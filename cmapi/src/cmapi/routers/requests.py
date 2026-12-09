"""The requests router (docs/02, routers/requests.py): list, get, events, approval-status, and the
decisions :approve, :reject, :cancel, :retry. Every decision is an audit event."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import Depends, Query
from starlette.convertors import StringConvertor, register_url_convertor

from cmapi import __version__
from cmapi.core.approvals import decider_refusal
from cmapi.core.context import AppContext
from cmapi.core.db.repo import AuditRepo, JobRepo, RequestRepo, utcnow
from cmapi.core.docs import DocumentedRouter
from cmapi.core.errors import Problem
from cmapi.core.identity.checks import revert_payload
from cmapi.core.identity.claims import Identity, automation_roles_of, is_automated
from cmapi.core.lifecycle import Event as E, State as S, transition
from cmapi.core.listquery import ListQuery
from cmapi.core.models import ApprovalStatus, ChangeRequest, DecisionBody, RequestEvents, RequestPage
from cmapi.core.naming import is_smoke_name
from cmapi.core.observability import APPROVAL_WAIT
from cmapi.core.reports import window_days
from cmapi.core.views import request_view
from cmapi.routers import Cursor, Limit, RequestId, caller, ctx, require

router = DocumentedRouter("requests", prefix="/api/v1", version=__version__, group="Requests and approvals",
                          description="The change requests: each write to a namespace is one request, with its approvals, "
                                      "its pull request and its events. Approve, reject, cancel, retry or revert a request here.")


def _visible_envs(c: AppContext, who: Identity) -> set[str]:
    envs = c.cfg.roles.environments(who, "requests:read")
    return set(c.cfg.allowed_environments) if envs is None else envs


@router.read("/requests", summary="List requests",
             returns="One page of requests, newest first (with decidedSince, the newest decision first), with the cursors "
                     "of the pages beside it.",
             permission="requests:read", response_model=RequestPage,
             problems=["invalid-cursor", "invalid-limit", "validation-failed"])
def list_requests(
        status: str | None = Query(default=None, examples=["pending_approval"],
                                   description="Only the requests in this lifecycle state."),
        state: str | None = Query(default=None, examples=["open"],
                                  description="`open` gives the requests that are not finished: pending_approval, approved, "
                                              "pr_open, applied, merge_failed, merged, awaiting_prune and sync_failed. `closed` gives all the others. "
                                              "Another value returns 422 `validation-failed`."),
        approver: str | None = Query(default=None, examples=["me"],
                                     description="With `me`, only the pending requests that `:approve` would take the "
                                                 "caller's approval of now: the caller has requests:approve in the request's "
                                                 "environment, is a person, has not approved it, is not its requester, its "
                                                 "submitter or an owner of the client that filed it (unless the rule allows "
                                                 "self-approval), and is in an approving group it still needs. Any other value has "
                                                 "no effect."),
        cluster_id: str | None = Query(default=None, alias="clusterId", examples=["CRC"],
                                       description="Only the requests for this cluster."),
        requested_by: str | None = Query(default=None, alias="requestedBy", examples=["cmapi.requester"],
                                         description="Only the requests that this username opened."),
        q: str = Query(default="", examples=["payments"],
                       description="Text that the request ID, the namespace or the cluster ID contains. Case does not matter."),
        decided_since: str | None = Query(default=None, alias="decidedSince", examples=["7d"],
                                          description="Only the requests whose approval was decided in the days before now "
                                                      "(`1d` to `395d`): approved by people, approved by a policy when "
                                                      "submitted, or rejected. The newest decision first. With "
                                                      "`approver=me`, or another value, 422 `validation-failed`."),
        limit: Limit = 50,
        cursor: Cursor = None,
        who: Identity = Depends(require("requests:read")), c: AppContext = Depends(ctx)) -> dict:
    """One page of requests in the environments where the caller may read requests, newest first.
    `approver=me` keeps only the pending requests that `:approve` would take the caller's approval of now. `decidedSince`
    keeps the requests decided in the window, newest decision first: the Approvals tab's "Recently decided" (#304). Who
    decided, and how, is the request's `approved`, `plan_auto_approved` or `rejected` event, with `approval`."""
    if state not in (None, "open", "closed"):
        raise Problem.unprocessable("validation-failed", f"state is open or closed, not {state}")
    decided: dict[str, datetime] | None = None
    if decided_since is not None:
        if approver == "me":
            raise Problem.unprocessable("validation-failed", "approver=me lists pending requests and decidedSince decided ones: "
                                                             "send one of them")
        since = datetime.now(timezone.utc) - timedelta(days=window_days(decided_since, "decidedSince"))
    with c.db.session() as s:
        repo = RequestRepo(s)
        envs, wanted, ledgers = _visible_envs(c, who), status, None
        filters = dict(cluster_id=cluster_id, requested_by=requested_by, open_=None if state is None else state == "open")
        found = None if decided_since is None else repo.decisions_since(since, status=status, envs=envs, **filters)   # newest decision first
        if approver == "me":
            # :approve's checks of the caller alone (decider_refusal) decide whole environments before anything is read, and
            # the query keeps only the pending requests there, so the 5000-row window holds candidates only (#851).
            automated = _automated(c, who)
            permitted = {env: c.cfg.roles.allowed(who, "requests:approve", env) for env in envs}
            envs = {env for env, ok in permitted.items() if decider_refusal(who, "approve", ok, automated) is None}
            if status and status != S.PENDING_APPROVAL.value:
                envs = set()                # only a pending request can be approved, so another status lists none
            wanted = S.PENDING_APPROVAL.value
        rows = repo.list(status=wanted, envs=envs, **filters) if found is None else [r for r, _ in found]
        decided = None if found is None else {r.request_id: at for r, at in found}
        if q:
            t = q.lower()
            rows = [r for r in rows if t in r.request_id.lower() or t in r.namespace.lower() or t in r.cluster_id.lower()]
        if approver == "me":
            # Then the ledger's checks, :approve's own rule, on every candidate's ledger, read in two statements (#840, #851).
            ledgers = repo.ledgers(rows)
            rows = [r for r in rows if r.request_id in ledgers
                    and ledgers[r.request_id].can_approve(who, permitted=permitted[r.env], automated=automated)]
        # Page over the bare rows, then view the page only: its ledgers at once, then each row's plan and events.
        # The sort "newest" orders by `_created`: the submit, or the decision with decidedSince.
        paging = [{"name": r.request_id, "clusterId": r.cluster_id, "_row": r,
                   "_created": (decided[r.request_id] if decided is not None else r.created_at).timestamp()} for r in rows]
        page = c.lister.page(paging, ListQuery(q="", sort="newest", limit=limit, cursor=cursor,
                                               context={"status": status or "", "state": state or "", "approver": approver or "", "q": q,
                                                        "clusterId": cluster_id or "", "requestedBy": requested_by or "",
                                                        # only when sent, so a cursor of the other lists stays valid
                                                        **({"decidedSince": decided_since} if decided_since else {})}))
        shown = [it["_row"] for it in page["items"]]
        if ledgers is None:
            ledgers = repo.ledgers(shown)
        page["items"] = [request_view(repo, r, with_events=True, ledgers=ledgers) for r in shown]
    return page


