"""The Git host's webhook (#783; docs/02, "Missing pieces needed for success", "Git webhook receiver").

POST /api/v1/webhooks/git advances a waiting pr_checks or merge_recheck job. The worker reads the PR from the host.
A lost delivery leaves the check or recheck due at its scheduled time.

Each step, and the source it rests on:

- The signature. GitHub: "The hash signature will appear in each delivery as the value of the X-Hub-Signature-256 header",
  "GitHub uses an HMAC hex digest to compute the hash", "The hash signature always starts with sha256=", and "Never use a plain
  == operator" (docs.github.com, "Validating webhook deliveries", read 2026-12-01). The HMAC is over the raw body, before any
  parse. Gitea sends the same header with the same value, `"sha256="+signatureSHA256`, beside X-GitHub-Delivery and
  X-GitHub-Event (go-gitea/gitea, services/webhook/deliver.go at 47f6278, read 2026-12-01), so one verifier serves both.
- The delivery ID. "If you request a redelivery, the X-GitHub-Delivery header will be the same as in the original delivery"
  (docs.github.com, "Best practices for using webhooks", read 2026-12-01). The receiver stores the ID in the transaction that
  moves the job; the same ID again changes nothing and is answered 200, since the host counts anything else as a failure: "Your
  server should respond with a 2XX response within 10 seconds of receiving a webhook delivery" (the same page).
- How long an ID is kept. "You can redeliver webhook deliveries that occurred in the past 3 days", and "GitHub does not
  automatically redeliver failed deliveries" (docs.github.com, "Redelivering webhooks", read 2026-12-01). DELIVERY_RETENTION
  is that window and four days more; a redelivery older than the rows only moves a waiting check once more.
- The events. The check reads the PR's state and head (`pulls/{n}`) and the CI workflow's pull_request runs on that head
  (core/git/github.py, `_actions_checks`). So `pull_request` (closed, reopened, synchronize; Gitea says synchronized) and
  `workflow_run` completed, of a pull_request run, can change what it reads. "You should only subscribe to the webhook events
  that you need" (the best-practices page): every other event, `ping` included, is answered 200 and does nothing.

What the signature does not cover. GitHub signs the body only; X-GitHub-Delivery and X-GitHub-Event are not signed. Someone who
holds a signed body (the host's own delivery log, or a copy taken in transit past TLS) can send it again under a new ID. The
most it does is run a waiting check once more: the check reads the host, never the body.

The provider seam. RECEIVERS maps CMAPI_GIT_PROVIDER to the function that verifies a delivery and returns it as a Delivery. A
GitLab receiver, not built, takes the same place: GitLab's signing token sends `webhook-signature`, "v1,{base64_signature}" over
"{message_id}.{timestamp}.{body}" (Standard Webhooks), and its key is `webhook-id`, the "Unique message ID consistent across
webhook retries". Not X-Gitlab-Event-UUID: the page says only that recursive webhooks share its value, not that a retry keeps it.
X-Gitlab-Token, the older secret, is "sent as plain text" and "not recommended for new webhooks" (docs.gitlab.com, "Webhooks",
read 2026-12-01).
"""
from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable, Literal, Mapping

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from cmapi.core.db.models import ChangeRequestRow, WebhookDeliveryRow
from cmapi.core.db.repo import JobRepo, RequestRepo, utcnow
from cmapi.core.errors import Problem
from cmapi.core.lifecycle import State as S
from cmapi.core.models import SURROGATE

DELIVERY_RETENTION = timedelta(days=7)
SIGNATURE_PREFIX = "sha256="
MAX_DELIVERY_ID = 100              # webhook_deliveries.delivery_id; GitHub's is a 36-character GUID
MAX_EVENT = 60                     # webhook_deliveries.event
PR_ACTIONS = frozenset({"closed", "reopened", "synchronize", "synchronized"})
BY = "git-webhook"                 # the `by` of the request event that a delivery writes

Outcome = Literal["queued", "duplicate", "ignored"]


