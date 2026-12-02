"""The tiers plugin: the catalog that core/tiers.py reads (GET /tiers, /tiers/{tier}) and the namespaces on one tier
(GET /tiers/{tier}/namespaces), with the hash each was rendered from against the catalog's (docs/02, "Tiers", "API").
Re-rendering the outdated namespaces is the tiers-rerender operation (POST /api/v1/operations)."""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, Path, Query

from cmapi import __version__
from cmapi.core.config import environment_not_served
from cmapi.core.context import AppContext
from cmapi.core.db.repo import RequestRepo
from cmapi.core.docs import DocumentedRouter
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.listquery import ListQuery
from cmapi.core.models import TierCatalogView, TierNamespacePage, TierView
from cmapi.core.render.manifests import own_quota
from cmapi.core.tiers import TierError
from cmapi.routers import Cursor, Limit, ctx, require

router = DocumentedRouter("tiers", prefix="/api/v1", version=__version__, group="Capacity and placement",
                          description="The tier catalog: the quota and LimitRange values that each environment offers, and the "
                                      "namespaces on each tier with the catalog they were rendered from.")

Environment = Annotated[str | None, Query(examples=["dev"],
                                          description="Only this environment. Without it, the answer has each environment that "
                                                      "the instance serves. One the instance does not serve returns 422 "
                                                      "`environment-not-served`.")]
TierName = Annotated[str, Path(description="The tier's name, as `GET /api/v1/tiers` lists it.", examples=["small"])]
STATES = ("current", "outdated")


def _environments(c: AppContext, environment: str | None) -> list[str]:
    if environment and environment not in c.cfg.allowed_environments:    # describe() reads "" as every environment
        raise environment_not_served(c.cfg, environment)
    return [environment] if environment else c.cfg.tiers.environments()


def _known(c: AppContext, tier: str) -> None:
    """404 for a tier the catalog does not have: GET of one tier names a resource, so an unknown name is not found, as an
    unknown cluster is (cluster-not-found)."""
    names = sorted({r.name for e in c.cfg.tiers.environments() for r in c.cfg.tiers.offered(e)})
    if tier not in names:
        raise Problem(404, "tier-not-found", f"No tier named {tier} in the catalog: the tiers are {', '.join(names)}"[:300])


@router.read("/tiers", summary="Get the tier catalog",
             returns="The tiers of each environment asked for, the catalog's hash, and what a request may size or "
                     "override.",
             permission="objects:read", response_model=TierCatalogView,
             problems=["environment-not-served"])
def tiers(environment: Environment = None, who: Identity = Depends(require("objects:read")),
          c: AppContext = Depends(ctx)) -> dict:
    """The tiers offered per environment with their quota and LimitRange values, the custom bounds, and the
    catalog hash a rendered quota carries as cmapi.net/tier-hash."""
    _environments(c, environment)
    return c.cfg.tiers.describe(environment)


@router.read("/tiers/{tier}", summary="Get one tier",
             returns="The tier resolved in each environment asked for that offers it, with its hash.",
             permission="objects:read", response_model=TierView,
             problems=["tier-not-found", "environment-not-served"])
def tier(tier: TierName, environment: Environment = None, who: Identity = Depends(require("objects:read")),
         c: AppContext = Depends(ctx)) -> dict:
    """One tier of the catalog, resolved in each environment that offers it: the catalog's defaults, the tier and the
    environment's override for it, merged key by key, and the hash that a namespace rendered from it now carries as
    `cmapi.net/tier-hash`. A tier the catalog does not have, or that the environment asked for does not offer, is 404
    `tier-not-found`."""
    envs = _environments(c, environment)
    _known(c, tier)
    resolved = {}
    for env in envs:
        try:
            resolved[env] = c.cfg.tiers.resolve(env, tier).as_dict()
        except TierError:                     # tier-not-offered: the environment does not offer it
            continue
    if not resolved:
        raise Problem(404, "tier-not-found", f"{environment} does not offer the tier {tier}")
    return {"name": tier, "catalogHash": c.cfg.tiers.catalog_hash, "environments": resolved}