def _automated(c: AppContext, who: Identity) -> bool:
    """A service client or an automation account, by the instance's identity.automationRoles: the reading of the requester
    check (Pipeline.requester_for). Such a caller decides no request (#811)."""
    return is_automated(who, automation_roles_of(c.pipeline.identity))


class RequestIdConvertor(StringConvertor):
    """A request ID in a path: never a colon. RequestRepo.next_id makes req-YYYYMMDD-NNNN, and a colon starts a custom
    method (Google AIP-136: "The HTTP URI must use a `:` character followed by the custom verb"). Without it the read's
    {request_id} took "x:approve" too, so GET and HEAD on a POST action answered as a read of request "x:approve" (401 or
    404) instead of 405 with Allow: POST."""
    regex = "[^/:]+"


register_url_convertor("request_id", RequestIdConvertor())


@router.read("/requests/{request_id:request_id}", summary="Get a request",
             returns="The request with its approval ledger, its pull request and every event so far.",
             permission="requests:read", response_model=ChangeRequest,
             problems=["object-not-found", "environment-forbidden"])
def get_request(request_id: RequestId, who: Identity = Depends(require("requests:read")), c: AppContext = Depends(ctx)) -> dict:
    """The request with its approval ledger, its PR and every event so far."""
    with c.db.session() as s:
        repo = RequestRepo(s)
        row = repo.get(request_id)
        c.cfg.roles.require(who, "requests:read", row.env)
        return request_view(repo, row)


