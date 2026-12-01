# #783: the Git webhook receiver and duplicate-delivery de-duplication

Part of story #19 (criterion 2: "Worker restart and duplicate webhook delivery do not duplicate side effects"). The design is
docs/02, "Missing pieces needed for success": "Git webhook receiver | Polling alone is slow and rate-limited | POST
/api/v1/webhooks/git with signature check; enqueues sync\_pr\_state". This record holds each decision the build made inside
that design, with the source it rests on. Every source was fetched on 2026-12-01.

## What was built

| Piece | Where |
|---|---|
| The route, no token, mounted beside `/api/v1/version` | `cmapi/src/cmapi/routers/webhooks.py`, `cmapi/src/cmapi/main.py` |
| Verification, the provider seam, de-duplication, retention | `cmapi/src/cmapi/core/webhooks.py` |
| `JobRepo.hasten`: a waiting job moved to now | `cmapi/src/cmapi/core/db/repo.py` |
| Table `webhook_deliveries`, migration `0015` (revises #785's `0014`) | `cmapi/src/cmapi/core/db/models.py`, `.../migrations/versions/0015_webhook_deliveries.py` |
| The daily job `webhook_prune` | `cmapi/src/cmapi/jobs/webhook_prune.py` |
| Secret `cmapi-git-webhook`, `CMAPI_GIT_WEBHOOK_SECRET`, API only | `deploy/manifests/components/cmapi/20-api.yaml`, the chart (`git.webhook.*`), `deploy/secrets.sh --git-webhook` |
| The tests, story #19's duplicate test among them | `cmapi/tests/service/test_git_webhook_783.py` |

## Decisions

**D1. A delivery moves the waiting check; it adds no job and changes no request.** "sync\_pr\_state" is the job `pr_checks`
as built (`jobs/pr_checks.py`): while the host's CI runs, `pr_checks` waits as one pending job, retried every
`delivery.pollInterval`. `jobs.enqueue` keeps one pending job per kind and request (`uq_jobs_pending`), so "enqueue" on a
waiting request is a no-op; the useful act is to make that job due now (`JobRepo.hasten`). A request with no waiting
`pr_checks` (its checks passed and `apply` or `merge` owns it, or it left `pr_open`) is left to the job that owns it: a second
path into the state machine from a payload would let a delivery race the apply. The worker still reads the PR and its CI from
the host; the payload is never trusted for state, as docs/02 says of the sync signal ("always confirmed by a read"). Polling
stays the fallback.

**D2. The signature.** "The hash signature will appear in each delivery as the value of the X-Hub-Signature-256 header",
"GitHub uses an HMAC hex digest to compute the hash", "The hash signature always starts with sha256=", "Never use a plain ==
operator", and the test vector: secret "It's a Secret to Everybody", payload "Hello, World!", signature
757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17
(https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries). The HMAC is over the raw bytes, before any
parse; `hmac.compare_digest` on bytes, since it refuses a `str` that is not ASCII. `test_githubs_own_test_vector_verifies`
holds the vector.

**D3. A bad or missing signature is 403 `webhook-signature-invalid`, not 401.** RFC 9110, section 15.5.2: "The server
generating a 401 response MUST send a WWW-Authenticate header field (Section 11.6.1) containing at least one challenge
applicable to the target resource." HTTP has no challenge for a signed body, and cmapi's 401 handler sends `Bearer`, which the
host cannot answer. Section 15.5.4 fits: "If authentication credentials were provided in the request, the server considers them
insufficient to grant access. The client SHOULD NOT automatically repeat the request with the same credentials."
(https://www.rfc-editor.org/rfc/rfc9110.txt). GitHub's docs show no single answer (its Python example refuses with 403, its
TypeScript example with 401, its Ruby example with 500); `@octokit/webhooks` answers 400 (`src/verify-and-receive.ts`,
`error.status = 400`). The brief asked for 401; this record retracts that in favour of the RFC's MUST, and the change is one
line (`verify_github`) if the owner rules otherwise.

**D4. Off is 404 `webhook-not-configured`.** With no secret the receiver cannot verify anything. RFC 9110, section 15.5.5:
"the origin server did not find a current representation for the target resource or is not willing to disclose that one
exists"; 503 is "a temporary overload or scheduled maintenance" (15.6.4), which a missing secret is not. GitLab's note matters
for a GitLab host later: "GitLab automatically disables project or group webhooks that fail four consecutive times"
(https://docs.gitlab.com/user/project/integrations/webhooks/), which is what an operator who left the receiver off wants.

**D5. De-duplication by delivery ID, in the transaction that moves the check.** "If you request a redelivery, the
X-GitHub-Delivery header will be the same as in the original delivery"
(https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks). `receive` inserts
`(provider, delivery_id)` with `INSERT ... ON CONFLICT DO NOTHING` first, then moves the job, in one transaction: a second
delivery with the same ID, even one sent at the same moment, waits on the first's uncommitted row and then finds it
(`test_two_deliveries_of_one_id_at_the_same_moment_move_the_check_once`). Every verified delivery is recorded, read or not, so
"the same ID twice does nothing" holds for every event.

**D6. A duplicate is answered 200 `duplicate`.** "Your server should respond with a 2XX response within 10 seconds of
receiving a webhook delivery" (the best-practices page); anything else is a failed delivery on the host's side, and GitLab
counts failures toward disabling the hook. The body says `duplicate`, so the host's delivery log shows what happened.

**D7. Retention: 7 days.** "You can redeliver webhook deliveries that occurred in the past 3 days" and "GitHub does not
automatically redeliver failed deliveries" (https://docs.github.com/en/webhooks/testing-and-troubleshooting-webhooks/redelivering-webhooks).
Seven days covers that window with room; a redelivery older than the rows only moves a waiting check once more, which the
worker's read makes harmless. The daily `webhook_prune` deletes the rest (`idx_webhook_received`).

**D8. The events.** The check reads `pulls/{n}` (state and head) and the CI workflow's `pull_request` runs
(`core/git/github.py`, `_actions_checks`). So `pull_request` closed, reopened and synchronize (Gitea: synchronized), and
`workflow_run` completed of a `pull_request` run, are read; every other event, `ping` included, is answered 200 `ignored`.
"You should only subscribe to the webhook events that you need" (the best-practices page). Only the configured repository, and
only a head in it: a fork's pull request is never a bot branch.

**D9. Gitea and the provider seam.** Gitea sends `X-Hub-Signature-256: "sha256="+signatureSHA256`, `X-GitHub-Delivery` and
`X-GitHub-Event` (go-gitea/gitea, `services/webhook/deliver.go` at 47f6278, lines 129-142), so `RECEIVERS` maps both
`github` and `gitea` to one verifier. A GitLab receiver, not built, takes the same place. Its key is `webhook-id` ("Unique
message ID consistent across webhook retries"; `Idempotency-Key` is the same value "Available for legacy reasons"), not
`X-Gitlab-Event-UUID`, of which the page says only that recursive webhooks share it; this retracts the brief's
`X-Gitlab-Event-UUID`. Its signature is the signing token's `webhook-signature`, "v1,{base64_signature}" over
"{message_id}.{timestamp}.{body}" (GA in GitLab 19.1); `X-Gitlab-Token` is "sent as plain text" and "not recommended for new
webhooks" (https://docs.gitlab.com/user/project/integrations/webhooks/).

**D10. The secret.** "The webhook secret should be a random string of text with high entropy" (the best-practices page).
`deploy/secrets.sh --git-webhook` writes 48 random alphanumerics once, like `cmapi-keys`, and never prints or rotates it; the
chart's `git.webhook.generate` does the same with `helm.sh/resource-policy: keep`. The API alone reads it, as an optional
`secretKeyRef`; the worker never needs it. docs/13 sets the same value on the host from the Secret through stdin, never an
argument: "You must be a repository owner or have admin access in the repository to create webhooks in that repository"
(https://docs.github.com/en/webhooks/using-webhooks/creating-webhooks), and `content_type` must be `json`, since "The default
is form" (https://docs.github.com/en/rest/repos/webhooks).

## What the signature does not cover

GitHub signs the body only. `X-GitHub-Delivery` and `X-GitHub-Event` are not signed, so someone who holds a signed body can
send it again under a new ID. The most that does is run a waiting check once more, a read of the host. The route needs TLS
from the host to the front door, as every route does.

## The proof

`test_the_same_delivery_twice_makes_one_job_one_event_and_one_state_change` was run against a receiver with the delivery-ID
check removed (`if inserted is None:` made `if False:`). It failed on the side effect, before the answer's word:
`AssertionError: a duplicate does not move the waiting check`, the job's `run_after` moved from 18:57:26 to 18:52:26. With the
check it passes. Measured on the service suite's PostgreSQL 16 (`127.0.0.1:55432`), macOS, 2026-12-01; not on CRC or kind.
