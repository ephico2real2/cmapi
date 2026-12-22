"""The quotas plugin: GET /quotas, :suggest and :export over the watch cache, on the one list contract (docs/01, Lists), and
one namespace's quota and container limits, GET, PUT and PATCH .../namespaces/{ns}/quota and .../limitrange (docs/02, the
endpoint catalog; story #22). A write of either is a namespace change request (Pipeline.plan_namespace), as a tier or quota
PATCH on the namespace is.

Each row carries its usage verdict from the latest daily sweep (capacity/sweep.py, #310), read in one query and joined in
memory: docs/01, "Rows come from the watch cache joined in memory with the latest verdicts and recommendations; nothing calls
Thanos and nothing queries the database per row". Recommendations are docs/03's phase 6 and not built.

One namespace that cmapi cannot fully read never fails the list: its row names what in `problems`, and the other rows are
unchanged (#1159, a quantity; #1167, a tier that the catalog no longer has)."""
from __future__ import annotations

from typing import Annotated, Any, Iterator, Mapping

from fastapi import Depends, Query, Request, Response
from fastapi.responses import StreamingResponse

from cmapi import __version__
from cmapi.capacity.sweep import LEAD_PERMISSION, VerdictRepo, row_verdict, shadow_until
from cmapi.capacity.verdicts import VERDICTS
from cmapi.core.clients.kube import WatchCache
from cmapi.core.context import AppContext
from cmapi.core.db.repo import AuditRepo, RequestRepo
from cmapi.core.docs import DocumentedRouter
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.listquery import ListQuery, severity
from cmapi.core.models import (ChangeRequest, LimitRangePatch, LimitRangePut, LimitRangeView, PlanView, QuotaPage, QuotaPatch,
                               QuotaPut, QuotaView, Suggestions)
from cmapi.core.registry import ClusterState
from cmapi.core.render.manifests import objects_of, own_limit_range, own_quota
from cmapi.core.tiers import BEYOND_TIER, TierCatalog, TierError
from cmapi.plugins.namespaces.reads import READ_PROBLEMS, read_namespace, send_etag
from cmapi.plugins.namespaces.router import (CHANGE_PROBLEMS, NAMESPACE_ETAG_HEADER, ON_BEHALF_PROBLEMS, RENDER_PROBLEMS,
                                             WRITE_PROBLEMS, change_write)
from cmapi.routers import ClusterId, Cursor, DryRun, Limit, NamespaceName, ctx, idempotency_key, if_match, require

router = DocumentedRouter("quotas", prefix="/api/v1", version=__version__, group="Capacity and placement",
                          description="The quota of each managed namespace on every cluster of the instance: a paged list, "
                                      "type-ahead matches and a CSV export; and one namespace's quota and container limits, "
                                      "read with its ETag and changed through a change request.")
# The filters that the list and its export share, so that an export returns the rows that the list shows.
Text = Annotated[str, Query(examples=["payments"],
                            description="Text that the name, the team label or the app label contains. Case does not matter.")]
Env = Annotated[str | None, Query(examples=["dev"], description="Only the namespaces of this environment (`cmapi.net/env`).")]
ClusterFilter = Annotated[str | None, Query(alias="clusterId", examples=["CRC"], description="Only the namespaces on this cluster.")]
Team = Annotated[str | None, Query(examples=["payments"], description="Only the namespaces of this team (the label that metadata-keys.yaml names in `teamKey`, `cmapi.net/team` by default).")]
Tier = Annotated[str | None, Query(examples=["small"], description="Only the namespaces of this tier (`cmapi.net/tier`).")]
Sort = Annotated[str, Query(examples=["used"],
                            description="`name` sorts by name, A to Z. `used` puts the highest use first: the largest of "
                                        "CPU, memory and pods, each as used divided by hard. `severity` puts the most urgent "
                                        "first: `quota-tight` or 95% or more, then 80% or more, then `idle`, "
                                        "`quota-oversized` or `requests-oversized`, then the others.")]
State = Annotated[str | None, Query(examples=["near-limit"],
                                    description="Only the namespaces that one attention count of `facets` counts: `quota-tight`, "
                                                "`near-limit`, `oversized`, `idle`, `tier-outdated`, `open-request` or "
                                                "`needs-attention`. Another value returns 422 `validation-failed`.")]
Verdict = Annotated[str | None, Query(examples=["quota-tight"],
                                      description="Only the namespaces whose usage verdict is this one: `quota-tight`, `idle`, "
                                                  "`quota-oversized`, `requests-oversized`, `right-sized` or `insufficient-data`. "
                                                  "Another value returns 422 `validation-failed`.")]

