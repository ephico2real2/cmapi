"""The policies plugin, read side (#302): what Kyverno decided on each cluster, and what cmapi refused before Git.

GET /policies/results reads each cluster's policy reports from its ReportCache (core/clients/policyreports.py), never from
the cluster at request time. GET /policies/rejections reads policy_rejections (core/rejections.py). Both are on the one list
contract (docs/01, Lists): a page, a signed cursor bound to every filter, `letters`.

What a caller sees (design B of #302, adopted by the arbitration):
- only the clusters of the environments where the caller holds objects:read (results) or requests:read (rejections);
- only results on namespaces that cmapi manages (`cmapi.net/managed=true` in the watch cache), and only of the policies of
  the bundle of the cluster's environment that are on the cluster. The rest is counted in `hidden`, with no names;
- for each cluster a named state, and counts that are null, never zero, when they are not known.

GET /policies (story #26, criterion 2: "Policies show bundle versions and failing resources") is the bundle itself: for each
cluster its version against the render, and for each policy its version, its readiness on each cluster and the resources it
fails, from the same read of each cluster's cache as /policies/results. No policy is named here: the bundle
(core/policybundle.py) names them, and #333 widens it without a change here.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Mapping

from fastapi import Depends, Query

from cmapi import __version__
from cmapi.core.clients.kube import WatchCache
from cmapi.core.clients.policyreports import LISTED, VERDICTS, LivePolicy
from cmapi.core.context import AppContext
from cmapi.core.docs import DocumentedRouter
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.listquery import Lister, ListQuery, Sorts
from cmapi.core.models import PolicyBundlePage, PolicyResultPage, RejectionPage
from cmapi.core.policybundle import BundlePolicy
from cmapi.core.policygen import ACTIONS
from cmapi.core.registry import ClusterState
from cmapi.core.rejections import RejectionRepo
from cmapi.routers import Cursor, Limit, ctx, require

# In the group of the namespaces and the expiration plugins: what the bundle checks is the metadata, the quota and the limits of
# the managed namespaces, and docs/01's six groups stay six (test_api_docs, #128).
router = DocumentedRouter("policies", prefix="/api/v1", version=__version__, group="Namespaces and metadata",
                          description="What the Kyverno bundle decided on each cluster, read from its policy reports, and the "
                                      "requests that cmapi refused before Git, with Kyverno's warnings on plans that went on.")

NAMES_MAX = 20                     # the names of missing or differing policies that one cluster lists

ClusterFilter = Annotated[str | None, Query(alias="clusterId", examples=["CRC"], description="Only this cluster.")]
EnvFilter = Annotated[str | None, Query(examples=["dev"], description="Only the clusters of this environment.")]
NamespaceFilter = Annotated[str | None, Query(examples=["orders-dev"], description="Only this namespace.")]
PolicyFilter = Annotated[str | None, Query(examples=["cmapi-metadata-dev-label-other-keys-prefix"],
                                           description="Only this policy (the policy or check of a finding, for rejections).")]
ResultFilter = Annotated[str, Query(examples=["fail,warn,error"],
                                    description="The verdicts to list, comma-separated: `fail`, `warn` and `error` (the default "
                                                "is all three). Pass and skip are counted, never listed: another value returns 422 "
                                                "`validation-failed`.")]
Text = Annotated[str, Query(examples=["orders"], description="Text that the namespace or the resource's name contains.")]
Since = Annotated[str, Query(examples=["7d"],
                             description="How far back, in days: `1d` to the instance's policy.rejections.retentionDays (90 by "
                                         "default). Another value returns 422 `validation-failed`.")]
Stage = Annotated[str | None, Query(examples=["plan"], description="Only `plan` or only `ci`.")]
Outcome = Annotated[str | None, Query(examples=["refused"], description="Only `refused` or only `warned`.")]


# --------------------------------------------------------------------------- the bundle

FAILING_MAX = 20                   # the failing resources that one policy lists; failingTotal counts them all


def _on_cluster(p: BundlePolicy, cluster_id: str, live: Mapping[str, LivePolicy] | None) -> dict[str, Any]:
    """The policy on one cluster: whether it is there, whether it is the render's version, and whether Kyverno has it ready.
    The digest compared is the one GET /policies/results compares for `bundle.current` (`_bundle_view`)."""
    if live is None:
        return {"clusterId": cluster_id, "live": None, "current": None, "ready": None, "actions": []}
    on = live.get(p.name)
    if on is None:
        return {"clusterId": cluster_id, "live": False, "current": None, "ready": None, "actions": []}
    return {"clusterId": cluster_id, "live": True, "current": (on.digest == p.digest) if p.digest else None,
            "ready": on.ready, "actions": list(on.actions)}


@router.read("/policies", summary="Get the policy bundle and its readiness",
             returns="The engine and its pinned version, each cluster's bundle against the render, and each policy with its "
                     "version, its readiness on each cluster and the resources it fails.",
             permission="objects:read", response_model=PolicyBundlePage, problems=["validation-failed"])
def bundle(cluster_id: ClusterFilter = None, env: EnvFilter = None,
           who: Identity = Depends(require("objects:read")), c: AppContext = Depends(ctx)) -> dict:
    """The policy bundle of each environment in the caller's scope (the environments where the caller holds objects:read),
    and how each cluster runs it, read from the watch of its ValidatingPolicies and policy reports:

    - for each cluster, the bundle's version on the cluster against the instance's render (`hashes.rendered`, `hashes.live`,
      `hashState`), how many of its policies are there, current and ready (`bundle`), and the state of its reports, as
      `GET /api/v1/policies/results` gives them;
    - for each policy, its version (`digest`, the render's `cmapi.net/policy-digest`), whether each cluster runs that version
      and has it ready, its counts, and the resources on managed namespaces that it fails, warns or errors on (at most 20,
      `failingTotal` counts them all).

    A cluster whose policies or reports are not known (Kyverno not installed, not reachable, not readable, its mode off) has a
    state and null values, never zeros or `false`. `clusterId` and `env` narrow the clusters; an unknown one lists none."""
    policies: dict[str, dict[str, Any]] = {}
    clusters: list[dict[str, Any]] = []
    if c.cfg.policy.engine != "none" and c.bundle:
        for st in sorted(c.registry.snapshots(), key=lambda s: s.cluster_id):
            cenv = st.environment
            if cenv is None or not c.cfg.roles.allowed(who, "objects:read", cenv):
                continue
            if (cluster_id or st.cluster_id) != st.cluster_id or (env or cenv) != cenv:
                continue
            view, rows, counts, live = _cluster(c, st, cenv, None, bundle_inventory=True)
            clusters.append(view)
            if c.cfg.policy.mode_for(cenv) == "off":
                continue
            for name, p in c.bundle.for_environment(cenv).items():
                entry = policies.setdefault(name, {
                    "name": name, "kind": p.kind, "description": p.description, "check": dict(p.check) if p.check else None,
                    "environments": set(), "generated": p.generated, "digest": p.digest, "clusters": [], "counts": None,
                    "failing": [], "failingTotal": None})
                entry["environments"].add(cenv)
                entry["clusters"].append(_on_cluster(p, st.cluster_id, live))
                n = counts.get(name)
                if n is not None:            # the cluster has counts for this policy: it runs it and its reports are read
                    total = entry["counts"] = entry["counts"] or _empty()
                    for v in VERDICTS:
                        total[v] += n[v]
                    entry["failingTotal"] = (entry["failingTotal"] or 0) + sum(n[v] for v in LISTED)
            for r in rows:
                if r["policy"] in policies:
                    policies[r["policy"]]["failing"].append(
                        {"clusterId": r["clusterId"], "namespace": r["namespace"], "resource": r["resource"],
                         "result": r["result"], "message": r["message"], "observedAt": r["observedAt"]})
    else:
        for st in sorted(c.registry.snapshots(), key=lambda s: s.cluster_id):
            cenv = st.environment
            if cenv is not None and c.cfg.roles.allowed(who, "objects:read", cenv) \
                    and (cluster_id or st.cluster_id) == st.cluster_id and (env or cenv) == cenv:
                clusters.append(_cluster(c, st, cenv, None, bundle_inventory=True)[0])
    out = []
    for name in sorted(policies):
        p = policies[name]
        failing = sorted(p["failing"], key=lambda f: (f["clusterId"], f["namespace"], f["resource"]["kind"],
                                                      f["resource"]["name"], f["result"]))
        out.append({**p, "environments": sorted(p["environments"]), "failing": failing[:FAILING_MAX]})
    return {"policy": c.cfg.policy.view(c.cfg.allowed_environments), "clusters": clusters, "policies": out}


# --------------------------------------------------------------------------- results

def _managed(cache: WatchCache) -> set[str]:
    return {ns["metadata"]["name"] for ns in cache.all("Namespace")
            if (ns["metadata"].get("labels") or {}).get("cmapi.net/managed") == "true"}


def _iso(t: float | datetime | None) -> datetime | None:
    if t is None or isinstance(t, datetime):
        return t
    return datetime.fromtimestamp(t, tz=timezone.utc)


def _empty() -> dict[str, int]:
    return {v: 0 for v in VERDICTS}


def hash_state(state: str, rendered: str | None, live: str | None, git: str | None = None) -> str:
    if state in ("mode-off", "engine-off") and rendered is None and live is None:
        return "off"
    # capped is about report rows past the cap. The policy list is complete, so the hashes still decide.
    if state not in ("ok", "drift", "capped"):
        return "unknown"
    if live == rendered:
        return "off" if live is None else "current"
    if git is not None and live == git:
        return "behind"
    return "drift"


def _bundle_view(bundle: Mapping[str, BundlePolicy], live: Mapping[str, LivePolicy] | None, mode: str, *,
                 nullable_totals: bool) -> tuple[dict[str, Any] | None, list[str], bool]:
    """(the bundle on the cluster against the render, the live validationActions, drift)."""
    if live is None:
        return None, [], False
    on = sorted(n for n in bundle if n in live)
    missing = sorted(n for n in bundle if n not in live)
    differing = [n for n in on if bundle[n].digest and live[n].digest != bundle[n].digest]
    want = ACTIONS.get(mode, [])
    actions_differ = [n for n in on if bundle[n].generated and list(live[n].actions) != want]
    current = None if nullable_totals and any(not bundle[n].digest for n in on) else len(on) - len(differing)
    readiness = [live[n].ready for n in on]
    view = {"expected": len(bundle), "live": len(on), "current": current,
            "ready": None if nullable_totals and None in readiness else readiness.count(True),
            "missing": missing[:NAMES_MAX], "differing": differing[:NAMES_MAX],
            "actionsDiffer": actions_differ[:NAMES_MAX], "actionsDifferTotal": len(actions_differ)}
    actions = sorted({a for n in on for a in live[n].actions})
    return view, actions, bool(missing or differing or actions_differ)


def _cluster(c: AppContext, st: ClusterState, env: str, namespace: str | None, *,
             bundle_inventory: bool = False) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, dict[str, int]], Mapping[str, LivePolicy] | None]:
    """One cluster's view, its listed rows, the counts of each policy that runs on it (following `namespace`), and the
    policies on the cluster from the same read of its cache (None when they are not read); no policy has counts from a
    cluster whose state leaves them unknown."""
    mode = c.cfg.policy.mode_for(env)
    rendered = c.bundle.rendered_hash(env) if c.bundle else None
    view: dict[str, Any] = {"clusterId": st.cluster_id, "env": env, "mode": mode, "liveActions": [], "state": "ok",
                            "hashes": {"rendered": rendered, "live": None}, "hashState": "unknown",
                            "stateDetail": None, "asOf": None, "bundle": None, "counts": None, "hidden": None, "dropped": None}

    def unknown(state: str, detail: str, as_of: Any = None):
        view.update(state=state, stateDetail=detail, asOf=_iso(as_of), hashState=hash_state(state, rendered, None))
        return view, [], {}, None

    if c.cfg.policy.engine == "none":
        return unknown("engine-off", "policy.engine is none on this instance: no Kyverno runs and no report is read")
    if mode == "off":
        return unknown("mode-off", f"the mode of {env} is off: no policy is rendered for it and no report is read")
    if st.status != "connected":
        return unknown(*st.not_connected(), st.status_since)
    # Each cache once: the registry clears or replaces them (`_stop_caches`, `_set`) while this view is built, and a second
    # read would be None, a 500, or another cache than the one checked (#402).
    reports, cache = st.reports, st.cache
    if reports is None:
        return unknown("loading", "the report cache has not started")
    bundle = c.bundle.for_environment(env) if c.bundle else {}
    if reports.bundle.keys() != bundle.keys():
        return unknown("loading", "the reports are being relisted for the changed bundle")
    snap = reports.snapshot()
    if snap.installed is None:
        return unknown("loading", snap.probe_error or "discovery has not answered yet")
    if snap.installed is False:
        return unknown("not-installed", "wgpolicyk8s.io/v1alpha2 is not served: Kyverno is not installed on the cluster")
    if snap.forbidden:
        kinds = ", ".join(k.lower() + "s" for k in snap.forbidden)
        return unknown("forbidden", f"cmapi-reader may not list {kinds}: the reader's ClusterRole needs get, list and watch on them")
    if not snap.listed:
        return unknown("loading", "the reports are being listed")
    if cache is None or cache.state["Namespace"].last_good is None:
        # Which namespaces cmapi manages is not known yet: every result would read as unmanaged.
        return unknown("loading", "the namespaces are being listed")

    live = snap.policies
    if live is None:
        if snap.policies_served is not False:
            return unknown("loading", "the cluster policies have not been observed")
        # Discovery establishes an empty bundle inventory. Results compare only a successful policy list.
        if bundle_inventory:
            live = {}
    managed = _managed(cache)
    counts, hidden = _empty(), {"unmanaged": 0, "otherPolicies": 0, "stale": 0}
    # A policy of the bundle that runs on this cluster has known counts here, zero until a result says otherwise; one that
    # is not on the cluster has none, so the caller never reads a zero for it from this cluster.
    per_policy: dict[str, dict[str, int]] = {n: _empty() for n in bundle if live is None or n in live}
    rows: list[dict[str, Any]] = []
    for rep in snap.reports:
        in_scope = rep.namespace is not None and rep.namespace in managed
        for (policy, verdict), n in rep.counts.items():
            if not in_scope:
                hidden["unmanaged"] += n
            elif policy not in bundle:
                hidden["otherPolicies"] += n
            elif live is not None and policy not in live:
                hidden["stale"] += n
            else:
                counts[verdict] += n
                if namespace in (None, rep.namespace):
                    per_policy[policy][verdict] += n
        if not in_scope:
            continue
        api_version, kind, name = rep.resource
        for row in rep.rows:
            if live is not None and row.policy not in live:
                continue
            check = bundle[row.policy].check
            rows.append({"clusterId": st.cluster_id, "env": env, "mode": mode, "namespace": rep.namespace,
                         "resource": {"apiVersion": api_version, "kind": kind, "name": name}, "policy": row.policy,
                         "rule": (check or {}).get("rule") or row.rule, "kyvernoRule": row.rule, "result": row.result,
                         "message": row.message, "process": row.process, "source": row.source, "observedAt": row.at})
    bundle_view, actions, drift = _bundle_view(bundle, live, mode, nullable_totals=bundle_inventory)
    view.update(liveActions=actions, asOf=_iso(snap.as_of), bundle=bundle_view, counts=counts, hidden=hidden,
                dropped=snap.dropped)
    if snap.stale:
        view.update(state="stale", stateDetail="no good read of the reports for 30 minutes: the counts are the last ones read")
    elif snap.dropped:
        view.update(state="capped", stateDetail=f"{snap.dropped} rows past policy.reports.maxResultsPerCluster "
                                                f"({c.cfg.policy.max_results_per_cluster}) are counted and not listed")
    elif drift and live is not None:
        # The totals, not the lengths of the name lists, which stop at NAMES_MAX.
        b = bundle_view or {}
        differing = sum(1 for n in bundle if n in live and bundle[n].digest and live[n].digest != bundle[n].digest)
        view.update(state="drift", stateDetail=f"{b['expected'] - b['live']} missing, {differing} differ "
                                               f"from the render, {b['actionsDifferTotal']} without the actions "
                                               f"{', '.join(ACTIONS.get(mode, []))} of mode {mode}")
    if live is not None and c.bundle is not None:
        observed = c.bundle.observed_hash(env, live.values())
        view["hashes"]["live"] = observed
        view["hashState"] = hash_state(view["state"], rendered, observed)
    return view, rows, per_policy, live


def _row_names(rows: list[dict[str, Any]]) -> None:
    """The Lister's key of each row, unique in the page set: the identity of the result, never its verdict or time, so a row
    whose verdict changes keeps its place between pages (design B, "Paging while reports change")."""
    seen: dict[str, int] = {}
    for r in rows:
        res = r["resource"]
        key = f"{r['namespace']}/{res['kind']}/{res['name']}/{r['policy']}/{r['kyvernoRule'] or ''}"
        seen[key] = seen.get(key, 0) + 1
        r["name"] = key if seen[key] == 1 else f"{key}#{seen[key]}"


@router.read("/policies/results", summary="List Kyverno results by cluster",
             returns="Each cluster's policy report state, each policy with its counts, and one page of the fail, warn "
                     "and error results.",
             permission="objects:read",
             response_model=PolicyResultPage, problems=["invalid-cursor", "invalid-limit", "validation-failed"])
def results(cluster_id: ClusterFilter = None, env: EnvFilter = None, namespace: NamespaceFilter = None, policy: PolicyFilter = None,
            result: ResultFilter = "fail,warn,error", q: Text = "", limit: Limit = 50, cursor: Cursor = None,
            who: Identity = Depends(require("objects:read")), c: AppContext = Depends(ctx)) -> dict:
    """The clusters of the caller's environments with the state of their policy reports, each policy of the bundle with its
    counts, and one page of the fail, warn and error results on managed namespaces, from the watch of each cluster's reports.
    A cluster whose results are not known (Kyverno not installed, not reachable, not readable, its mode off) has a state and
    null counts, never zeros. The `policy` object is the one of GET /admin/integrations."""
    wanted = [v.strip() for v in result.split(",") if v.strip()]
    if not wanted or any(v not in LISTED for v in wanted):
        raise Problem.unprocessable("validation-failed", f"result is a comma-separated list of {list(LISTED)}, not {result!r}")
    clusters, rows, per_policy, scoped_envs = [], [], {}, set()
    for st in sorted(c.registry.snapshots(), key=lambda s: s.cluster_id):
        cenv = st.environment
        if cenv is None or not c.cfg.roles.allowed(who, "objects:read", cenv):
            continue
        view, cluster_rows, counts, _ = _cluster(c, st, cenv, namespace)
        clusters.append(view)
        if (cluster_id or st.cluster_id) != st.cluster_id or (env or cenv) != cenv:
            continue
        scoped_envs.add(cenv)
        rows.extend(cluster_rows)
        for name, n in counts.items():
            acc = per_policy.setdefault(name, _empty())
            for v in VERDICTS:
                acc[v] += n[v]
    policies = []
    if c.cfg.policy.engine != "none" and c.bundle:
        found: dict[str, tuple[BundlePolicy, set[str]]] = {}
        for e in sorted(scoped_envs):
            if c.cfg.policy.mode_for(e) == "off":
                continue
            for name, p in c.bundle.for_environment(e).items():
                found.setdefault(name, (p, set()))[1].add(e)
        for name in sorted(found):
            p, envs = found[name]
            policies.append({"name": name, "kind": p.kind, "description": p.description,
                             "check": dict(p.check) if p.check else None, "environments": sorted(envs),
                             # null, never zero, when no cluster in scope that runs the policy has known counts
                             "generated": p.generated, "counts": per_policy.get(name)})
    rows = [r for r in rows if r["result"] in wanted]
    _row_names(rows)
    query = ListQuery(q=q, filters={"clusterId": cluster_id or "", "env": env or "", "namespace": namespace or "",
                                    "policy": policy or ""}, sort="name", limit=limit, cursor=cursor,
                      context={"result": ",".join(sorted(wanted))})
    page = Lister(c.lister.secret).page(rows, query)
    for item in page["items"]:
        item.pop("name", None)
    return {"policy": c.cfg.policy.view(c.cfg.allowed_environments), "clusters": clusters, "policies": policies, **page}


# --------------------------------------------------------------------------- rejections

_SINCE = re.compile(r"^([0-9]{1,4})d$")
NEWEST = Sorts({"newest": lambda r: r["_first"]})


def _rejection(row: Any) -> dict[str, Any]:
    return {"id": f"rej-{row.id}", "firstAt": row.first_at, "lastAt": row.last_at, "count": row.count, "stage": row.stage,
            "outcome": row.outcome, "problem": row.problem, "clusterId": row.cluster_id, "env": row.env,
            "namespace": row.namespace, "plugin": row.plugin, "action": row.action, "requestId": row.request_id,
            "username": row.username, "automated": row.automated, "findings": row.findings,
            # the Lister's keys: newest first, then the namespace and the id, which are unique and never change
            "name": f"{row.namespace}/{row.id:012d}", "_first": row.first_at.timestamp()}


@router.read("/policies/rejections", summary="List policy rejections before Git",
             returns="One page of refusals, warnings and failed checks, newest first, in the caller's environments.",
             permission="requests:read",
             response_model=RejectionPage, problems=["invalid-cursor", "invalid-limit", "validation-failed"])
def rejections(since: Since = "7d", cluster_id: ClusterFilter = None, env: EnvFilter = None, namespace: NamespaceFilter = None,
               stage: Stage = None, outcome: Outcome = None, policy: PolicyFilter = None, q: Text = "", limit: Limit = 50,
               cursor: Cursor = None, who: Identity = Depends(require("requests:read")), c: AppContext = Depends(ctx)) -> dict:
    """The plans that cmapi refused (a 422 that never became a request), Kyverno's warnings on plans that went on to a request,
    and the pull requests that the worker's checks failed, in the environments where the caller holds requests:read, newest
    first. Each holds who asked by username only. A refusal repeated on its UTC day is one row with its `count`."""
    m = _SINCE.fullmatch(since)
    days = int(m.group(1)) if m else 0
    retention = c.cfg.policy.rejection_retention_days
    if not 1 <= days <= retention:
        raise Problem.unprocessable("validation-failed", f"since is 1d to {retention}d, not {since!r}")
    if stage not in (None, "plan", "ci"):
        raise Problem.unprocessable("validation-failed", f"stage is plan or ci, not {stage!r}")
    if outcome not in (None, "refused", "warned"):
        raise Problem.unprocessable("validation-failed", f"outcome is refused or warned, not {outcome!r}")
    envs = sorted(e for e in c.cfg.allowed_environments if c.cfg.roles.allowed(who, "requests:read", e))
    start = datetime.now(timezone.utc) - timedelta(days=days)
    with c.db.session() as s:
        found, truncated = RejectionRepo(s).since(envs, start)
        rows = [_rejection(r) for r in found]
    if policy:
        rows = [r for r in rows if any(f.get("policy") == policy for f in r["findings"])]
    query = ListQuery(q=q, filters={"clusterId": cluster_id or "", "env": env or "", "namespace": namespace or "",
                                    "stage": stage or "", "outcome": outcome or ""}, sort="newest", limit=limit, cursor=cursor,
                      context={"since": since, "policy": policy or ""})
    page = Lister(c.lister.secret, NEWEST).page(rows, query)
    for item in page["items"]:
        item.pop("name", None)
        item.pop("_first", None)
    return {"since": since, "from": start, "truncated": truncated, **page}