@router.read("/requests/{request_id}/events", summary="List a request's events",
             returns="Every state change of the request, oldest first.",
             permission="requests:read",
             response_model=RequestEvents, problems=["object-not-found", "environment-forbidden"])
def get_events(request_id: RequestId, who: Identity = Depends(require("requests:read")), c: AppContext = Depends(ctx)) -> dict:
    """Every state change of the request, oldest first: what the portal's WorkflowViewer draws."""
    with c.db.session() as s:
        repo = RequestRepo(s)
        row = repo.get(request_id)
        c.cfg.roles.require(who, "requests:read", row.env)
        return {"requestId": row.request_id, "status": row.status,
                "events": [{"at": e.at, "event": e.event, "status": e.status, "by": e.by, "note": e.note}
                           for e in repo.events(request_id)]}


@router.read("/requests/{request_id}/approval-status", summary="Get a request's approval status",
             returns="Whether the request is approved, its status and the plan hash that its pull request must carry.",
             permission="requests:read", response_model=ApprovalStatus,
             problems=["object-not-found", "environment-forbidden"])
def approval_status(request_id: RequestId, who: Identity = Depends(require("requests:read")), c: AppContext = Depends(ctx)) -> dict:
    """What the cmapi check in CI asks: the request is approved (or further along) and the plan hash the PR must carry."""
    with c.db.session() as s:
        row = RequestRepo(s).get(request_id)
        c.cfg.roles.require(who, "requests:read", row.env)
        # applied and merge_failed (#286) are past pr_open and before merged: a check CI runs on the PR then must read approved.
        approved = row.status in ("approved", "pr_open", "applied", "merge_failed", "merged", "awaiting_prune", "synced")
        return {"requestId": row.request_id, "approved": approved, "status": row.status, "planHash": row.plan_hash}


@router.write("/requests/{request_id}:approve", summary="Approve a request",
              returns="The request with this approval recorded; `status` says whether more approvals are needed.",
              permission="requests:approve",
              response_model=ChangeRequest, status_code=200,
              problems=["object-not-found", "not-pending", "person-required", "already-approved", "self-approval", "not-eligible",
                        "environment-forbidden", "capacity-exceeded"])
