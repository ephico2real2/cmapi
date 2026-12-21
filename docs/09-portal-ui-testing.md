# How the portal UI was tested

This records how the two portal UIs were tested on 2026-11-04, what was found, and what remains unproven. The method is
the `/test-ui` skill in diagram-kit (`skill/test-ui/SKILL.md`).

There are two UIs and two kinds of proof:

| UI | Must match | Proof |
|---|---|---|
| `mockups/portal/dist/portal.html` (standalone, dc-lite) | The Claude Design render of `Main.dc.html` | DOM and pixels, against the canvas runtime |
| `cmapi-portal-ui/` (React, TypeScript, Vite, PatternFly) | What the mockup says and does | Content and behaviour; PatternFly replaces the look, so never a pixel diff |

Browser: Google Chrome 156.0.8078.80 on macOS, with the windows visible, and Playwright's bundled Chromium.

**Set up first.** In each of `tests/portal/` and `cmapi-portal-ui/`, run `npm install`, then
`npx playwright install chromium`. `PW_CHANNEL=chrome PW_HEADED=1` runs a suite in the installed Chrome. The React test
reads `mockups/portal/dist/portal.html` and needs `npm run build` first.

## Standalone page

**The oracle.** The published Design artifact includes `dc-runtime.js`. Run locally beside a copy of `Main.dc.html`, it
is the real renderer. It is not stored in this repo. The copy of `Main.dc.html` in the artifact was byte-identical to the
repo's (`cmp`).

| Check | Command, in `tests/portal/` | Result |
|---|---|---|
| Logic with no browser | `node logic.test.mjs` | 8 passed |
| Scripted walks, standalone checks | `node interactions.test.mjs` | 180 steps, no console errors |
| Build guard, caret, bad hash | `node standalone.test.mjs` | Passed |
| Walks compared with the canvas runtime | `--source-dir <folder> --record <file>`, then `--compare <file>` | 180 of 180 steps match on DOM, focus and caret |
| Views compared with the canvas runtime | `node capture.mjs <dir> [<folder>]`, then `node diff.mjs` | 13 of 13 views: 0.000% different, DOM identical |

The 13 views are all nine tabs on nonprod, and Workflow and Quotas on staging and prod, at 1320 px.

The walks cover every scenario on every instance, including "AI agent onboards · rnd" (13 steps, ending in 403); paging
to the end and back; the letter jump; type-ahead, with focus and caret asserted on each key; each filter and sort; picking
a row and planning a change; a team name updating the namespace name; typing mid-field; switching tiers; approving;
rejecting with a required reason; extending and making permanent. The standalone checks cover the hash, the instance
bar, playback, no sideways scroll at 1100, 820 and 390 px on every tab, and running with Google Fonts blocked.

**Not proven: a match with claude.ai itself.** No reference screenshots of the claude.ai render were available, so
the comparison above is with the runtime run locally, not with the Design viewer around it. To finish it, save PNGs
named like the captures (`nonprod-workflow.png`) and run `node diff.mjs <reference-dir> <capture-dir>`.

The original `test-paging.js` and `test-roles.js` could not be found on this machine or in git history.
`logic.test.mjs` covers the same subjects but was written new, not ported.

## React app

| Check | Command, in `cmapi-portal-ui/` | Result |
|---|---|---|
| Generated model is current | `node scripts/extract-model.mjs --check` | Passed |
| App styles use tokens only | `node scripts/check-discipline.mjs` | Passed |
| Types and build | `tsc --noEmit`, `vite build` | Passed |
| Nothing missing from the page | `node tests/parity.test.mjs` | 98 states, 15,944 strings, 0 missing |
| Nothing invented by the page | The same test | 0 added |
| Layout at 1440, 820 and 390 px, all tabs | The same test | No sideways scroll, no leftover placeholders |
| Accessibility, axe at 1440 and 390 px | The same test | No serious or critical findings on each tab's first view |
| What text cannot show: native form limits, threshold ticks, meter values for screen readers, the open type-ahead with axe | `node tests/behaviour.test.mjs` | Passed |

The test drives the mockup and the page through the same steps and compares after each: all tabs on all instances,
every nonprod scenario to its end, then Quotas, New namespace, Approvals and Expiration actions. Each comparison checks
the strings, the count of every character, each table cell by cell, each status pill's colour, which choices are selected,
which buttons are disabled and each meter's value. A state the walk does not visit is not compared; `qPage.stale` has no
path a person can take, so it is the one template state never rendered here.

One failing mutation was not enough. A changed heading made the first version of this test fail, and I took that as proof.
An independent review then ran 16 mutants and 13 survived it: swapped columns, Fail showing Pass, every status pill the
wrong colour. After the comparison was extended, 14 of 16 are caught. The two left are a state no person can reach and a
region choice that changes nothing on screen. Four more mutants of my own were all caught: swapped columns, a wrong
count, validation turned off, and ticks removed.

**Not proven.** No API exists, so there are no contract tests, loading states or error states, and no sign-in to test.
See `cmapi-portal-ui/MOCKUP-CONTRACT.md`. Keyboard use relies on PatternFly and axe; no walk tabs through every
control. No CI runs these suites yet.

## The portal on the API: Workflow, New namespace and Approvals (#300)

Measured on 2026-11-16 on this Mac, against the built portal (`dist/`), a stand-in issuer and a stand-in API
(`cmapi-portal-ui/tests/api/standin.mjs`). Stage: built-mocked. It does not prove the deployed product.

| Check | Command, in `cmapi-portal-ui/` | Result |
|---|---|---|
| Everything | `npm test` | exit 0 in Chromium 156.0.8078.4 and with `PW_CHANNEL=chrome` in Chrome 157.0.8103.51; portal suite 23 checks, config cases 10 |
| Parity both ways, per tab | `tests/api/portal.test.mjs`, check "6 the Workflow, New namespace and Approvals tabs" | 15, 33 and 11 strings of the mockup's blocks found, in 4, 4 and 3 states; nothing shown that is not listed |
| Layout at 390, 820, 1440 px, both themes | the same suite, check "7 the Workflow, New namespace and Approvals tabs" | 18 views, no sideways scroll, no placeholder |
| axe at 390 and 1440 px, both themes | the same check | 12 scans, no serious or critical finding; the Approvals scan has the reason field open |
| Mutants | `npm run test:mutants` | 65 mutants (36 before, 29 new), 65 killed |
| New tests fail on main | each new check run alone with `CHECK=` on a build of main 0a805b0 | all 10 changed or new portal checks and both new config cases fail |

**Found while testing.** Chrome sends a POST again by itself when a reused connection closes with no answer. The
stand-in's lost-answer case had to hold until the test cleared it; the retry carried the same Idempotency-Key, so the API
answered with the first request. **Not proven here:** keyboard use beyond PatternFly and axe. The sign-in and the submit on
CRC are in the next section.

### Live on CRC (#300)

Measured on 2026-11-16 by OB1 run 13, on CRC, against main 130ff6c deployed by docs/13 steps 5 and 21 (images
`cmapi@sha256:4a0b0b34…` and `cmapi-portal@sha256:669cf3d2…`, both labelled `130ff6c98e`; `/api/v1/version` answered
`130ff6c98e`). Stage: deployed. Playwright drove Chromium 156.0.8078.4, and installed Chrome 157.0.8103.51 for the read-only
walks, at 1440 px in the light theme, through `https://cmapi.apps-crc.testing` with HTTPS errors not ignored. The browser
trusts the two CRC CAs from the login keychain, whose SHA-256 fingerprints equal `ingress-ca.pem` and `keycloak-ca.pem` of
docs/13 step 1. Each person signed in on Keycloak's own login form, with the password piped from Secret
`cmapi-ldap-test-users` to the script's stdin. Screenshots: `cmapi-portal-ui/screenshots/slice-2-crc/`.

| Check | Who | Result |
|---|---|---|
| New namespace, auto-approved | `cmapi.requester` | `cmapi-live-d`, small, team platform. The dry run showed four checks, the last "Approval dev-create · 0 of 0 (auto)", and the card "Auto-approved by baseline-rnd-namespace". Submit: one create POST, 202, `req-20261116-0002`, with one `Idempotency-Key` (a UUID). The Workflow tab opened on it and, reading every 5 s, showed `approved`, `pr_open`, `applied` and `synced`; it finished at step 10 of 10, `branch_deleted`, lead time 26 s |
| New namespace that needs a person | `cmapi.requester` | `cmapi-live-e`, large. The dry run showed "! Approval dev-create · 1 of approver-platform" and the card "1 approval in cmapi from approver-platform". Submit: 202, `req-20261116-0003`, `pending_approval` |
| Approvals | `cmapi.approver-platform` | The card for `req-20261116-0003`, "0 of 1 approvals", eligibility "Role cmapi-approver" and "Not the requester". Approve: "Approved · 1 of 1". The requester's open Workflow tab then showed `approved`, `pr_open`, `applied` and `synced` (04:16:45 to 04:17:05Z) |
| Requests, and "Open at current step" | `cmapi.requester` | Both requests listed with status, last event, approval and PR. The button opened `#workflow?request=<id>` at its last step |
| Tabs by permission | `cmapi.viewer` | Workflow, Quotas, Expiration, Requests, Policies, Capacity: no New namespace, no Approvals |
| Tabs by permission | `cmapi.noaccess` | Expiration, Policies, Capacity, each "This tab is not on the API yet."; the only API call was `GET /api/v1/me` |
| The cluster and Git | `oc`, `gh` | Both namespaces exist with `cmapi.net/managed=true` and both LimitRanges (`-limits-cpu`, `-limits-memory`) and the quota of the tier. PRs #8 and #9 on `cmapi-cluster-configs` are merged, five files each, commits by `cmapi-git-bot` with the five `Cmapi-` trailers, branches deleted |
| Same origin, CSP | every walk | Every request went to `cmapi.apps-crc.testing` or `keycloak.apps-crc.testing`; no CSP violation; no page error |
| Chrome | the read-only walks | The same tabs per person, a dry run of `cmapi-live-f` (auto-approved, not submitted), and the same Requests and Workflow views |