def _text(value: Any) -> str:
    """A member of the payload that the receiver reads as text: "" for anything that is not a string, and for a string that
    PostgreSQL cannot store and the UTF-8 receipt cannot carry (U+0000, #653; a surrogate code point, #353). What is read goes
    into a query, the delivery's reason and the request event, so a signed payload with such a member is read as one without
    it, and ignored; before, it was a 500."""
    return value if isinstance(value, str) and "\x00" not in value and not SURROGATE.search(value) else ""


@dataclass(frozen=True)
class Delivery:
    provider: str
    delivery_id: str
    event: str
    payload: dict[str, Any]

    @property
    def action(self) -> str:
        return _text(self.payload.get("action"))


@dataclass(frozen=True)
class Receipt:
    delivery_id: str
    event: str
    outcome: Outcome
    request_id: str | None
    reason: str


def _header(headers: Mapping[str, str], name: str, limit: int) -> str:
    """The header's value; the mapping is a request's, whose names are case-insensitive (RFC 9110, section 5.1)."""
    value = (headers.get(name) or "").strip()
    if not value:
        raise Problem.bad_request("bad-request", f"{name} is required: the Git host sends it with every delivery")
    if len(value) > limit or not value.isprintable():
        raise Problem.bad_request("bad-request", f"{name} is not a value the Git host sends: at most {limit} printable characters")
    return value


def signature_matches(secret: str, body: bytes, header: str | None) -> bool:
    """X-Hub-Signature-256 is `sha256=` and the HMAC-SHA256 of the raw body, in hex. The comparison is constant-time, on bytes:
    hmac.compare_digest refuses a str that is not ASCII, and a header can hold Latin-1."""
    if not header or not header.startswith(SIGNATURE_PREFIX):
        return False
    expected = SIGNATURE_PREFIX + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header.encode("latin-1", "replace"))


def verify_github(provider: str, secret: str, headers: Mapping[str, str], body: bytes) -> Delivery:
    """GitHub's delivery, and Gitea's, which carries GitHub's headers. The signature is checked before anything is read from
    the body or trusted from a header."""
    if not signature_matches(secret, body, headers.get("X-Hub-Signature-256")):
        raise Problem(403, "webhook-signature-invalid",
                      "X-Hub-Signature-256 is missing, or is not the HMAC-SHA256 of the body with this instance's webhook secret")
    delivery_id = _header(headers, "X-GitHub-Delivery", MAX_DELIVERY_ID)
    event = _header(headers, "X-GitHub-Event", MAX_EVENT)
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):   # not JSON, not UTF-8, or nested past the parser's limit
        payload = None
    if not isinstance(payload, dict):
        raise Problem.unprocessable("validation-failed", "The delivery's body is not a JSON object: set the webhook's content "
                                                         "type to application/json")
    return Delivery(provider, delivery_id, event, payload)


RECEIVERS: dict[str, Callable[[str, str, Mapping[str, str], bytes], Delivery]] = {"github": verify_github, "gitea": verify_github}


def _obj(value: Any) -> dict[str, Any]:
    """A member of the payload that must be an object: {} for anything else, so a payload of another shape is ignored, not a 500."""
    return value if isinstance(value, dict) else {}


def _full_name(value: Any) -> str:
    return _text(_obj(value).get("full_name")).lower()