def tier_rows(c: AppContext, who: Identity, tier: str, envs: list[str], cluster_id: str | None = None) -> list[dict[str, Any]]:
    """The managed namespaces on `tier` in the caller's environments, from each connected cluster's watch cache, with the
    hash of their ResourceQuota against the catalog's: what tiers-rerender's select-outdated reads (ops/__init__.py)."""
    with c.db.session() as s:
        open_map = RequestRepo(s).open_namespaces()
    rows: list[dict[str, Any]] = []
    for st in c.registry.connected():
        if cluster_id and st.cluster_id != cluster_id:
            continue
        env = st.policy.environment if st.policy else None
        if env is None or env not in envs or not c.cfg.roles.allowed(who, "objects:read", env):
            continue
        cache = st.cache                    # once: the registry clears it when the cluster drops (#402)
        if cache is None or cache.state["Namespace"].last_good is None:
            raise Problem(503, "cluster-unreachable", f"The namespace inventory of {st.cluster_id} is loading",
                          extra={"retryAfter": 30})
        quotas: dict[str, list[dict[str, Any]]] = {}
        for q in cache.all("ResourceQuota"):
            quotas.setdefault(q["metadata"].get("namespace", ""), []).append(q)
        try:
            current = c.cfg.tiers.resolve(env, tier).hash
        except TierError:
            current = None                  # no rerender target in this environment
        for ns in cache.all("Namespace"):
            m = ns["metadata"]
            labels = m.get("labels") or {}
            if labels.get("cmapi.net/managed") != "true" or labels.get("cmapi.net/tier") != tier:
                continue
            rq = own_quota(quotas.get(m["name"], []), m["name"])
            rendered = ((rq or {}).get("metadata", {}).get("annotations") or {}).get("cmapi.net/tier-hash")
            state = None
            if rq is not None and current is not None and cache.state["ResourceQuota"].last_good is not None:
                state = "current" if rendered == current else "outdated"
            rows.append({"name": m["name"], "clusterId": st.cluster_id, "env": env, "team": c.cfg.metadata.team_of(labels),
                         "renderedHash": rendered, "currentHash": current,
                         "state": state,
                         "openRequest": open_map.get((st.cluster_id, m["name"]))})
    return rows


@router.read("/tiers/{tier}/namespaces", summary="List the namespaces on one tier",
             returns="One page of managed namespaces on the tier, each with the hash it was rendered from and the catalog's.",
             permission="objects:read", response_model=TierNamespacePage,
             problems=["tier-not-found", "environment-not-served", "cluster-unreachable", "invalid-cursor", "invalid-limit", "validation-failed"])
def tier_namespaces(tier: TierName, environment: Environment = None,
                    state: str | None = Query(default=None, examples=["outdated"],
                                              description="Only `current` or only `outdated` namespaces. Another value returns "
                                                          "422 `validation-failed`."),
                    cluster_id: str | None = Query(default=None, alias="clusterId", examples=["CRC"],
                                                   description="Only the namespaces on this cluster."),
                    q: str = Query(default="", examples=["payments"],
                                   description="Text that the name or the team contains. Case does not matter."),
                    limit: Limit = 50, cursor: Cursor = None,
                    who: Identity = Depends(require("objects:read")), c: AppContext = Depends(ctx)) -> dict:
    """The managed namespaces on the tier, in the environments where the caller holds objects:read, scoped as `GET
    /api/v1/quotas` is, from each cluster's watch cache. Each has `renderedHash`, the `cmapi.net/tier-hash` of its
    ResourceQuota, and `currentHash`, the catalog's hash of the tier in its environment: `outdated` when they differ, which
    the tiers-rerender operation renders again. `facets` counts each state over the other filters."""
    envs = _environments(c, environment)
    _known(c, tier)
    if state is not None and state not in STATES:
        raise Problem.unprocessable("validation-failed", f"state is one of {list(STATES)}, not {state!r}")
    rows = tier_rows(c, who, tier, envs, cluster_id)
    query = ListQuery(q=q, filters={"clusterId": cluster_id or "", "state": state or ""}, sort="name", limit=limit,
                      cursor=cursor, context={"tier": tier, "environment": environment or ""})
    page = c.lister.page(rows, query)
    others = ListQuery(q=q, filters={"clusterId": cluster_id or ""}, sort="name", limit=limit)
    page["facets"] = {s: sum(1 for r in c.lister.filtered(rows, others) if r["state"] == s) for s in STATES}
    return page