def approve(request_id: RequestId, body: DecisionBody | None = None, who: Identity = Depends(require("requests:approve")),
            c: AppContext = Depends(ctx)) -> dict:
    """Records one approval from an eligible person. When every slot is filled the request becomes approved
    and the worker opens the bot PR. The approver's own token decides: no relay, no Git review. A service client or an
    automation account decides no request: 403 person-required (#811). The last approval checks the capacity that the
    request holds again: when the cluster can no longer take it, 422 capacity-exceeded, and neither the approval nor the
    state change is recorded."""
    comment = (body.comment if body else "") or ""
    with c.db.session() as s:
        repo, jobs = RequestRepo(s), JobRepo(s)
        # Locked for the whole decision: two approvers count each other, and a person counts once.
        row = repo.get_for_update(request_id)
        # As in reject: a role that does not cover this environment gets environment-forbidden, with where it does apply (#141).
        c.cfg.roles.require(who, "requests:approve", row.env)
        if row.status != S.PENDING_APPROVAL.value:
            raise Problem.conflict("not-pending", f"{request_id} is {row.status}", state=row.status)
        ledger = repo.ledger(row)
        if ledger is None:
            raise Problem.conflict("not-pending", f"{request_id} needs no approval", state=row.status)
        met = ledger.approve(who, permitted=c.cfg.roles.allowed(who, "requests:approve", row.env), comment=comment,
                             automated=_automated(c, who))
        repo.record_approval(row, who, comment, None, ledger.counted_for())
        AuditRepo(s).record(who, "request.approve", request_id, {"comment": comment})
        if met:
            repo.move(row, E.APPROVED, who.username, "approval count met")
            # "approved: The count is met (auto or :approve) and capacity still fits" (docs/01): after the row lock that move
            # takes, and under the cluster's lock (#62).
            c.pipeline.capacity.confirm(s, row.request_id, row.cluster_id, row.env)
            if row.approved_at and row.created_at and row.requirement:
                APPROVAL_WAIT.labels(row.requirement.get("rule", "")).observe((row.approved_at - row.created_at).total_seconds())
            jobs.enqueue("push_branch", request_id=request_id, cluster_id=row.cluster_id)
            jobs.enqueue("channel_notify", request_id=request_id, cluster_id=row.cluster_id, payload={"kind": "approved"})
        return request_view(repo, row)


@router.write("/requests/{request_id}:reject", summary="Reject a request",
              returns="The request, now rejected.",
              permission="requests:reject",
              response_model=ChangeRequest, status_code=200,
              problems=["object-not-found", "not-pending", "validation-failed", "person-required", "already-approved",
                        "self-approval", "not-eligible", "environment-forbidden"])
def reject(request_id: RequestId, body: DecisionBody, who: Identity = Depends(require("requests:reject")),
           c: AppContext = Depends(ctx)) -> dict:
    """Rejects a pending request with a comment, which the requester sees. Releases the namespace lock. The rejecter is
    checked as an approver is: a person, not a service client or an automation account (#811), in an approving group that
    the request still needs, not its requester where the environment forbids self-approval, and not a person who approved
    it. One rejection ends the request."""
    if not body.comment.strip():
        raise Problem.unprocessable("validation-failed", "A comment is required to reject")
    with c.db.session() as s:
        repo, jobs = RequestRepo(s), JobRepo(s)
        # Locked for the whole decision, as in approve: the eligibility is checked against the approvals that count now.
        row = repo.get_for_update(request_id)
        c.cfg.roles.require(who, "requests:reject", row.env)
        transition(S(row.status), E.REJECTED)                  # 409 not-pending unless pending_approval
        ledger = repo.ledger(row)
        if ledger is None:
            raise Problem.conflict("not-pending", f"{request_id} needs no approval", state=row.status)
        decided_for = ledger.reject(who, permitted=c.cfg.roles.allowed(who, "requests:reject", row.env),
                                    automated=_automated(c, who))
        repo.record_rejection(row, who, body.comment, decided_for)
        repo.move(row, E.REJECTED, who.username, body.comment)
        AuditRepo(s).record(who, "request.reject", request_id, {"comment": body.comment})
        jobs.enqueue("channel_notify", request_id=request_id, cluster_id=row.cluster_id, payload={"kind": "rejected"})
        return request_view(repo, row)


@router.write("/requests/{request_id}:cancel", summary="Cancel a request",
              returns="The request, now cancelled; the worker then closes its pull request and deletes its branch.",
              permission="requests:cancel",
              response_model=ChangeRequest, status_code=200,
              problems=["object-not-found", "invalid-transition", "environment-forbidden"])
