"""cmapi, local: the reference modules behind a real HTTP API.

Wires examples/src/cmapi (tiers, metadata, approvals, lifecycle, expiration, listquery, identity,
render, authz) to a local Keycloak (real tokens, real JWKS), a local Git repository (bot PRs and
merges) and a Kubernetes cluster (the folder applied server-side in place of Argo CD): k3s, kind, or
any cluster your kubeconfig reaches. The request store is in memory.

    uvicorn app:app --port 8000          (from examples/local, PYTHONPATH=../src)

Environment (run.sh sets these):
    CMAPI_STACK          where the local Git repositories live            (/opt/stack)
    KUBECONFIG           the cluster to use                               (kubectl's default)
    CMAPI_KUBE_CONTEXT   a context in that kubeconfig                     (its current context)
    CMAPI_KUBECTL        the kubectl command                              (kubectl)
    KC_URL               Keycloak                                         (http://localhost:8080)
"""
from __future__ import annotations

import itertools
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import jwt
import yaml
from fastapi import Body, Depends, FastAPI, Request
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles

from adapters import KubeCluster, KubectlFailed, LocalGit, LocalValidator, NotThePlannedNamespace, SimulatedCapacity, is_managed
from cmapi.core.approvals import ApprovalLedger
from cmapi.core.config import load_instance
from cmapi.core.configfile import read_config
from cmapi.core.errors import Problem
from cmapi.core.identity.checks import add_client_owners, public_record, resolve_requester
from cmapi.core.identity.claims import Identity, automation_roles_of, is_access_token, is_automated
from cmapi.core.identity.directory import CachedDirectory, DirectoryUnavailable
from cmapi.core.identity.keycloak_admin import KeycloakAdminDirectory
from cmapi.core.identity.owners import OwnerUnknown
from cmapi.core.naming import check_name, check_not_unmanaged
from cmapi.core.lifecycle import Event as E, State as S, transition
from cmapi.core.listquery import Lister, ListQuery, Sorts
from cmapi.core.render.manifests import (ManifestRenderer, NamespaceSpec, diff_files, folder, objects_of, own_quota,
                                         plan_hash)
from cmapi.core.tiers import TierError, binding_hard, qty
from cmapi.plugins.expiration.rules import ExpiryInfo

HERE = Path(__file__).resolve().parent
LOG = logging.getLogger("cmapi.local")
CFG = load_instance(HERE / "config", HERE / "config/metadata-keys.yaml")
CLUSTERS = read_config(HERE / "config/clusters.yaml")["clusters"]
ISSUER = CFG.raw_instance["instance"]["auth"]["issuer"]
AUDIENCE = CFG.raw_instance["instance"]["auth"]["audience"]
# instance.yaml auth.acceptLegacyTokenType, read as the service reads it (core/context.py): see config/instance.yaml for why.
LEGACY_TOKEN_TYPE = bool(CFG.raw_instance["instance"]["auth"].get("acceptLegacyTokenType", False))
JWKS = jwt.PyJWKClient(f"{ISSUER}/protocol/openid-connect/certs", cache_keys=True, lifespan=600)

SEED = {"README.md": "cluster-configs-nonprod (local)\n",
        "clusters/OCP_LOCAL/namespaces/.keep": "",
        "policies/metadata-keys.yaml": (HERE / "config/metadata-keys.yaml").read_text()}
STACK = Path(os.environ.get("CMAPI_STACK", "/opt/stack"))
KC_URL = os.environ.get("KC_URL", "http://localhost:8080")
GIT = LocalGit(str(STACK / "git/cluster-configs-nonprod.git"), str(STACK / "git/bot"), SEED)
VALIDATOR = LocalValidator(str(HERE / "policies"))
CLUSTER = KubeCluster("OCP_LOCAL", os.environ.get("KUBECONFIG"), os.environ.get("CMAPI_KUBE_CONTEXT"),
                  os.environ.get("CMAPI_KUBECTL", "kubectl"))
CAPACITY = SimulatedCapacity(str(HERE / "config/clusters.yaml"), CLUSTER)
RENDER = ManifestRenderer(CFG.tiers, CFG.metadata)
LISTER = Lister(b"local-cursor-key", Sorts({"used": lambda r: r["used"]}))


def _http(method, url, headers, form):
    r = httpx.request(method, url, headers=headers, data=form, timeout=10)
    return r.status_code, (r.json() if r.content else None)


