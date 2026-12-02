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

## What the review changed

Reviewer 1 was Codex (gpt-6.2-astra, xhigh) and reviewer 2 was Fable; the tests are in `test_git_webhook_783.py`.

**R1. The receiver reads the request under its row lock.** `receive` chose the request with a plain `SELECT`, so a delivery
that arrived while `:cancel` held the row still saw `pr_open`: it moved the check and wrote a `git_webhook` event for a
request that was cancelled by then. The `SELECT` is now `FOR UPDATE`, the lock that `:cancel` and `RequestRepo.move` take.
"The search condition of the command (the WHERE clause) is re-evaluated to see if the updated version of the row still
matches the search condition" (https://www.postgresql.org/docs/16/transaction-iso.html, 13.2.1, read 2026-12-01), so the
delivery waits and then finds no open request. The order is the request's row, then the job's. A worker that runs a job may
take them in the other order, but `hasten` never matches a job that a worker holds (a held job is due and leased; `hasten`
wants one that is not due and not leased), so the receiver never waits for a job's row and the two cannot deadlock.
`test_cancellation_wins_before_the_receiver_matches_the_request`.

**R2. A check that retries after an error is not moved.** `JobRepo.hasten` moved any pending `pr_checks` that was not due,
and a check that failed on a Git host outage is one too: it waits the worker's backoff (5, 15, 45 and 135 s between its five
attempts, 200 s in all) and each run spends one attempt. Four deliveries during an outage spent the four attempts left at
once, and the request was `failed` and its pull request closed. `hasten` now moves only a job with no attempt
spent, which is the check that waits for CI (`_wait_for_ci` sets `attempts` to 0).
`test_a_delivery_does_not_hurry_a_check_that_backs_off_after_an_error`; on the PR head it ended with the request `failed`.

**R3. Signed text that PostgreSQL cannot store.** A signed payload whose `action`, `full_name`, `ref`, `head_branch` or
`workflow_run.event` held U+0000 or a lone surrogate was answered 500: the value went into the query, the reason or the
event (#653 and #353 are the same refusal for the other routes). Such a member is now read as absent, so the delivery is
`ignored`. The rest of the payload is not checked, since cmapi keeps none of it.
`test_signed_text_that_postgresql_cannot_store_is_ignored_and_never_a_500`.

**Not changed: the chart's `git.webhook.generate`.** Reviewer 1 asked to remove it, because a rendered manifest holds the
value: "The --dry-run flag will output all generated chart manifests, including Secrets which can contain sensitive values"
(https://helm.sh/docs/helm/helm_install/, read 2026-12-01). That is true of every Secret this chart writes
(`templates/secrets.yaml`: the cursor and link keys, the Keycloak client secrets, the test users, the Git bot), with the same
`lookup` and `randAlphaNum`, and the file's first comment records the decision for a renderer with no cluster. The option is
off by default. It is a question about the chart's pattern, for its own issue, not a defect of this change.

## What the signature does not cover

GitHub signs the body only. `X-GitHub-Delivery` and `X-GitHub-Event` are not signed, so someone who holds a signed body can
send it again under a new ID. The most that does is run a waiting check once more, a read of the host. The route needs TLS
from the host to the front door, as every route does.

## The proof

`test_the_same_delivery_twice_makes_one_job_one_event_and_one_state_change` was run against a receiver with the delivery-ID
check removed (`if inserted is None:` made `if False:`). It failed on the side effect, before the answer's word:
`AssertionError: a duplicate does not move the waiting check`, the job's `run_after` moved from 18:57:26 to 18:52:26. With the
check it passes. Measured on the service suite's PostgreSQL 16 (`127.0.0.1:55432`), macOS, 2026-12-01; not on CRC or kind.

## The coordinator's ruling (2026-12-01)

Reviewer 1: Codex, gpt-6.2-astra xhigh (`codex-report.md`, no test run: its sandbox refused `sysctl`). Reviewer 2: Fable 5.2
(`r2-report.md`). The coordinator read every production hunk of reviewer 2's `final.diff`, applied it with `patch -p1 -F0` and
found the six files byte-identical to reviewer 2's tested tree (`cmp`).

| Finding | Ruling |
|---|---|
| R1 High: the chart's opt-in `git.webhook.generate` renders the secret | Not this PR's defect: `templates/secrets.yaml` generates its other Secrets the same way, a decision its lines 1-5 record. Filed chart-wide as #799 (Low) |
| R1 Medium: `:cancel` races the request lookup | Accepted: the lookup takes the request's row lock (`with_for_update`). Premise checked: `hasten` never matches a job a worker holds, so the receiver never waits on a job row while holding the request |
| R2 Medium: a delivery hurried a check in error backoff and spent its attempts | Accepted: `hasten` moves only a job with `attempts == 0`. Premise checked: `_wait_for_ci` sets `job.attempts = 0` (`jobs/pr_checks.py:198`) and `claim` adds one (`core/db/repo.py:302`) |
| R1 Low, widened by R2: unstorable text in a signed payload was a 500 | Fixed: the members read go through `_text` (NUL and surrogates read as absent) |
| R2 Low: a nested body past the parser's limit was a 500 | Fixed: `except (ValueError, RecursionError)`, now 422 |
| R1 Low: a downgrade leaves the pending `webhook_prune` job | The codebase's pattern; filed as #800 (Low) |
| 403 rather than 401 for a bad signature | Upheld (RFC 9110 §15.5.2 requires a WWW-Authenticate challenge; §15.5.4 fits) |

Coordinator's run, on the patched branch: `tests/service/test_git_webhook_783.py` 20 passed (local PostgreSQL 16);
`doc-citations --check` 0 problems. Reviewer 2 noted one refused command (`rm -rf` of its own scratch folder); it deleted nothing
and used a new folder.