def head_branch(d: Delivery, repository: str) -> tuple[str | None, str]:
    """The branch whose PR check the delivery can change, with "", or None with the reason it changes none. Only the configured
    repository, and only a head in it: a fork's PR is never a bot branch."""
    repo = repository.lower()
    if _full_name(d.payload.get("repository")) != repo:
        return None, f"the delivery is about {_full_name(d.payload.get('repository')) or 'no repository'}, not {repository}"
    if d.event == "pull_request":
        if d.action not in PR_ACTIONS:
            return None, f"pull_request {d.action or 'with no action'} does not change what the PR check reads"
        head = _obj(_obj(d.payload.get("pull_request")).get("head"))
        if _full_name(head.get("repo")) != repo:
            return None, "the pull request's head is in another repository"
        branch = _text(head.get("ref"))
        return (branch, "") if branch else (None, "the pull request has no head branch")
    if d.event == "workflow_run":
        run = _obj(d.payload.get("workflow_run"))
        started_by = _text(run.get("event"))
        if d.action != "completed" or started_by != "pull_request":
            return None, (f"a workflow run {d.action or 'with no action'} on {started_by or 'no event'}: only a completed "
                          "pull_request run changes what the PR check reads")
        if _full_name(run.get("head_repository")) != repo:
            return None, "the workflow run's head is in another repository"
        branch = _text(run.get("head_branch"))
        return (branch, "") if branch else (None, "the workflow run has no head branch")
    return None, f"cmapi does not read {d.event} events"


def receive(s: Session, d: Delivery, repository: str) -> Receipt:
    """Record the delivery once, then move the request's waiting PR check or merge recheck to now, in the caller's one
    transaction. The insert comes first and takes the delivery's key: a second delivery with the same ID, even one sent at the
    same moment, waits for the first transaction and then finds the row (PostgreSQL's INSERT ... ON CONFLICT DO NOTHING), so
    it moves nothing."""
    inserted = s.scalar(insert(WebhookDeliveryRow).values(
        provider=d.provider, delivery_id=d.delivery_id, event=d.event, outcome="ignored", reason="")
        .on_conflict_do_nothing(index_elements=["provider", "delivery_id"]).returning(WebhookDeliveryRow.delivery_id))
    if inserted is None:
        first = s.get(WebhookDeliveryRow, (d.provider, d.delivery_id))
        return Receipt(d.delivery_id, d.event, "duplicate", first.request_id if first else None,
                       "this delivery ID was received before: nothing is done again")
    branch, reason = head_branch(d, repository)
    request_id: str | None = None
    queued = False
    if branch:
        # The row lock that :cancel and RequestRepo.move take: a request that is being cancelled is read after its commit, as
        # cancelled (Read Committed checks the condition again), so no check is moved and no event written for it. The lock
        # comes before the job's, and a job that a worker holds is never matched by hasten, so the two cannot wait on each other.
        request_id = s.scalar(select(ChangeRequestRow.request_id).where(
            ChangeRequestRow.status == S.PR_OPEN.value, ChangeRequestRow.pr["branch"].astext == branch).with_for_update())
        if request_id is None:
            reason = f"no request with an open pull request has the branch {branch}"
        else:
            jobs = JobRepo(s)
            checks = jobs.hasten("pr_checks", request_id)
            recheck = jobs.hasten("merge_recheck", request_id)
            queued = checks is not None or recheck is not None
            if queued:
                task = "PR check" if recheck is None else "merge recheck"
                verb = "runs"
                if checks is not None and recheck is not None:
                    task, verb = "PR check and merge recheck", "run"
                reason = f"{d.event} {d.action}: the {task} of {request_id} {verb} now"
                repo = RequestRepo(s)
                repo.event(repo.get(request_id), "git_webhook", BY,
                           f"{d.event} {d.action} from the Git host: the {task} {verb} now",
                           {"delivery": d.delivery_id, "event": d.event, "action": d.action})
            else:
                reason = (f"no PR check or merge recheck of {request_id} is waiting: "
                          "it runs now, it retries after an error, or the checks are done")
    outcome: Outcome = "queued" if queued else "ignored"
    row = s.get(WebhookDeliveryRow, (d.provider, d.delivery_id))
    row.outcome, row.request_id, row.reason = outcome, request_id, reason[:500]
    return Receipt(d.delivery_id, d.event, outcome, request_id, reason)


def prune(s: Session) -> int:
    """Delete the deliveries older than DELIVERY_RETENTION: the number deleted."""
    return s.execute(delete(WebhookDeliveryRow).where(WebhookDeliveryRow.received_at < utcnow() - DELIVERY_RETENTION)).rowcount