IDENTITY = CFG.raw_instance["instance"]["identity"]
RESERVED = CFG.raw_instance["instance"].get("namespaces", {}).get("reservedPatterns", [])
DIRECTORY = CachedDirectory(KeycloakAdminDirectory(KC_URL, "ephico2real", "cmapi-directory",
                                                   "dir-secret", _http))


# ---------------------------------------------------------------------------- store


@dataclass
class Req:
    id: str
    cluster_id: str
    namespace: str
    env: str
    action: str
    plugin: str
    state: S | None
    spec: NamespaceSpec | None
    files: dict[str, str | None]
    hash: str
    requirement: Any
    ledger: ApprovalLedger | None
    requester: dict[str, Any]
    team: str | None
    reason: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    pr: Any = None
    merge_sha: str | None = None
    attempts: int = 0
    namespace_uid: str | None = None    # a delete's: the one namespace its prune may remove (#1156)

    def view(self) -> dict[str, Any]:
        req = self.requirement
        return {"requestId": self.id, "clusterId": self.cluster_id, "namespace": self.namespace, "env": self.env,
                "plugin": self.plugin, "action": self.action, "reason": self.reason,
                "status": self.state.value if self.state else None, "planHash": self.hash,
                "approval": None if req is None else {
                    "rule": req.rule, "auto": req.auto, "autoFallback": req.auto_fallback,
                    "slots": [{"group": s.group, "count": s.count, "reason": s.reason} for s in req.slots],
                    "remaining": self.ledger.remaining() if self.ledger else [],
                    "approvals": [{"username": e["username"], "relayedBy": e["relayedBy"]}
                                  for e in (self.ledger.entries if self.ledger else [])],
                    "reasons": list(req.reasons)},
                "requester": public_record(self.requester),
                "pr": None if self.pr is None else {"branch": self.pr.branch, "head": self.pr.head_sha[:8]},
                "mergeSha": self.merge_sha and self.merge_sha[:8],
                "files": diff_files(GIT_PREV.get(self.id, {}), self.files),
                "events": self.events}


REQS: dict[str, Req] = {}
LOCKS: dict[tuple[str, str], str] = {}
GIT_PREV: dict[str, dict[str, str]] = {}
AUTO_TODAY: dict[str, int] = {}
LOCK = threading.RLock()
PRUNE_LOCK = threading.Lock()       # one prune at a time: its wait can take a minute, and LOCK stays free meanwhile
SEQ = itertools.count(1)


def now() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def move(r: Req, event: E, who: str, note: str = "", **kw) -> None:
    t = transition(r.state, event, **kw)
    if t.acquires_lock:
        holder = LOCKS.get((r.cluster_id, r.namespace))
        if holder and holder != r.id:
            raise Problem.conflict("change-pending", f"{holder} holds {r.namespace}", requestId=holder)
        LOCKS[(r.cluster_id, r.namespace)] = r.id
    if t.releases_lock and LOCKS.get((r.cluster_id, r.namespace)) == r.id:
        del LOCKS[(r.cluster_id, r.namespace)]
    r.state = t.after
    r.events.append({"at": now(), "event": event.value, "status": t.after.value, "by": who, "note": note})


def add_event(r: Req, event: str, who: str, text: str) -> None:
    """An event that leaves the request in its state."""
    r.events.append({"at": now(), "event": event, "status": r.state.value, "by": who, "note": text})


# ---------------------------------------------------------------------------- auth


BEARER = HTTPBearer(auto_error=False, description="A Keycloak access token for the cmapi-nonprod audience")


def caller(cred: HTTPAuthorizationCredentials | None = Depends(BEARER)) -> Identity:
    if cred is None or cred.scheme.lower() != "bearer":
        raise Problem(401, "unauthenticated", "Bearer token required")
    token = cred.credentials
    try:
        key = JWKS.get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=AUDIENCE, issuer=ISSUER,
                            options={"require": ["exp", "iat", "iss", "aud", "sub"]})
    except jwt.PyJWTError as exc:
        raise Problem(401, "unauthenticated", f"Invalid token: {exc}") from exc
    # An ID token or a refresh token is never a bearer credential, as in the service (core/auth.py; docs/14, step 1; #809).
    # The header is under the signature that was just verified.
    if not is_access_token(jwt.get_unverified_header(token), claims, legacy=LEGACY_TOKEN_TYPE):
        raise Problem(401, "unauthenticated", "Token is not an access token")
    return Identity.from_claims(claims, AUDIENCE)