COLUMNS = ["name", "clusterId", "env", "team", "tier", "cpuUsed", "cpuHard", "memoryUsed", "memoryHard", "podsUsed", "podsHard",
           "used", "expiresAt", "tierOutdated", "verdict"]


def readable_caches(c: AppContext, who: Identity) -> Iterator[tuple[ClusterState, str, WatchCache]]:
    """(cluster, its environment, its watch cache) of each connected cluster whose environment the caller may read."""
    for st in c.registry.connected():
        env = st.policy.environment if st.policy else None
        if env is None or not c.cfg.roles.allowed(who, "objects:read", env):
            continue
        cache = st.cache                    # once: the registry clears it when the cluster drops, after `connected()` (#402)
        if cache is None:
            continue
        yield st, env, cache


def suggest_rows(c: AppContext, who: Identity) -> list[dict[str, Any]]:
    """What a suggestion is matched on and shows (core/listquery.py, match_rank and Lister.suggest): the name, cluster, team
    and app of each managed namespace that quota_rows lists.

    Nothing from the database or the quotas (#1126). A suggestion is asked for on each keystroke: two in three calls of the
    design load. Building the whole quota list for it, with its three database reads, was most of the route's CPU at 5,000
    namespaces. A tier that tiers.yaml no longer has is no refusal here, as it is none in quota_rows (#1167): a suggestion
    shows no tier."""
    rows = []
    for st, env, cache in readable_caches(c, who):
        for ns in cache.all("Namespace"):
            labels = ns["metadata"].get("labels") or {}
            if labels.get("cmapi.net/managed") != "true":
                continue
            rows.append({"name": ns["metadata"]["name"], "clusterId": st.cluster_id, "team": c.cfg.metadata.team_of(labels),
                         "app": labels.get("cmapi.net/app")})
    return rows


def _tier_outdated(c: AppContext, env: str | None, tier: str | None, tier_hash: str | None) -> tuple[bool, dict | None]:
    """(tier-outdated, the row's problem) of a tier label. A label that the catalog does not have here, such as a retired
    tier, is not outdated, as GET .../quota reads it (_tier_facts), and the row names the TierError that resolving the live
    label gives (#1167). A change of the namespace checks the tier that Git holds (review of PR #1172, F6)."""
    if not tier or not env:
        return False, None
    try:
        return c.cfg.tiers.is_outdated(env, tier, tier_hash), None
    except TierError as exc:
        return False, {"code": exc.code, "detail": exc.detail}


def _unread_problem(quota: str, keys: tuple[str, ...], at_requests: tuple[str, ...],
                    waiting: tuple[str, ...]) -> dict[str, str]:
    """The problem of a quota whose quantities of `keys` cmapi cannot read (#1159): capacity_ledger.py, _list_usage. It names
    the quota, as a namespace can hold several and the row shows one (review of PR #1172, F3). `at_requests`: the resources
    that capacity counts at the namespace's live requests instead, as docs/02 says, "with a warning" (#1175). `waiting`:
    those it cannot count yet, for want of live requests that it can read (QuotaFacts). `keys` of ("spec",) or ("spec.hard",):
    that field is not a mapping (quota_facts, #1211)."""
    if keys in (("spec",), ("spec.hard",)):
        detail = f"cmapi cannot read {keys[0]} of ResourceQuota {quota}: it is not a mapping. `used` leaves it out"
        if waiting:
            detail += ". Capacity is unknown until the quota is readable"
        return {"code": "quantity-unreadable", "detail": detail}
    detail = (f"cmapi cannot read {', '.join(keys)} of ResourceQuota {quota}: a quantity does not parse, or is above "
              "2^63-1. `used` leaves it out")
    if at_requests:
        detail += f". Capacity counts its {' and '.join(at_requests)} at the namespace's live requests (status.used)"
    if waiting:
        detail += f". Capacity is unknown until status.used is readable for {' and '.join(waiting)}"
    return {"code": "quantity-unreadable", "detail": detail}


def _pair(used: Mapping[str, Any], hard: Mapping[str, Any], key: str) -> list[str | None]:
    """[used, hard] of one key, as text: a raw value of another JSON type is shown, as GET .../quota shows it, and does not
    fail the page (review of PR #1172, F5)."""
    return [None if v is None else str(v) for v in (used.get(key, "0"), hard.get(key))]


