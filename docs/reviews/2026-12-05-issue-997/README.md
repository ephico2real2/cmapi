# #997: email approval links grant nothing (story #27, criterion 3)

**Parent:** story #27, criterion 3: "Email approval links enforce identity and current request state; notification retries
do not duplicate approvals". **Owner decision 33** (2026-12-05): an email approval link only opens the request; approving
happens in the portal with the person's own sign-in (`cmapi/src/cmapi/core/channels.py`, `EmailChannel._link` and
`notify_pending`).

## The research the checks rest on

Each source was fetched on 2026-12-05 and is quoted from the fetched text.

| Source | What it says | What it asks of cmapi |
|---|---|---|
| OWASP Authorization Cheat Sheet, "Validate the Permissions on Every Request" and "Ensure Lookup IDs are Not Accessible Even When Guessed or Cannot Be Tampered With" (<https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html>) | "Permission should be validated correctly on every request"; "Perform access control checks on every request for the specific object or functionality being accessed."; "Developers must never rely on client-side access control checks." | The request ID in a link is a lookup ID: knowing it gives nothing. Every `:approve` and `:reject` checks the caller's own token, its role in the request's environment and the approving group the request still needs, on the server |
| OWASP Cross-Site Request Forgery Prevention Cheat Sheet, Introduction (<https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html>) | "Do not use GET requests for state changing operations." | Opening the link, and every read the portal makes for it, changes nothing; a decision is a POST only |
| RFC 9110, section 9.2.1, Safe Methods (<https://www.rfc-editor.org/rfc/rfc9110#section-9.2.1>) | "If the purpose of such a resource is to perform an unsafe action, then the resource owner MUST disable or disallow that action when it is accessed using a safe request method. Failure to do so will result in unfortunate side effects when automated processes perform a GET on every URI reference for the sake of link maintenance, pre-fetching, building a search index, etc." | Mail scanners and previews follow every link in a message. A GET or HEAD of `:approve`, `:reject` or `:cancel` answers 405 and decides nothing |
| RFC 3986, section 3.5, Fragment (<https://www.rfc-editor.org/rfc/rfc3986#section-3.5>) | "the fragment identifier is separated from the rest of the URI prior to a dereference, and thus the identifying information within the fragment itself is dereferenced solely by the user agent, regardless of the URI scheme." | The link's request ID and link ID ride in the fragment (`/#<instance>/approvals?request=…&link=…`), so no server, proxy or access log receives them |
| OWASP Forgot Password Cheat Sheet, "URL Tokens" and "General Security Practices" (<https://cheatsheetseries.owasp.org/cheatsheets/Forgot_Password_Cheat_Sheet.html>) | A URL token that authenticates must be "Single use and expire after an appropriate period", be "Invalidated after they have been used", and the page must set "the Referrer Policy tag with the `no-referrer` value" | These are the duties of a link that *is* a credential. Decision 33 makes cmapi's link a pointer that authenticates nothing, so single use and expiry protect nothing here: the sign-in and the server's checks do. The code's old wording, "signed, single-use link", described a property nothing enforced and nothing needs; it is retracted in `core/channels.py` and `jobs/channel_notify.py` |
| RFC 9457, section 3.2, Extension Members (<https://www.rfc-editor.org/rfc/rfc9457#section-3.2>) | "Problem type definitions MAY extend the problem details object with additional members that are specific to that problem type." | The 409 `not-pending` of a decided request carries its `state`, as `:reject`, `:cancel` and `:retry` already did |
| W3C, "Cool URIs don't change", Tim Berners-Lee (<https://www.w3.org/Provider/Style/URI>) | "When you change a URI on your server, you can never completely tell who will have links to the old URI." | The portal learns to read the links already in mailboxes (#236), rather than the links changing their form |

## What the proof found

| Issue | What was wrong | Fix |
|---|---|---|
| #998 (Medium, filed here) | `:approve` on a request that is no longer `pending_approval` answered 409 `not-pending` with the state only inside the English `detail` ("req-… is approved"); `:reject`, `:cancel` and `:retry` carry a `state` member | `routers/requests.py`: `state=row.status` on the two conflicts of `approve` and on `reject`'s "needs no approval" |
| #236 (Medium, filed 2026-11-14) | The shipped portal read `#<tab>?query`, so both email links (`#<instance>/approvals?…`, `#<instance>/requests?…`) opened its first tab; and no tab read the request of the link | `cmapi-portal-ui/src/portal/route.ts`: the tab is the last segment before the query. `ApprovalsTab.tsx`: the card of `?request=` takes the focus, which scrolls it into view. `core/channels.py`: the decision link opens the request's Workflow (`#<instance>/workflow?request=…`), which reads `request` |

Nothing else failed: the link was already no credential, every refusal of a person without the approver role was already 403,
and two approvals at once already made one decision (the row lock in `approve`, and `RequestRepo.move` reading the state
again under `FOR UPDATE`).

## Decisions

**D1: fix the reader, not the links (#236).** The fix Fable proposed on PR #233 (F1). The links keep the form #222 gave them,
with the instance first, so each message already in a mailbox opens its request once the portal is deployed (W3C, above);
both builds of the portal then read one address. The decision link changes its tab from `requests` to `workflow`, because the
Requests tab reads no `request` parameter and the Workflow tab shows exactly that request; an older decision message still
opens the Requests tab, no longer the first tab.

**D2: the Approvals tab focuses the card, and adds no words.** The mockup's walk is "opens the request from the email link, reads
the plan in the portal and approves" (`mockups/portal/Main.dc.html`). The card of the request is the place where the plan and
Approve are, so it takes the focus (PatternFly Card, `tabIndex -1` through `Panel`'s `focusable`, out of the Tab order); no
text, label or state is added, so the screens the owner approved are unchanged. A request that is not waiting for the person
has no card: the tab shows what it shows today, and "Recently decided" names a request decided in the last 7 days.

**D3: the link ID stays, and is no credential.** It identifies the message in `approval_notifications.link_id`. Removing it
would change a recorded column for no security gain: the test proves that no route reads it.

## Measured

All service runs on the Mac's PostgreSQL 16 (`127.0.0.1:55432`, the agent's own database `cmapi_fp_997`), one file at a time,
after `gate.sh`. The browser runs are `cmapi-portal-ui/tests/api/portal.test.mjs` on the built portal with its stand-in issuer and
API (Playwright's Chromium 156). Nothing ran on kind or CRC.

| Run | Code | Result |
|---|---|---|
| `test_email_links_grant_nothing_997.py` | main's `routers/requests.py` | The three cases of `test_a_decided_request_answers_409_with_its_current_state` and the two of `test_two_approvals_from_the_email_at_once_make_one_decision` fail at `:approve`'s 409: `(409, 'not-pending', None) != (409, 'not-pending', 'approved')` (#998). Every other check passes on main: the link already granted nothing, and the refusals were already 403 |
| The same file | this branch | 15 passed |
| `test_email_links.py`, `test_email_links_by_assertion.py` (#222, with the decision link's new tab), `test_decisions_story_18.py`, `test_review_a_concurrency.py`, `test_flow.py`, `test_approver_me_parity_857.py`, `test_third_pass_converged.py::test_stale_channel_notify_sends_no_message` | this branch | 5, 3, 3, 13, 20, 3 and 1 passed |
| `test_doc_citations.py` | this branch | One citation moved (`docs/16`: `jobs/channel_notify.py:30` to `:31`, the docstring is a line longer); `scripts/doc-citations.py --relocate`, then `--check`: 0 problems |
| Mutant: `approve` reads the request without `FOR UPDATE` and `RequestRepo.move` uses the state read at the start, not re-read under a lock; both approvals read before either writes (a copy of the tree outside the repository) | mutant | `test_two_approvals_…` fails in both cases: two approvers both get 200 `approved` (two decisions), one approver in two tabs gets a 500 (`IntegrityError` on the approvals table's one row per person) |
| Mutant: only the two `FOR UPDATE`s removed, `move` still re-reads the state | mutant | Two approvers: passes, one 200 and one 409 `not-pending`; one approver in two tabs: 500. So `move`'s re-read alone already stops a second decision |
| `portal.test.mjs` with `CHECK=236` | main's `route.ts` and `ApprovalsTab.tsx` | Not ok: after the sign-in the portal shows its first tab, and the request's Approvals card never appears (`TimeoutError` waiting for it) |
| `portal.test.mjs` with `CHECK` = 236, 10, 8 Workflow, 6, 7, R3, R4, 840-B | this branch | 30 checks ok, among them 236 (the emailed links), the Approvals and Workflow checks, the mockup's words (6) and the layout and axe sweep at 390, 820 and 1440 px in both themes (7) |

**Retracted:** a first mutant run passed, but it never loaded the mutant: `tests/service/conftest.py` puts the worktree's `src`
first on `sys.path`, ahead of `PYTHONPATH`. The mutant runs above use a full copy of `cmapi/` whose conftest loads its own
`src`; each asserts that `RequestRepo.move` comes from the copy.

## Not done, and why

- The examples of the API document and the design docs' sentences were first left out; the review's findings below add them.
- No email went through a real SMTP server: `EmailChannel._send` is faked, as in the #222 tests.

## Screenshots

`screenshots/236-emailed-link-approvals-390.png`: a new browser opens the approval link at 390 px, signs in, and lands on the
Approvals tab with the request's card focused and in view. `screenshots/236-emailed-decision-link-workflow-1440.png`: the
requester opens the decision link and lands on the request's Workflow.

## The review of PR #1001

Reviewer 1 Codex gpt-6.2-astra (xhigh), reviewer 2 Opus; each finding was read, tested before and after, and applied.

| Finding | Found by | Fix | Before, after |
|---|---|---|---|
| Medium: the Approvals tab read 25 requests, so a linked 26th had no card | Codex | `useLinkedPendingApproval` (`cmapi-portal-ui/src/api/hooks.ts`) looks the request up through the same `approver=me` filter, narrowed by `q` to its ID, page by page; the card is shown last and takes the focus. Changed from Codex's patch: the hook returns hooks.ts's `Result` like every other read, and its failure shows an Alert with the cause and Try again, as the tab's other reads do | Portal check "236 a linked request beyond the first page…": not ok (no card, `TimeoutError`), then ok |
| Medium: the route sweep passed with both webhook receivers off (404 before any check) and skipped HEAD | Codex | The sweep turns both receivers on with test secrets and expects Argo CD 401 `webhook-token-invalid`, the Git host 403 `webhook-signature-invalid`, and 401 on each signed-in HEAD | The same sweep without the secrets fails `(404, 'webhook-not-configured') != (401, 'webhook-token-invalid')`; with them it passes. No product defect: the receivers already refused the link |
| Low: `route.ts` took the last segment of any path, so `#one/two/approvals`, `#/approvals`, `#//evil.example/approvals` and `#one%2Ftwo/approvals` opened Approvals | Codex, confirmed by reviewer 2 in the browser | Only `#<tab>` and `#<instance>/<tab>` (a non-empty instance with no encoded slash) name a tab; the rest fall back to the first tab | Portal check "236 a malformed address…": not ok, then ok |
| Low: the design still said "signed, single-use link" and "signed links issued and used" | Codex | docs/01 and docs/02 in the coordinator's wording (below), mirrored into the live Claude Docs by the coordinator | Text |
| Low: the API document's `not-pending` and `invalid-transition` examples showed no `state` | Reviewer 2 | `core/docs.py` `PROBLEM_EXTRAS`: `not-pending` `{state: synced}`, `invalid-transition` `{state: merged}`; the contract regenerated with `CMAPI_WRITE_CONTRACT=1` | `test_the_api_document_shows_the_state_of_each_state_conflict`: fails (4 examples without `state`), then passes |

The three sentences:

- docs/01, the email channel: "The email link opens the request in the portal. The API authorizes approval using the person's own sign-in."
- docs/01, `approval_notifications`: "What each channel sent for a request, pending or decided, and the ID recorded with each email link. The email link opens the request in the portal. The API authorizes approval using the person's own sign-in."
- docs/02, the names of instances: "The shipped portal now reads that address (#236): the email link opens the request in the portal. The API authorizes approval using the person's own sign-in."

### Measured after the review fixes and the merge of origin/main

| Run | Result |
|---|---|
| `test_email_links_grant_nothing_997.py` | 16 passed |
| `test_api_docs.py` (the contract rewritten first with `CMAPI_WRITE_CONTRACT=1`) | 26 passed; `scripts/api-examples-doc.py --check` 0; `api-types.mjs --check` ok |
| `test_doc_citations.py` | 23 passed; three citations of `core/docs.py` moved by `PROBLEM_EXTRAS`, relocated with `--relocate`, `--check` 0 problems |
| `test_api_samples.py`, `test_email_links.py`, `test_email_links_by_assertion.py` | 3, 5 and 3 passed |
| `portal.test.mjs`, `CHECK` = 236, 10, 8 Workflow, 6 the Workflow, 7 the Workflow, R3, R4, 840-B | 18 checks ok, the three 236 checks among them |