def refuse_dry_run(request: Request, _who: Identity = Depends(caller)) -> None:
    """The guard of a write that has no dry run (#613), as the service's (core/docs.py, refuse_dry_run; #606). FastAPI
    ignores a query parameter that a route does not declare, so without it `?dryRun=true` would act for real. Any dryRun
    is refused, whatever its value, as the Kubernetes API server refuses one on a call that cannot honour it
    (apiserver, endpoints/handlers/rest.go, ConnectResource and isDryRun). Sign-in comes first, as in the service, whose
    router adds it to every route (main.py, include_router): a call without a token is 401 (#618 review)."""
    if "dryRun" in request.query_params:
        raise Problem.bad_request("dry-run-not-supported", "This call has no dry run, and nothing was done")


NO_DRY_RUN = [Depends(refuse_dry_run)]


# Air-gapped hosts cannot load Swagger UI from its CDN: point CMAPI_SWAGGER_UI_DIR at an unpacked
# swagger-ui-dist package (npm pack swagger-ui-dist) and /docs is served from it.
SWAGGER_DIR = os.environ.get("CMAPI_SWAGGER_UI_DIR")
app = FastAPI(title="cmapi (local)", version="0.1.0", docs_url=None if SWAGGER_DIR else "/docs",
              swagger_ui_parameters={"persistAuthorization": True})
if SWAGGER_DIR:
    app.mount("/static/swagger", StaticFiles(directory=SWAGGER_DIR), name="swagger")

    @app.get("/docs", include_in_schema=False)
    def docs():
        return get_swagger_ui_html(openapi_url="/openapi.json", title="cmapi (local) - API docs",
                                   swagger_js_url="/static/swagger/swagger-ui-bundle.js",
                                   swagger_css_url="/static/swagger/swagger-ui.css",
                                   swagger_favicon_url="/static/swagger/favicon-32x32.png",
                                   swagger_ui_parameters={"persistAuthorization": True})


@app.exception_handler(Problem)
async def problem_handler(_: Request, exc: Problem):
    return JSONResponse(exc.body(), status_code=exc.status, media_type="application/problem+json")


@app.exception_handler(TierError)
async def tier_error_handler(_: Request, exc: TierError):
    p = Problem.policy_violation(exc.detail, [{"code": exc.code, **exc.data}])
    return JSONResponse(p.body(), status_code=p.status, media_type="application/problem+json")


@app.exception_handler(KubectlFailed)
async def kubectl_failed_handler(_: Request, exc: KubectlFailed):
    p = Problem(503, "cluster-unreachable", str(exc)[:300])
    return JSONResponse(p.body(), status_code=p.status, media_type="application/problem+json")


# ---------------------------------------------------------------------------- planning


def requester_for(who: Identity, on_behalf_of: str | None):
    """Who the request is for, with the owners of the service client that sends it, as Pipeline.requester_for (#789, #809)."""
    try:
        requester = resolve_requester(who, on_behalf_of, DIRECTORY, IDENTITY.get("requireEmployeeId", True),
                                      IDENTITY.get("requireOnBehalfOf", False), automation_roles())
        return add_client_owners(requester, CFG.client_owners, DIRECTORY)
    except DirectoryUnavailable as exc:
        raise Problem(503, "idp-unavailable", f"Directory unavailable: {exc}", extra={"retryAfter": 30}) from exc
    except OwnerUnknown as exc:
        # The instance's configuration is at fault, not the request: nothing is filed without its owner, and the cause goes
        # to the log, not to the caller, as in the service (Pipeline.with_client_owners).
        LOG.error("client_owner_unknown: %s", exc)
        raise Problem(500, "internal-error", "The service failed; its log names the cause") from exc


def automation_roles() -> tuple[str, ...]:
    return automation_roles_of(IDENTITY)


