"""The SQL-backed request list. Only the selected page carries plans and child histories."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import bindparam, false, func, or_, select, true, tuple_
from sqlalchemy.orm import aliased

from cmapi.core.approvals import ApprovalLedger
from cmapi.core.db.models import DECISION_EVENTS, OPEN_STATES, ApprovalRow, ChangeRequestRow as Request, RequestEventRow as Event
from cmapi.core.db.repo import REBUILT_REQUESTER, RequestRepo, approval_entry, request_ledger
from cmapi.core.listquery import Lister, ListQuery
from cmapi.core.views import request_body


def matching_requests(*, envs: set[str], status: str | None, state: str | None, cluster_id: str | None,
                      requested_by: str | None, q: str):
    matches = select(Request).where(Request.env.in_(envs))
    if state is not None:
        matches = matches.where(Request.status.in_(OPEN_STATES) if state == "open" else Request.status.not_in(OPEN_STATES))
    if status:
        matches = matches.where(Request.status == status)
    if cluster_id:
        matches = matches.where(Request.cluster_id == cluster_id)
    if requested_by:
        matches = matches.where(Request.requester_username == requested_by)
    if "\x00" in q:  # PostgreSQL text cannot contain NUL.
        return matches.where(false())
    if q:
        # Literal substring, including %, _ and backslash. The three stored identifiers are ASCII.
        matches = matches.where(or_(*(func.strpos(func.lower(col.collate("C")), q.lower()) > 0
                                      for col in (Request.request_id, Request.namespace, Request.cluster_id))))
    return matches


def decided_requests(matches, since):
    # The old MIN(at) was taken *after* the window predicate. Keep the first such event per
    # request (id breaks ties) so the page can scan the decision index in either direction.
    decisions = bindparam("decision_events", DECISION_EVENTS, expanding=True, literal_execute=True)
    candidate = aliased(Event)
    first = (select(candidate.id).where(candidate.request_id == Event.request_id, candidate.event.in_(decisions),
                                        candidate.at >= since).order_by(candidate.at, candidate.id).limit(1)
             .correlate(Event).scalar_subquery())
    return matches.join(Event, Event.request_id == Request.request_id).where(
        Event.event.in_(decisions), Event.at >= since, Event.id == first)


def page_summary(session, matches, boundary):
    """Letter counts over all matches and how many lie on the requested side of the cursor, in one row."""
    letter = func.upper(func.left(Request.request_id.collate("C"), 1))
    groups = matches.with_only_columns(letter.label("letter"), func.count().label("n"),
                                       func.count().filter(boundary).label("on_side")).group_by(letter).subquery()
    letters, on_side = session.execute(select(func.jsonb_object_agg(groups.c.letter, groups.c.n),
                                              func.sum(groups.c.on_side))).one()
    return letters or {}, int(on_side or 0)


def child_history(model, fields, *criteria):
    """One ordered array per displayed request. Joining both child tables would multiply events by approvals."""
    obj = func.jsonb_build_object(*(arg for field in fields for arg in (field, getattr(model, field))))
    return (select(func.jsonb_agg(obj).aggregate_order_by(model.id))
            .where(model.request_id == Request.request_id, *criteria).correlate(Request).scalar_subquery())


def request_page(repo: RequestRepo, matches, since: datetime | None, lister: Lister, query: ListQuery,
                 ledgers: dict[str, ApprovalLedger] | None) -> dict:
    query.validate_limit()
    cursor = lister.open_cursor(query.cursor, query) if query.cursor else None
    backwards = cursor is not None and cursor["d"] == "prev"
    if since is None:
        at, rid = Request.created_at, Request.request_id.collate("C")
    else:
        matches = decided_requests(matches, since)
        at, rid = Event.at, Event.request_id.collate("C")
    boundary = true()
    if cursor:
        stamp, name, cluster = cursor["k"]
        instant = datetime.fromtimestamp(-stamp, timezone.utc)
        tie = tuple_(rid, Request.cluster_id.collate("C"))
        # Expose the leading range to the index, and compare the full legacy key at equal times.
        if backwards:
            boundary = (at >= instant) & ((at > instant) | (tie < (name, cluster)))
        else:
            boundary = (at <= instant) & ((at < instant) | (tie > (name, cluster)))
    letters, on_side = page_summary(repo.s, matches, boundary)
    total = sum(letters.values())
    order = (at.asc(), rid.desc()) if backwards else (at.desc(), rid.asc())
    events = child_history(Event, ("at", "event", "status", "by", "note"))
    page = matches.add_columns(at, events).where(boundary).order_by(*order).limit(query.limit)
    if ledgers is None:
        approvals = child_history(ApprovalRow, ("approver_sub", "username", "groups", "comment", "relayed_by", "at"),
                                  ApprovalRow.decision == "approve")
        page = page.add_columns(REBUILT_REQUESTER, approvals)
    rows = repo.s.execute(page).all() if on_side else []
    if backwards:
        rows.reverse()
    start = on_side - len(rows) if backwards else total - on_side
    items, keys = [], []
    for row, when, history, *approval_data in rows:
        if ledgers is None:
            named, entries = approval_data
            ledger = request_ledger(row, named)
            if ledger:
                ledger.entries.extend(approval_entry(entry) for entry in entries or [])
        else:
            ledger = ledgers[row.request_id]
        items.append(request_body(row, ledger, history or []))
        keys.append([-when.timestamp(), row.request_id, row.cluster_id])
    return {"items": items, "page": lister.page_info(query, total, start, keys), "letters": letters}
