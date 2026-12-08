"""Argo CD Notifications' webhook (story #26; docs/02, "Optional integrations": "Argo CD Notifications push results; polling
drops to a 10-minute reconcile pass", and the module catalog's "plugins/sync | POST /webhooks/argocd (per-cluster token)").

POST /api/v1/webhooks/argocd makes the worker read a merged request's cluster sooner, as POST /api/v1/webhooks/git makes it
read a pull request sooner (#783). It never changes a request itself: it moves the waiting `watch_sync` (or `prune`) job of
each request that the notified Application delivers to now, and that job reads the cluster as it does on every poll. Polling
stays the fallback, so a notification that is lost, refused or late costs at most one poll interval (`delivery.pollInterval`).
The per-cluster `syncSignal: notify` that lengthens the poll to the reconcile interval is #767, not built here.

Each step, and the source it rests on:

- The authentication. Argo CD Notifications signs nothing: its webhook service has `url`, `headers`, `basicAuth`,
  `insecureSkipVerify` and the retry settings, and sends the template's body with the configured headers
  (argoproj/notifications-engine, pkg/services/webhook.go, WebhookOptions and Send, read 2026-12-02; Argo CD docs,
  "Webhook" service, read 2026-12-02: "`headers` - optional, the headers to pass along with the webhook"). The secret is a
  header value that Argo CD reads from argocd-notifications-secret ("value: token $github-token", the same page). So each
  cluster's Argo CD sends `Authorization: Bearer <token>`, a bearer token as RFC 6750 defines one: "Any party in possession
  of a bearer token (a "bearer") can use it to get access to the associated resources" (section 1.2). Each cluster has its
  own token (docs/02: "per-cluster token"), so a cluster's token cannot speak for another cluster: the token is checked
  before the body is read, it names its cluster, and a body that names another cluster is refused. A missing or wrong token is 401 with `WWW-Authenticate: Bearer
  error="invalid_token"` (RFC 6750, section 3.1: "invalid_token ... The resource SHOULD respond with the HTTP 401 (Unauthorized)
  status code"), which main.py sends with every 401.
- Where the tokens live. One Secret, `cmapi-argocd-webhook`, mounted in the API as a folder: one key per cluster ID, its value
  the token. A Secret volume is updated in place when the Secret changes ("When a volume contains data from a Secret, and that
  Secret is updated, Kubernetes tracks this and updates the data in the volume, using an eventually-consistent approach",
  kubernetes.io, "Secrets", read 2026-12-02; not through a subPath mount, which the manifests do not use), so a token is read at
  each delivery and rotates with no restart. A Secret's keys "must consist of alphanumeric characters, `-`, `_` or `.`" (the
  same page), which every cluster ID is. Only a key that is a cluster ID (is_cluster_id, core/models.py, #891) identifies a
  cluster. A key that an earlier release read as one (LEGACY_KEY: `ocp-gf1` before #891, `QA_` from #891 until #1030) is
  read too, but only so that a token it shares with a cluster's key is refused as ambiguous, as it was: a key renamed by
  adding the new one first never makes a stale copy of the token speak for the new name. The volume's own `..data` entries
  and any path are never read.
- The delivery's identity. Argo CD sends no delivery ID, and its retries resend the same request: "The webhook service will
  automatically retry the request if it fails due to network errors" (the Webhook page). The template's body names the sync
  (the Application, its revision, the operation's phase and its finishedAt), so the SHA-256 of the body identifies a delivery,
  and a retry of it is acted on once, through the same table as the Git webhook's deliveries (webhook_deliveries, provider
  `argocd`, #783).

What the token does not cover. A copy of a valid request sent again within DELIVERY_RETENTION is a duplicate; after it, it only
moves a waiting read once more. The read itself never trusts the body: the job reads the cluster.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from cmapi.core.db.models import ChangeRequestRow, WebhookDeliveryRow
from cmapi.core.db.repo import JobRepo, RequestRepo
from cmapi.core.errors import Problem
from cmapi.core.lifecycle import State as S
from cmapi.core.models import SURROGATE, is_cluster_id
from cmapi.core.sync import application_name

PROVIDER = "argocd"                 # webhook_deliveries.provider
BY = "argocd-webhook"               # the `by` of the request event that a delivery writes
TOKEN_MAX_BYTES = 4096              # a token file larger than this is not a token
# The job that waits on each state for a read of the cluster (jobs/watch_sync.py): merged waits for the sync, awaiting_prune
# for the prune.
WAITING = {S.MERGED.value: "watch_sync", S.AWAITING_PRUNE.value: "prune"}

Outcome = Literal["queued", "duplicate", "ignored"]
# The key names that an earlier release read as cluster IDs: before #891, a Kubernetes label value of 1 to 63 characters
# (valid_cluster_id of core/operations.py, removed by #891); from #891 to #1030, also an ID of #891's pattern that ends in `_`.
# Read only to count a shared token as ambiguous; never an identity.
LEGACY_KEY = re.compile(r"[A-Za-z0-9](?:[-A-Za-z0-9_.]{0,61}[A-Za-z0-9])?|[A-Z][A-Z0-9_]{0,61}_")


class Unauthorized(Exception):
    """The token is missing, or is not the cluster's: the route answers 401 webhook-token-invalid."""