def plan_namespace(who: Identity, cluster_id: str, body: dict[str, Any], *, action: str,
                   current: dict[str, str] | None = None) -> dict[str, Any]:
    if cluster_id not in CLUSTERS:
        raise Problem(404, "cluster-not-found", f"Unknown cluster {cluster_id}")
    env = CLUSTERS[cluster_id]["environment"]
    ns = body["namespace"]
    # Roles from the token decide; there is no team or namespace-name scoping.
    CFG.roles.require(who, "namespaces:create" if action == "create" else "namespaces:write", env)
    if action == "create":
        check_name(ns, RESERVED)
        check_not_unmanaged(ns, CLUSTER.namespace(ns))
    requester = requester_for(who, body.get("onBehalfOf"))
    operator = "cmapi-operator" in who.roles
    prev_files, base_sha = GIT.read_folder(folder(cluster_id, ns))
    prev_ns = next((yaml.safe_load(t) for p, t in prev_files.items() if p.endswith("namespace.yaml")), None)
    cur_l = {k: v for k, v in (prev_ns or {}).get("metadata", {}).get("labels", {}).items()
             if CFG.metadata.classify(k) in ("governed", "team")}
    cur_a = {k: v for k, v in (prev_ns or {}).get("metadata", {}).get("annotations", {}).items()
             if CFG.metadata.classify(k) in ("governed", "team")}
    if action == "create" and prev_ns:
        raise Problem.conflict("namespace-exists", f"{ns} is already in Git")
    if action != "create" and not prev_ns:
        raise Problem(404, "object-not-found", f"{ns} is not managed on {cluster_id}")
    labels, anns = body.get("labels", {}), body.get("annotations", {})
    if action == "create":
        # As core/pipeline.py: a create fills in its value.from and default keys, is checked with them, and renders them.
        sources = {"namespace": ns, "environment": env, "cluster": cluster_id, "instance": CFG.name}
        CFG.metadata.check(labels, anns, operator=operator, sources=sources, create=True)
        filled = CFG.metadata.filled(labels, anns, sources)
        labels, anns = filled["label"], filled["annotation"]
    else:
        CFG.metadata.check(labels, anns, operator=operator, current_labels=cur_l, current_annotations=cur_a)
    labels = CFG.metadata.merge_patch(cur_l, labels)
    anns = CFG.metadata.merge_patch(cur_a, anns)

    old_tier = (prev_ns or {}).get("metadata", {}).get("labels", {}).get("cmapi.net/tier")
    old_exp = (prev_ns or {}).get("metadata", {}).get("annotations", {}).get("cmapi.net/expires-at")
    tier = body.get("tier") or old_tier or "small"
    quota = body.get("quota")
    expires = date.fromisoformat(body["expiresAt"]) if body.get("expiresAt") else (
        date.fromisoformat(old_exp) if old_exp and action != "create" else None)
    exp_facts: dict[str, Any] = {}
    if action == "create":
        p = CFG.expiration.plan_create(env, expires, date.today()) if expires else None
        if p:
            exp_facts = p.facts()
    elif body.get("extendDays"):
        p = CFG.expiration.plan_extend(ExpiryInfo(ns, env, created=date.today(), expires_at=expires),
                                       date.today(), days=int(body["extendDays"]))
        expires, exp_facts = p.new_date, p.facts()
    hard = CFG.tiers.quota_for(env, tier, quota)
    spec = NamespaceSpec(namespace=ns, cluster_id=cluster_id, instance=CFG.name, env=env, tier=tier,
                         request_id="(planned)", requested_by_user=requester.person.username.lower(),
                         requested_by_email=requester.email, labels=labels, annotations=anns,
                         quota=quota if CFG.tiers.resolve(env, tier).custom else None, expires_at=expires)
    files = RENDER.render(spec, previous=prev_files)
    changes = {p: s for p, s in diff_files(prev_files, files).items() if s != "unchanged"}
    if not changes:
        raise Problem.unprocessable("no-change", "The request changes nothing")
    findings = VALIDATOR.validate(files, cluster_id, env)
    if any(f.severity == "error" for f in findings):
        raise Problem.policy_violation("Rendered files failed validation",
                                       [{"code": f.rule, "source": f.source, "detail": f.message} for f in findings])
    old_hard = {k: v for k, v in (CFG.tiers.quota_for(env, old_tier) if old_tier and
                                  not CFG.tiers.resolve(env, old_tier).custom else {}).items()}
    # As the service (core/pipeline.py, #710): the change is sized from the quota that Git holds, not from today's catalog,
    # and a short name (`cpu`) is the same resource as its long one, the smaller binding (binding_hard).
    git_quota = own_quota(objects_of(prev_files, "ResourceQuota"), ns)
    git_hard = binding_hard(git_quota.get("spec", {}).get("hard") if git_quota else {})
    new_hard = binding_hard(hard)
    cpu_delta = float(qty(new_hard.get("requests.cpu", "0")) - qty(git_hard.get("requests.cpu", "0")))
    mem_delta = float(qty(new_hard.get("requests.memory", "0")) - qty(git_hard.get("requests.memory", "0")))
    cap = CAPACITY.check(cluster_id, env, max(cpu_delta, 0), max(mem_delta, 0))
    # As the service (core/capacity_backend.py, refuse_raised, #1223): refused only for a resource that the change raises and
    # that the cluster would commit over its limit. The plan keeps the cluster's status for the approval rules.
    raised = {"cpu": cpu_delta, "memory": mem_delta}
    for res in cap.over:
        if raised[res] > 0:
            raise Problem.unprocessable("capacity-exceeded", f"{res} would exceed the cluster", capacity=dict(cap.detail))
    facts = {"plugin": "namespaces", "action": action, "environment": env, "namespace": ns, "clusterId": cluster_id,
             "team": labels.get("cmapi.net/team"), "tier": tier, "capacity": cap.status, "capacityFresh": cap.fresh,
             "automated": requester.automated, "requesterClient": who.client_id if who.kind == "service" else None,
             "clusterLabels": CLUSTERS[cluster_id].get("labels", {}), "warnings": [], **exp_facts,
             **CFG.metadata.change_facts({**cur_l, **cur_a}, {**labels, **anns})}
    if old_tier and action != "create":
        facts.update(CFG.tiers.compare(env, old_tier, old_hard or hard, tier, hard).facts())
    requirement = CFG.approvals.decide(facts, team_auto_today=AUTO_TODAY.get(facts["team"] or "", 0))
    return {"spec": spec, "files": files, "prev": prev_files, "changes": changes, "requirement": requirement,
            "capacity": cap, "facts": facts, "requester": requester, "env": env, "findings": findings,
            "base": base_sha}


