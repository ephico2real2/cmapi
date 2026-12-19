"""POST .../namespaces/{ns}/serviceaccounts/{sa}/tokens: the one direct write of cmapi (docs/01, "Writes: Only through Git. The
one direct call is ServiceAccount token issuance").

The order of the checks, each refusing before the next runs (BOUNDARY.md, "Who may issue, and for what"): the permission in
the cluster's environment, the cluster takes writes, the plugin is on there, the namespace is managed, the ServiceAccount is
cmapi's in Git, the issuer is imported, then the cluster's own answer to the issuer's TokenRequest.

What it never does: keep the token (no Idempotency-Key replay: docs/01, "sa-tokens responses are never kept in the
idempotency cache"), write it to a log, an audit row or a problem, or name a text of the cluster's answer, which a proxy can
fill with the issuer's credential. A token leaves cmapi only after its audit row is committed.
"""
from __future__ import annotations

import base64
import json
import re
from contextlib import closing
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

from fastapi import Depends, Path, Response
from pydantic import Field, StringConstraints, model_validator
from sqlalchemy.exc import SQLAlchemyError

from cmapi import __version__
from cmapi.core import kube_yaml
from cmapi.core.clients.kube import BadResponse, ClusterUnreachable, IssuedToken, KubeError, ServiceAccountMissing
from cmapi.core.cluster_tokens import (CLOCK_SKEW, ISSUER_IDENTITY, ISSUER_NAME, MAX_WORKLOAD_TOKEN_SECONDS,
                                       TOKEN_ACCOUNTS_ANNOTATION, ReaderGrant)
from cmapi.core.context import AppContext
from cmapi.core.db.repo import AuditRepo
from cmapi.core.docs import PROBLEMS, DocumentedRouter
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.models import ClusterScoped, RequestBody
from cmapi.core.naming import is_label
from cmapi.core.observability import log
from cmapi.core.registry import HEADER_TOKEN, parse_token_expiry
from cmapi.routers import ClusterId, NamespaceName, ctx, require

PLUGIN = "sa-tokens"
PERMISSION = "serviceaccounts:token"
AUDIT_ACTION = "serviceaccount.token"
# The lifetime the caller may ask for. 600 s is the API server's floor ("may not specify a duration less than 10 minutes",
# pkg/apis/authentication/validation/validation.go) and 3600 s its default (pkg/apis/authentication/v1/defaults.go), both
# at release-1.31. 86400 s is the one fixed bound of #24; a policy per environment is the deferred lifetime cap. The
# cluster's policy cmapi-issuer-declared-only holds the issuer to the same ceiling (examples/baseline/cmapi-issuer-rbac.yaml).
MIN_SECONDS, DEFAULT_SECONDS, MAX_SECONDS = 600, 3600, MAX_WORKLOAD_TOKEN_SECONDS
MAX_AUDIENCES, MAX_AUDIENCE_LENGTH = 10, 253

# A ServiceAccount's name is a DNS-1123 subdomain (Kubernetes API conventions, "Names"): checked before it is part of a path
# sent to the cluster.
ServiceAccountName = Annotated[str, Path(max_length=253, pattern=r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$",
                                         description="The name of a ServiceAccount of the namespace that cmapi manages: one "
                                                     "that the namespace's folder in Git declares.",
                                         examples=["ci-deployer"])]
# Visible ASCII: an audience is an identifier the recipient compares as written (usually a URL), never text to show.
Audience = Annotated[str, StringConstraints(min_length=1, max_length=MAX_AUDIENCE_LENGTH, pattern=r"^[!-~]+$")]

router = DocumentedRouter(PLUGIN, prefix="/api/v1/clusters/{cluster_id}", version=__version__, group="Access",
                          description="ServiceAccount tokens: a short-lived TokenRequest token for a ServiceAccount that cmapi "
                                      "manages, issued directly on the cluster, audited without the token and never stored.")