def tokens(tokens_dir: Path | None) -> dict[str, bytes]:
    """Each key's token in the mounted Secret, read now: the cluster IDs' and the LEGACY_KEY names', which authenticate()
    counts for ambiguity only. {} when no folder is set, which is the receiver off; the manifests mount the Secret as
    optional, so without it the folder is there and empty: off too, and so is a Secret whose keys are all LEGACY_KEY names.
    The volume's `..data` and its timestamped folder are no key, and an empty or oversized file is no token."""
    out: dict[str, bytes] = {}
    if tokens_dir is None:
        return out
    try:
        projection = tokens_dir / "..data"
        generation = projection.resolve(strict=True) if projection.is_symlink() else tokens_dir
        entries = sorted(generation.iterdir())
    except OSError:
        return out
    for path in entries:
        if not (is_cluster_id(path.name) or LEGACY_KEY.fullmatch(path.name)):
            continue
        try:
            with path.open("rb") as stream:
                data = stream.read(TOKEN_MAX_BYTES + 1)
            token = data.strip() if len(data) <= TOKEN_MAX_BYTES else b""
        except OSError:
            return {}   # an incomplete set cannot establish uniqueness
        if token:
            out[path.name] = token
    current = projection.resolve() if projection.is_symlink() else tokens_dir
    if generation != current:
        return {}
    return out if any(is_cluster_id(name) for name in out) else {}


def bearer(header: str | None) -> bytes | None:
    """The token of `Authorization: Bearer <token>` (RFC 6750, section 2.1; the scheme is case-insensitive, RFC 9110 section
    11.1), as bytes; None for any other form."""
    if not header:
        return None
    scheme, _, token = header.strip().partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return None
    return token.encode("latin-1", "replace")


def authenticate(known: dict[str, bytes], authorization: str | None) -> str:
    """The cluster whose token the bearer token is, before anything of the body is read; Unauthorized for none. Every
    cluster's token is compared, each in constant time on bytes (hmac.compare_digest), so the time says nothing of which
    token, if any, matched. Two clusters given the same token are refused: neither can be told from the other. So is a token
    that only a LEGACY_KEY name holds, or that it shares with a cluster's key (#891): such a name identifies no cluster."""
    sent = bearer(authorization)
    if sent is None:
        raise Unauthorized()
    matched = [cid for cid, token in known.items() if hmac.compare_digest(sent, token)]
    if len(matched) != 1 or not is_cluster_id(matched[0]):
        raise Unauthorized()
    return matched[0]


def _text(value: Any, limit: int) -> str:
    """A string of the payload that the receiver stores or compares: "" for anything else, and for a string PostgreSQL cannot
    store (U+0000, #653) or that holds a surrogate (#353)."""
    if not isinstance(value, str) or "\x00" in value or SURROGATE.search(value):
        return ""
    return value[:limit]


@dataclass(frozen=True)
class Notification:
    delivery_id: str
    cluster_id: str
    application: str
    revision: str
    phase: str
    sync_status: str
    health_status: str

    @property
    def summary(self) -> str:
        parts = [p for p in (self.phase, self.sync_status, self.health_status) if p]
        at = f" at {self.revision[:8]}" if self.revision else ""
        return f"{self.application} {' '.join(parts) or 'notified'}{at}"