def plan_view(p: dict[str, Any]) -> dict[str, Any]:
    r = p["requirement"]
    return {"changes": p["changes"], "planHash": plan_hash(p["files"]), "requester": public_record(p["requester"].record()),
            "capacity": {"status": p["capacity"].status, **p["capacity"].detail},
            "approval": {"rule": r.rule, "auto": r.auto, "autoFallback": r.auto_fallback,
                         "slots": [{"group": s.group, "count": s.count} for s in r.slots], "reasons": list(r.reasons)},
            "files": {k: v for k, v in p["files"].items() if k in p["changes"]}}


def submit(who: Identity, cluster_id: str, p: dict[str, Any], action: str, reason: str | None = None) -> Req:
    rid = f"req-{date.today():%Y%m%d}-{next(SEQ):04d}"
    spec: NamespaceSpec = p["spec"]
    spec.request_id = rid
    files = RENDER.render(spec, previous=p["prev"]) if spec else p["files"]
    requirement = p["requirement"]
    requester = p["requester"]
    with LOCK:
        r = Req(id=rid, cluster_id=cluster_id, namespace=spec.namespace, env=p["env"], action=action,
                plugin="namespaces", state=None, spec=spec, files=files, hash=plan_hash(files),
                requirement=requirement, team=p["facts"].get("team"), reason=reason,
                ledger=ApprovalLedger.for_request(requirement, requester.sub, requester.record()),
                requester=requester.record())
        GIT_PREV[rid] = p["prev"]
        auto = requirement.approved_at_plan
        move(r, E.PLAN_AUTO_APPROVED if auto else E.PLAN_NEEDS_APPROVAL, who.username,
             requirement.auto or f"waiting for {[(s.group, s.count) for s in requirement.slots]}")
        if requirement.auto and requirement.auto.startswith("auto:"):
            AUTO_TODAY[r.team or ""] = AUTO_TODAY.get(r.team or "", 0) + 1
        REQS[rid] = r
    return r


# ---------------------------------------------------------------------------- routes


@app.get("/healthz")
def healthz():
    """No token needed: which Keycloak, Git repository and cluster this instance is wired to."""
    try:
        cluster = {"reachable": True, "serverVersion": CLUSTER.server_version()}
    except RuntimeError as e:
        cluster = {"reachable": False, "error": str(e)[:200]}
    return {"instance": CFG.raw_instance["instance"]["name"], "issuer": ISSUER, "audience": AUDIENCE,
            "git": str(GIT.bare), "cluster": {"id": CLUSTER.cluster_id,
                                              "flavour": os.environ.get("CMAPI_CLUSTER", "existing"), **cluster}}


@app.get("/api/v1/me")
def me(who: Identity = Depends(caller)):
    return {"username": who.username, "kind": who.kind, "client": who.client_id, "roles": sorted(who.roles),
            "groups": sorted(who.groups), "identity": who.record(), "access": CFG.roles.describe(who)}


@app.get("/api/v1/tiers")
def tiers(environment: str | None = None, who: Identity = Depends(caller)):
    return CFG.tiers.describe(environment)