**Found on CRC.** PatternFly warns once per Workflow step on every render because `ProgressStep` has no `id` (#306). The
Workflow tab's scenario button keeps the status it was first read with while the page follows the request to `synced`
(#307). Bundled Chromium 156 warns on the `web-share` feature of the portal's `Permissions-Policy` header; Chrome 157 does
not. The Approvals callout says "Argo CD applies it", the mockup's sentence; CRC applies with the worker (delivery mode
`apply`, docs/13).

**Not proven on CRC.** Reject, a refused write, the 401 renewal, the 390 and 820 px widths, the dark theme and axe: these
ran built-mocked only (above). The first screenshots of `cmapi-live-d` stopped at the viewport, because the page frame
scrolls an inner element; the New namespace pictures in the folder are a dry run of the same large-tier form
(`cmapi-live-g`, never submitted), and the auto-approved plan is the Chrome dry run of `cmapi-live-f`, never submitted.

## The portal on the API: Quotas and KPIs (#301)

Measured on 2026-11-15 on this Mac, against the built portal (`dist/`), the stand-in issuer and the stand-in API
(`cmapi-portal-ui/tests/api/standin.mjs`). The stand-in now serves `GET /api/v1/quotas` (with the list engine of
`cmapi/src/cmapi/core/listquery.py`: filters, sorts, a keyset cursor bound to the filters, `startsWith`, letters and the
attention counts), `:suggest`, `:export`, `GET` and `PATCH .../namespaces/{ns}` (If-Match, Idempotency-Key, `change-pending`)
and `GET /api/v1/admin/kpi`, and a `cmapi.operator` user. Stage: built-mocked. It does not prove the deployed product.

| Check | Command, in `cmapi-portal-ui/` | Result |
|---|---|---|
| Everything | `npm test` | exit 0 in Chromium 156.0.8078.4; portal suite 39 checks (12 new, 1 changed) |
| The installed Chrome | `PW_CHANNEL=chrome npm test`, then the portal suite again | Chrome 157.0.8103.51: the first run failed one slice 2 check on a colour transition (#312); the portal suite run again passed 39 of 39, and the behaviour and parity suites passed |
| Parity both ways | check "6 the Quotas and KPIs tabs" | Quotas: 49 strings of the mockup's block found over 13 states (list, type-ahead with and without a match, applied search, export, the same size, custom, a plan, the 202, a lock, a stale cursor, empty); KPIs: 5 strings; nothing shown that is not listed |
| Layout at 390, 820, 1440 px, both themes | check "7 the Quotas and KPIs tabs" | 24 views (a planned change, the open type-ahead, the export, the KPIs), no sideways scroll, no placeholder |
| axe at 390 and 1440 px, both themes | the same check | 16 scans, no serious or critical finding |
| One write at a time | check "R6" | a double click and two submits in one task each sent 1 PATCH |
| Mutants | `npm run test:mutants` | 119 mutants (69 before, 50 new), 119 killed. The first run had 2 survivors: both were weak checks, fixed (below) |
| New tests fail on main | each new check run alone with `CHECK=` on a build of main 01a23fe with this branch's `portal.test.mjs` and `standin.mjs` | all 12 new checks fail (the Quotas and KPIs tabs say "This tab is not on the API yet."); the changed check 5 (an operator sees KPIs) passes on main, because main already gated the tab by `reports:read` |

**Found while testing.** The first parity check of the Quotas tab could not fail on an invented sentence: the letters of the
A–Z bar were "known" strings, and taking each letter out of a text left nothing. A mutant showed it; the letters are now
matched whole. A double click did not prove the hook's one-at-a-time guard either, because the page's own "sending" state
had already reached React; two submits in one task do. **Not proven here:** keyboard use beyond PatternFly and axe, and
the custom-size PATCH against the real service (the stand-in follows `cmapi/tests/service/test_custom_tier_change.py`). The
Quotas and KPIs tabs on CRC are in the next section.

### Quotas and KPIs live on CRC (#301)

Measured on 2026-11-16 by OB1 run 15, on CRC, against main 525ca27 deployed by docs/13 steps 5 and 21 (images
`cmapi@sha256:7f48c24b…` and `cmapi-portal@sha256:18c12140…`; `/api/v1/version` answered `525ca27725`). Stage: deployed.
docs/13 step 23 (`deploy/crc-proof.sh`, unmodified) printed "proof: all passed", and step 24 ended the watch with `rc=0`
(217 lines, no breach); keycloak-0 had 0 restarts before and after every step. The method is slice 2's (above): Playwright
at 1440 px in the light theme, through `https://cmapi.apps-crc.testing` with HTTPS errors not ignored, the two CRC CAs
trusted from the login keychain (fingerprints equal to docs/13 step 1's), each person signed in on Keycloak's own form with
the password piped from Secret `cmapi-ldap-test-users` to stdin. Every walk ran in bundled Chromium 156.0.8078.4 and in the
installed Chrome 157.0.8103.51. Screenshots: `cmapi-portal-ui/screenshots/slice-3-crc/`.

| Check | Who | Result |
|---|---|---|
| The list | `cmapi.requester` | `GET /api/v1/quotas?limit=50`: 5 rows, `cmapi-live-a` to `cmapi-live-e`, in the API's order; the pill "5 namespaces in scope · 0 near the limit" |
| Filters | `cmapi.requester` | Tier large: `?tier=large`, 1 row (`cmapi-live-e`), "1–1 of 1 (filtered from 5)". Tier small: 4 rows. Env dev: `?env=dev`, 5. "Show all matches" for `live-d`: `?q=live-d`, 1 row |
| Sort | `cmapi.requester` | "% used": `?sort=used`, "most used first"; "Needs attention": `?sort=severity`, "most urgent first"; the rows in the API's order each time |
| A–Z jump | `cmapi.requester` | One letter enabled, "C: 5 namespaces"; the other 25 are disabled. C sent `?startsWith=c` |
| Paging | `cmapi.requester` | Per page 25: `?limit=25`, Previous and Next disabled (the API gave no cursor). After a pick opened the page at `cmapi-live-e` ("5–5 of 5"), Previous sent the API's cursor and showed 1–4 of 5; Next came back to 5–5 of 5 |
| Type-ahead | `cmapi.requester` | One `GET /api/v1/quotas:suggest?q=live-e` for the typed text, none for fewer than 2 characters; the list showed "cmapi-live-e · CRC name contains". ArrowDown set `aria-activedescendant` to `q-opt-0`; Enter opened `#quotas?ns=CRC%2Fcmapi-live-e` with `?startsWith=cmapi-live-e` |
| Export | `cmapi.requester` | `GET /api/v1/quotas:export`: 200, `text/csv; charset=utf-8`. The callout "quotas-nonprod-2026-11-16.csv · 5 rows"; Download saved the file, 5 rows under the header, the same 5 names as the list (total 5), in both browsers |
| A quota change | `cmapi.requester` (`namespaces:write`) | `cmapi-live-e`, large to medium. The plan: `PATCH ...?dryRun=true` with `If-Match: "9e2464b935262b48"`, the ETag of `GET .../namespaces/cmapi-live-e`; 200, four checks, "No approval needed" (rule `dev-change`: 0 approvals for a change in dev). Submit: `PATCH` with the same `If-Match` and an `Idempotency-Key`, 202, `req-20261116-0004`. It reached `synced`, finished at step 10 of 10, `branch_deleted`; the row then read medium, 16 cores, 32 Gi, 100 pods |
| The same in Chrome | `cmapi.requester` | `cmapi-live-e`, medium back to large, `If-Match: "66941dd71597b020"`: 202 `req-20261116-0005`, `approved`, then `pr_open`, `applied` and `synced` on the page's 5 s reads (07:56:12 to 07:56:32Z); the row then read large |
| The cluster and Git | `oc`, `gh` | After `req-20261116-0004`, `oc get resourcequota -n cmapi-live-e`: `requests.cpu 0/16`, `requests.memory 0/32Gi`, `pods 0/100` (from 32, 64Gi and 200), field manager `cmapi-deliverer`; LimitRange max cpu 4, memory 8Gi; PR #10 on `cmapi-cluster-configs` merged, four files. After `req-20261116-0005`: 32, 64Gi, 200 again; PR #11 merged |
| If-Match | the browser, the API | The browser's PATCH requests carried it (above). The API's access log names the two PATCHes (200 and 202 Accepted) but logs no header, and the request's events do not record it |
| KPIs | `cmapi.operator` | `GET /api/v1/admin/kpi`: 200. One component, `cmapi-api`: "Memory 28% · 141 MiB of 512 MiB" (147677184 of 536870912 bytes), "Throttled 3.1% of periods (limit 1%)" (36 of 1167), so "watch". Database "Connections 10 of 60", "Pools 0 in use of 5", "Oldest transaction 0 s", "Size 8 MiB". Seven KPI cards with the API's values (for example "4.4 h", "83.3%", "16.7%") |
| "unavailable" | `cmapi.operator` | The API's only null was `database.walBytes`; the page read "WAL unavailable". CPU, Event-loop lag p99, Volume, Volume trend and Last backup read "unavailable", as the contract lists, because the API has no such figure |
| No KPIs tab | `cmapi.requester` | Tabs: Workflow, New namespace, Quotas, Expiration, Requests, Policies, Capacity; no call to `/api/v1/admin/kpi`. The API answers the requester 403 `forbidden`, "Missing permission reports:read" |
| Same origin, CSP | every walk | Every request went to `cmapi.apps-crc.testing` or `keycloak.apps-crc.testing`; no CSP violation; no page error |

**Found on CRC.** The 202 callout of a quota change says "Argo CD re-stamps the quota on CRC", the mockup's sentence; CRC
applies with the worker before the merge (delivery mode `apply`), as the request's events say. It is the same defect as the
Approvals and Workflow text, so it was added to #309. The Workflow tab still warns once per `ProgressStep` on each render
(#306: 42 warnings while one request was followed). The events of a request are stamped with the transaction's start, so
`applied` reads before `apply_started` (#294; it was so in run 13 too). Chromium 156 warns on `web-share` in the
`Permissions-Policy` header, as before.

**Not proven on CRC.** A change that needs a person (every change in dev needs 0 approvals), a custom size, a 409
`change-pending` lock on a row, a 412 or 428 on a stale ETag, the stale-cursor callout, Next on a list of more than one
page from the first page (5 namespaces fit one page at the smallest size, 25), the 390 and 820 px widths, the dark theme and
axe: these ran built-mocked only (above). The first Chromium change run stopped at the 202 callout on a script locator,
after the PATCH was sent; the request was followed in a second run, and its 202 picture is the Chrome one.

## The portal on the API: Expiration (#318)

Measured on 2026-11-16 on this Mac, against the built portal (`dist/`), the stand-in issuer and the stand-in API. The
stand-in now serves `GET /api/v1/expirations` (the states, filters, `urgency` sort, counts and keyset cursor of
`cmapi/src/cmapi/plugins/expiration/router.py`, counted from the recorded `today`) and `POST .../expiration:extend`, `:set`
and `:makePermanent` with their dry runs (If-Match, Idempotency-Key, `change-pending`, and the refusals of `rules.py`). The
fleet is 40 namespaces in dev and rnd over every state. Stage: built-mocked. It does not prove the deployed product.

| Check | Command, in `cmapi-portal-ui/` | Result |
|---|---|---|
| Everything | `npm test` | exit 0 in Chromium 156.0.8078.4; portal suite 49 checks (9 new: the review of #322 added check 17) |
| The installed Chrome | `PW_CHANNEL=chrome npm test` | Chrome 157.0.8103.79: the first run, beside the 17-minute service suite on the same Mac, timed out the existing check "7 the Quotas and KPIs tabs" at its 90 s limit; run again with the machine idle, exit 0, 48 of 48, and the behaviour and parity suites passed |
| Parity both ways | check "6 the Expiration tab" | 19 strings of the mockup's block found over 6 states (the list, make permanent planned and sent, a date set, empty, an instance where nothing expires); nothing shown that is not listed |
| Layout at 390, 820, 1440 px, both themes | check "7 the Expiration tab" | 18 views (a planned make permanent, the date field, the list), no sideways scroll, no placeholder |
| axe at 390 and 1440 px, both themes | the same check | 12 scans, no serious or critical finding |
| One write at a time | check "R7" | two submits in one task sent 1 POST |
| Mutants | `npm run test:mutants` | 140 mutants (119 before, 21 new), 140 killed, 0 survived. Of the first 20 new, 9 fail a direct assertion and 11 fail on a check's 8 s wait for text that the mutant removes. The review of #322 added the 21st (a role of another environment sees the expiry form), killed by check 17 |
| New tests fail on main | each new check run alone with `CHECK=` on a build of main b7149d2 with this branch's `portal.test.mjs`, `standin.mjs` and samples | all 8 new checks fail (the tab says "This tab is not on the API yet.") |

**Not proven here:** the tab against the real service and Keycloak (the live walk on CRC, extending `cmapi-live-a`, comes
after the review), and keyboard use beyond PatternFly and axe. The live walk is in the next section.

### Expiration live on CRC (#318)

Measured on 2026-11-17 by OB1 run 17, on CRC, against main 9ba33b2 deployed by docs/13 steps 5 and 21 (images
`cmapi@sha256:345c39a6…` and `cmapi-portal@sha256:45bd4d32…`; `/api/v1/version` answered `9ba33b2064`, where it answered
`525ca27725` before). Stage: deployed. Step 6 was not run: `oc diff` of `environment/` was empty. No migration: the
migrations folder did not change since 525ca27, and `alembic_version` read `0005`, the head, before and after. docs/13
step 23 (`deploy/crc-proof.sh`, unmodified) printed "proof: all passed", and step 24 ended the watch with `rc=0`.
keycloak-0 had 0 restarts before and after every step, and the api, worker, portal and db pods 0 restarts after the walk.
The method is slice 3's (above): Playwright through `https://cmapi.apps-crc.testing`, HTTPS errors not ignored,
`cmapi.requester` signed in on Keycloak's own form with the password piped from Secret `cmapi-ldap-test-users`, light theme.
The change ran in bundled Chromium 156.0.8078.4; the list ran in it and in the installed Chrome 157.0.8103.79.
Screenshots and the API's answers: `cmapi-portal-ui/screenshots/expiration-crc/`.

| Check | Who | Result |
|---|---|---|
| The API | `cmapi.requester`, curl with the token on stdin | `GET /api/v1/expirations?limit=50`: 200, 5 rows `cmapi-live-a` to `cmapi-live-e`, all dev, all `permanent`; `today` 2026-11-17; rules for dev 30 / 180 / [14, 7, 1] / 7 (`api-expirations-before.json`) |
| `:extend` on a permanent namespace | the same | `POST .../cmapi-live-a/expiration:extend?dryRun=true` `{"days":30}` with If-Match: 422 `expiration-not-set`, "The namespace is permanent; use :set" (`api-extend-live-a-422.json`). So the walk first used Set a date, the only action the tab offers a permanent namespace, then extended the date it set |
| The list | `cmapi.requester` | The tab opens on Needs action (`?limit=25&state=attention`, 0 rows); All shows the API's 5 rows in its order, "1–5 of 5 · most urgent first", Expires "never", State "Permanent 5". The same after the change in both browsers, with `cmapi-live-a` first. At 390 px the rows become cards and the page does not scroll sideways |
| The plan | `cmapi.requester` (`namespaces:write`) | Set a date, the default 2026-12-17 (today + 30). `POST .../expiration:set?dryRun=true` with `If-Match: "a191fbec7278f89c"`, the ETag of `GET .../namespaces/cmapi-live-a`: 200. The checks "Lifetime within 180 days · 32 days from creation (Nov 15)", "The plan writes cmapi.net/expires-at: 2026-12-17", and "No approval needed" (rule `dev-change`, 0 approvals) |
| Submit | `cmapi.requester` | `POST .../expiration:set` with the same If-Match and an Idempotency-Key: 202 `req-20261117-0001`, `approved` at once ("Approved at once; the bot PR updates cmapi.net/expires-at when CI passes"). No approval by a person: a change in dev needs none |
| To synced | the Workflow tab | On the page's reads: `approved` 04:55:43, `pr_open` 04:55:58, `applied` 04:56:03, `synced` 04:56:13Z; "finished at step 10 of 10: branch_deleted". The request's events: created 04:55:42.15, `pr_opened` #12 04:55:52, CI pass 04:55:54, `applied` 04:56:01, `merged` 2ec73449 and `synced` 04:56:02.83, `branch_deleted` 04:56:08Z |
| The row after | `cmapi.requester` | Dec 17, 30 days left, "32 of 180 d", Active; the API: `expiresAt` 2026-12-17, `graceEnds` 2026-12-24, facets active 1, permanent 4 (`api-expirations-after.json`). The form now offers Extend 7, 14 and 30 days and Make permanent |
| The cluster and Git | `oc`, `gh` | `oc get ns cmapi-live-a -o jsonpath='{.metadata.annotations.cmapi\.net/expires-at}'`: `2026-12-17` (it had none before), field manager `cmapi-deliverer`. PR #12 on `cmapi-cluster-configs` merged at 04:56:06Z: `namespace.yaml` +3 −1 (`cmapi.net/expiry: managed`, `cmapi.net/expires-at: '2026-12-17'`, the request id) |
| Extend from the tab | `cmapi.requester` | With the date set, the form offered Extend 7, 14 and 30 days and Make permanent. Extend 30 days: `POST .../expiration:extend?dryRun=true` with `If-Match: "4520db45a0c5d2f6"`: 200, "Extension within 30 days · +30 days, to Jan 16", "Lifetime within 180 days · 62 days from creation", "The plan writes cmapi.net/expires-at: 2027-01-16", "No approval needed". Submit: 202 `req-20261117-0002`, `approved`; on the page's reads `pr_open` 05:00:30, `applied` 05:00:35, `synced` 05:00:46Z. Events: created 05:00:20.37, `pr_opened` #13 05:00:25, CI pass 05:00:27, `merged` d752bcc2 and `synced` 05:00:35.84Z |
| Extend: the row, the cluster, Git | the tab, `oc`, `gh` | The row: Jan 16, 60 days left, "62 of 180 d", Active (`api-expirations-after-extend.json`: `expiresAt` 2027-01-16, `graceEnds` 2027-01-23). `oc get ns cmapi-live-a` annotation `cmapi.net/expires-at`: `2027-01-16`. PR #13 merged at 05:00:39Z: `expires-at` `'2026-12-17'` to `'2027-01-16'` and the request id |
| Same origin, CSP | every walk | Every request went to `cmapi.apps-crc.testing` or `keycloak.apps-crc.testing`; no CSP violation; no page error |

**Found on CRC.** At 390 px the State chips break their words ("Need s actio n 0"), and so does the Quotas New size
choice in the built-mocked pictures ("mediu m"): the shared `Choices` component shrinks its items instead of scrolling
them. The layout check cannot see it, as nothing scrolls sideways (#324). The Workflow tab warned 44 times on
`ProgressStep` while one request was followed (#306). Chromium 156 warns on `web-share`, as before. The events are
stamped with the transaction's start, so `applied` (04:56:01.13) reads before `apply_started` (04:56:02.70) (#294). After each
change, the picture taken after `synced` and after the page read the namespace again still shows the ETag from before the
change: `a191fbec7278f89c` after the set (the API served `4520db45a0c5d2f6` later), `4520db45a0c5d2f6` after the extend
(the API served `28feaca300c6d77a` at 05:01:09Z). This run does not show whether the API's Git read or the page's cache
held the old value (#325). The form reads the namespace again on a 412, which this run did not test.

**Not proven on CRC.** Make permanent and its approver-platform approval, a refusal shown on the page, the grace
and pending-delete states, the 820 px width, the dark theme and axe: these ran built-mocked only (above).

## The New namespace form from the instance's metadata config (#336)

Measured on 2026-11-17 on this Mac, against the built portal (`dist/`), the stand-in issuer and the stand-in API, which now
serves `GET /api/v1/metadata-keys` (the recorded answer of the reference file, or the company file's answer in
`tests/api/metadata-keys.company.json`) with a strong ETag, `private, no-cache` and `304`, and refuses a create that leaves
out a required key of the served rules in the shape of the recorded `policy-violation`. Stage: built-mocked. It does not
prove the deployed product. The local runs were filtered with `CHECK=` to the New namespace checks; CI runs the whole suite.

| Check | Command, in `cmapi-portal-ui/` | Result |
|---|---|---|
| The form never refuses what cmapi accepts | `node tests/api/direct.test.mjs` (M1) on `tests/api/metadata-corpus.json` | reference: 1,315 cases, 96 accepted by `validate()`, 0 refused by the form, 3 let through (an empty optional key, which the form does not send); company: 1,654 cases, 170 accepted, 0 refused by the form, 2 let through (the same) |
| Each keyword of the answer is read or listed as ignored | `node tests/contract.test.mjs` | passes on both answers; fails with `x-cmapi-format` taken out of the list (mutant) |
| The company form | check "18 New namespace on a company instance" | the mnemonic, lob and cl inputs (cl a select of 0 to 6), `name` and `company.net/app-environment` read-only, no `cmapi.net/protected`; `ABC`, `amg sst` and `xyz-dev` refused in the validator's words with nothing sent; the dry-run body is the requester's three labels and the URL that `type=url` would refuse |
| The reference form | check "18 New namespace on the reference instance" | "Team (required)" and "Team DL (required)" with the mockup's hints from the file; "Optional labels (3)" collapsed; the second opening sends `If-None-Match` with the tag (Chromium 156 revalidates; the stand-in answers 304) |
| A refusal on its fields | check "18 New namespace: a refused dry run's errors" | the team error under its field with `aria-invalid`; the three errors in the callout, which takes the focus; its link focuses the field; a missing key the form does not show reads the rules again |
| A pattern that backtracks | check "18 New namespace: a configured pattern that backtracks" | `^(?:[a-z0-9]+-?)*[a-z0-9]$` on 41 characters: the page answers in under 1 s and a field takes keys; no error shown; the dry run's refusal is under the field |
| Rules that change while the form is open | check "18 New namespace: rules that change" | after a window focus: the warning, Team DL gone, a new required key empty and required, Team keeps its value, the body has no removed key |
| States | check "18 New namespace states with the rules" | a 403 of the rules: the forbidden state; a 5xx: "The form did not load." and Try again; `labels: []`: the error state with "not in the form this portal reads", no form; a role limited to rnd gets the form |
| Existing New namespace checks | checks 6 (parity), 9, R1, R2, R3 | pass; check 6 lists the API's words and the two sections, and splits the mockup's Team DL hint (MOCKUP-CONTRACT.md) |
| Layout at 390, 820, 1440 px, both themes, and axe | check "7 the Workflow, New namespace and Approvals tabs" with a fourth view, the company form with an error shown | 4 tabs, 24 views, no sideways scroll; 16 axe scans, no serious or critical finding |
| The placeholder's contrast, which axe does not measure | `docs/reviews/2026-11-17-issue-336/evidence/screens.mjs` | light `rgb(77, 77, 77)` on white, 8.45:1; dark `rgb(199, 199, 199)` on `rgb(56, 56, 56)`, 6.94:1 (`placeholder.log`) |
| Mutants | `node tests/api/mutants.mjs "#336"` | 26 new mutants (a field dropped, a pattern, the label syntax, the prefix, an enum, UTF-16 lengths, patterns on the page's thread, no time limit, the errors dropped or not on their fields, no re-read, the summary's focus and link, a derived key sent or editable, an empty optional key sent, an operator-only key offered, `type=url`, the example as the value, the titles, the warning, no re-read on focus, the 403 state, another shape read, a keyword not listed): 26 killed, 0 survived (`mutants-336.log`) |
| New tests fail on main | each new check with `CHECK=`, and the direct and contract tests, on a build of main c7ab6c4 with this branch's tests, stand-in and samples | the 6 new checks and checks 6 and 9 fail; direct M1 to M6 and the contract test fail (no `metadataForm.ts`) (`before-portal.log`) |

Screenshots of the whole form for both files, at 390, 820 and 1440 px in each theme:
`docs/reviews/2026-11-17-issue-336/screenshots/`.

**Not proven here:** the form against the real service and Keycloak (the route itself is proven by the service tests, on
the reference and company files, with `policy.engine: none`), the installed Chrome, and the company file on CRC (CRC runs
the reference file and is shared). Whether a browser other than Chromium 156 revalidates the answer is not measured; the
form does not depend on it.

## The New namespace form of #479 (Phase 4)

Measured on 2026-11-20 on this Mac, against the built portal (`dist/`), the stand-in issuer and the stand-in API. The
stand-in now builds the dry run's `metadata` (each value with its source, A7) and its `namespace.yaml` from the body and
the served rules, fills the keys that cmapi sets and the defaults, refuses a name whose ends do not match their keys in the
words of `core/metadata.py`, and refuses `expiresAt` where `x-cmapi-expiration` turns expiration off
(`expiration-not-allowed`) or on a day not after today (`expiration-in-past`). The new answer
`tests/api/metadata-keys.company-479.json` is the service's answer for the configuration of design section 3.1
(`examples/cluster-configs/policies/metadata-keys.company-479.yaml`), held equal by
`cmapi/tests/core/test_metadata_form_336.py`. Stage: built-mocked. It does not prove the deployed product.

| Check | Command, in `cmapi-portal-ui/` | Result |
|---|---|---|
| The pure parts of the form | `node tests/api/direct.test.mjs` (479-P1, P2, P4, P6, P10 twice, P11, P12) | the name's ends and checks (63 characters is the limit, `abc--x-dev` is taken); a default copied and never sent until edited; every refusal word of an extra key and value; UTF-8 bytes; the expiry rules per environment from `enabled`, never from the name; no company domain or sample value in `src/portal` |
| Each keyword of the answer is read | `node tests/contract.test.mjs` | `x-cmapi-expiration`, `propertyNames` and its branches, `x-cmapi-other-keys`, `x-cmapi-team-key`, `x-cmapi-namespace-suffix` and `x-cmapi-default-from` are read, on the three answers; the form finds the team that placement ranks for by the answer's team label (`teamFieldOf`, #258) |
| Each behaviour at 390, 820 and 1440 px in each theme | checks 479-P2, 479-P3-P5, 479-P6-P7, 479-P9-P11, 479-P12 (two), each on a fresh form six times | pass; no console error |
| The page says what the mockup says, both ways | check 6, New namespace part, against `mockups/portal/new-namespace-479.html` | 82 strings of the mockup on the page; each one it does not show is listed with its reason; nothing invented outside the listed additions (MOCKUP-CONTRACT.md) |
| Layout and axe | check 7 with two new views (`new-479-problems`, `new-479-checked`) | 6 views, 3 widths, 2 themes, no sideways scroll; 24 axe scans, no serious or critical finding |
| Mutants | `node tests/api/mutants.mjs "#479"`, then `"#336"` and the New namespace mutants of #300 and #366 by name | 29 new mutants (each of P2 to P12, the parity strings, the contract keyword, P1): 29 killed. The 27 of #336 and the 13 of #300 and #366, their texts moved to the new code: 40 killed. "#336 the prefix is not checked" now runs the direct test: the locked start leaves no form that sends another start, so the browser check cannot see it |
| A defect found on the way | check 479-P12 Expires, and the mutant "#479 maxLifetimeDays refuses a date" | main's form set the date input's `max` to today + 180 and marked a later date "✕ Expiry", so it refused a date that cmapi takes with one more approval (design P12, D15). The check now picks day 200, sees the warning, and the dry run is sent; the mutant puts the refusal back and the check fails |

Screenshots of the whole form: `cmapi-portal-ui/screenshots/479-p4-built-mocked/`.

**Not proven here:** the form against the real service and Keycloak, and on CRC, which runs the reference file until
Phase 5 configures section 3.1 there. "In N days" counts from the browser's UTC day, not the server's (plan R7):
`GET /api/v1/metadata-keys` carries no `today`.

## Protection from deletion (#366)

Measured on 2026-11-17 on this Mac, against the built portal (`dist/`), the stand-in issuer and the stand-in API. The stand-in
now answers `operator` and `operatorEnvironments` on `GET /api/v1/me` (an operator holds `namespaces:protect`; a new user,
`rnd.operator`, holds it in rnd only), `protected` and `protectedBy` on `GET .../namespaces/{ns}`, refuses a protection label
from a caller who is not an operator (403) and a value other than `"true"` (422 `invalid_value`), and plans a removal with
the approval that the service measured (`threshold sensitiveKeyChanged: +1 approver-platform`). Stage: built-mocked. It
does not prove the deployed product.

| Check | Command, in `cmapi-portal-ui/` | Result |
|---|---|---|
| The badge and its sentence, to everyone; the control to an operator only | check "19 Protection: everyone" | viewer, requester and operator see "Protected" and "cmapi refuses a delete request for this namespace (422 namespace-protected): cmapi.net/protected=true, do-not-delete=true."; only the operator has "Remove protection"; an unprotected namespace has no badge and "Protect from deletion" |
| The protect dialog | check "19 Protection: the operator's dialog" | the dry run's body is `{"labels":{"cmapi.net/protected":"true"}}` with If-Match and no key; a lost answer, then Submit again: the same key, one request made; the 202 is a status message; "Open at current step" opens the Workflow tab |
| An operator in rnd only | check "19 Protection: an operator limited to rnd" | no control on a dev namespace, the control on an rnd one; no create box in dev, the box in rnd |
| The remove dialog | check "19 Protection: removing it" | the body is `null`, never `"false"`; "1 approval in cmapi from approver-platform"; "Still protected by do-not-delete=true"; Cancel writes nothing and the focus returns to the button |
| A 412 and a 403 | check "19 Protection: a 412" | the stale ETag once, then the namespace's new one, with no 412 callout; a 403 shows "403 forbidden · nothing written" and reads `/me` again |
| The create box | check "19 New namespace" | absent for a requester; for an operator, unchecked sends no protection key, checked sends `"cmapi.net/protected": "true"` in the dry run and in the submit |
| Layout and axe | check "19 Protection at 390 and 1440 px" | the detail, the open dialog and the create box at 390 and 1440 px in each theme: no sideways scroll; axe on the page and on the dialog, no serious or critical finding. Screenshots: `docs/reviews/2026-11-17-issue-366/screenshots/` |
| The installed Chrome | `CHECK=19 PW_CHANNEL=chrome node tests/api/portal.test.mjs` | 7 checks pass in Chrome 157.0.8103.79 (`evidence/portal-19-chrome.log`) |
| The whole portal suite | `npm test` | 62 checks pass in Chromium 156, then the behaviour and parity tests: 98 states, 0 with a missing string (the run before the last three checks were added) |
| New checks fail on main | each check with `CHECK=`, on a build of main 7ba5d78 with this branch's tests and stand-in | the six checks that existed then each fail (`evidence/portal-19-before.log`) |
| Mutants | `node tests/api/mutants.mjs "<name>"` for each new one | 11 new mutants (the control or the box for everyone, an operator somewhere counted everywhere, the badge from the labels, `"false"` for a removal, a second key in the body, no key kept across a retry, no re-read on a 412 or a 403, no note of what still protects, the box sending the label unchecked) and the four whose text moved: 15 killed. The first run had one survivor, "an operator somewhere is an operator everywhere": the detail also needs `namespaces:write` in the environment, so the check now tests the create box in dev and rnd (`evidence/portal-mutants-366.log`) |

**Not proven here:** the controls against the real service and Keycloak (the service suite proves the API side with
`policy.engine: none`, `tests/service/test_protected_366.py`), and the walk on CRC.

## The portal on the API: Policies (#302)

Measured on 2026-11-17 on this Mac, against the built portal (`dist/`), the stand-in issuer and the stand-in API. The
stand-in now serves `GET /api/v1/policies/results` (the recorded answer, and a fleet built from it: CRC with 30 fail, warn
and error rows, and one cluster in each other state: off the bundle, unreachable, Kyverno not installed, no access, capped,
stale with mode enforce; the keyset cursor bound to `clusterId`, `policy` and `result`; the counts of `policies` following
`clusterId`) and `GET /api/v1/policies/rejections` (a plan refusal with Kyverno's warning, a warned plan, a CI refusal;
`since` from 1d to 90d). Stage: built-mocked. It does not prove the deployed product.

| Check | Command, in `cmapi-portal-ui/` | Result |
|---|---|---|
| Everything | `npm test` | exit 0 in Chromium 156.0.8078.4: the portal suite 68 checks (5 new), then the behaviour and parity suites: 98 states, 0 with a missing string |
| The installed Chrome | `CHECK=<name> PW_CHANNEL=chrome node tests/api/portal.test.mjs` for each Policies check | the 5 Policies checks pass in Chrome 157.0.8103.79 (`docs/reviews/2026-11-17-issue-302-policies/evidence/portal-chrome.log`) |
| The clusters, the policies and the rows, cell by cell | check "20 Policies: the clusters" | each cluster's 10 cells, `—` (never 0) for the 3 clusters whose counts are unknown, each state's tone; the lede's pinned version and modes; the head's pill; 31 policies from the API with what each checks; 25 rows then 5, by namespace, Previous back to 25; a chip sends `clusterId`, Show failures sends `policy`, each in the address |
| The refusals | check "20 Policies: the refusals" | the stage ("plan (422)", "plan, warned", "CI"), the policy or check and its rule, Kyverno's warning beside cmapi's error, "(2 times that day)", the username; no `@`, employee ID or justification in the panel |
| States | check "21 Policies states" | loading, empty, a 403 with no action, a 5xx and Try again, a stale cursor and "Back to the first page", the refusals' 403 in their panel only (the results stay), and `policy.engine: none` (the callout and the refusals only) |
| Parity both ways | check "6 the Policies tab" | 31 strings of the mockup's block found over 3 states; nothing shown that is not listed (MOCKUP-CONTRACT.md); the mockup's clusters footnote is the one string listed as mockup only |
| Layout at 390, 820, 1440 px, both themes | check "7 the Policies tab" | 12 views (the tab, and a cluster and a policy chosen), no sideways scroll, no placeholder. Screenshots: `docs/reviews/2026-11-17-issue-302-policies/screenshots/` |
| axe at 390 and 1440 px, both themes | the same check | 8 scans, no serious or critical finding |
| Mutants | `node tests/api/mutants.mjs "<name>"` for each new one | 16 new mutants, 16 killed (`docs/reviews/2026-11-17-issue-302-policies/evidence/mutants.log`). The first run had two survivors: "the hidden counts are dropped" changed nothing (`Small` takes no `hidden`), replaced by "the hidden counts are not summed"; "a changed Policies heading" survived the string comparison, which finds "Policies" in other text, so check 6 now reads the `h1` by role |
| New checks fail on main | each Policies check with `CHECK=`, on a build of main abad314 with this branch's tests, stand-in and samples | all 5 fail: the tab says "This tab is not on the API yet.", so no Clusters table and no loading line appear within the 8 s wait (`evidence/portal-before.log`) |

**Not proven here:** the tab against the real service and Keycloak, and the walk on CRC (the coordinator deploys). The
service side ran against a real cluster: `docs/reviews/2026-11-17-issue-302-policies/evidence/kind/` (kind, Kyverno
v1.20.0 in audit, the reader of `deploy/manifests/environments/crc/reader/`).

## The portal on the API: Capacity (#302)

Measured on 2026-11-18 on this Mac, against the built portal (`dist/`), the stand-in issuer and the stand-in API. The
stand-in now serves `GET /api/v1/capacity`: the recorded answer, and a fleet built from it (CRC as the arbitration says it
must show, 72 of 128 cores and 144 of 320 Gi against its simulated size with the node's 7.8 cores and 19.1 Gi beside them; a
second dev cluster; and one cluster in each other state: warn, over 100 %, stale, unreachable, loading, no access to the
quotas, no size, and read-only with its nodes forbidden). Its groups follow the API's rules (a fixture, `capacityGroups`). It
answers with a strong ETag and `private, no-cache`, and 304 to an `If-None-Match` that matches. Stage: built-mocked. It does
not prove the deployed product.

| Check | Command, in `cmapi-portal-ui/` | Result |
|---|---|---|
| Everything | `npm test` | exit 0 in Chromium 156.0.8078.4: the portal suite 73 checks (4 new), then the behaviour and parity suites: 98 states, 15,938 strings, 0 with a missing string (`docs/reviews/2026-11-18-issue-302-capacity/evidence/portal-npm-test.log`) |
| The installed Chrome | `CHECK=<name> PW_CHANNEL=chrome node tests/api/portal.test.mjs` for checks 23, 24, 6, 7 and 5 | all 5 pass in Chrome 157.0.8103.79 (`evidence/portal-chrome.log`) |
| The groups and the clusters, cell by cell | check "23 Capacity" | the 10 clusters' 9 cells, "—" and no meter for each unknown commitment (no `aria-valuenow`), a full danger bar with "615%" for the cluster over 100 %, "over by 742.2 cores", each status's tone; the 3 group cards (pill, meta line with the coverage and each cluster left out, the four stats, "cpu on CRC · memory on OCP_GF15"); the footnote from the API's `targets` (rnd's 1.5 and 1.1, not the mockup's constants); one call, with the API's default `groupBy` |
| States | check "24 Capacity" | loading, empty, a 403 with no action, a 5xx and Try again; the approval relay (no `capacity:read`) has no Capacity tab and makes no call; a read again on focus goes out with `If-None-Match` from the browser's own cache, the API answers 304 and the figures stay; a changed answer is a 200 and shows "stale since 09:14" |
| Tabs by permission | check "5 a role sees the tabs" | the four roles as before, and the approval relay: Workflow and Requests only |
| Parity both ways | check "6 the Capacity tab" | 12 strings of the mockup's block found; nothing shown that is not listed in MOCKUP-CONTRACT.md. The mockup's lede, its pill and its "Snapshot" heading are the strings listed as mockup only (no snapshot exists) |
| Layout at 390, 820, 1440 px, both themes | check "7 the Capacity tab" | 12 views (the fleet, and CRC alone), no sideways scroll, no placeholder. Each screenshot is the full height of the tab: `docs/reviews/2026-11-18-issue-302-capacity/screenshots/` |
| axe at 390 and 1440 px, both themes | the same check | 8 scans, no serious or critical finding |
| Mutants | `node tests/api/mutants.mjs "302 Capacity"` | 18 new mutants, 18 killed (`docs/reviews/2026-11-18-issue-302-capacity/evidence/portal-mutants.log`) |
| New checks fail on main | each Capacity check and check 5 with `CHECK=`, on a build of main e48dbb4 with this branch's tests, stand-in and samples | all 5 fail: the tab says "This tab is not on the API yet.", so no Clusters table appears within the 8 s wait, and the approval relay still sees a Capacity tab (`evidence/portal-before.log`) |

**Not proven here:** the tab against the real service and Keycloak, and the walk on CRC (the coordinator deploys). The service
side ran against fake clusters only (`tests/service/test_capacity_302.py`), not against kind or CRC.

## Two flaky reads: check 7's settle and check 11's sort (#347, #392)

Measured on 2026-11-18 on this Mac (Intel, 16 cores, load average 8 to 18 from other work), Chromium 156.0.8078.4, against the
built portal and the stand-ins. Stage: built-mocked.

**Check 7 (#347, and #312 in Chrome).** Every CI failure read `<view> 390 light: no colour transition still runs when the page
is read`, `6 !== 0`. The six are PatternFly's tab scroll buttons, not a colour: `margin`, `transform` and `opacity` on each of
the two `.pf-v6-c-tabs__scroll-button` (measured with `document.getAnimations()` and `transitionrun` events). PatternFly
react-core 6.7.0 (`Tabs.js`) shows the buttons through two timers: `handleScrollButtons` decides 100 ms after the mount, and
`componentDidUpdate` sets `pf-m-scrollable` 100 ms later, which starts the 125 ms transitions (`tabs.css`). A transition exists
only from its style change, so `getAnimations()` cannot see one that a timer has not started yet. The check's settle loop
therefore passed with nothing running when it read the page inside that gap, and failed when the timer fired between its last
look and the assertion. Light is the theme read first after the view is reached, so light is where it showed. The check now
waits first for the tab bars' end state (`TABS_AT_REST`: `pf-m-scrollable` set when the first or last tab is out of view, as
PatternFly's `isElementInView` judges it, and no scroll button rendered when both are in view), then for the animations, then
asserts as before. The tab bar overflows only at 390 px (measured: 7 or 8 tabs, 613 to 714 px wide, in a 236 px list), so only
390 px has the timers. The app was not changed: it leaves no transition running; the read came too early.

**Check 11 (#392, and #317).** The pager's "· most used first" came from the sort just asked for, while the table still showed
the last answer's rows (TanStack Query's `keepPreviousData`), and the API's page does not say its sort. "1–25 of 70" is the same
for both sorts, so for the length of one API answer the page said "most used first" over A–Z rows, and the check, waiting on
that text, read them. The fix is in the portal: each quotas page carries the query that asked for it (`asked`), the pager and
the letter bar describe the rows shown, and the table is `aria-busy` while it shows the last answer's rows. The check holds the
sort's answer in the stand-in (`hold`) and asserts that moment: busy, "A–Z", and the A–Z rows.

| Check | How | Before (main 1537977) | After |
|---|---|---|---|
| Check 7, Expiration list at 390 px | the check alone, 4× CPU throttle (CDP `Emulation.setCPUThrottlingRate`), the read 0 to 200 ms after the view is reached | 3 of 30 runs failed, each `expiration-list 390 light ... 6 !== 0` | 0 of 50 |
| The settle at 100 phases of the tab bar's timers | the New namespace tab at 390 px, read 0 to 396 ms after the tab bar appears, 4× throttle | 2 of 100 failed (`6 !== 0`); 28 passed with nothing running while the scroll buttons were still to start | 0 of 100 failed; 0 read before the tab bar was at rest |
| Check 11 | the check alone, the stand-in answering every call 50 ms late | 30 of 30 failed with CI's diff (`accounts-api-dev`, ... for `checkout-api-rnd`, ...) | 0 of 50 |
| Check 11 | the check alone, 4× CPU throttle, no delay | 0 of 30 (the race needs an answer slower than the read) | not run |
| The new check 11 on main's portal | `CHECK="11 Quotas: the rows"` on a build of main's `src/` with this branch's tests | fails: the table is never `aria-busy` | passes |
| Mutants | `node tests/api/mutants.mjs "392:"`, `"347:"` | | 4 new, 4 killed: the pager with the asked-for sort (the "A–Z" assertion), a table never busy (the busy wait), a 6 s transition on the tab scroll buttons and a 6 s colour transition on the page (both "did not end in 5 s"). The first tab-bar mutant set a PatternFly variable that PatternFly's own rule overrides, so it changed nothing and survived; it now sets the duration itself. The existing "page size loses the first namespace" mutant follows the changed line and is still killed |

The stress harness (a copy of the suite with the throttle, the delay and the read's jitter added; never committed), the phase
probe and every run's log are in `docs/reviews/2026-11-18-issue-347-392/evidence/`.

## Cursor paging during a query change (#407)

The four held-response `407` checks start on page two with both a Previous and a Next cursor. The stand-in holds the answer to a
Requests search, an Expiration environment change, a Policies cluster change, or a page turn in the seven-day refusals
list. Each check verifies that the old rows stay visible, the table has `aria-busy="true"`, and both buttons have
`aria-disabled="true"`. Forced clicks must send no additional list request. After release, the check verifies the new
range, the cleared busy state and the available buttons. Quotas check 11 covers the same guard during a sort change.

Run these commands from `cmapi-portal-ui` with a local browser and loopback sockets available. The mutants remove the
shared guard and then disconnect each list's pager separately. Each disconnected pager runs its own browser check.

```sh
npx vite build
CHECK=407 node tests/api/portal.test.mjs
CHECK="11 Quotas: the rows" node tests/api/portal.test.mjs
node tests/api/mutants.mjs "407:"
```

## A pattern's time limit that counted the worker's start, and two checks 7 near their limit (#508, #521)

Measured on 2026-11-21 on this Mac (load average 8 to 11 from other work), Chromium 156.0.8078.4, against the built portal
and the stand-ins. Stage: built-mocked. The logs, the probe harness (never committed) and the scripts are in
`docs/reviews/2026-11-21-issue-508/evidence/`.

**479-P9 (#508): the cause was in the product.** The form tests each configured pattern in a Web Worker with a 200 ms limit
(`patterns.ts`, #336). A test that runs out of time marks its pattern slow for the session: from then on the pattern is "not
checked here", so its errors stop showing. The limit was timed from `postMessage`. A test posted to a worker that is still
starting waits in its queue (HTML, "run a worker": the worker's implicit port's message queue is enabled after the script
runs; web messaging: a port message queue "is initially disabled"), so the first test of a page also paid the worker's
start-up. A probe wrapping `Worker` measured that start at 7 to 8 ms with no throttle, 49 to 74 ms at a CPU throttle of 6
(CDP `Emulation.setCPUThrottlingRate`), and above 200 ms at 25: spawned at 11880 ms, the first test posted at 11886 ms and
ended at 12118 ms. The pattern was the label-value pattern, so "check out" never showed "A label value: …". The 2026-11-20
Chrome miss was the same class, on an extra key's syntax pattern. A slow main thread was not the trigger: tests answered
more than 200 ms after their post were not ended, because the answer and the timer both wait for the same busy thread.

The worker now says that it has started a test (`{ id, started: true }`) before it runs it, and the page arms the 200 ms limit
on that message. Until then only a start limit runs (`WORKER_START_LIMIT_MS`, 5 s). A worker that has not started by then
is treated as no worker, as when `new Worker` throws, and cmapi's dry run decides. So is a worker that fails before it
starts a test: a script that a CSP blocks or that is not found reaches the page as an `error` event, not as an exception
from `new Worker` (HTML, "run a worker"), and the page makes no new worker for each later test (#522 reviewer 2). `dispose()`
settles the test in hand at once, in either phase, and marks neither the pattern slow nor the checker broken (#522 reviewer 1). A pattern that runs on is still ended
200 ms after it starts (check "18 New namespace: a configured pattern that backtracks").

**Check 7 (#508, #521): the time is the scans.** "7 the Quotas and KPIs tabs" ran 91.3 s, past its 90 s limit. By step over
its 12 pages: axe 73.0 s for 16 scans, reaching the views 7.1 s, the settle 5.4 s, screenshots 1.9 s. One
`AxeBuilder.analyze()` of the Quotas page took 5.3 s. Measured apart, `axe.runPartial` took 3.2 s (a 3.98 MB partial result
for 1938 elements), and `axe.finishRun`, in the blank page that @axe-core/playwright 4.14.0 opens, took 4.6 s.
`setLegacyMode(true)` took 2.2 s, but the vendor's README calls it "a last resort", and fewer scans would drop assertions. So
each view is its own check now, with the same lines. "7 the Workflow, New namespace and Approvals tabs" was the same class
at 67.1 s (#521), and is split the same way. Each `ok` line now prints its time against the limit.

| Check | How | Before (main 0304e60) | After |
|---|---|---|---|
| 479-P9-P11, the 390 light view | `PROBE=1 PROBE_THROTTLE=25 PROBE_VIEW="390 light"`, 8 runs each (`ab.sh`) | 7 of 7 runs that reached the form failed, `the field's error is null, not /^A label value: /` (one more timed out in sign-in, before the form) | 7 of 7 passed, no worker ended (one timed out in sign-in) |
| The checker alone | `node tests/api/direct.test.mjs`, the two 508 tests: the real `patternWorker.ts` in a stand-in Worker that starts 400 ms late, a test that runs on, a worker that never starts | with the limit timed from the post (mutant "#508 the pattern's time limit counts the worker's start"): `checked after the start: not 'not checked here'` | 32 of 32 |
| Mutants | `node tests/api/mutants.mjs "#508"` | | 3 new, 3 killed: the limit from the post, a worker that never starts holding the form, and one waited for again |
| 7 the Quotas and KPIs tabs | `CHECK="7 the Quotas and KPIs"` | one check, 91.3 s: `did not end in 90 s` | quotas 24.9 s, quotas-typeahead 25.4 s, quotas-export 30.4 s, kpis 8.4 s (in `npm test`) |
| 7 the Workflow, New namespace and Approvals tabs | `CHECK="7 "` | one check, 67.1 s | workflow 8.5 s, new 10.8 s, approvals 7.8 s, new-company 10.8 s, new-479-problems 14.3 s, new-479-checked 15.7 s (in `npm test`) |
| The assertions of both checks | the lines with `assert`, the scan, the screenshot and the waits, before and after (`check7*-assert-*.txt`) | 14 and 18 lines | identical |
| Everything | `npm test` | | exit 0; portal 100 checks, the longest 39.7 s ("7 the Policies tab") |
| The installed Chrome | `PW_CHANNEL=chrome node tests/api/portal.test.mjs` | | exit 0; Chrome 158.0.8127.36, 100 of 100, the longest 34.5 s; 479-P9-P11 25.1 s; the Quotas and KPIs parts 27.0, 28.1, 28.1 and 8.5 s |

## The Namespaces tab (#484)

Measured on 2026-11-21 on this Mac, against the built portal (`dist/`), the stand-in issuer and the stand-in API, in
Playwright's Chromium 156.0.8078.4. The design is `docs/reviews/2026-11-20-epic-481-metadata-patch/design.md` (sections 3
to 6, T1 to T9); the visual source is `mockup-namespaces-tab.html` beside it. Stage: built-mocked. It does not prove the
deployed product.

The stand-in API (`tests/api/standin.mjs`) now holds the tab's namespaces (`namespaceRecord`, `namespacesOfMockup`: the
mockup's seven on CRC and three on KIND_CMAPI_TEST, with the keys of `metadata-keys.company-479.json`). It follows the API as
built: `GET .../namespaces` with `q`, `mnemonic` and `limit`, `total` and the facets over every filter but the mnemonic
(`router.py`, `_namespace_page`; `listquery.py`, `match_rank`); the read's `git`, `sync` and ETag, with the drift of the named
keys only and the cluster's own keys left out (`state.py`, `sync_view`; `metadata.py`, `drifted_keys`); and the PATCH in the
route's order: 400 `idempotency-key-required`, the replay, 403 `environment-forbidden`, 428, 412 with the new `etag`, the
metadata refusal per key (`derived_key`, `missing_required_key`, `invalid_value`, `invalid_key`; `metadata.py`,
`_fixed_key_error`), 422 `no-change`, the dry run's `metadataDiff` and the sensitive key's approval, and 409 `change-pending`
with the holder's `requestId` (`repo.py`, lines 172 to 173). The etag is a hash of what Git holds, as `folder_etag`. The read's
`git.edits` (#528) classifies each undeclared key of Git in `classify()`'s order, with the system keys, reserved prefixes and
adoption labels of `metadata-keys.company-479.yaml`, and the PATCH refuses a change of a fixed one (`reserved_key`) and a value
for a removable one (`invalid_key`).

| Check | Command, in `cmapi-portal-ui/` | Result |
|---|---|---|
| The pure parts | `node tests/api/direct.test.mjs` (484-T2, 484-T4, 484-T8) | the rows from `x-cmapi-edit`, locked first, then required, optional and additional; the draft as a merge patch (null removes, Git's value or an emptied new key is no change); `rebase` keeps a key only the person changed, drops one Git now holds as wanted, and asks about one both changed |
| Each keyword of the answer is read | `node tests/contract.test.mjs` | `x-cmapi-edit` moved from "ignored" to "read" |
| T1 to T9, the 409 and the 412, each at 390, 820 and 1440 px in each theme on a fresh profile | `CHECK="484-T" node tests/api/portal.test.mjs` | 11 checks, 66 views, pass, no console error; in the full `npm test` the longest 22.5 s (484-T9), then 13.2 s (484-T1) |
| Operator-only keys | `CHECK="484-O"`, a requester and an operator, each at the six views | the requester: `do-not-delete` locked with the API's reason and `cmapi.net/protected` (not in Git) not offered; the operator: both are values to type, the dry run sends `{"do-not-delete": null, "cmapi.net/protected": "true"}` and the approval says one approver-platform |
| A key that no rule admits (#492 M2) | `CHECK="484-R"`, the six views | locked with "Not allowed by this instance's rules.", no input, Remove and Undo; the dry run sends `null` and the plan's diff shows the removal; `cmapi.net/managed` is a locked row with no control |
| The read's `git.edits` (#528), on the service | `PYTHONPATH=src:tests/service python -m pytest tests/service/test_namespace_git_edits_528.py` in `cmapi/`, PostgreSQL 16 on 55432 | 2 tests: fail before the change (`KeyError: 'edits'`), pass after; a system, an adoption, a reserved, an extra and a disallowed key each with the rule of `edit_rule`, and the removable key is the one the PATCH lets a change remove and never set |
| Keyboard | `CHECK="484-K"`, at 390 and 1440 | the cluster by its first letter (a closed select's type-ahead; ArrowDown opens the native list on macOS and does not change it), Tab past the chips to the lookup, ↓ ↓ ↑ ↓ with `aria-activedescendant` and `aria-selected`, Enter opens the namespace, Escape closes the list. 4.4 s |
| A viewer and a role limited to rnd | `CHECK="484-V"` | no change box for a viewer, nor for the rnd requester on a dev namespace; the box on an rnd one |
| The mockup's words | `CHECK="484-6"` | 21 static strings of the mockup on the page; 3 listed in MOCKUP-CONTRACT.md (the required mark in words, the caret, the closed section's placeholder sentence). The other direction is the list of differences, not a test |
| Layout and axe | `CHECK="484-L"`, 11 states (empty, lookup, drift, in-sync, pending, unknown, problems, checked, conflict, held, submitted) | 3 widths, 2 themes: no sideways scroll, no leftover placeholder; the change box beside the table at 820 and 1440 and below it at 390; 44 axe scans, no serious or critical finding. In the full `npm test` the longest 17.5 s |
| Mutants | `node tests/api/mutants.mjs 484`, then `"#527"`, then the two whose text moved | 14 new mutants, one for each of T1 to T9, the 409, the 412, the operator-only keys, the removal of a key that no rule admits, the keyboard and the layout, each run with only its own check: 14 killed. "#527": killed by 484-T7. "the approval count of the plan is wrong" (now in `plan.ts`) and "N1 a dry run reuses a cached pass" (its text made unique): both killed |
| A gap found on the way | #528 | the read did not say how an undeclared key of Git may change, so the tab could not tell a system key from a key that no rule admits. The read's `git` gains `edits` (additive; `oasdiff breaking` against main: no breaking change), and `edit_rule` gains `removable` for a disallowed key, which a declared key never is, so `GET /api/v1/metadata-keys` is unchanged |
| A defect found on the way | #527 | `usePatchPlan` kept the QueryClient's 15 s `staleTime`, so a change checked before was answered from the cache with no dry run (TanStack Query v5, "Important Defaults": cached data is fresh for `staleTime`). It now has `staleTime: 0` and `gcTime: 0`, as `usePlan`. Check 484-T7 asserts the second dry run; the mutant "#527" puts the cache back and the check fails |

The full suite, `npm test` in `cmapi-portal-ui/`: exit 0 in 935.7 s; the portal suite 127 checks (27 of them #484), the
longest 35.5 s of the 90 s limit (check 7, Policies), the direct tests 35 of 35.

Screenshots at 1440 and 390, light and dark: `cmapi-portal-ui/screenshots/484-namespaces-tab/` (11 states, 44 files). They
are the pull request's evidence, captured once. A run of check 484-L writes its screenshots to the ignored
`cmapi-portal-ui/test-output/api/484-namespaces-tab/`; only `UPDATE_COMMITTED_SCREENSHOTS=1 CHECK="484-L" node tests/api/portal.test.mjs`
writes the committed folder (#530).

**Not proven here:** the tab against the real service and Keycloak, and on CRC. The stand-in runs no configured value
pattern (cmapi matches with RE2), so a value that only the pattern refuses is refused in the browser and by cmapi, not by the
stand-in.

## The Policies tab in sections, Results by policy last and paged (#537)

The owner's layout of #537: the header pill; Clusters, the failing resources and the refusals, each open and collapsible;
Results by policy last, collapsible, closed, 25 rows a page with `‹ 1 2 3 … N ›`, 25, 50 or 100 a page and "1–25 of 80".
Measured on 2026-11-21 on this Mac, Chromium 156.0.8078.4, against the built portal and the stand-ins with a fleet of 80
policies (as CRC had in OB1 run 31). Stage: built-mocked. The sources and decisions are in
`docs/reviews/2026-11-21-issue-537-policies-paged/decisions.md`, the logs in its `evidence/`.

| What | How | Result |
|---|---|---|
| The mockup | `npm test` in `tests/portal/` | 13 logic tests (3 new: the page slots, the sections and their counts, the paging and its resets) and the walk "policies" (9 steps: the order, closed at first, Enter opens, 25 rows, Enter on page 2 is rows 26–36, 50 a page goes back to page 1, a cluster goes back to page 1, Space closes Clusters); no console error |
| The mockup's checks can fail | one edit to `Main.dc.html` each, the dist rebuilt, the one test that claims it (`evidence/mock-mutants.log`) | 6 killed. "a new page size keeps the page" survived first: 36 policies have no page 2 at 50, so the logic test now reads the state |
| Order, counts, closed until opened | check 537-O, 390, 820 and 1440 px, both themes | Clusters 8, Failing 30, Refused 3, Results by policy 80, the first three open and the last closed; the pill above Clusters; no cluster filter until the list opens; a closed section keeps its count |
| Pages | check 537-P, 3 widths, both themes | page 1 is policies 1–25, page 2 is 26–50 ("26–50 of 80"), Next is page 3, page 4 is 76–80; 50 a page goes back to page 1 with pages `1 2`; 100 a page is all 80; a cluster chip and a cluster changed in the address each go back to page 1; with 250 policies `‹ [1] 2 3 4 5 … 10 ›`, `‹ 1 … 4 [5] 6 … 10 ›` and `‹ 1 … 6 7 8 9 [10] ›` |
| Keyboard | check 537-K, 3 widths, both themes | Enter opens and Space closes the toggle; Tab reaches the first chip; Enter on page 2 and Space on page 3, focus staying on the button pressed; Enter on Previous; Space on 50 and Enter on 25 |
| Layout and axe | check 537-L, 4 states (closed, page 2, 100 a page, page 10 of 10 with 250 policies), 3 widths, 2 themes | no sideways scroll, nothing outside its card but in a scroll area, no chip label split inside a word, 16 axe scans with no serious or critical finding. Screenshots at 1440 and 390: `cmapi-portal-ui/screenshots/537-policies-paged/after/`, written only with `UPDATE_COMMITTED_SCREENSHOTS=1` (820 goes to `test-output/`) |
| Content parity with the mockup | `tests/parity.test.mjs`, 5 new states (open, page 2, 50 a page, a cluster, Clusters closed) | 103 states, 16825 strings, nothing missing, nothing added, no structural difference |
| The existing Policies checks | the assertion lines of `portal.test.mjs`, indentation aside, before and after (`evidence/assert-*.txt`) | 1218 lines before, 1278 after: none removed, 60 added. The checks that read every policy open the list at 100 a page; check 6 and the deep link of check 7 open it first |
| Mutants | `node tests/api/mutants.mjs 537`, `"#538"`, and the one whose text moved | 12 new, 12 killed, each by its own check (`evidence/mutants-*.log`). Two more were tried and dropped as equivalent: the pager row and the page buttons set to `nowrap`, measured at 390 px with 250 policies, shrink to fit (278 px of buttons in a 310 px nav) and show no defect |
| A defect found on the way | #538 | at 390 px a cluster chip broke inside a word ("CR / C"): `.cp-wrap`'s `overflow-wrap: anywhere` counts its breaks in the min-content width (CSS Text 3), so the chips shrank instead of their strip scrolling. `.cp-wrap .cp-scroll { overflow-wrap: normal; }`; 537-L asserts it and the mutant "#538" removes it |
| Check 7 near its limit | `npm test` | "7 the Policies tab" took 47.1 s of 90 s, past half its limit, so each view is its own check with the same lines (as #508, #521): policies 12.6 s, policies-policy 16.0 s in `npm test` |
| Everything | `npm test` in `cmapi-portal-ui/` | exit 0 in 1116.9 s; the portal suite 136 checks, the longest 37.7 s of 90 s (537-L open-100); 537-O 3.6 s, 537-P 8.5 s, 537-K 4.8 s, 537-L 21.8, 28.0, 37.7 and 21.9 s; direct 42 of 42; parity as above |

The tab's height, the tallest element, with 80 policies on the stand-in:

| Width | Before (main ba104c6) | After, Results by policy closed | After, open at 25 a page | After, open at 100 a page |
|---|---|---|---|---|
| 1440 | 8038 px | 3467 px | 5034 px | 8084 px |
| 820 | 12718 px | 6428 px | 9750 px | 12764 px |
| 390 | 43629 px | 15406 px | 24397 px | 43761 px |

On CRC before: 1440 x 5662 px (OB1 run 31). Before screenshots: `cmapi-portal-ui/screenshots/537-policies-paged/before/`.

**Not proven here:** the tab on CRC with the real service and Keycloak; the deployment and its live screenshots are the
coordinator's next step.

## The type-ahead lists outside their cards (#535)

OB1 run 31 on CRC found the Namespaces lookup showing only its first match
(`workbench/cmapi/ob1-run31/screens/n1-req-lookup-1440-light-chrome.png`); the committed `lookup-1440-light.png` of #484
showed the same. The cause, read in the installed PatternFly 6.7.0: `card.css` l.88-92 gives `.pf-v6-c-card` `overflow: auto`,
and the list was `position: absolute` (`.cp-combo-menu`) inside the card of `Panel`, so the card clipped it. The Quotas
type-ahead, on the API and in the demo build, sat in a `Panel` too and was clipped the same way. The New namespace tab has no
type-ahead (its region and cluster are native selects), so nothing else was affected.

The fix, one component (`ComboBox` in `src/components/ui.tsx`) used by the three type-aheads: the list is a PatternFly
`Popper` with `appendTo={() => document.body}` and `width="trigger"`, mounted only while the list is open. The sources, read
2026-11-21:

- PatternFly's Select puts its menu in a `Popper` (`@patternfly/react-core` 6.7.0 `Select.tsx`: `<Popper trigger=… popper={menu}
  isVisible={isOpen} … {...popperProps} />`), and the Popper's default in the code is `appendTo = () => document.body`
  (`helpers/Popper/Popper.tsx` l.196). The documentation still says "The container to append the popper to. Defaults to
  'inline'." (https://www.patternfly.org/components/menus/select, PopperOptions), so the component passes `appendTo` itself
  rather than rely on either.
- `MenuContainer` was not used: it is a Popper plus key handling where, "when the toggle has focus and the menu is open,
  pressing the up/down arrow keys will focus a valid non-disabled menu item" (`MenuContainer.d.ts`, `onToggleKeydown`), and it
  closes on Tab. That moves DOM focus off the input.
- The ARIA APG combobox (https://www.w3.org/WAI/ARIA/apg/patterns/combobox/): "When a descendant of a listbox, grid, or tree
  popup is focused, DOM focus remains on the combobox", and "The combobox element has aria-controls set to a value that refers
  to the element that serves as the popup." Both are ID references, so they hold wherever the list is in the document; the
  type-aheads keep their own keys and `aria-activedescendant`.

| What | How | Before the fix | After |
|---|---|---|---|
| Each option is on the screen, not only in the DOM | `CHECK="484-T1 cluster"`: `document.elementFromPoint` at the centre of each option of `#nsx-list` returns it or its child, at 390, 820 and 1440 px in each theme | fails at the first view, 390 light: `abc-payments-dev` hidden | passes, 6 views |
| The same for the Quotas type-ahead | `CHECK="11 Quotas type-ahead"`, at 1440 | fails: `payments-web-rnd` and `payments-worker-rnd` hidden | passes |
| The same in the demo build | `node tests/behaviour.test.mjs` | fails: `q-opt-2` to `q-opt-5` hidden | passes; axe now scans the list too (`.include("#q-sug")`) |
| Focus stays on the input | `CHECK="484-K"`: `document.activeElement` is `#nsx-ns` after ↓ ↓ | (new assertion) | passes |
| Mutants | `node tests/api/mutants.mjs "#535"`: `appendTo="inline"` in `ComboBox` | | 2 of 2 killed, by 484-T1 and by check 11 |

Two content checks read the tab panel or `#root` only, and so lost the list's text: portal check 6 (Quotas) and
`tests/parity.test.mjs`. Each now also reads each list that a combobox of the page controls (`aria-controls`), where it is.

The full suite, `npm test` in `cmapi-portal-ui/` against the stand-ins: exit 0 in 933.0 s; the portal suite 128 checks, the
longest 36.5 s of the 90 s limit (check 7, Quotas and KPIs layout), the direct tests 42 of 42, behaviour and parity pass (98
states, 15,938 strings, none missing, none added). Not run on CRC in this change.

Screenshots: `UPDATE_COMMITTED_SCREENSHOTS=1 CHECK="484-L … lookup"` rewrote the four `lookup-*` files of
`cmapi-portal-ui/screenshots/484-namespaces-tab/`, which now show both matches and the footer.

## A mockup ahead of the page: the `data-proposed` marker (#879)

A mockup round is approved before the portal is built, so for a while the mockup shows what the page does not. A region of
`mockups/portal/Main.dc.html` that the portal does not build carries `data-proposed="<issue>"`; `tests/parity.test.mjs` and
the mockup checks of portal check 6 leave it out and hold the page to the rest. `MOCKUP-CONTRACT.md` has the rule, and
`docs/reviews/2026-12-02-issue-879/` the decision, its sources and the runs. Measured on macOS, Chromium, 2026-12-02, on the
#150 and #840 mockup round with main merged:

| Run | Command | Result |
|---|---|---|
| Before, the round alone | `npm test` | exit 1 at portal check 6, Workflow: 8 strings of the round missing |
| Before, the round alone | `node tests/parity.test.mjs` | 116 states, 20,845 strings, 116 states with a missing string, 116 that differ, 1 added |
| The new test on the head's comparison | `node tests/parity-proposed.test.mjs` | exit 1: the 8 strings of the fixture's proposed region reported missing |
| After, with main at `c295a31c` | `npm test` | exit 0 in 19 min 27 s: 222 checks; parity 116 states, 19,318 strings, none missing, none that differ, none added |
| After, the same head | `npm test` in `tests/portal/` | exit 0 in 25.1 s |
| Mutant: "Why it needs approval" (Approvals) and the "Events" title (Workflow) dropped from the demo | `node tests/parity.test.mjs` | exit 1: both missing, in 69 states |

## The actions of #150 and the event labels of #840

The approved round, built in the portal on the API and in the demo build (`docs/reviews/2026-12-02-portal/`). Stage
built-mocked: the built portal against the stand-in issuer and the stand-in API, which answers `:cancel`, `:retry`, `:revert`,
`prune:confirm` and the namespace `DELETE` (with its dry run) by the service's rules and words (`tests/api/standin.mjs`). Not run
against the real service or on CRC. Measured on macOS, Chromium 156, 2026-12-02.

| What | How | Result |
|---|---|---|
| The offers, the reasons and the service's words, with no browser | `node tests/api/actions.test.mjs` | 7 checks; before this change, `ERR_MODULE_NOT_FOUND` |
| Requests kebab, Cancel's confirmation and 200; Workflow actions, Retry's 409 and 200; Revert; Confirm prune with the typed name; Delete namespace refused three ways, then its dry run and one DELETE kept across a lost answer | portal checks 150-R, 150-W, 150-V, 150-P, 150-D | all ok |
| Event labels and the Event names table; the rebuilt card and the approver=me sentence | portal checks 840-E, 840-B | all ok |
| The menu, the dialogs and the cards at 390, 820 and 1440 px in both themes, with axe | portal check 150-7 (one check for each width, about 40 s each) | no sideways scroll, no serious or critical finding |
| The whole portal suite and the demo, after main was merged (`e5c76869`) | `npm test` in `cmapi-portal-ui/` | exit 0 in 1,437 s; portal 168 checks; parity as below (`docs/reviews/2026-12-02-portal/evidence/after-npm-test.txt`) |
| The mockup's own suite | `npm test` in `tests/portal/` | exit 0 in 33 s |
| Before: the new checks on main (b9d8f8c2) with the label table copied in | `CHECK=150-R`, `150-W`, `150-D`, `840-E`, `840-B` | each fails: no kebab, no actions card, no Delete card, the events by their names, no rebuilt card (`evidence/before-portal.txt`) |
| The demo against the mockup, the walk extended through the person switch, Cancel asked, confirmed and refused, Retry and Revert as the operator, Confirm prune before and after the name, and Delete namespace | `node tests/parity.test.mjs` | 136 states, 25,168 strings, none missing, none that differ, none added |

Mutants: one for each guard, 15 in all (the offers' permission, cancel marks, requester-or-operator, states, never merged, the
cluster's delivery; the typed name, Keep, the kebab's filter; the protected namespace, the delete's key, dry run and If-Match; the
label and the step's label): 15 killed (`evidence/mutants.txt`). They ran with a local copy of the driver that skips its check of
every mutant's text, because nine older mutants make `npm run test:mutants` stop before it builds, on main too (#917).

Found by these runs and fixed before the pull request: the Requests row's menu, gone once its request offered nothing, unmounted
the dialog that showed the answer of the Cancel that emptied it.

## A focus put off to the next frame took the typing (#668)

Measured on 2026-12-02 on this Mac (load average 9 to 31 from other work), Chromium 156.0.8078.4, against the built portal and
the stand-ins. Stage: built-mocked. The logs, the timings and the stress harness (never committed) are in
`docs/reviews/2026-12-02-issue-668/evidence/`.

**What CI showed.** Check 479-P9-P11 waited 8 s for "1 of 50 · 36 of 65536 bytes" after filling annotation 1's key and value,
and the text never came: main `160bd83` at 390 light (run 45548443361, 2026-11-25), PR #863 at 390 dark (run 46895525341,
attempt 1, 2026-12-02). #552 had made the read wait; the text never became right, so the wait was not the fault.

**The cause was in the product.** "+ Add" focused the new row's key one frame later: `requestAnimationFrame(() =>
document.getElementById(…)?.focus())` in `addRow` of both tabs. Playwright's `fill` is two steps: it focuses the field, then
sends the text to whatever has the focus (`keyboard.insertText`; playwright-core 1.64.1, `_fill` in `lib/coreBundle.js`). A
frame that comes between those two steps of the value's fill moves the focus back to the key, and the URL goes into the key:
the key reads `runbook.company.net/urlhttps://wiki.company.net/abc/runbook`, the value stays empty, and the summary says 0
bytes for good. A person who types just after the click on a busy page meets the same. In 34 timed runs at 390 px and 4x CPU
throttle, the frame came 41 to 73 ms after the click, and the value's focus-to-text window opened at 157 to 347 ms and lasted
7 to 19 ms. A DevTools CPU throttle slows the page's main thread, so the frame and the fills slow together (at 20x the frame
came at 223 to 289 ms and the window at 1110 ms or later); it never landed the frame in the window, and 0 of 90 throttled runs
failed at the byte summary. That CI's frame was late enough is inferred, not measured: a CI log has no timeline.

**The fix.** `focusAfter(update, id)` in `src/components/ui.tsx` applies the state change with `flushSync` and focuses the
element at once, inside the click's handler, as react.dev shows for acting on a node that an update has just added: "This will
instruct React to update the DOM synchronously right after the code wrapped in flushSync executes"
(https://react.dev/learn/manipulating-the-dom-with-refs, read 2026-12-02). The five deferred focuses go through it: "+ Add" and
the problem links in both tabs, and "Add missing metadata". The `requestAnimationFrame` left in `onCheck` waits for the section
to open and moves no focus. The test's read was already web-first (Playwright: "using non-retrying assertions can lead to a
flaky test", https://playwright.dev/docs/test-assertions, read 2026-12-02); the page itself was wrong.

**The new check "668"** holds the page's frames back, clicks "+ Add annotation" and asserts that the key has the focus when the
click returns. It then fills the value in the two steps of `fill`, runs the held frames between them, and asserts the focus,
both fields and the summary. It runs on the New namespace and Namespaces tabs at 390 px.

| Check | How | Before (main 5c5b7831) | After |
|---|---|---|---|
| 479-P9-P11, the check alone | 390 px light and dark, 4x CPU throttle (CDP `Emulation.setCPUThrottlingRate`); 50 runs, then 40 with a state dump | 0 of 90 failed at the byte summary; 1 of 90 failed at a later step, filed as #883 | 0 of 50 failed |
| The new check 668 | `CHECK=668`, main's build with this branch's test | 5 of 5 fail: `the new row's key has the focus when the click returns`; with that assertion taken out, `each text is in its own field` fails with CI's state | 20 of 20 pass |
| A focus at a fixed delay | the old build, the focus by `setTimeout` at 40 to 300 ms, 3 runs each | 18 of 18 pass: a fixed delay misses the 7 to 19 ms window, so only holding the frames proves the race | not run |
| Mutants | the three `668:` entries, run one by one (`run-668-mutants.mjs.txt`; the harness stops before any mutant on main, #882) | | 3 of 3 killed by 668 |

The full suites, one at a time: `npm test` in `cmapi-portal-ui/` exit 0 in 1075 s (the portal suite 157 checks, 479-P9-P11
19.3 s of its 90 s limit, 668 2.0 s; direct 46 of 46; parity 103 states, 16,825 strings, none missing), and `npm test` in
`tests/portal/` exit 0 in 23 s. Not run on CRC in this change.

## The Service accounts card (#23, #24)

Measured on 2026-12-03 on this Mac, against the built portal (`dist/`), the stand-in issuer and the stand-in API, and the demo
build against the mockup. The stand-in answers `GET .../serviceaccounts` with each kind of ServiceAccount (`serviceAccountsOf`:
the platform's three, one made by hand, two of cmapi's with their grants), and the writes as `plugins/serviceaccounts/router.py`
and `core/access_plan.py` plan them: the dry run, the Idempotency-Key and its replay, `If-Match` on a removal (428, 412), the
refusals of each write (reserved, existing, Metadata refused, not on the allowlist with the list named, an unsafe Role, a grant
that exists), the lock (409 change-pending), and the token of `plugins/sa_tokens/router.py` (no key, no dry run,
`Cache-Control: no-store`, its 422s and 503). Stage: built-mocked. It does not prove the deployed product.

| Check | Command, in `cmapi-portal-ui/` | Result |
|---|---|---|
| The list, cell by cell | check "23-L" | one `GET .../serviceaccounts` and no read per ServiceAccount (D1); the six rows in the mockup's words and tones; `other` reads "by hand" (#920); a ✕ only on cmapi's grants; the menu's four items in the mockup's order, in the document's body |
| The list's states | check "23-S" | "Loading the service accounts…", the empty sentence, a 403 with its detail and no action, a 503 `cluster-unreachable` as an error with Try again (never an empty list), and a 401 renewed once |
| What is offered | check "23-P" | a viewer: read only, the 403's code, no control; a requester limited to rnd: no card and no call on a dev namespace; a held namespace: no change, Issue token still offered; sa-tokens off in dev: no Issue token, and the foot says why |
| Create | checks "23-C" and "23-R" | the portal's own checks send nothing; the dry run has no key and no If-Match; Submit `aria-disabled` until a check passes and again after a change; one write for a double click, with the checked body; the four refusals of the dry run with the API's problem; 409 change-pending and a lost answer at submit, one Idempotency-Key throughout |
| Grants and SCC grants | checks "23-G" and "23-U" | off the allowlist, the allowlist named (D2); admin with its risk and 2 approvals; an unsafe Role; a grant that exists; anyuid with 2 approvals; the bodies `{kind, name}` and `{scc}` |
| Removals and the delete | checks "23-D" and "23-E" | each plans at once with `If-Match`; the delete in the danger style with no typed name; each confirm with `If-Match` and a key; a 412 reads the list again and plans on the new etag, the stale etag sent once, the same key |
| The token | checks "24-T", "24-C" and "24-R" | four presets, 1 hour by default (D3); no key and no dry run; the token once, read-only, the focus on the answer; Copy writes it, or says the browser refused (`NotAllowedError`, or no Clipboard API); it is in no storage, address or console line, and gone from the page after Done or another panel; the 422s in the API's words, a 503 with Try again |
| The keyboard | check "23-K" | Enter opens the menu with the first item focused, arrows move, Escape closes it and gives the focus back, Enter on an item opens its panel with the focus in it |
| The parity of the demo | `node tests/parity.test.mjs`, in Chromium 156 and with `PW_CHANNEL=chrome` in Chrome 158 | 147 states (31 of them the card's walk), 30,057 strings compared: none missing, none that differ, none added; layout at 1440, 820 and 390 px and axe on every tab. Logs: `docs/reviews/2026-12-03-portal-sa/evidence/` |
| The new checks fail without the card | each check alone with `CHECK=`, on a build of the base commit e0458e95 with this branch's tests and stand-in | all 15 fail (exit 1: the card is not there) |
| Layout and axe | check "23-V", seven views (the list, the open menu, a passing create, a refused grant, the delete, an issued token, a viewer) | 390, 820 and 1440 px in each theme: no sideways scroll of the page or of the table's own box, no leftover placeholder, no serious or critical axe finding (4 scans a view). The box check failed first at 820 px (114 px: a focused kebab scrolled the names out of view); the rows now stack below `lg`. Screenshots: `docs/reviews/2026-12-03-portal-sa/screenshots/` |
| Mutants | `node tests/api/mutants.mjs "SA-"` through a local copy whose staleness check covers the selected mutants only (#882: 14 mutants of other tabs are stale on main) | run 1: 29 mutants, 27 killed, 2 survived. "Submit stays on after a change" was equivalent (two guards turn Submit off) and is replaced by a mutant of the other guard: killed. "a refused token hides the API's words" survived a check that read the whole panel; 24-R now reads the alert: killed. A new mutant, "Check runs before the governed keys load", for the guard its reading found: killed. 30 mutants in all, each killed |
| The parity test sees the card | two mutants of `src/components/serviceAccounts.tsx`, then `node tests/parity.test.mjs` | a changed sentence of the token panel: exit 1, "Copy it now: it is shown once" missing in 1 state; the SCC grants column showing the role grants: exit 1. The source restored after each |
| The installed Chrome | `PW_CHANNEL=chrome CHECK=23-,24- node tests/api/portal.test.mjs` | 21 checks pass in Chrome 158.0.8127.89. Chrome allows the copy where bundled Chromium refuses it; check 23-6 waits for either answer |
| CI | the pull request's runs | portal-ui (`npm test`), portal-mockup and service (the portal map's test) pass; front-door and charts fail as they fail on the base pull request #901 (#927, #926) |

**Not proven here:** the card against the real service and Keycloak, and on CRC: the stand-in answers as the routes do, not as
the service does. The service side is `tests/service/test_serviceaccounts_23.py` and `test_sa_tokens_24.py` (PR #901, main).

## Swagger UI with each operation open, one tag at a time (#927)

Measured on 2026-12-03, in CI and on this Mac. Stage: built-mocked (`cmapi-portal-ui/tests/front-door.test.mjs`: nginx with the
front door's configuration, the stand-in issuer and API, and cmapi's own docs routes). The logs, the probes and the harness
(never committed) are in `docs/reviews/2026-12-03-issue-927/evidence/`.

**What CI showed.** The checks "Swagger UI at 390 px" and "at 1440 px, every operation open" opened all the operations of
`/docs` at once and waited for every Extensions table, under one 300 s limit. On main `b8228655` (95 operations) they took
247.6 s and 244.9 s (run 47113228951, from the log's timestamps). On PR #901 `e0458e95` (108 operations) both timed out at
300 s (run 47124249974). Every other front-door check passed in both runs.

**Where the time goes.** A probe of the same steps against the docs stand-in, at 390 px on main `53725c25` (99 operations;
`probe-phases-main-390.txt`), timed each phase. Opening a tag took 78 to 90 ms, reading the page 7 to 140 ms and closing the tag
69 to 228 ms. The wait from the operations' toggles to their Extensions tables took 30.8 s for the 9 operations of `admin`,
63.2 s for the 16 of `capacity`, and 2.5 s for the single operation of `sa-tokens`. With the same operations opened again, their
answers already in Swagger UI's state, the tables were there in 2 ms. So the time is Swagger UI resolving each operation it
opens, not rendering it. Swagger UI 5.34.1 resolves an opened operation with swagger-client's `resolveSubtree`, whose OpenAPI
3.1 strategy normalizes the whole document first (`openApi31ApiDOMResolveStrategy` in `src/core/plugins/swagger-client/index.js`;
swagger-client 3.38.4 `src/subtree-resolver/index.js` and `src/resolver/strategies/openapi-3-1-apidom/`, read 2026-12-03). The
operations opened together are resolved one after another in one batch, each resolved operation added to the document that the
next one normalizes (`debResolveSubtrees` in `src/core/plugins/spec/actions.js`: `specWithCurrentSubtrees = assocPath(path, spec,
specWithCurrentSubtrees)`), so each costs more than the last: 2.5 s for one operation, 3.4 s each for 9, 4.0 s each for 16 on
this Mac (load 14 to 27). In CI, 95 operations in one batch took 2.6 s each (main `b8228655`, 247.6 s), and the 99 of main
`53725c25`, one tag at a time, 1.5 to 1.7 s each (150.0 s and 171.6 s in two runs of PR #939). The time grows with the operations
opened and with the document, so one fixed limit over all of them is passed as the contract grows.

**A second wall at 150.** Swagger UI renders the operations through a virtualizer once its list of tags and the operations of
open tags reaches 150 rows (`VIRTUALIZE_OPERATIONS_THRESHOLD`, `src/core/utils/virtualization.ts`), and then mounts only the
rows near the window. The design notes: "virtualize only above an item-count threshold. No config key." PR #901's list is 20
tags and 108 operations, 128 rows. A copy of its contract with each path doubled (216 operations, 40 tags) listed 8 operations
and 1 tag heading at 390 px (`probe-virtualization.txt`), so a check that opens what it finds would see 8 of 216.

**The check now.** Every tag is closed first. Then, one tag at a time, its heading is clicked and each of its operations is
opened with its own toggle. The check waits for that tag's Extensions tables, then runs the same assertions on the whole page:
its width; anything past its right edge that no scrolling box ending inside the window reaches; and each Extensions cell
visible and whole. The tag is closed before the next. The x- rows of all the steps must equal the contract's. Swagger UI's
`Collapse` renders nothing for a closed tag (`src/core/components/layout-utils.jsx`), so a step mounts the tags and one tag's
operations. An open operation is a block in the page's flow, so its width does not depend on which others are open. Each step
asserts that the page is still taller than the window, so a window scrollbar, if any, takes the same width as with every
operation open; Playwright's headless Chromium has none (`--hide-scrollbars`, playwright-core 1.64.1). Each step has its own
limit, 30 s plus 15 s for each of its operations (`tagStepMs`), 3.4 times the slowest step measured (below); the check's limit is
one minute plus the steps' limits. The time of a step follows its tag's operations; the check's time still grows with the
contract, but no single limit does.

| Check | Contract | Before: every operation open at once, one 300 s limit | After: one tag at a time |
|---|---|---|---|
| CI, front-door job | main | `b8228655`, 95 operations: 247.6 s and 244.9 s (run 47113228951) | `53725c25`, 99 operations, on PR #939: 150.0 s and 147.7 s, the slowest step `capacity` (16 operations) 25.1 s and 24.8 s of 270 s (run 47216297780, `ea2d0f9f`); 171.6 s and 170.4 s, `capacity` 28.7 s and 28.6 s (run 47236701513, `ceb75f58`) |
| CI, front-door job | PR #901 `e0458e95`, 108 operations | both widths timed out at 300 s (run 47124249974) | not run in CI: #901 runs it once it takes main |
| This Mac | main `53725c25`, 99 operations | both widths timed out at 300 s (`before-main.txt`) | 369.7 s and 371.0 s of 2085 s; `capacity` 60.8 s and 61.3 s of 270 s; every check ok (`after-steps-main.txt`) |
| This Mac | #901 `e0458e95`, 108 operations | both widths timed out at 300 s (`before-901.txt`) | 432.9 s and 475.8 s of 2280 s; `capacity` 70.4 s and 78.4 s of 270 s; every check ok (`after-steps-901.txt`) |
| This Mac, 390 px | 152 rows: #901 plus 23 copies of one operation under a new tag (131 operations, 21 tags) | Swagger UI listed 8 operations at load (`probe-virtualization-152.txt`); "Swagger UI renders the operations" failed on its count of more than 10 (#940) | the width check passed: 571.6 s of 2655 s, 21 tags, 650 x- rows, the slowest step `copies` (23 operations) 105.8 s of 375 s (`after-152-390.txt`). With #940's fix, every check ok: 586.8 s of 2655 s, the slowest step `copies` 116.8 s of 375 s (`final-152-390.txt`) |

The first limit I chose, 60 s a step, failed on `capacity` (16 operations) at 60 s (`first-limit-60s-after-steps-main.txt`);
the probe above then showed where the time goes, and the limit became 30 s plus 15 s an operation.

**Mutants** (`mutants.py` in the harness; CSS mutants rewrite `/docs/swagger.css` in `cmapi/src/cmapi/main.py`, test mutants a
copy of the test). Each ran the whole front-door test on main `53725c25` with the test of commit `ea2d0f9f`, except `no-close`,
on the 152-row copy with `dc2fc7d1`. #940's commit moved the closing of the tags into `closeEveryTag` without changing it, and the
final run on `dc2fc7d1` passed every check: 350.6 s and 348.2 s of 2085 s, `capacity` 59.4 s and 59.7 s of 270 s
(`final-main.txt`).

| Mutant | Result |
|---|---|
| `no-wrap`: #556's rule taken out | killed at 390 px: `tag admin: the page is 524 px wide in a 390 px window`; 1440 px ok |
| `no-responses-scroll`: #558's rule taken out | killed at 390 px: `tag admin: the page is 405 px wide in a 390 px window`; 1440 px ok |
| `clip-box`: the wide table in a box that clips | killed at 390 px: `tag admin: these pass the page's right edge, and no box that ends inside the window scrolls to them: ["table. ...` ; 1440 px ok |
| `cut-value`: each value on one line, clipped in its cell | killed at both widths: `tag admin: an Extensions cell is hidden, cut off, or runs past the page` |
| `hidden-value`: each value hidden | killed at both widths, by the same assertion |
| `cut-last-tag`: values clipped in the last tag, `tiers`, only | killed at both widths: `tag tiers: an Extensions cell is hidden, cut off, or runs past the page` |
| `cut-wide-only`: values clipped only in a window 1000 px wide or more | 390 px ok; killed at 1440 px: `tag admin: an Extensions cell is hidden, ...` |
| `skip-last-tag` (test): the last tag never visited | killed at both widths: `the Extensions tables show each x- field of the contract, whole; not shown: ["x-cmapi-plugin \"tiers\"", ...` |
| `no-close` (test, #940): the tags read without closing them | killed: "Swagger UI renders the operations" and both width checks, `Swagger UI lists each tag of the contract` (`mutant-no-close-152.txt`); without the mutant, every check passed: 586.8 s of 2655 s, the slowest step `copies` 116.8 s of 375 s (`final-152-390.txt`) |

## The Quotas and Capacity cards of the round of #936 (#15, #22, #26, #27, #29, #481)

Measured on 2026-12-05 on this Mac (Chromium 156.0.8078.4), against the built portal (`dist/`), the stand-in issuer and the
stand-in API, and the demo build against the mockup. The stand-in's routes of the round (`cmapi-portal-ui/tests/api/standin-quotas.mjs`)
answer as the service's do: each route's permission and where it is checked (404 `cluster-not-found` where the route scopes the
cluster, 403 where it requires the permission), the dry run, the Idempotency-Key and its replay, `If-Match` (428, 412), the lock
(409 `change-pending`), the refusals in the service's words (`limits-with-named-tier`, `limit-exceeds-quota`, `recommendation-not-open`,
`plugin-disabled`, `operations-engine-unavailable`), and the answers in the shape of the recorded samples. Its drift is of what cmapi
owns only (the owner's decision 28, #973). Stage: built-mocked. It does not prove the deployed product.

| Check | Command, in `cmapi-portal-ui/` | Result |
|---|---|---|
| Drift, cell by cell, its three states and a 503 | `node tests/api/portal-quotas.test.mjs`, check "Q-D" | one read; the differences and drifted keys in the mockup's columns; drift warn, in sync ok, pending info with the holder; 503 `cluster-unreachable` an error with Try again, never "in sync" |
| Each card by its read's permission | check "Q-P" | a requester limited to rnd has none of the five detail cards on a dev namespace, and makes none of their calls |
| Usage and analysis, the recommendation | checks "Q-A", "Q-A2" | the 14-day figures in cores and Gi, requested and quota from the watch; the headline pill and tone; the recommendation's seven rows; Apply and Dismiss off for a viewer with the API's answer in words (`aria-describedby`), Apply off while a request holds the namespace, a dismissed one's "Not open any more" |
| Apply | checks "Q-AP", "Q-AR" | the focus in the confirmation; the dry run with `If-Match` quoted and no key; Apply recommendation `aria-disabled` until a check passes; a justification keeps the check; one POST for a double click, with its key and the checked etag; the 202 in a live region that takes the focus; Open at current step; a 412 reads the namespace again and plans on its new etag (the stale etag sent once); 409 `recommendation-not-open` in its words |
| Dismiss | check "Q-X" | no dry run; the date's bounds; the status says what is left and the confirm sends nothing until the fields pass; one POST with the reason and the date and no key; the 200; the focus back to Dismiss on Keep it open |
| Container limits | checks "Q-L", "Q-LW" | the tier's, Git's and the cluster's values cell by cell; the page's own checks send nothing; a named tier's dry run refused with `limits-with-named-tier`; on the custom tier the plan beyond the tier with its approval, one PATCH with key and `If-Match`; PUT of an empty form sends `{}`; 409 `change-pending` at the send; off for a viewer |
| Labels and annotations, Roles | checks "Q-M", "Q-R" | every key with kind, owner, Git and live, a changed key marked drift, no field or button; each Role's rules and each binding's role, subjects, maker and findings |
| The tier catalog, Re-render | checks "Q-T", "Q-TR" | the named tiers (not custom); the tier in each environment; its namespaces and states; the chips' counts kept while the API filters by `state`; Re-render off for a requester with the 403's code; for an operator one POST /api/v1/operations with its key, a 503 of the engine "Not sent" and the same key sent again |
| The Capacity tab | checks "C-H", "C-S", "C-R", "C-A" | the last 7 days with a missing day as "—"; the forecast's insufficient history with no figure and a rising trend with "past warn"; Check a size's one POST and answer, cleared by a new choice, and `unknown` with the API's reason; the reports hidden from a requester with no call, and an operator's backtest cell by cell; the verdict chips' counts from the kind's own answer, one read for each kind chosen (#971, #994), the rows of one kind, Open in Quotas, and Run sweep now queued then already queued |
| The mockup's words, both ways | check "Q-6" | 105 strings of the mockup's regions found on the page across an operator's and a requester's views; each of the 324 strings shown is the mockup's or one of the exact patterns the check lists (the mockup's logic built from the API's values, or `MOCKUP-CONTRACT.md`'s differences) |
| Layout and axe | checks "Q-V", one for each width (390, 820, 1440 px) and theme | seven views (the detail, Apply checked, Dismiss asked, limits refused, Re-render asked, the Capacity tab, Run sweep asked), light and dark: no sideways scroll of the page or of a table's box, no placeholder, no serious or critical axe finding (42 scans). Screenshots: `docs/reviews/2026-12-05-portal-quotas/screenshots/` |
| The demo against the mockup | `node tests/parity.test.mjs` (in `npm test`), its walk extended through the round: Apply asked, checked, sent and refused; Dismiss asked, filled and sent; limits asked, empty, refused, the custom plan and sent; Set every limit; the tier chips and Re-render as the operator; the Capacity tab's check, report kind, verdict and sweep | 195 states (29 of them the round's), 56,174 strings: none missing, none that differ, none added; layout and axe on every tab |
| Everything | `npm test` | exit 0 in 31 min before the last merge of main: the portal suite 217 checks, this round's 21 (now 24: Q-V split by theme), parity as above (`docs/reviews/2026-12-05-portal-quotas/evidence/npm-test.txt`); after merging main d1b0f294 the round's 24 checks pass again |
| The new checks fail without the round | each of the 18 behaviour checks alone (`CHECK=`) on a build of main 15c50ddb with this branch's tests, stand-in and mockup | all 18 fail: no card (`evidence/before-main-15c50ddb.txt`) |
| Mutants | `node tests/api/mutants.mjs "QR "` through a local copy whose staleness check covers the selected mutants only (#882) | run 1: 30 mutants, 26 killed, 4 survived: the Live column (the stand-in's live equalled Git), a drifted key (none in the fixture), past warn of CPU (none in the fixture), and a choice asked before (the page kept the old answer, which the mockup clears): each check strengthened, and the page fixed for the last; run 2 of the four: 4 killed (`evidence/mutants-run1.txt`, `mutants-run2-survivors.txt`) |
| The installed Chrome | `PW_CHANNEL=chrome node tests/api/portal-quotas.test.mjs` | 24 checks pass in Chrome 158.0.8127.108 (`evidence/chrome-checks.txt`); Q-V was split by theme there, as one check of 14 views passed the 90 s limit |
| The mockup's own suite | `npm test` in `tests/portal/` | exit 0, with `recommendation.test.mjs` now proving that Apply reaches the plan |
| The review of PR #990 (Fable, reviewer 1) and #992 | checks "R1-S", "R1-F", "R1-T", "R1-W", "R1-N", "R1-E", "R1-R", "R1-K"; `tests/portal/roles-owned-only.test.mjs` | the round's suite 32 checks pass (2026-12-05). Each review check failed before its fix (the reviewer's logs, `workbench/cmapi/review-990/`); R1-K (#992) is killed by its two mutants. F1: a 412 at the send now shows the plan made on the new etag in place of the refusal, sends nothing until the person confirms it, and keeps the key; F2: the mockup's Roles card has no "made by hand: not in Git" finding (decision 28); F3, F4: a cluster or tier chip drops its confirmation and keeps the focus; F5: a missing permission reads "403 forbidden", as the API answers first; #992: the Re-render key is kept with the start until a final answer, so a start sent again after a lost answer, from a confirmation opened again, starts one operation |
| Apply and Change some limits after a lost answer | check "R1-L" | their key stays in the panel, and a confirmation opened again cannot make a second request: Apply's new dry run is refused 409 `recommendation-not-open`, and the limits' send (a new key, the same If-Match) is refused 409 `change-pending` by the request the first one opened; one request each. No change to the code was needed |

**Found by these runs and fixed before the pull request:** the confirm of a dismissal with a field left was `aria-disabled` and
took no press (PatternFly's `isAriaDisabled`), so the mockup's "Not sent. Fix these:" could not be reached: the status line says
what is left instead (`MOCKUP-CONTRACT.md`); axe found the mockup's "Open <ns> in Quotas" name not starting with its visible
label (WCAG 2.5.3, `label-content-name-mismatch`), now "Open in Quotas: <ns>" in the mockup and the page; a change of the
address's `ns` while the Quotas tab is open keeps the old page (#972, Low, Backlog: it predates this change).
**API defects filed:** #970 (the CORS policy omits PUT, so a second origin cannot send Set every limit), #971 (the analysis list's
counts were over the kind filter; fixed by #994, and the page's second read is gone).

## What testing found

| Found by | Problem | Fix |
|---|---|---|
| Identical DOM with different pixels | The artboard sat at y = 32.1875 because the bar's height was fractional, moving up to 1.4% of pixels | A whole-pixel bar height |
| Step-by-step comparison | React mirrors a textarea's value into its text child | The runtime does too |
| Reading the source in full | An invented Workflow intro, a "Share" column and placement headings | Replaced with the file's content |
| Reverse content check, added after that | A check for missing strings cannot see invented ones | The test now fails on both |
| Layout run at 820 px | PatternFly's overflow mode folded a tab into a menu | Scrolling tabs |
| Axe | A long token made a KPI card a scrollable region no keyboard could reach | Text wraps inside cards |
| Installed Chrome | `/favicon.ico` 404 reported as a console error; a dev server hid it | An inline icon |
| Repeated runs under CPU throttle and API delay | Check 7 read the page in the gap before PatternFly's tab scroll buttons started their transitions (#347); the Quotas pager said the new sort over the old rows (#392) | The check waits for the tab bar at rest; the pager says the shown rows' sort and the table is `aria-busy` |
| A probe of the pattern worker under a CPU throttle | The first pattern test of a page also timed the worker's start-up, so a cold start past 200 ms marked a plain pattern slow and its errors stopped showing (#508) | The limit starts when the worker starts the test; a separate start limit |
| A timeline of focus, input and frame events, then the page's frames held back | "+ Add" focused the new key one frame later, so a late frame moved the focus under the next fill and the value went into the key (#668) | The state change is flushed and the focus moved inside the click (`focusAfter`); a check that holds the frames |
| CI's 300 s limit on PR #901, then a probe of each phase of a tag step and a contract past 150 rows | Opening every operation of Swagger UI at once waited on it resolving each against the whole document, under one limit the contract outgrew (#927); past 150 rows Swagger UI lists only the rows in view, which also failed "Swagger UI renders the operations" (#940) | One tag at a time, each step under a limit from its operations; the tags read with every tag closed |
| CI's log of check 23-V, then the tooltip's timeline in that check | The check's scroll slid a shortened label under the pointer, then away. axe could read the label's tooltip while it faded and report poor contrast (#1059) | Each contrast scan goes through `tests/axe-at-rest.mjs`: PatternFly's tooltip transitions are off for the whole scan, and the pointer and focus stay as the check left them. Check 1059 holds a fade at 10% that plain axe reports, then proves the hovered tooltip at rest passes and a poor-contrast tooltip under keyboard focus is still reported |
| OB1 run 31 on CRC | A Card clips its overflow (`overflow: auto`), so the type-ahead lists inside cards showed only their first match (#535) | The lists are a Popper in document.body; a check of `elementFromPoint` on every option |
| Screenshots of the Service accounts card at 820 px (#23) | The table scrolled inside its own box, and a focused kebab hid the names; the page-level check could not see it | Rows stack below `lg`; check 23-V measures the table's box |
| Reading a surviving mutant (#23) | Check on a create could run before the instance's metadata rules loaded, and send a body without the governed keys | Check waits for them; check 23-C holds the read |
| Independent review | 17 defects the suites had passed, including forms submitting what the mockup refuses and a footnote about a tick that did not exist | See `docs/reviews/2026-11-05-portal-ui.md` |

Mockup behaviour worth a decision, left unchanged in `Main.dc.html`: the Team DL field has a value and no handler, so typing
in it does nothing. The React app makes it editable.

"Use this size" on a custom recommendation was fixed in `Main.dc.html` on 2026-11-05 (`tests/portal/recommendation.test.mjs`).
