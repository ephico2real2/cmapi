"""Rotate bounded baseline imports from a fresh hub list. A conflicting write discards the grant.

Two kinds of import are renewed, each by its own identity with the same policy (clusterTokens, docs/18): the reader's, which
holds the connection, and the token issuer's of the sa-tokens plugin (#24), which holds only a token and is renewed over its
cluster's reader connection, so the issuer's token only ever goes to the cluster that cmapi reads."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import timezone
from time import time

from sqlalchemy.orm import Session

from cmapi.core.clients.kube import KubeError
from cmapi.core.cluster_tokens import ISSUER_IDENTITY, ISSUER_NAME, ISSUER_NAMESPACE, READER_IDENTITY, ReaderGrant, TokenPolicy
from cmapi.core.context import AppContext
from cmapi.core.db.models import JobRow
from cmapi.core.db.repo import JobRepo
from cmapi.core.models import is_cluster_id
from cmapi.core.observability import CLUSTER_TOKEN_RENEWALS, log
from cmapi.core.registry import ClusterRegistry, HubImportSource, parse_token_expiry, token_expiry

# The reason of cluster_token_renew_skipped for an import whose label cmapi.net/cluster-id is no cluster ID (#891).
NOT_A_CLUSTER_ID = "label is no cluster ID"
# Scan every minute; failed scans retry using the capped delays below.
TOKEN_RENEW_EVERY = 60
RETRY_DELAYS = (5, 10, 20, 40, 60)


class RenewalError(ValueError):
    """Only fixed diagnostics are safe to report for a response containing a credential."""


# (identity, namespace, ServiceAccount) of each kind of import: whose token it holds, and the TokenRequest that renews it.
READER = (READER_IDENTITY, "cmapi-system", "cmapi-reader")
ISSUER = (ISSUER_IDENTITY, ISSUER_NAMESPACE, ISSUER_NAME)


def _renew(registry: ClusterRegistry, source: HubImportSource, cid: str, secret: dict, defaults: TokenPolicy, *,
           account: tuple[str, str, str] = READER, connection: dict | None = None) -> None:
    """Renew one import when it is due. `connection` is the import whose apiUrl and TLS fields reach the cluster: the Secret
    itself for a reader import, the cluster's reader import for an issuer import, which holds a token only."""
    identity, namespace, name = account
    connection = secret if connection is None else connection
    cluster = registry.policies.get(cid)
    policy = cluster.cluster_tokens if cluster else defaults
    expiry = token_expiry(secret)
    if expiry is None:
        raise RenewalError("invalid expiry annotation")
    old = ReaderGrant.parse(secret["data"].get("token"), identity)
    now = time()
    if old.expires != expiry.timestamp() or not old.issued <= now < old.expires:
        raise RenewalError("current token or annotated expiry is invalid")
    if now < old.renewal_time(policy):
        return
    version = secret.get("resourceVersion")
    if not version:
        raise RenewalError("missing Secret resourceVersion")
    trust, _ = registry.import_trust(connection, cluster)
    if trust is None:
        raise RenewalError("invalid cluster connection")
    if account == ISSUER and trust.source == "insecure":
        # As the route refuses (plugins/sa_tokens): the issuer's credential, old and new, never crosses unverified TLS. The
        # reader's renewal keeps the mode its environment allows (instance.clusterTLS, #434).
        raise RenewalError("issuer renewal requires verified cluster TLS")
    # Construct from this exact Secret version. The registry's cached client may belong to an older import.
    with closing(registry.client_factory(cid, connection["data"]["apiUrl"], secret["data"]["token"], trust,
                                         insecure=trust.source == "insecure")) as client:
        issued = client.request_token(namespace, name, policy.duration)
    token = issued.token
    grant = ReaderGrant.parse(token, identity)
    grant.check_new(policy, time())
    stamp = parse_token_expiry(issued.expires_at)
    if stamp is None or stamp.timestamp() != grant.expires:
        raise RenewalError("TokenRequest expirationTimestamp disagrees with token")
    expires = stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    source.patch_token(secret["name"], version, token, expires)
    CLUSTER_TOKEN_RENEWALS.labels(cid, "success").inc()
    log.info("cluster_token_renewed", cluster_id=cid, identity=identity, expires_at=expires)