@app.get("/api/v1/directory/users")
def directory_users(q: str, who: Identity = Depends(caller)):
    return {"items": [p.public("cmapi-operator" in who.roles) for p in DIRECTORY.search(q)]}


@app.post("/api/v1/clusters/{cluster_id}/namespaces", status_code=202)
def create_namespace(cluster_id: str, body: dict = Body(...), dryRun: bool = False, who: Identity = Depends(caller)):
    p = plan_namespace(who, cluster_id, body, action="create")
    if dryRun:
        return JSONResponse(plan_view(p), status_code=200)
    return submit(who, cluster_id, p, "create").view()


@app.patch("/api/v1/clusters/{cluster_id}/namespaces/{ns}", status_code=202)
def update_namespace(cluster_id: str, ns: str, body: dict = Body(...), dryRun: bool = False,
                     who: Identity = Depends(caller)):
    p = plan_namespace(who, cluster_id, {**body, "namespace": ns}, action="update")
    if dryRun:
        return JSONResponse(plan_view(p), status_code=200)
    return submit(who, cluster_id, p, "update").view()


@app.post("/api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:extend", status_code=202, dependencies=NO_DRY_RUN)
def extend(cluster_id: str, ns: str, body: dict = Body(...), who: Identity = Depends(caller)):
    p = plan_namespace(who, cluster_id, {"namespace": ns, "extendDays": body["days"]}, action="update")
    return submit(who, cluster_id, p, "update", reason="expiration:extend").view()


@app.delete("/api/v1/clusters/{cluster_id}/namespaces/{ns}", status_code=202, dependencies=NO_DRY_RUN)
def delete_namespace(cluster_id: str, ns: str, who: Identity = Depends(caller)):
    env = CLUSTERS[cluster_id]["environment"]
    CFG.roles.require(who, "namespaces:write", env)
    requester = requester_for(who, None)
    prev, _ = GIT.read_folder(folder(cluster_id, ns))
    if not prev:
        raise Problem(404, "object-not-found", f"{ns} is not managed")
    live = CLUSTER.namespace(ns)
    check_not_unmanaged(ns, live)
    labels = yaml.safe_load(next(t for p, t in prev.items() if p.endswith("namespace.yaml")))["metadata"]["labels"]
    facts = {"plugin": "namespaces", "action": "delete", "environment": env, "namespace": ns,
             "automated": requester.automated,
             "protected": CFG.approvals.is_protected(labels), "namespaceAgeDays": 0, "pods": 0, "pvcs": 0}
    requirement = CFG.approvals.decide(facts)
    files = RENDER.delete(cluster_id, ns, prev)
    rid = f"req-{date.today():%Y%m%d}-{next(SEQ):04d}"
    with LOCK:
        r = Req(id=rid, cluster_id=cluster_id, namespace=ns, env=env, action="delete", plugin="namespaces",
                state=None, spec=None, files=files, hash=plan_hash(files), requirement=requirement,
                ledger=ApprovalLedger.for_request(requirement, requester.sub, requester.record()),
                requester=requester.record(), team=labels.get("cmapi.net/team"),
                namespace_uid=live["metadata"]["uid"] if live else None)
        GIT_PREV[rid] = prev
        move(r, E.PLAN_AUTO_APPROVED if requirement.approved_at_plan else E.PLAN_NEEDS_APPROVAL, who.username)
        REQS[rid] = r
    return r.view()


@app.get("/api/v1/requests")
def list_requests(status: str | None = None, approver: str | None = None, who: Identity = Depends(caller)):
    reqs = [r for r in REQS.values() if status is None or (r.state and r.state.value == status)]
    if approver == "me":            # what :approve would take from the caller now, asked with its own checks (#840)
        automated = is_automated(who, automation_roles())
        reqs = [r for r in reqs if r.state == S.PENDING_APPROVAL and r.ledger is not None
                and r.ledger.can_approve(who, permitted=CFG.roles.allowed(who, "requests:approve", r.env), automated=automated)]
    return {"items": sorted((r.view() for r in reqs), key=lambda x: x["requestId"], reverse=True)}


def find(rid: str) -> Req:
    if rid not in REQS:
        raise Problem(404, "object-not-found", f"No request {rid}")
    return REQS[rid]


@app.get("/api/v1/requests/{rid}")
def get_request(rid: str, who: Identity = Depends(caller)):
    return find(rid).view()