def quota_rows(c: AppContext, who: Identity) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with c.db.session() as s:
        open_map = RequestRepo(s).open_namespaces()
        verdicts = VerdictRepo(s).latest() if c.usage.configured else {}
        first = VerdictRepo(s).first_days() if c.usage.configured else {}
    for st, env, cache in readable_caches(c, who):
        # docs/03, "Shadow period": a cluster's verdicts reach teams 30 days after its first sweep; platform leads
        # (reports:read) see them from the first day.
        until = shadow_until(first.get(st.cluster_id), c.analysis.shadow_days)
        hidden = until if until is not None and not c.cfg.roles.allowed(who, LEAD_PERMISSION, env) else None
        # The row shows one managed quota of its namespace, the last that the cache holds; it names every one that cmapi
        # cannot read, so a second quota never hides it (review of PR #1172, F3).
        quotas: dict[str, dict[str, Any]] = {}
        unread: dict[str, list[tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...]]]] = {}   # _unread_problem's
        for q in cache.all("ResourceQuota"):
            meta = q["metadata"]
            if (meta.get("labels") or {}).get("cmapi.net/managed") != "true":
                continue
            quotas[meta["namespace"]] = q
            if q.get("_listUnread"):
                unread.setdefault(meta["namespace"], []).append((meta["name"], q["_listUnread"], q.get("_atRequests", ()),
                                                                 q.get("_waiting", ())))
        for ns in cache.all("Namespace"):
            m = ns["metadata"]
            labels, ann = m.get("labels") or {}, m.get("annotations") or {}
            if labels.get("cmapi.net/managed") != "true":
                continue
            q = quotas.get(m["name"], {})
            spec = q.get("spec") or {}
            hard = spec.get("hard") if isinstance(spec, Mapping) else None
            if not isinstance(hard, Mapping):
                hard = {}                   # not a mapping: _unread_problem names it (quota_facts)
            used = (q.get("status") or {}).get("used") or {}
            tier = labels.get("cmapi.net/tier")
            tier_hash = (q.get("metadata", {}).get("annotations") or {}).get("cmapi.net/tier-hash")
            outdated, tier_problem = _tier_outdated(c, env, tier, tier_hash)
            problems = [_unread_problem(*entry) for entry in sorted(unread.get(m["name"], []))]
            if tier_problem:
                problems.append(tier_problem)
            rows.append({"name": m["name"], "clusterId": st.cluster_id, "env": labels.get("cmapi.net/env"),
                         "team": c.cfg.metadata.team_of(labels), "app": labels.get("cmapi.net/app"), "tier": tier,
                         "cpu": _pair(used, hard, "requests.cpu"), "memory": _pair(used, hard, "requests.memory"),
                         "pods": _pair(used, hard, "pods"),
                         "used": q["_listUsage"] if q else 0.0,
                         "expiresAt": ann.get("cmapi.net/expires-at"), "tierHash": tier_hash,
                         "tierOutdated": outdated, "problems": problems,
                         "openRequest": open_map.get((st.cluster_id, m["name"])),
                         **row_verdict(verdicts.get((st.cluster_id, m["name"])), c.usage.configured, hidden)})
    return rows


# docs/01, Lists: "facets.attention counts quota-tight, near limit (80% or more of any hard limit), open recommendation,
# oversized, idle and open request". tier-outdated is the catalog's (#301); the recommendation is phase 6 and not built.
FACETS = {"quota-tight": lambda r: r.get("verdict") == "quota-tight", "near-limit": lambda r: r["used"] >= 0.8,
          "oversized": lambda r: r.get("verdict") in ("quota-oversized", "requests-oversized"),
          "idle": lambda r: r.get("verdict") == "idle", "tier-outdated": lambda r: r["tierOutdated"],
          "open-request": lambda r: bool(r.get("openRequest")),
          # The heading's "{N} need attention" (mockups/portal/Main.dc.html, quotaView: severity(x) > 0).
          "needs-attention": lambda r: severity(r["used"], r.get("verdict")) > 0}
# docs/01, Lists: "sort is name (default), used (highest percentage of quota first) or severity". The shared Lister also
# knows `newest`, the request list's order (core/context.py), which a quota row has no time for.
SORTS = ("name", "used", "severity")


def _query(q: str, env: str | None, cluster_id: str | None, team: str | None, tier: str | None, sort: str, limit: int,
           cursor: str | None, starts_with: str | None, state: str | None = None, verdict: str | None = None) -> ListQuery:
    if sort not in SORTS:
        raise Problem.bad_request("invalid-sort", f"Unknown sort {sort}")
    if verdict and verdict not in VERDICTS:
        raise Problem.unprocessable("validation-failed", f"verdict is one of {list(VERDICTS)}, not {verdict}")
    return ListQuery(q=q, filters={"env": env or "", "clusterId": cluster_id or "", "team": team or "", "tier": tier or "",
                                   "verdict": verdict or ""},
                     sort=sort, limit=limit, cursor=cursor, starts_with=starts_with, context={"state": state or ""})