def parse(body: bytes) -> Notification:
    """The template's body as a Notification, and its identity: `sha256:` and the hex SHA-256 of the raw body."""
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):                 # not JSON, not UTF-8, or nested past the parser's limit
        payload = None
    if not isinstance(payload, dict):
        raise Problem.unprocessable("validation-failed", "The notification's body is not a JSON object: use the template of "
                                                         "docs/13, \"Argo CD Notifications\"")
    cluster_id, application = _text(payload.get("clusterId"), 63), _text(payload.get("application"), 253)
    missing = [{"field": f, "code": "missing", "message": "a string is required"}
               for f, v in (("clusterId", cluster_id), ("application", application)) if not v]
    if missing:
        raise Problem(422, "validation-failed", "The notification does not name its cluster and Application", missing)
    if payload["clusterId"] != cluster_id or payload["application"] != application:
        raise Problem.unprocessable("validation-failed", "Invalid cluster or Application identifier")
    return Notification("sha256:" + hashlib.sha256(body).hexdigest(), cluster_id, application,
                        _text(payload.get("revision"), 64), _text(payload.get("phase"), 20),
                        _text(payload.get("syncStatus"), 20), _text(payload.get("healthStatus"), 20))


@dataclass(frozen=True)
class Receipt:
    delivery_id: str
    outcome: Outcome
    request_ids: tuple[str, ...]
    reason: str


def receive(s: Session, n: Notification, *, template: str | None) -> Receipt:
    """Record the delivery once, then move the waiting read of each request that the notified Application delivers to now, in
    the caller's one transaction. The insert comes first and takes the delivery's key, as the Git webhook's does
    (core/webhooks.py, receive): a second delivery of the same body waits for the first transaction and finds the row.

    `template` is integrations.yaml delivery.argocd.rootApplication: the Application of a request's namespace is
    application_name(template, cluster, namespace), the one the worker reads (jobs/watch_sync.py)."""
    inserted = s.scalar(insert(WebhookDeliveryRow).values(
        provider=PROVIDER, delivery_id=n.delivery_id, event="notification", outcome="ignored", reason="")
        .on_conflict_do_nothing(index_elements=["provider", "delivery_id"]).returning(WebhookDeliveryRow.delivery_id))
    if inserted is None:
        first = s.get(WebhookDeliveryRow, (PROVIDER, n.delivery_id))
        return Receipt(n.delivery_id, "duplicate", (first.request_id,) if first and first.request_id else (),
                       "this notification was received before: nothing is done again")
    if template is None:
        reason = "this cluster does not use an Argo CD Application for delivery"
        s.get(WebhookDeliveryRow, (PROVIDER, n.delivery_id)).reason = reason
        return Receipt(n.delivery_id, "ignored", (), reason)
    # The row lock that :cancel and RequestRepo.move take, before the job's, as the Git webhook takes it (#783).
    rows = s.scalars(select(ChangeRequestRow).where(
        ChangeRequestRow.cluster_id == n.cluster_id, ChangeRequestRow.status.in_(list(WAITING)))
        .order_by(ChangeRequestRow.request_id).with_for_update()).all()
    repo, jobs = RequestRepo(s), JobRepo(s)
    moved: list[str] = []
    for row in rows:
        if application_name(template, n.cluster_id, row.namespace) != n.application:
            continue
        if jobs.hasten(WAITING[row.status], row.request_id) is None:
            continue
        moved.append(row.request_id)
        repo.event(row, "argocd_webhook", BY, f"Argo CD notified {n.summary}: the read of the cluster runs now",
                   {"delivery": n.delivery_id, "application": n.application, "revision": n.revision, "phase": n.phase,
                    "syncStatus": n.sync_status, "healthStatus": n.health_status})
    if moved:
        outcome: Outcome = "queued"
        reason = f"{n.summary}: the read of {', '.join(moved)} runs now"
    else:
        outcome = "ignored"
        reason = (f"no request delivered by {n.application} on {n.cluster_id} waits for a read: it runs now, it retries after "
                  "an error, or none is merged")
    row = s.get(WebhookDeliveryRow, (PROVIDER, n.delivery_id))
    # webhook_deliveries keeps one request per delivery (ck_webhook_queued_request): the first; each moved request has its event.
    row.outcome, row.request_id, row.reason = outcome, moved[0] if moved else None, reason[:500]
    return Receipt(n.delivery_id, outcome, tuple(moved), reason)