@app.post("/api/v1/requests/{rid}:approve", dependencies=NO_DRY_RUN)
def approve(rid: str, body: dict = Body(default={}), who: Identity = Depends(caller)):
    with LOCK:
        r = find(rid)
        if r.state != S.PENDING_APPROVAL:
            raise Problem.conflict("not-pending", f"{rid} is {r.state.value}")
        met = r.ledger.approve(who, permitted=CFG.roles.allowed(who, "requests:approve", r.env),
                               comment=body.get("comment", ""), automated=is_automated(who, automation_roles()))
        r.events.append({"at": now(), "event": "approval", "status": r.state.value, "by": who.username,
                         "note": body.get("comment", "")})
        if met:
            move(r, E.APPROVED, who.username, "approval count met")
    return r.view()


@app.post("/api/v1/requests/{rid}:reject", dependencies=NO_DRY_RUN)
def reject(rid: str, body: dict = Body(...), who: Identity = Depends(caller)):
    with LOCK:
        r = find(rid)
        CFG.roles.require(who, "requests:reject", r.env)
        transition(r.state, E.REJECTED)                  # 409 not-pending unless pending_approval, as before
        if r.ledger is None:
            raise Problem.conflict("not-pending", f"{rid} needs no approval")
        # The checks of an approval, as in the service (#779, #811): only a person whose approval could count may veto it.
        r.ledger.reject(who, permitted=CFG.roles.allowed(who, "requests:reject", r.env),
                        automated=is_automated(who, automation_roles()))
        move(r, E.REJECTED, who.username, body["comment"])
    return r.view()


@app.post("/api/v1/requests/{rid}:cancel", dependencies=NO_DRY_RUN)
def cancel(rid: str, who: Identity = Depends(caller)):
    with LOCK:
        r = find(rid)
        move(r, E.CANCEL, who.username, actor_is_requester=r.requester["requester"]["username"] == who.username,
             actor_is_operator="cmapi-operator" in who.roles)
    return r.view()


# A refused prune leaves the request `awaiting_prune` with the name's lock. This app has no other end for it than the two below.
REFUSED_PRUNE_NEXT = ("This request waits. Confirm the prune again when no namespace has the name. Delete the one that is "
                      "there by hand only if it is yours to delete")


@app.post("/api/v1/admin/prune:confirm", dependencies=NO_DRY_RUN)
def prune_confirm(body: dict = Body(...), who: Identity = Depends(caller)):
    """Deletes the namespace that the delete was planned for. 200 and `synced` once it is gone; 202 and `awaiting_prune` when
    it is still there after the wait; 412 when the namespace on the cluster is another one, or cmapi does not manage it."""
    CFG.roles.require(who, "operations:run")
    # A second confirmation waits here for the first, so that none answers for a request that another one has ended.
    with PRUNE_LOCK:
        with LOCK:
            r = next((x for x in REQS.values() if x.state == S.AWAITING_PRUNE and x.namespace == body["namespace"]), None)
            if r is None:
                raise Problem.conflict("nothing-to-prune", f"No delete of {body['namespace']} is awaiting a prune")
        # Without LOCK: the wait can take a minute, and the other requests go on meanwhile.
        try:
            CLUSTER.delete_namespace(r.namespace, r.namespace_uid)
        except NotThePlannedNamespace as exc:
            why = f"{exc}. {REFUSED_PRUNE_NEXT}"
            add_event(r, "prune_refused", who.username, why)
            raise Problem(412, "precondition-failed", why) from exc
        except TimeoutError as exc:
            add_event(r, "prune_waiting", who.username, f"{exc}. To look again, confirm the prune again")
            return JSONResponse(r.view(), status_code=202)
        except KubectlFailed as exc:
            why = f"Cannot tell that {r.namespace} is gone: {str(exc)[:300]}. Confirm the prune again"
            add_event(r, "prune_failed", who.username, why)
            raise Problem(503, "cluster-unreachable", why) from exc
        with LOCK:
            move(r, E.PRUNE_CONFIRMED, who.username, "operator confirmed the prune; the namespace is gone")
        return r.view()


@app.get("/api/v1/quotas")
def quotas(q: str = "", limit: int = 25, cursor: str | None = None, sort: str = "name",
           startsWith: str | None = None, who: Identity = Depends(caller)):
    rows = [x for x in CLUSTER.managed_namespaces()
            if CFG.roles.allowed(who, "objects:read", x["env"])]
    for x in rows:
        x["tierOutdated"] = x["tier"] is not None and CFG.tiers.is_outdated(x["env"], x["tier"], x["tierHash"])
    return LISTER.page(rows, ListQuery(q=q, limit=limit, cursor=cursor, sort=sort, starts_with=startsWith),
                       facets={"near-limit": lambda r: r["used"] >= 0.8, "tier-outdated": lambda r: r["tierOutdated"]})