def _in_state(rows: list[dict[str, Any]], state: str | None) -> list[dict[str, Any]]:
    """The rows that one attention count covers. The counts in `facets` stay those of the other filters, so the chips keep their numbers."""
    if not state:
        return rows
    if state not in FACETS:
        raise Problem.unprocessable("validation-failed", f"state is one of {sorted(FACETS)}, not {state}")
    return [r for r in rows if FACETS[state](r)]


@router.read("/quotas", summary="List namespace quotas",
             returns="One page of namespaces with their quota, used and hard, the attention counts, and the cursors of"
                     " the pages beside it.",
             permission="objects:read", response_model=QuotaPage,
             problems=["invalid-cursor", "invalid-sort", "invalid-limit", "validation-failed"])
def quotas(q: Text = "", env: Env = None, cluster_id: ClusterFilter = None, team: Team = None, tier: Tier = None,
           state: State = None, verdict: Verdict = None, sort: Sort = "name", limit: Limit = 50, cursor: Cursor = None,
           starts_with: str | None = Query(default=None, alias="startsWith", examples=["p"],
                                           description="With `sort=name`, the page starts at the first name at or after this "
                                                       "text. Use it to jump to a letter."),
           who: Identity = Depends(require("objects:read")), c: AppContext = Depends(ctx)) -> dict:
    """One page of managed namespaces in the caller's environments with hard and used requests.cpu,
    requests.memory and pods from the watch cache, their tier, whether the catalog moved on (tier-outdated), their usage
    verdict from the latest daily sweep, and the attention counts over the current filters."""
    rows = quota_rows(c, who)
    query = _query(q, env, cluster_id, team, tier, sort, limit, cursor, starts_with, state, verdict)
    if not state:
        return c.lister.page(rows, query, facets=FACETS)
    # The attention counts are over the other filters, not over the chosen state: each chip keeps its number. The rows of
    # the other filters are found once for all seven counts (#1126), not once for each.
    page = c.lister.page(_in_state(rows, state), query)
    others = c.lister.filtered(rows, query)
    page["facets"] = {name: sum(1 for r in others if test(r)) for name, test in FACETS.items()}
    return page


@router.read("/quotas:suggest", summary="List quota search suggestions",
             returns="Up to ten namespaces that match the text, each with why it matched.",
             permission="objects:read", response_model=Suggestions)
def suggest(q: str = Query(default="", examples=["pay"],
                           description="The text to match. Fewer than two characters return no match."), who: Identity = Depends(require("objects:read")),
            c: AppContext = Depends(ctx)) -> dict:
    """Up to ten namespaces whose name starts with the text, then contains it, then whose team or app label matches."""
    return {"items": c.lister.suggest(suggest_rows(c, who), q)}


@router.read("/quotas:export", summary="Export the quota list as CSV",
             returns="Every row of the quota list with the same filters, in the same order, as CSV: at most 10,000 "
                     "rows.",
             permission="objects:read", media_type="text/csv", problems=["invalid-sort", "validation-failed"])
