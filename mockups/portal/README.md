# cmapi Portal mockup

Source of the portal mockup. It is a Claude Design canvas artboard (`Main.dc.html` plus
`canvas.json`). It renders in the Design canvas and, through a small runtime, as a plain HTML page.

Live version: https://claude.ai/artifact/HW3mp5RRmuapPhj8beBH1M

## Open it outside claude.ai

- **Double-click or publish:** `dist/portal.html` is one self-contained file.
- **While editing:** serve this folder (`python3 -m http.server`) and open `index.html`, which fetches
  `Main.dc.html`. A browser will not fetch from `file://`, so `index.html` needs a server.
- **Rebuild after any edit:** `node scripts/build-portal.mjs`. Add `--check` to fail if the file is out of date.

The bar above the artboard switches instance. The hash holds the instance and tab (`#staging/quotas`) and follows
the portal's own controls. The page works offline; without Google Fonts it falls back to system fonts, so its text
then wraps differently.

## How the runtime works

`runtime/dc-lite.js` is a small renderer with no dependencies. `Main.dc.html` stays the single source: the runtime
parses it, runs its `Component` class, and renders from `renderVals()`. Every `setState` re-renders, and the result
is patched into the page by position, so focus, caret and scroll survive.

It copies these details of the canvas runtime, because they decide the layout: `<sc-for>` and `<sc-if>` add no
element, a text hole renders in `<span class="sc-interp">`, and a bare newline between elements is dropped.

## What the runtime does not support

Only what `Main.dc.html` uses. It has none of: `<dc-import>`, `<x-import>`, expressions in holes (`{{ !x }}`), pseudo-class
attributes, keyframe tracks, streaming placeholders, the editor, `forceUpdate`, `componentDidUpdate`, the callback
of `setState`, or events other than `onClick`, `onChange`, `onSubmit` and `onKeyDown`. An unsupported event attribute
stops the page with a message. Light theme only, as in the source.

## Tests

In `tests/portal/`, after `npm install` and `npx playwright install chromium`:

| Command | What it checks |
|---|---|
| `node logic.test.mjs` | The logic class with no browser: scenarios, 403 and 422 endings, paging, ES2019 syntax, `dist` up to date |
| `node interactions.test.mjs` | Scripted walks with no console errors: every scenario, paging, type-ahead, forms, approvals, expiration, the hash, reflow, offline |
| `node standalone.test.mjs` | The build's guard on the runtime, the caret on an untouched field, a bad hash on the view already showing |
| `node capture.mjs <dir>` | Captures the acceptance views at 1320 px, as PNG and as canonical DOM |
| `node diff.mjs <reference-dir> <dir>` | Pixel-diffs against references named like the captures; a view passes under 0.5% |

To compare with the canvas runtime itself, put a copy of `dc-runtime.js` named `support.js` beside a copy of
`Main.dc.html` in a folder, and pass that folder: `node capture.mjs <dir> <folder>` and
`node interactions.test.mjs --source-dir <folder> --record <file>`, then `--compare <file>` on a normal run.

## What the mockup shows

What it shows, per instance (nonprod, staging, prod; switched with the `instance` tweak):

- **Workflow:** the request flow in the same lanes as `../cmapi-flow.html` (caller, Keycloak,
  cmapi-api, cmapi-capacity, cluster-configs, Argo CD), including a wrong-instance request that
  gets 422 `environment-not-served` with the right instance's URL, and (nonprod) an AI agent signed in
  as `bot-user` with the `cmapi-onboarding` role: it creates a namespace, auto-approved and recorded as
  automated, and its change and delete are refused with 403.
- **New namespace:** schema-driven form limited to the instance's allowedEnvironments. Access comes from
  Keycloak roles only: the team is free text (ownership and cost) and any DNS-1123 name that is not
  reserved may be asked for. With
  placement, an optional expiry date (hidden in prod) and plan preview.
- **Quotas:** every namespace's ResourceQuota (requests.cpu, requests.memory, pods; used
  vs hard) with its usage verdict and any recommendation, for a few hundred generated namespaces
  per instance: A to Z, 25/50/100 per page with previous/next, a letter bar, type-ahead search
  (name prefix, then contains, then team or app), env/cluster/tier filters, sort by name, % used
  or attention, attention counts as one-click filters, and CSV export. Pick one to plan a tier or custom
  change: live 14-day usage, CPU and memory checks against the cluster (zone-failure in prod),
  the approval that will apply, and the 202 or 422 that submitting returns.