@app.get("/api/v1/admin/git-log")
def git_log(who: Identity = Depends(caller)):
    return {"log": GIT.log().splitlines()}


# ---------------------------------------------------------------------------- worker


def worker() -> None:
    while True:
        time.sleep(1)
        with LOCK:
            todo = [r for r in REQS.values() if r.state in (S.APPROVED, S.PR_OPEN, S.MERGED)]
        for r in todo:
            try:
                step(r)
            except Exception as exc:                                    # noqa: BLE001
                r.events.append({"at": now(), "event": "error", "status": r.state.value, "by": "worker",
                                 "note": str(exc)[:300]})
                if r.state in (S.APPROVED, S.PR_OPEN):
                    with LOCK:
                        move(r, E.PR_FAILED, "worker", str(exc)[:120])


def step(r: Req) -> None:
    base = folder(r.cluster_id, r.namespace)
    if r.state == S.APPROVED:
        current, base_sha = GIT.read_folder(base)
        if current != GIT_PREV[r.id]:
            with LOCK:
                move(r, E.BASE_CHANGED, "worker", "folder changed in Git since the plan")
            return
        if plan_hash(r.files) != r.hash:
            raise RuntimeError("plan hash mismatch")
        r.pr = GIT.open_pr(f"cmapi/{r.cluster_id}/{r.namespace}/{r.id}", r.files,
                           f"{r.action} {r.namespace} ({r.id})",
                           f"Request: {r.id}\nPlan hash: {r.hash}\nApproval: {r.requirement.auto or 'approved in cmapi'}",
                           base_sha)
        with LOCK:
            move(r, E.PR_OPENED, "cmapi-bot", r.pr.branch)
    elif r.state == S.PR_OPEN:
        tree = GIT.tree_files(f"origin/{r.pr.branch}", base)
        expected = {p: t for p, t in r.files.items() if t is not None}
        cmapi_check = r.state == S.PR_OPEN and tree == expected       # approved request, head == approved plan
        findings = VALIDATOR.validate(tree, r.cluster_id, r.env)
        r.events.append({"at": now(), "event": "ci", "status": r.state.value, "by": "ci",
                         "note": f"kubeconform+kyverno: {'pass' if not findings else findings}; "
                                 f"cmapi check: {'pass' if cmapi_check else 'fail'}"})
        if findings or not cmapi_check:
            with LOCK:
                move(r, E.PR_FAILED, "ci", "checks failed")
            return
        r.merge_sha = GIT.merge(r.pr, r.pr.head_sha)
        with LOCK:
            move(r, E.MERGED, "cmapi-bot", f"merged {r.merge_sha[:8]}")
    elif r.state == S.MERGED:
        if r.action == "delete":
            with LOCK:
                move(r, E.PRUNE_PENDING, "argocd-standin", "Prune=confirm: waiting for an operator")
            return
        ns = CLUSTER.namespace(r.namespace)
        if ns is not None and not is_managed(ns):
            # Someone made it since the plan, or took the label off. The apply would take it over (#1185).
            with LOCK:
                move(r, E.SYNC_TIMEOUT, "worker",
                     f"{r.namespace} is on the cluster without the label cmapi.net/managed=true, so cmapi does not manage it; "
                     "this round applied nothing. This app cannot try the request again. If the namespace is yours, delete it "
                     "or give it the label. Then restart this app, which drops every request it holds (they are in memory), "
                     "and send a change: Git already holds the folder, and the change applies all of it")
            return
        live = {p: t for p, t in r.files.items() if t is not None}
        removed = [p for p, t in r.files.items() if t is None]
        CLUSTER.apply_folder(live)
        CLUSTER.prune_objects(r.namespace, removed, GIT_PREV[r.id])
        ns = CLUSTER.namespace(r.namespace)
        q = CLUSTER.quota(r.cluster_id, r.namespace)
        # Found by kind and name, as the renderer says to: its file is named after the object (#253).
        quotas = {d["metadata"]["name"]: d for d in objects_of(live, "ResourceQuota")}
        want = quotas[f"{r.namespace}-quota"]["spec"]["hard"]
        if ns and q and all(str(q["spec"]["hard"].get(k)) == str(v) for k, v in want.items()):
            with LOCK:
                move(r, E.SYNCED, "argocd-standin", f"applied {len(live)} files; confirmed by a read")


threading.Thread(target=worker, daemon=True).start()