class TokenRequestBody(RequestBody):
    """What the token is for. Both fields are optional: `{}` asks for a one-hour token for the cluster's API server."""
    expiration_seconds: int | None = Field(
        default=None, ge=MIN_SECONDS, le=MAX_SECONDS, examples=[3600],
        description=f"How long the token is valid, in seconds: {MIN_SECONDS} to {MAX_SECONDS}, {DEFAULT_SECONDS} when it is "
                    "left out. The cluster may grant less; `expiresAt` of the answer is what it granted.")
    audiences: list[Audience] | None = Field(
        default=None, min_length=1, max_length=MAX_AUDIENCES, examples=[["https://vault.ephico2real.com"]],
        description=f"Who the token is for: 1 to {MAX_AUDIENCES} distinct identifiers of up to {MAX_AUDIENCE_LENGTH} visible "
                    "ASCII characters, which each recipient compares with its own. Left out, the token is for the cluster's "
                    "API server. A token for several audiences can be used against each of them.")

    @model_validator(mode="after")
    def distinct_audiences(self) -> TokenRequestBody:
        if self.audiences is not None and len(set(self.audiences)) != len(self.audiences):
            raise ValueError("audiences must be distinct")
        return self


class ServiceAccountToken(ClusterScoped):
    """A token issued for a ServiceAccount. cmapi keeps no copy of it: read it from this answer, once."""
    namespace: str = Field(description="The ServiceAccount's namespace", examples=["payments-dev"])
    service_account: str = Field(description="The ServiceAccount the token authenticates as", examples=["ci-deployer"])
    token: str = Field(description="The bearer token. Send it as `Authorization: Bearer` to a recipient in `audiences`. "
                                   "It is not stored by cmapi and cannot be read again; ask for a new one instead.",
                       examples=["fake-sa-token-for-the-recorded-sample"])
    expires_at: datetime = Field(description="When the token stops being valid, as the cluster granted it (RFC 3339, UTC)",
                                 examples=["2026-12-02T18:00:00Z"])
    audiences: list[str] = Field(description="The audiences the cluster issued the token for",
                                 examples=[["https://kubernetes.default.svc"]])


def _issuer_token(c: AppContext, cluster_id: str) -> str:
    """The issuer's token from the cluster's one token-issuer import, read now and kept nowhere. Its subject is checked before
    it is sent, so a token put there by mistake (the reader's, or a person's) is never used to issue."""
    source = c.registry.source
    if source is None:
        raise Problem.unprocessable("token-issuer-not-imported", f"This instance reads no imports, so {cluster_id} has no "
                                                                 "token-issuer import")
    try:
        imports = source.issuer_imports(cluster_id)
    except Exception as exc:                        # noqa: BLE001 - a hub answer may echo the Secrets: name the type only
        log.warning("sa_token_refused", cluster_id=cluster_id, reason="issuer import list failed", error_type=type(exc).__name__)
        raise Problem(503, "token-issuer-unavailable", "The token-issuer import could not be read from the hub",
                      extra={"retryAfter": 30}) from None
    if not imports:
        raise Problem.unprocessable("token-issuer-not-imported", f"No token-issuer import names {cluster_id}")
    if len(imports) > 1:
        raise Problem.unprocessable("token-issuer-not-imported", f"{len(imports)} token-issuer imports name {cluster_id}: keep "
                                                                 "exactly one")
    token = imports[0]["data"].get("token")
    if not isinstance(token, str) or not HEADER_TOKEN.fullmatch(token):
        raise Problem.unprocessable("token-issuer-not-imported", f"The token-issuer import of {cluster_id} has no usable token")
    try:
        ReaderGrant.parse(token, ISSUER_IDENTITY)
    except ValueError:
        raise Problem.unprocessable("token-issuer-not-imported", f"The token-issuer import of {cluster_id} does not hold a "
                                                                 f"token of {ISSUER_IDENTITY}") from None
    return token