def cancel(request_id: RequestId, who: Identity = Depends(require("requests:cancel")), c: AppContext = Depends(ctx)) -> dict:
    """The requester, or an operator, withdraws a request before its apply starts and before its merge is sent to the Git host;
    after either, 409 `invalid-transition`. The worker then closes its PR and deletes its branch."""
    with c.db.session() as s:
        repo, jobs = RequestRepo(s), JobRepo(s)
        # Locked first: the apply job writes apply_started, and the merge job merge_started (#858), under the same lock, so the
        # two cannot interleave (#286). Both are committed before their job's first external write (jobs/delivery.py).
        row = repo.get_for_update(request_id)
        c.cfg.roles.require(who, "requests:cancel", row.env)
        marks = {e.event for e in repo.events(request_id)} if row.status == S.PR_OPEN.value else set()
        if "apply_started" in marks:
            raise Problem.conflict("invalid-transition", f"{request_id}: an apply has started, so the cluster may be ahead of "
                                                         "main; it can no longer be cancelled", state=row.status)
        if "merge_started" in marks and repo.delivery_mark(request_id, "merge_started") is not None:
            # The host may have merged, and the cleanup a cancel queues would delete the branch while main holds the change.
            # Only the mark of the PR that is open now counts: after a :retry from failed, the earlier PR's says nothing of it.
            raise Problem.conflict("invalid-transition", f"{request_id}: its merge was sent to the Git host, so main may hold "
                                                         "the change; it can no longer be cancelled", state=row.status)
        repo.move(row, E.CANCEL, who.username, actor_is_requester=row.requester_username == who.username,
                  actor_is_operator=c.cfg.roles.is_operator(who, row.env))
        AuditRepo(s).record(who, "request.cancel", request_id, None)
        jobs.enqueue("git_cleanup", request_id=request_id, cluster_id=row.cluster_id)
        return request_view(repo, row)


@router.write("/requests/{request_id}:retry", summary="Retry a failed request",
              returns="The request, with the next delivery step queued for the worker: the pull request again (from "
                      "failed), the merge (merge_failed), or the apply, the prune or the sync watch (sync_failed).",
              permission="requests:retry",
              response_model=ChangeRequest, status_code=200,
              problems=["object-not-found", "invalid-transition", "change-pending", "environment-forbidden",
                        "capacity-exceeded"])
def retry(request_id: RequestId, who: Identity = Depends(require("requests:retry")), c: AppContext = Depends(ctx)) -> dict:
    """Queues the next delivery step; the worker runs it after this answer. From failed: re-takes the namespace lock (409
    if another request holds it) and the capacity the request held (422 capacity-exceeded if the cluster can no longer take
    it), and pushes the branch and opens the PR again. From merge_failed: merges again. From
    sync_failed: applies again (an apply that had not finished), looks for the pruned namespace again (a delete), or
    watches the sync again."""
    with c.db.session() as s:
        repo, jobs = RequestRepo(s), JobRepo(s)
        row = repo.get(request_id)
        c.cfg.roles.require(who, "requests:retry", row.env)
        before = row.status
        if before == S.FAILED.value and is_smoke_name(row.namespace):
            # #765: a failed smoke request ended its step and the run's cleanup with it; sent again, it would make or remove a
            # namespace that no run waits on. A new run of cluster-onboard tries again.
            raise Problem.conflict("invalid-transition", f"{request_id} is cluster-onboard's smoke test's and failed, which ended "
                                                         "its run: it is not retried; start cluster-onboard again",
                                   state=row.status)
        after = repo.move(row, E.RETRY, who.username, "retry requested")
        if after is S.APPROVED:
            c.pipeline.capacity.confirm(s, row.request_id, row.cluster_id, row.env)   # the hold it took again still fits (#62)
        row.attempts = 0
        AuditRepo(s).record(who, "request.retry", request_id, {"from": before})
        # Which job :retry runs (#286; Fable's design 2.5).
        if after is S.APPROVED:
            jobs.enqueue("push_branch", request_id=request_id, cluster_id=row.cluster_id)
        elif after is S.MERGE_FAILED:
            jobs.enqueue("merge", request_id=request_id, cluster_id=row.cluster_id)
        elif row.action == "delete":                       # sync_failed after a prune that could not be confirmed
            jobs.enqueue("prune", request_id=request_id, cluster_id=row.cluster_id)
        elif not row.merge_sha and row.pr:                 # apply mode: an apply that had not finished, before any merge
            jobs.enqueue("apply", request_id=request_id, cluster_id=row.cluster_id, payload={"since": utcnow().isoformat()})
        else:
            jobs.enqueue("watch_sync", request_id=request_id, cluster_id=row.cluster_id, payload={"since": utcnow().isoformat()})
        return request_view(repo, row)