- **Expiration:** non-prod namespaces by expiry state (needs action, expiring, in grace, pending delete,
  active, permanent), paged and searchable, with Extend 7/14/30 days, Make permanent and Set a date,
  the limits and the approval each one needs. On the prod instance: "production namespaces never expire".
- **Requests:** drill-down that opens the workflow at the request's current step, newest first.
- **Approvals:** requests waiting in cmapi (nothing in Git yet) with Approve and Reject (a reason is
  required), your eligibility, the approvals so far and the channels that notified approvers.
- **Policies:** Kyverno bundle per cluster against the pinned tag, results by policy, failing resources,
  and cmapi's own refusals at plan time and in CI.
- **Capacity:** CPU and memory commitment and headroom per cluster and group from stored
  snapshots, with the resource that binds each one.
- **KPIs:** System status (each component's memory, CPU, throttling and event-loop lag against
  kpi.thresholds, with the rule beside any amber meter) and the database (connections, volume,
  size by schema, pools, backups; unavailable where nothing reports), then the agreed KPIs and the
  eight dashboards (Perses in the OpenShift console).

Approved mockup (the owner, 2026-12-02), proposed, not built (#150, #840; marked "proposed" on the page):

- **Actions on a request:** Cancel, Retry, Revert and Confirm prune on a Requests row and in the Workflow tab's request card,
  offered by person and state, each with a confirmation step in the page and the API's answer (200, or its 403, 409 or 422).
  "Signed in as" in the bar switches between a requester and approver (ola), an operator (platform-operator) and a viewer (vic).
- **Delete namespace** in the Quotas tab's namespace detail: the dry-run plan in the confirmation, then 202, or the refusal.
- **Event labels:** each event in the Workflow tab shows a label with its API name under it, and an "Event names" table lists
  all 51 names the API writes.
- **A rebuilt request** (#762): its Approvals card and the "Rebuilt after a restore" scenario say why it needs approval again.
- **approver=me** (#846, #857): the Approvals tab lists only what `:approve` would accept from the person signed in.
- New nonprod scenarios: "Delete → prune confirm · dev" (apply delivery), "Sync failed → retry or revert" and "Rebuilt after a
  restore".

Approved mockup (the owner, 2026-12-02), built in the portal (#23, #24; `cmapi-portal-ui/MOCKUP-CONTRACT.md`, "Where the
portal's Service accounts card differs from the mockup"), so no longer marked `data-proposed`:

- **Service accounts** in the Quotas tab's namespace detail: the namespace's ServiceAccounts with their role and SCC grants,
  each managed row's kebab menu (Add role grant, Add SCC grant, Issue token, Delete service account), Create service account,
  the removal of a grant, each with its dry run and the API's answers (202, 409, 412, 422), offered by person and lock.
- **Issue token** (#24): a bound, short-lived token, shown once with Copy, never stored; not offered where `sa-tokens` is off.
- A nonprod scenario, "ServiceAccount · dev", that the sample create (payments-ci in payments-dev) opens at its current step;
  another nonprod create opens it as the example.

Proposed for the owner's approval, not built (2026-12-03; marked `data-proposed` with #15, #21, #22, #26, #27, #29 and #481):
screens for the operations of the API that had no action (`docs/reviews/2026-12-03-api-mockup-round/README.md`).

- **Clusters** (a new tab): the instance's clusters, then one cluster's import and health with Probe now, its delivery, its
  capacity snapshot with Run snapshot now, its namespaces and the adoption scan with its dry run.
- **Access** (a new tab): a cluster's ClusterRoles, ClusterRoleBindings, SCCs, users and groups, every grant that reaches one
  user or group, and a person found in the directory.
- **The Quotas detail:** the namespace's drift from Git, its usage and analysis with the recommendation's Apply (dry run, then
  the request) and Dismiss, its container limits (PATCH and PUT, each with its dry run), its labels and annotations, and its
  live Roles and RoleBindings; under the detail, the tier catalog with Re-render outdated.
- **Policies:** the bundle on each cluster. **Capacity:** commitment over 7 days and the forecast, Check a size, the stored
  reports and the usage analysis of one cluster with Run sweep now.
- **Admin** (a new tab): version, integrations and plugins, Reload rules, the auto-approval switch, operations (start, steps,
  cancel) and the recent commits. "Signed in as" gains ada (cmapi-admin), who alone holds `admin:reload` and `approvals:pause`.

The header links to the instance's Swagger UI (`/docs`) and ReDoc (`/redoc`).