def _declared(files: dict[str, str], ns: str, sa: str) -> bool:
    """Whether the folder's serviceaccounts.yaml in Git declares the ServiceAccount: the file the access plugins write for the
    ServiceAccounts cmapi manages (story #23), and the one the Namespace's list is read from (core/access.py,
    declared_service_accounts). A ServiceAccount in any other file of the folder is not one cmapi renders, and the cluster's policy
    would refuse it. The folder was parsed once already by _read_folder, which refuses a file that is not YAML."""
    for path, text in files.items():
        if path.rpartition("/")[2] != "serviceaccounts.yaml":
            continue
        for doc in kube_yaml.load_all(text):
            meta = doc.get("metadata")
            if (doc.get("kind") == "ServiceAccount" and isinstance(meta, dict) and meta.get("name") == sa
                    and meta.get("namespace", ns) == ns):
                return True
    return False


def _listed(live: dict[str, Any], sa: str) -> bool:
    """Whether the live Namespace lists the ServiceAccount for the issuer (TOKEN_ACCOUNTS_ANNOTATION): what the cluster's
    policy reads. False for a namespace delivered before the list existed, and for a ServiceAccount that Git declares and
    the delivery has not reached yet."""
    listed = ((live.get("metadata") or {}).get("annotations") or {}).get(TOKEN_ACCOUNTS_ANNOTATION)
    return isinstance(listed, str) and sa in listed.split(",")


def _credential_id(token: str) -> str | None:
    """The token's `jti`, which the API server writes in its own audit log as authentication.kubernetes.io/credential-id: it
    names the token without being it. None when the token is not a JWT with one; nothing of the token is ever reported."""
    try:
        payload = token.split(".")[1]
        jti = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("jti")
    except Exception:                               # noqa: BLE001 - any token shape: the answer is only "no jti"
        return None
    return jti if isinstance(jti, str) and re.fullmatch(r"[!-~]{1,128}", jti) else None


def _request_token(c: AppContext, cluster_id: str, ns: str, sa: str, seconds: int, audiences: list[str] | None,
                   issuer: str) -> IssuedToken:
    """The issuer's TokenRequest, sent to the connection the reader's import was verified with. Each refusal names the status
    of the cluster's answer only."""
    api_url, trust = c.registry.connection(cluster_id)
    target = f"{cluster_id}/{ns}/{sa}"
    if trust.source == "insecure":
        # instance.clusterTLS lets a cluster of this environment be READ without verification (docs/18, #434). The issuer's
        # credential mints identities, and the answer is one: neither crosses a connection that authenticates no server.
        log.warning("sa_token_refused", target=target, reason="cluster TLS is not verified")
        raise Problem(503, "token-issuer-unavailable", f"{cluster_id} is read with insecure: \"true\": token issuance needs "
                                                       "verified TLS to the cluster", extra={"retryAfter": 30})
    try:
        client = c.registry.client_factory(cluster_id, api_url, issuer, trust, insecure=trust.source == "insecure")
    except OSError as exc:                          # the TLS context of the cluster's trust did not load
        log.warning("sa_token_refused", target=target, reason="cluster TLS context", error_type=type(exc).__name__)
        raise Problem(503, "cluster-unreachable", f"{cluster_id}: the TLS context of its import could not be built",
                      extra={"retryAfter": 30}) from None
    with closing(client):
        try:
            return client.request_token(ns, sa, seconds, audiences)
        except ServiceAccountMissing:
            raise Problem(404, "object-not-found", f"ServiceAccount {sa} is not on {cluster_id} in {ns}") from None
        except KubeError as exc:
            log.warning("sa_token_refused", target=target, reason="TokenRequest refused", http_status=exc.status)
            if exc.status == 403:
                raise Problem.unprocessable(
                    "token-issuer-not-bound", f"The cluster refused the token issuer for {sa} in {ns} (HTTP 403): check the "
                                              f"namespace's RoleBinding {ISSUER_NAME} and the cluster's baseline policy") from None
            raise Problem(503, "token-issuer-unavailable", f"{cluster_id} refused the token issuer's TokenRequest (HTTP "
                                                           f"{exc.status})", extra={"retryAfter": 30}) from None
        except ClusterUnreachable:
            log.warning("sa_token_refused", target=target, reason="cluster unreachable")
            raise Problem(503, "cluster-unreachable", f"{cluster_id} did not answer the TokenRequest",
                          extra={"retryAfter": 30}) from None
        except BadResponse as exc:
            log.warning("sa_token_refused", target=target, reason="TokenRequest answer unreadable", http_status=exc.status)
            raise Problem(503, "token-issuer-unavailable", f"{cluster_id} answered the TokenRequest with no token and expiry "
                                                           f"(HTTP {exc.status})", extra={"retryAfter": 30}) from None