@router.write("/requests/{request_id}:revert", summary="Revert a sync-failed request",
              returns="The request, with its revert queued: the worker marks it reverted and opens a new request that "
                      "restores the folder.",
              permission="requests:retry",
              response_model=ChangeRequest, status_code=200,
              problems=["object-not-found", "invalid-transition", "environment-forbidden", "identity-incomplete"])
def revert(request_id: RequestId, who: Identity = Depends(require("requests:retry")), c: AppContext = Depends(ctx)) -> dict:
    """Queues the revert of a sync_failed request: the worker marks it reverted and opens a new request that
    restores the folder as it was before the plan, through the same approval rules, in one transaction. The new
    request's ID is in the events."""
    with c.db.session() as s:
        repo, jobs = RequestRepo(s), JobRepo(s)
        row = repo.get(request_id)
        c.cfg.roles.require(who, "requests:retry", row.env)
        transition(S(row.status), E.REVERT)                    # 409 invalid-transition unless sync_failed
        if row.plugin == "adoption":
            # The adoption design's D11, step 4 (Fable's A2): a revert would remove the folder, and Argo CD would then prune
            # objects that existed before cmapi. :retry, after the cause is removed, is the way out.
            raise Problem.conflict("invalid-transition", f"{request_id} is an adoption: it is never reverted, because a revert "
                                                         "would prune objects that existed before cmapi; :retry it once the "
                                                         "cause is removed", state=row.status)
        if is_smoke_name(row.namespace):
            # #765, D14: a revert is an ordinary request on a namespace that only cluster-onboard's smoke test may change (D13),
            # and it would undo what the smoke test checked: a create's revert deletes by name what the create refused to touch.
            raise Problem.conflict("invalid-transition", f"{request_id} is cluster-onboard's smoke test's: it is never reverted, "
                                                         "since its run alone changes its namespace; :retry it once the cause "
                                                         "is removed", state=row.status)
        if not row.merge_sha:
            # Before any merge Git holds nothing to revert, while the cluster may hold part of the plan: the owner decides how
            # that is undone (#286, the arbitration's row 15). Until then, :retry.
            raise Problem.conflict("invalid-transition", f"{request_id} was never merged: there is nothing in Git to revert; "
                                                         ":retry applies it again", state=row.status)
        # The caller is the submitter of the request the revert opens, and its service client's owners are taken now, as when
        # a client files one (#807): under selfApproval: false neither may approve it. The caller's identity is checked here,
        # as on its own request (#816). A client whose owners cannot be read is refused (503 idp-unavailable), and one whose
        # owner the directory does not know with 500 internal-error (#789, #817): before anything is recorded.
        initiator = c.pipeline.revert_initiator(who, warn=who.sub != row.requester_sub)
        if jobs.enqueue("open_revert", request_id=request_id, cluster_id=row.cluster_id, payload=revert_payload(initiator)) is None:
            # A revert is queued already (uq_jobs_pending), and its job names one submitter. The same caller asking again gets
            # the answer of the first call. Anyone else is refused: a 200 would record a revert that this call did not queue,
            # by a caller the new request does not hold.
            queued = jobs.pending("open_revert", request_id)
            if queued is None or ((queued.payload or {}).get("initiator") or {}).get("sub") != who.sub:
                raise Problem.conflict("invalid-transition", f"A revert of {request_id} is already queued", state=row.status)
            return request_view(repo, row)
        repo.event(row, "revert_requested", who.username, "")
        AuditRepo(s).record(who, "request.revert", request_id, None)
        return request_view(repo, row)