def renew_imports(registry: ClusterRegistry, defaults: TokenPolicy) -> bool:
    """Return whether another scan should be scheduled with backoff. Directory imports are offline fixtures."""
    source = registry.source
    if not isinstance(source, HubImportSource):
        return False
    try:
        imports = source.list()
    except Exception as exc:
        log.warning("cluster_token_renew_failed", stage="list_imports", reason=type(exc).__name__)
        return True
    counts = Counter(s["labels"].get("cmapi.net/cluster-id") for s in imports)
    failed = False
    for secret in imports:
        cid = secret["labels"].get("cmapi.net/cluster-id")
        if not cid:
            continue
        annotations = secret["annotations"]
        if "cmapi.net/token-expires-at" not in annotations:
            log.info("cluster_token_renew_skipped", cluster_id=cid, reason="missing expiry annotation")
            continue
        if annotations.get("cmapi.net/managed-by") != "cluster-baseline":
            continue
        if not is_cluster_id(cid):
            # The registry refuses this import before any client is made (#891), so its token is not sent from here either.
            # Named, as CmapiClusterTokenExpiring will come for it: its label is the fix (GET /api/v1/clusters).
            log.info("cluster_token_renew_skipped", cluster_id=cid, reason=NOT_A_CLUSTER_ID)
            continue
        try:
            if counts[cid] != 1:
                raise RenewalError("duplicate cluster ID")
            _renew(registry, source, cid, secret, defaults)
        except Exception as exc:
            # Neither exception text from transports nor response bodies are safe (the old AND new token may appear).
            reason = str(exc) if isinstance(exc, RenewalError) else type(exc).__name__
            status = exc.status if isinstance(exc, KubeError) else None
            log.warning("cluster_token_renew_failed", cluster_id=cid, reason=reason, http_status=status)
            CLUSTER_TOKEN_RENEWALS.labels(cid, "failure").inc()
            failed = True
    return _renew_issuers(registry, source, defaults, imports) or failed


def _renew_issuers(registry: ClusterRegistry, source: HubImportSource, defaults: TokenPolicy, imports: list[dict]) -> bool:
    """The token-issuer imports (#24), each over its cluster's one reader import in `imports`, the list of this scan. True
    when one failed or the list could not be read."""
    try:
        issuers = source.issuer_imports()
    except Exception as exc:
        log.warning("cluster_token_renew_failed", stage="list_issuer_imports", reason=type(exc).__name__)
        return True
    readers: dict[str, list[dict]] = {}
    for secret in imports:
        readers.setdefault(secret["labels"].get("cmapi.net/cluster-id"), []).append(secret)
    counts = Counter(s["labels"].get("cmapi.net/cluster-id") for s in issuers)
    failed = False
    for secret in issuers:
        cid = secret["labels"].get("cmapi.net/cluster-id")
        if not cid:
            continue
        annotations = secret["annotations"]
        if "cmapi.net/token-expires-at" not in annotations:
            log.info("cluster_token_renew_skipped", cluster_id=cid, identity=ISSUER_IDENTITY, reason="missing expiry annotation")
            continue
        if annotations.get("cmapi.net/managed-by") != "cluster-baseline":
            continue
        if not is_cluster_id(cid):                      # as for the reader: neither token goes out for such a label (#891)
            log.info("cluster_token_renew_skipped", cluster_id=cid, identity=ISSUER_IDENTITY, reason=NOT_A_CLUSTER_ID)
            continue
        try:
            if counts[cid] != 1:
                raise RenewalError("duplicate token-issuer import")
            if len(readers.get(cid, [])) != 1:
                raise RenewalError("no single reader import holds the cluster's connection")
            _renew(registry, source, cid, secret, defaults, account=ISSUER, connection=readers[cid][0])
        except Exception as exc:
            # As for the reader: neither a transport's text nor an answer's body is safe (both tokens may appear).
            reason = str(exc) if isinstance(exc, RenewalError) else type(exc).__name__
            status = exc.status if isinstance(exc, KubeError) else None
            log.warning("cluster_token_renew_failed", cluster_id=cid, identity=ISSUER_IDENTITY, reason=reason,
                        http_status=status)
            CLUSTER_TOKEN_RENEWALS.labels(cid, "failure").inc()
            failed = True
    return failed


def token_renew(ctx: AppContext, session: Session, job: JobRow) -> None:
    jobs = JobRepo(session)
    if renew_imports(ctx.registry, ctx.cfg.cluster_tokens):
        delay = RETRY_DELAYS[min(max(0, job.attempts - 1), len(RETRY_DELAYS) - 1)]
        jobs.retry(job, "import token renewal failed; see cluster_token_renew_failed", delay)
    else:
        jobs.done(job)
        jobs.enqueue("token_renew", delay=TOKEN_RENEW_EVERY, payload={"every": TOKEN_RENEW_EVERY})