def export(request: Request, q: Text = "", env: Env = None, cluster_id: ClusterFilter = None, team: Team = None,
           tier: Tier = None, state: State = None, verdict: Verdict = None, sort: Sort = "name",
           who: Identity = Depends(require("objects:read")), c: AppContext = Depends(ctx)):
    """Every row matching the same filters in the same order, capped at 10,000 rows, written to the audit log."""
    # A HEAD (main.py, _serve_head_with_get, #605) sends no rows, so it exports nothing: no audit event, and no CSV made to be
    # dropped. RFC 9110, section 9.3.2: HEAD gets the metadata "without transferring its representation data", and skipping
    # "generating and discarding the content for a HEAD request" is "preferable". The docstring is the API document's text.
    head = request.method == "HEAD"
    rows = [{**r, "cpuUsed": r["cpu"][0], "cpuHard": r["cpu"][1], "memoryUsed": r["memory"][0], "memoryHard": r["memory"][1],
             "podsUsed": r["pods"][0], "podsHard": r["pods"][1]} for r in quota_rows(c, who)]
    # The refusals first, for both methods (a sort, 400; a state, 422): a refused export is no export, so it writes no audit
    # event, and the refusal is sent before a stream's 200.
    query = _query(q, env, cluster_id, team, tier, sort, 50, None, None, state, verdict)
    selected = _in_state(rows, state)
    lines: Iterator[str] = iter(())
    if not head:
        lines = c.lister.export_csv(selected, query, COLUMNS)
        with c.db.session() as s:
            AuditRepo(s).record(who, "quotas.export", "csv", {"rows": len(rows), "q": q, "env": env, "clusterId": cluster_id})
    return StreamingResponse(lines, media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="quotas.csv"'})


# ---- one namespace's quota (story #22)

PLUGIN = "quotas"
QUOTA = "/clusters/{cluster_id}/namespaces/{ns}/quota"
# The limits are part of a namespace's size, as its quota is, and both are this plugin's: one permission (docs/14).
QUOTA_PERMISSION = "quotas:write"
QUOTA_WRITE_PROBLEMS = (WRITE_PROBLEMS + ON_BEHALF_PROBLEMS + RENDER_PROBLEMS + CHANGE_PROBLEMS
                        + ["no-change", "several-resource-quotas"])


def _tier_facts(c: AppContext, env: str | None, tier: str | None, tier_hash: str | None) -> tuple[bool, bool]:
    """(custom, tier-outdated) of a tier label. A label that the catalog does not know here is neither: the read shows what
    Git holds, and the next change of the namespace is refused with tier-unknown or tier-not-offered."""
    if not env or not tier:
        return False, False
    try:
        return c.cfg.tiers.resolve(env, tier).custom, c.cfg.tiers.is_outdated(env, tier, tier_hash)
    except TierError:
        return False, False


@router.read(QUOTA, summary="Get a namespace's quota and its ETag",
             returns="The ResourceQuota that a change of the namespace's quota acts on, as Git holds it and as the cluster "
                     "has it now, with its tier and the ETag that PUT and PATCH send in If-Match.",
             permission="objects:read", response_model=QuotaView, problems=READ_PROBLEMS,
             responses={"200": {"headers": NAMESPACE_ETAG_HEADER}})
def get_quota(cluster_id: ClusterId, ns: NamespaceName, response: Response, who: Identity = Depends(require("objects:read")),
              c: AppContext = Depends(ctx)) -> dict:
    """The quota of one namespace: `hard` is the desired `spec.hard` of its ResourceQuota in Git, and `live` the same object
    on the cluster with `status.used`, from the watch cache. Neither touches Thanos (docs/01, "Quota view"). The `etag` (and
    the `ETag` header) is the namespace's, the one that GET .../namespaces/{ns} gives: send it as If-Match on PUT or PATCH.

    The object is cmapi's `<ns>-quota`, or the only ResourceQuota of the folder; `resourceQuotas` names every one. A folder with
    several and none of them `<ns>-quota` has no such object (`resourceQuota` null), and a change of its quota is 409
    `several-resource-quotas` (#250)."""
    read = read_namespace(c, who, cluster_id, ns)
    quotas = objects_of(read.files, "ResourceQuota")
    own = own_quota(quotas, ns)
    meta = (own or {}).get("metadata") or {}
    annotations = meta.get("annotations") or {}
    tier = read.labels().get("cmapi.net/tier")
    tier_hash = annotations.get("cmapi.net/tier-hash")
    custom, outdated = _tier_facts(c, read.env, tier, tier_hash)
    live = None
    if own is not None and read.cache is not None:
        obj = read.cache.get("ResourceQuota", ns, meta.get("name"))
        if obj is not None:
            live = {"hard": {k: str(v) for k, v in ((obj.get("spec") or {}).get("hard") or {}).items()},
                    "used": {k: str(v) for k, v in ((obj.get("status") or {}).get("used") or {}).items()},
                    "fresh": read.fresh("ResourceQuota")}
    send_etag(response, read.etag)
    return {"clusterId": cluster_id, "namespace": ns, "env": read.env, "tier": tier, "custom": custom, "etag": read.etag,
            "sizable": c.cfg.tiers.sizable, "resourceQuota": meta.get("name"),
            "resourceQuotas": [{"name": str((q.get("metadata") or {}).get("name")),
                                "hard": {k: str(v) for k, v in ((q.get("spec") or {}).get("hard") or {}).items()},
                                "scoped": bool((q.get("spec") or {}).get("scopes") or (q.get("spec") or {}).get("scopeSelector"))}
                               for q in sorted(quotas, key=lambda q: str((q.get("metadata") or {}).get("name")))],
            "hard": {k: str(v) for k, v in ((own or {}).get("spec") or {}).get("hard", {}).items()},
            "beyondTier": [k for k in (annotations.get(BEYOND_TIER) or "").split(",") if k],
            "tierHash": tier_hash, "tierOutdated": outdated, "live": live, "openRequest": read.open_request}


def _quota_write(c: AppContext, who: Identity, cluster_id: str, ns: str, body: QuotaPut | QuotaPatch, *, replace: bool,
                 key: str | None, etag: str | None, dry_run: bool):
    raw: dict[str, Any] = {"namespace": ns, "clusterId": cluster_id, "sizes": dict(body.hard), "replaceSizes": replace}
    if body.on_behalf_of:
        raw["onBehalfOf"] = body.on_behalf_of
    # The route is part of the fingerprint: the same key and sizes sent as a PUT and as a PATCH are two requests (#592's rule).
    fingerprinted = {**raw, "justification": body.justification, "route": "quota:put" if replace else "quota:patch"}
    return change_write(c, who, cluster_id, raw, key=key, etag=etag, dry_run=dry_run, reason=None,
                        justification=body.justification, fingerprinted=fingerprinted, plugin=PLUGIN,
                        permission=QUOTA_PERMISSION)


@router.write(QUOTA, summary="Replace a namespace's quota", permission=QUOTA_PERMISSION, method="PUT",
              response_model=ChangeRequest, dry_run_model=PlanView, problems=QUOTA_WRITE_PROBLEMS)
def put_quota(cluster_id: ClusterId, ns: NamespaceName, body: QuotaPut, dry_run: DryRun = False,
              key: str | None = Depends(idempotency_key), etag: str | None = Depends(if_match),
              who: Identity = Depends(require(QUOTA_PERMISSION)), c: AppContext = Depends(ctx)):
    """Sets every sizable quota value of a namespace (`sizable` of GET /api/v1/tiers: requests.cpu, requests.memory and pods
    in the reference catalog) through a change request. A key left out is 422 `policy-violation` with
    `custom-quota-required`, another key `quota-key-not-sizable`. The other keys of the quota (the tier's, and approved
    values beyond it) are kept.

    **The tier follows the sizes** (docs/02, Tiers: "the named tier when the values equal one exactly, otherwise custom").
    Values equal to a named tier of the environment move the namespace to it; others put it on the custom tier, each within
    the environment's custom bounds and on its step (422 `policy-violation` with `custom-out-of-bounds` otherwise). A value
    that Git already holds is not checked against the bounds again. A custom namespace with approved values beyond its tier
    (`beyondTier` of the read, or overrides of its LimitRanges) stays custom: a move to a named tier, which drops them, is the
    namespace PATCH with `tier`. The plan sizes the change from the quota that Git holds: an increase is checked against the
    cluster's capacity and holds its delta, a decrease below what the pods request adds an approval, and the live 14-day
    usage is read for the approval facts.

    **If-Match** is the namespace's etag, from this resource's GET or GET .../namespaces/{ns}: 428 `precondition-required`
    without it or with `*`, 412 `precondition-failed` with the current `etag` when Git changed since. A namespace missing
    from Git is 404 first. One request at a time holds a namespace: 409 `change-pending` names it. `dryRun=true` answers 200
    with the plan and opens nothing; otherwise the Idempotency-Key is required, and the answer is 202 with the change
    request."""
    return _quota_write(c, who, cluster_id, ns, body, replace=True, key=key, etag=etag, dry_run=dry_run)


@router.write(QUOTA, summary="Change some of a namespace's quota values", permission=QUOTA_PERMISSION, method="PATCH",
              response_model=ChangeRequest, dry_run_model=PlanView, problems=QUOTA_WRITE_PROBLEMS)
def patch_quota(cluster_id: ClusterId, ns: NamespaceName, body: QuotaPatch, dry_run: DryRun = False,
                key: str | None = Depends(idempotency_key), etag: str | None = Depends(if_match),
                who: Identity = Depends(require(QUOTA_PERMISSION)), c: AppContext = Depends(ctx)):
    """Changes some sizable quota values of a namespace through a change request: a JSON Merge Patch (RFC 7396,
    https://www.rfc-editor.org/rfc/rfc7396) of `hard` over the sizable values of the quota that Git holds. A key left out
    keeps its value; null is refused (422 `validation-failed`), since every sizable key stays bounded. The body is read as
    JSON whether it is sent as `application/merge-patch+json` or `application/json`.

    **The tier follows the sizes** (docs/02, Tiers: "the named tier when the values equal one exactly, otherwise custom").
    Values equal to a named tier of the environment move the namespace to it; others put it on the custom tier, each within
    the environment's custom bounds and on its step (422 `policy-violation` with `custom-out-of-bounds` otherwise). A value
    that Git already holds is not checked against the bounds again. A custom namespace with approved values beyond its tier
    (`beyondTier` of the read, or overrides of its LimitRanges) stays custom: a move to a named tier, which drops them, is the
    namespace PATCH with `tier`. The plan sizes the change from the quota that Git holds: an increase is checked against the
    cluster's capacity and holds its delta, a decrease below what the pods request adds an approval, and the live 14-day
    usage is read for the approval facts.

    **If-Match** is the namespace's etag, from this resource's GET or GET .../namespaces/{ns}: 428 `precondition-required`
    without it or with `*`, 412 `precondition-failed` with the current `etag` when Git changed since. A namespace missing
    from Git is 404 first. One request at a time holds a namespace: 409 `change-pending` names it. `dryRun=true` answers 200
    with the plan and opens nothing; otherwise the Idempotency-Key is required, and the answer is 202 with the change
    request."""
    return _quota_write(c, who, cluster_id, ns, body, replace=False, key=key, etag=etag, dry_run=dry_run)


# ---- one namespace's container and PVC limits (story #22, #211). docs/02: "The limitranges plugin is gone: the LimitRange
# now comes from the tier catalog, and its read sits under quotas", so .../limitrange of the endpoint catalog is this plugin's.
# The values are cmapi's own LimitRanges, one object for each resource (`<ns>-limits-cpu`, `<ns>-limits-memory`, and
# `<ns>-limits-storage` where the storage switch is on; #253). They come from the tier, and only a namespace on the custom
# tier takes values of its own, each a key of the catalog's `overridable` (docs/02, Tiers, "Beyond the tier").

LIMITRANGE = "/clusters/{cluster_id}/namespaces/{ns}/limitrange"


def _names(docs: list[dict[str, Any]]) -> list[str]:
    return sorted(str((d.get("metadata") or {}).get("name")) for d in docs)


@router.read(LIMITRANGE, summary="Get a namespace's container limits and its ETag",
             returns="The values of the namespace's LimitRanges in Git and on the cluster, the tier's own values, the keys "
                     "beyond the tier, and the ETag that PUT and PATCH send in If-Match.",
             permission="objects:read", response_model=LimitRangeView, problems=READ_PROBLEMS,
             responses={"200": {"headers": NAMESPACE_ETAG_HEADER}})
def get_limitrange(cluster_id: ClusterId, ns: NamespaceName, response: Response,
                   who: Identity = Depends(require("objects:read")), c: AppContext = Depends(ctx)) -> dict:
    """The limits of one namespace. `limitRange` holds the values of cmapi's own LimitRanges in Git (`<ns>-limits-*`, the
    desired state), `tierLimitRange` the values that the tier sets, and `overrides` the keys that an approved request set
    beyond the tier (`cmapi.net/beyond-tier`). `live` holds the same objects on the cluster, from the watch cache, after the
    API server's defaults. `limitRanges` names every LimitRange of the folder, also one that an adoption kept as it was.
    The `etag` (and the `ETag` header) is the namespace's: send it as If-Match on PUT or PATCH."""
    read = read_namespace(c, who, cluster_id, ns)
    every = objects_of(read.files, "LimitRange")
    own = [d for d in every if own_limit_range(d, ns)]
    tier = read.labels().get("cmapi.net/tier")
    custom, tier_values, storage = False, None, False
    if read.env:
        try:
            storage = c.cfg.tiers.storage_limits(read.env)
            if tier:
                resolved = c.cfg.tiers.resolve(read.env, tier)
                custom, tier_values = resolved.custom, resolved.limit_range
        except TierError:
            pass                          # an environment or a tier that the catalog does not have here: shown as Git has it
    live = None
    if own and read.cache is not None:
        objects = [o for name in _names(own) if (o := read.cache.get("LimitRange", ns, name)) is not None]
        if objects:
            live = {"limitRange": TierCatalog.limits_of(objects), "fresh": read.fresh("LimitRange")}
    send_etag(response, read.etag)
    return {"clusterId": cluster_id, "namespace": ns, "env": read.env, "tier": tier, "custom": custom, "etag": read.etag,
            "limitRange": TierCatalog.limits_of(own), "tierLimitRange": tier_values,
            "overrides": sorted(k for k in TierCatalog.rendered_overrides(None, own)),
            "overridable": c.cfg.tiers.overridable_limits, "storageLimitRange": storage, "limitRanges": _names(every),
            "live": live, "openRequest": read.open_request}


def _limits_write(c: AppContext, who: Identity, cluster_id: str, ns: str, body: LimitRangePut | LimitRangePatch, *,
                  replace: bool, key: str | None, etag: str | None, dry_run: bool):
    raw: dict[str, Any] = {"namespace": ns, "clusterId": cluster_id, "limitRange": body.limit_range, "replaceLimits": replace}
    if body.on_behalf_of:
        raw["onBehalfOf"] = body.on_behalf_of
    fingerprinted = {**raw, "justification": body.justification, "route": "limitrange:put" if replace else "limitrange:patch"}
    return change_write(c, who, cluster_id, raw, key=key, etag=etag, dry_run=dry_run, reason=None,
                        justification=body.justification, fingerprinted=fingerprinted, plugin=PLUGIN,
                        permission=QUOTA_PERMISSION)


@router.write(LIMITRANGE, summary="Replace a namespace's container limits", permission=QUOTA_PERMISSION, method="PUT",
              response_model=ChangeRequest, dry_run_model=PlanView, problems=QUOTA_WRITE_PROBLEMS)
def put_limitrange(cluster_id: ClusterId, ns: NamespaceName, body: LimitRangePut, dry_run: DryRun = False,
                   key: str | None = Depends(idempotency_key), etag: str | None = Depends(if_match),
                   who: Identity = Depends(require(QUOTA_PERMISSION)), c: AppContext = Depends(ctx)):
    """Sets the whole set of a custom namespace's limit overrides through a change request: each value that `limitRange`
    names, and the tier's value for every other key, so `{}` removes every override.

    **The rules** (docs/02, Tiers, "Beyond the tier"). Only a namespace on the custom tier takes values: on a named tier a value
    is 422 `policy-violation` with `limits-with-named-tier`. A key that is not overridable is `limit-key-not-overridable`, a
    pvc value where storageLimitRange.enabled is false `storage-limits-off`, a value outside the environment's bounds
    `custom-out-of-bounds`, values of one resource out of the order min, defaultRequest, default, max `limit-order-invalid`,
    and a container max above the namespace's requests quota `limit-exceeds-quota`. A value that differs from the tier and
    from Git adds the beyond-tier approval of approval-rules.yaml.

    **If-Match** is the namespace's etag, from this resource's GET or GET .../namespaces/{ns}: 428 `precondition-required`
    without it or with `*`, 412 `precondition-failed` with the current `etag` when Git changed since. A namespace missing
    from Git is 404 first. One request at a time holds a namespace: 409 `change-pending` names it. `dryRun=true` answers 200
    with the plan and opens nothing; otherwise the Idempotency-Key is required, and the answer is 202 with the change
    request."""
    return _limits_write(c, who, cluster_id, ns, body, replace=True, key=key, etag=etag, dry_run=dry_run)


@router.write(LIMITRANGE, summary="Change some of a namespace's container limits", permission=QUOTA_PERMISSION, method="PATCH",
              response_model=ChangeRequest, dry_run_model=PlanView, problems=QUOTA_WRITE_PROBLEMS)
def patch_limitrange(cluster_id: ClusterId, ns: NamespaceName, body: LimitRangePatch, dry_run: DryRun = False,
                     key: str | None = Depends(idempotency_key), etag: str | None = Depends(if_match),
                     who: Identity = Depends(require(QUOTA_PERMISSION)), c: AppContext = Depends(ctx)):
    """Changes some of a custom namespace's limit overrides through a change request: a JSON Merge Patch (RFC 7396,
    https://www.rfc-editor.org/rfc/rfc7396) of `limitRange` over the overrides that Git holds. A value sets an override, null
    removes it so the key takes the tier's value again, and a key left out keeps its value. The body is read as JSON whether
    it is sent as `application/merge-patch+json` or `application/json`.

    **The rules** (docs/02, Tiers, "Beyond the tier"). Only a namespace on the custom tier takes values: on a named tier a value
    is 422 `policy-violation` with `limits-with-named-tier`. A key that is not overridable is `limit-key-not-overridable`, a
    pvc value where storageLimitRange.enabled is false `storage-limits-off`, a value outside the environment's bounds
    `custom-out-of-bounds`, values of one resource out of the order min, defaultRequest, default, max `limit-order-invalid`,
    and a container max above the namespace's requests quota `limit-exceeds-quota`. A value that differs from the tier and
    from Git adds the beyond-tier approval of approval-rules.yaml.

    **If-Match** is the namespace's etag, from this resource's GET or GET .../namespaces/{ns}: 428 `precondition-required`
    without it or with `*`, 412 `precondition-failed` with the current `etag` when Git changed since. A namespace missing
    from Git is 404 first. One request at a time holds a namespace: 409 `change-pending` names it. `dryRun=true` answers 200
    with the plan and opens nothing; otherwise the Idempotency-Key is required, and the answer is 202 with the change
    request."""
    return _limits_write(c, who, cluster_id, ns, body, replace=False, key=key, etag=etag, dry_run=dry_run)
