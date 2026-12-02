"""POST /api/v1/webhooks/git: the Git host's webhook (#783). core/webhooks.py holds the verification, the de-duplication and
its sources; this module is the route.

The Git host is not a person and holds no token, so the route has no sign-in and no rate limit bucket (main.py mounts it beside
the version, outside the token check). The delivery's HMAC signature, with the secret that the host and this instance share, is
its authentication. Without a secret the receiver is off and answers 404 webhook-not-configured: RFC 9110, section 15.5.5, "the
origin server did not find a current representation for the target resource", not 503, which is "a temporary overload or
scheduled maintenance" (section 15.6.4).

A signature that is missing or wrong is 403 webhook-signature-invalid, not 401: "The server generating a 401 response MUST send
a WWW-Authenticate header field ... containing at least one challenge applicable to the target resource" (RFC 9110, section
15.5.2), and HTTP has no challenge for a signed body; main.py would send `Bearer`, which the host cannot answer. Section 15.5.4
fits: "If authentication credentials were provided in the request, the server considers them insufficient to grant access. The
client SHOULD NOT automatically repeat the request with the same credentials." GitHub's own Python example refuses one with 403
(docs.github.com, "Validating webhook deliveries", read 2026-12-01)."""
from __future__ import annotations

from typing import Any

from fastapi import Depends, Header, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from cmapi.core.context import AppContext
from cmapi.core.docs import CORE, DocumentedRouter
from cmapi.core.errors import Problem
from cmapi.core.models import Api
from cmapi.core.observability import WEBHOOK_DELIVERIES, log
from cmapi.core.webhooks import RECEIVERS, Receipt, receive
from cmapi.routers import ctx

router = DocumentedRouter("core", prefix="/api/v1/webhooks", **CORE)

EXAMPLE_DELIVERY = "72d3162e-cc78-11e3-81ab-4c9367dc0958"


class WebhookReceipt(Api):
    delivery_id: str = Field(description="X-GitHub-Delivery of the delivery", examples=[EXAMPLE_DELIVERY])
    event: str = Field(description="X-GitHub-Event of the delivery", examples=["workflow_run"])
    outcome: str = Field(description="`queued`: the request's waiting PR check or merge recheck runs now. `duplicate`: this "
                                     "delivery ID was received before, and nothing is done again. `ignored`: nothing to do, "
                                     "and `reason` says why",
                         examples=["queued"])
    request_id: str | None = Field(default=None, description="The request whose pull request the delivery is about, when cmapi "
                                                             "has one", examples=["req-20261201-0001"])
    reason: str = Field(description="What was done, or why nothing was",
                        examples=["workflow_run completed: the PR check of req-20261201-0001 runs now"])


# GitHub's documented delivery headers (docs.github.com, "Webhook events and payloads", read 2026-12-01), declared so that the API
# document describes them; the verifier reads them from the request. Optional to FastAPI, so that a delivery without its signature
# is the 403 of the route and not a 422 of the framework.
SIGNATURE = Header(default=None, alias="X-Hub-Signature-256", examples=["sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"],
                   description="`sha256=` and the HMAC-SHA256 of the raw body, in hex, keyed with the webhook's secret. Required: "
                               "without it, or with another value, the answer is 403 `webhook-signature-invalid`.")
DELIVERY = Header(default=None, alias="X-GitHub-Delivery", examples=[EXAMPLE_DELIVERY],
                  description="The delivery's ID. A redelivery keeps it, so cmapi acts on each ID once. Required: 400 `bad-request` "
                              "without it.")
EVENT = Header(default=None, alias="X-GitHub-Event", examples=["pull_request"],
               description="The event's name. cmapi reads `pull_request` (closed, reopened, synchronize) and `workflow_run` "
                           "(completed, of a pull_request run); every other event is answered 200 `ignored`. Required: 400 "
                           "`bad-request` without it.")

class HostPayload(BaseModel):
    """A part of the host's payload. The host's own names (snake_case), and every other field the host sends is kept."""
    model_config = ConfigDict(extra="allow")


class HostRepository(HostPayload):
    full_name: str = Field(description="`owner/name` of the repository. cmapi reads a delivery of the configured repository only",
                           examples=["ephico2real2/cmapi-cluster-configs"])