@router.write("/namespaces/{ns}/serviceaccounts/{sa}/tokens", summary="Create a ServiceAccount token", permission=PERMISSION,
              response_model=ServiceAccountToken, status_code=200,
              returns="The token, once, with when it expires and who it is for. The answer carries `Cache-Control: no-store`.",
              problems=["cluster-not-found", "cluster-not-writable", "environment-not-served", "environment-forbidden",
                        "plugin-disabled", "validation-failed", "object-not-found", "namespace-not-managed",
                        "serviceaccount-not-managed", "token-issuer-not-imported", "token-issuer-not-bound",
                        "token-issuer-unavailable", "git-unavailable", "folder-not-utf8", "folder-not-yaml",
                        "cluster-unreachable"],
              responses={"200": {"headers": {"Cache-Control": {
                  "description": "`no-store`: the answer holds a credential, so no cache keeps it (RFC 9111, section 5.2.2.5).",
                  "schema": {"type": "string", "examples": ["no-store"]}}}}})
def issue_token(cluster_id: ClusterId, ns: NamespaceName, sa: ServiceAccountName, body: TokenRequestBody, response: Response,
                who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict[str, Any]:
    """Issues a token for a ServiceAccount that cmapi manages, through the cluster's TokenRequest API, and returns it once. It
    is the one direct write of cmapi: no change request, no approval and no pull request. A namespace's ServiceAccounts are
    requested through Git as usual; this call only issues tokens for them.

    **Who and what.** The caller needs `serviceaccounts:token` in the cluster's environment. The namespace must be on the
    cluster and managed by cmapi (`cmapi.net/managed=true`, else 422 `namespace-not-managed`), and its folder in Git must
    declare the ServiceAccount (else 422 `serviceaccount-not-managed`): cmapi issues tokens only for the ServiceAccounts it
    manages. plugins.yaml can turn issuance off in an environment (422 `plugin-disabled`).

    **The token.** `expirationSeconds` is 600 to 86400, 3600 when it is left out; the cluster may grant less, and `expiresAt`
    is what it granted. `audiences` names who the token is for; left out, it is for the cluster's API server. The token is
    not bound to a Pod or a Secret, so it stays valid until `expiresAt`: to revoke every token of a ServiceAccount, delete
    and re-create the ServiceAccount through a request.

    **Kept nowhere.** cmapi stores no copy of the token and reads no Idempotency-Key here: each call issues a new token. The
    issuance is audited (`serviceaccount.token`: who, the ServiceAccount, the expiry and the audiences, never the token), and
    the token is returned only once that record is written. There is no dry run.

    **Refusals from the cluster.** 422 `token-issuer-not-bound`: the live namespace does not list the ServiceAccount for
    the issuer yet (a namespace delivered before token issuance existed, or a ServiceAccount whose delivery is not there:
    the namespace's next change delivers the list), or the cluster answered the issuer 403. 422 `token-issuer-not-imported`:
    the cluster has no token-issuer import on the hub. 503 `token-issuer-unavailable`: the cluster refused the issuer
    itself, granted an expiry outside the request, or is read without TLS verification. None of these names a text of the
    cluster's answer."""
    st = c.registry.writable(cluster_id)
    env = st.policy.environment
    c.pipeline.check_env_served(env)
    c.cfg.roles.require(who, PERMISSION, env)
    c.pipeline.check_plugin_offered(PLUGIN, env)
    if not is_label(ns):
        raise Problem(404, "object-not-found", f"{ns!r} is not a namespace name")
    live = c.registry.cache(cluster_id).namespace(ns)
    if live is None:
        raise Problem(404, "object-not-found", f"{ns} is not on {cluster_id}")
    if ((live.get("metadata") or {}).get("labels") or {}).get("cmapi.net/managed") != "true":
        raise Problem.unprocessable("namespace-not-managed", f"{ns} on {cluster_id} is not managed by cmapi")
    files, _ = c.pipeline._read_folder(cluster_id, ns)
    if not _declared(files, ns, sa):
        raise Problem.unprocessable("serviceaccount-not-managed", f"{sa} is not a ServiceAccount that cmapi manages in {ns}: "
                                                                  "the namespace's folder in Git does not declare it")
    if not _listed(live, sa):
        raise Problem.unprocessable("token-issuer-not-bound", f"{ns} on {cluster_id} does not list {sa} for the token issuer "
                                                              f"yet (annotation {TOKEN_ACCOUNTS_ANNOTATION}): the namespace's "
                                                              "next change delivers the list")
    issuer = _issuer_token(c, cluster_id)
    seconds = body.expiration_seconds or DEFAULT_SECONDS
    issued = _request_token(c, cluster_id, ns, sa, seconds, body.audiences, issuer)
    expires = parse_token_expiry(issued.expires_at)
    if expires is None or not issued.audiences:
        log.warning("sa_token_refused", target=f"{cluster_id}/{ns}/{sa}", reason="TokenRequest answer incomplete")
        raise Problem(503, "token-issuer-unavailable", f"{cluster_id} answered the TokenRequest without a valid expiry and "
                                                       "audiences", extra={"retryAfter": 30})
    # The API server grants the seconds asked for or fewer, from its own clock (registry/core/serviceaccount/storage/token.go:
    # "shortened to", then nowTime plus the seconds). An expiry outside that, with CLOCK_SKEW for a cluster clock ahead of
    # this one, is not a grant of this request: the token is dropped, as one without an audit row is.
    now = datetime.now(timezone.utc)
    if not now < expires <= now + timedelta(seconds=seconds + CLOCK_SKEW):
        log.warning("sa_token_refused", target=f"{cluster_id}/{ns}/{sa}", reason="granted expiry outside the request",
                    requested_seconds=seconds)
        raise Problem(503, "token-issuer-unavailable", f"{cluster_id} answered the TokenRequest with an expiry outside the "
                                                       f"{seconds} seconds asked for", extra={"retryAfter": 30})
    expires = expires.astimezone(timezone.utc)
    if body.audiences is not None and set(issued.audiences) != set(body.audiences):
        log.warning("sa_token_refused", target=f"{cluster_id}/{ns}/{sa}", reason="different token audiences")
        raise Problem(503, "token-issuer-unavailable", f"{cluster_id} returned different token audiences",
                      extra={"retryAfter": 30})
    record = {"clusterId": cluster_id, "namespace": ns, "serviceAccount": sa, "requestedSeconds": seconds,
              "expiresAt": expires.strftime("%Y-%m-%dT%H:%M:%SZ"), "audiences": issued.audiences,
              "credentialId": _credential_id(issued.token)}
    try:
        with c.db.session() as s:
            AuditRepo(s).record(who, AUDIT_ACTION, f"{cluster_id}/{ns}/{sa}", record)
    except SQLAlchemyError as exc:
        # The token was minted and is dropped here, held by no one: no token leaves cmapi without its audit row.
        log.error("sa_token_refused", target=f"{cluster_id}/{ns}/{sa}", reason="audit write failed",
                  error_type=type(exc).__name__)
        raise Problem(500, "internal-error", PROBLEMS["internal-error"][1]) from None
    log.info("sa_token_issued", caller_sub=who.sub, caller=who.username, client=who.client_id, **record)
    response.headers["Cache-Control"] = "no-store"
    return {"clusterId": cluster_id, "namespace": ns, "serviceAccount": sa, "token": issued.token, "expiresAt": expires,
            "audiences": issued.audiences}