class HostHead(HostPayload):
    ref: str = Field(description="The pull request's head branch: a request's branch is `cmapi/<clusterId>/<requestId>`",
                     examples=["cmapi/CRC/req-20261201-0001"])
    repo: HostRepository | None = Field(default=None, description="The repository of the head: a fork's is never a request's")


class HostPullRequest(HostPayload):
    head: HostHead = Field(description="The pull request's head")


class HostWorkflowRun(HostPayload):
    event: str = Field(description="The event that started the run. cmapi reads a `pull_request` run", examples=["pull_request"])
    head_branch: str | None = Field(default=None, description="The branch the run is on", examples=["cmapi/CRC/req-20261201-0001"])
    head_repository: HostRepository | None = Field(default=None, description="The repository of the run's head")


class GitWebhookPayload(HostPayload):
    """The event's payload, as the Git host sends it with the content type application/json. These are the fields that cmapi
    reads; the host sends many more, and cmapi keeps none of them. The body is read as bytes: its signature is checked first."""
    action: str | None = Field(default=None, description="What happened: `closed`, `reopened` or `synchronize` of a "
                                                         "`pull_request`; `completed` of a `workflow_run`", examples=["completed"])
    repository: HostRepository | None = Field(default=None, description="The repository the event is about")
    pull_request: HostPullRequest | None = Field(default=None, description="A `pull_request` event's pull request")
    workflow_run: HostWorkflowRun | None = Field(default=None, description="A `workflow_run` event's run")


@router.read("/git", method="POST", permission=None, response_model=WebhookReceipt,
             summary="Receive a delivery of the Git host's webhook",
             returns="The delivery is received: `outcome` says what it did. Each 2xx tells the host that the delivery arrived.",
             problems=["webhook-signature-invalid", "webhook-not-configured", "bad-request", "validation-failed"],
             raw_body=GitWebhookPayload)
async def git_webhook(request: Request, c: AppContext = Depends(ctx), signature: str | None = SIGNATURE,
                      delivery: str | None = DELIVERY, event: str | None = EVENT) -> WebhookReceipt:
    """The Git host calls this when a pull request or a workflow run changes; no person calls it. It needs no token: the
    delivery's HMAC-SHA256 signature, with the secret that the host and this instance share, says that the host sent it
    (Secret `cmapi-git-webhook`, docs/13). With no secret configured the receiver is off: 404 `webhook-not-configured`.

    A delivery never changes a request. It moves the request's waiting PR check, or the read that follows a merge whose outcome
    is unknown (`merge_recheck`), to now, and the worker reads the pull request and its CI from the host, as it does on every
    poll; polling stays the fallback. Each delivery ID is acted on once: the same ID again, as a redelivery sends it, is
    answered 200 `duplicate` and does nothing. Subscribe the webhook to `pull_request` and `workflow_run`, with the content
    type application/json."""
    secret = c.settings.git_webhook_secret
    if not secret:
        WEBHOOK_DELIVERIES.labels("off").inc()
        raise Problem(404, "webhook-not-configured", "This instance has no Git webhook secret, so its receiver is off; the worker "
                                                     "polls the pull requests instead")
    verify = RECEIVERS.get(c.settings.git_provider)
    if verify is None:                     # core/git/__init__.py make_provider refuses a provider that PROVIDERS does not name
        raise RuntimeError(f"no webhook receiver for the Git provider {c.settings.git_provider}")
    body = await request.body()
    try:
        d = verify(c.settings.git_provider, secret, request.headers, body)
    except Problem as p:
        WEBHOOK_DELIVERIES.labels("refused").inc()
        log.warning("git_webhook_refused", code=p.code, delivery=(delivery or "")[:100], gh_event=(event or "")[:60])
        raise
    receipt = await run_in_threadpool(_receive, c, d)
    WEBHOOK_DELIVERIES.labels(receipt.outcome).inc()
    log.info("git_webhook", delivery=receipt.delivery_id, gh_event=receipt.event, action=d.action, outcome=receipt.outcome,
             request_id=receipt.request_id, reason=receipt.reason)
    return WebhookReceipt(delivery_id=receipt.delivery_id, event=receipt.event, outcome=receipt.outcome,
                          request_id=receipt.request_id, reason=receipt.reason)


def _receive(c: AppContext, d: Any) -> Receipt:
    with c.db.session() as s:
        return receive(s, d, c.git.repository)
