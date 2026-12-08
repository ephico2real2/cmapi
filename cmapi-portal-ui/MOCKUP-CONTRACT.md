# cmapi-portal-ui: what it takes from the mockup

The contract between `mockups/portal/Main.dc.html` and this app. The mockup does not follow `/build-mockup` (no
`$target`, hex colours in markup, no section types), so `/mockup-to-page-react` requires this inventory.

**The mockup file is the source.** Copy, labels and fields come from it. `npm run model` extracts its logic class,
and `tests/parity.test.mjs` fails if a string it shows is missing here, except in a region marked `data-proposed` (below).

## Two builds from one source

| Build | Command | What it is |
|---|---|---|
| The portal | `vite build`, to `dist/` | The portal on the API. It reads `config.json`, signs the person in through Keycloak, and calls the API. It holds no sample data |
| The demo | `vite build --mode demo`, to `dist-demo/` | The mockup's stand-in. It runs the mockup's logic class (`src/model/logic.generated.js`) with no sign-in and no API call. It must not be deployed as the portal |

`tests/api/bundle.test.mjs` reads the names of the mockup's sample data from the mockup. It fails if one of them is in `dist/`.

## The portal on the API (issue #204)

- **Cluster probe (#397).** `POST /api/v1/clusters/{id}:probe` is the Clusters tab's "Probe now" (#15), built: "Where the portal's Clusters and Access tabs differ from the mockup".
- **Settings.** `config.json` lies beside `index.html`. It gives `apiUrl`, `issuer`, `clientId`, `instance`, `displayName`, `environments` and `otherInstances` (the portals of the other instances, each an https URL). `config.example.json` is a sample. With no valid `config.json`, the portal shows "The portal is not configured." and starts nothing.
- **Sign-in.** Authorization Code with PKCE (`S256`) through `oidc-client-ts` and `react-oidc-context` (`src/portal/auth.ts`). The tokens stay in the memory of the page. `docs/15-keycloak-integration.md` gives the flow and the sources.
- **Data.** `src/api/schema.generated.ts` holds the types of `cmapi/contract/openapi.json` (`npm run api:types`). `src/api/client.ts` is the one client. `src/api/hooks.ts` has one TanStack Query hook for each endpoint: `useMe`, `useRequests`, `useRequest`, `useEvents`, `useTiers`, `useClusters`, `usePlan` (the dry run), `useSubmitNamespace`, `useApprove` and `useReject`; for the Quotas and KPIs tabs (#301) `useQuotas`, `useSuggest`, `useExport`, `useNamespace`, `useQuota` (the detail's quota and ETag, story #22), `useCatalog`, `usePatchPlan` (the dry run of a change), `useSubmitPatch` and `useKpi`; for the Expiration tab (#318) `useExpirations`, `useExpiration` (the detail's expiry and ETag, story #25), `useExpiryPlan` (the dry run of an expiry change) and `useSubmitExpiry`; for the New namespace form's labels and annotations (#336) and, since #479, its name's two ends, the team's default, the rules of additional keys and each environment's expiry rules, `useMetadataKeys`, read through `src/portal/metadataForm.ts`; for the Policies tab (#302) `usePolicyResults` and `usePolicyRejections`; for the Namespaces tab (#484) `useNamespaceList` (the lookup) with `useNamespace`, `usePatchPlan` and `useSubmitPatch` (on `PATCH .../namespaces/{ns}/metadata`, #930), and for its Adopt view (#26) `useAdoptionList`, `useAdoptPlan` and `useSubmitAdoption`; for the New namespace tab's placement (#303) `usePlacementPreview` (the ranking, `dryRun=true`) and `usePlace` (the hold at Submit); for the Capacity tab (#302) `useCapacity`, read again on focus and every 60 s, which the browser's own cache sends with `If-None-Match` so an unchanged answer is a 304 with no body; for the Quotas and Capacity cards of the round of #936, `src/api/hooks/quotas.ts` (`useDrift`, `useNsRoles`, `useNsRoleBindings`, `useNsUsage`, `useNsAnalysis`, `useLimitRange`, `useNsMetadata`, `useTier`, `useTierNamespaces`, `useFleetHistory`, `useForecast`, `useCapacityReports`, `useAnalysisList`, `useOpenRecommendations`, `useNsWritePlan`, `useSubmitNsWrite`, `useDismiss`, `useStartRerender`, `useRunSweep`, `useCapacityCheck`); for the Quotas detail's Service accounts card (#23, #24) `useServiceAccounts` (one call, each row with its grants and SCC grants), `usePlugins` (where sa-tokens is off), `useSaPlan` (the dry run of a write), `useSubmitSa` and `useIssueToken` (the token, held by its panel only and never in Query's caches); for the Clusters and Access tabs (#15, #21, #26) the hooks of `src/api/hooks/clusters.ts`; for the Admin tab, the KPIs tab's Reports card and the Policies tab's bundle card (#26, #27), in `src/api/hooks/admin.ts`, `useVersion`, `useIntegrations`, `useAutoApproval`, `useGitLog`, `useReload`, `useSwitch` (pause and resume), `useOperations`, `useOperation`, `useStartOperation`, `useCancelOperation`, `useKpiExport`, `useNamespacesReport`, `useEfficiencyReport`, `useUnmanagedReport` and `usePolicyBundle`, with `usePlugins`. A refusal keeps its problem's `errors` (`src/api/problem.ts`), so the form puts each one on its field.
- **Permissions.** A tab shows only when `GET /api/v1/me` gives its permission in `access.permissions`. The permission of each call comes from the OpenAPI document (`src/api/permissions.generated.ts`). The browser reads no role from the token.
- **Writes.** The create sends an `Idempotency-Key` that the portal makes with `crypto.randomUUID()`: one for each request that the New namespace form sends (#282, docs/04 "Rules for each call"). The same form sent again, after a refusal or a lost answer, carries the same key, so it cannot make a second request. A form changed since its last submit is another request and gets a new key: the API answers an old key with another body with 409 `idempotency-replay`. Leaving the tab ends the form, and the next one starts with no key. Approve and reject take no key: they are not writes to a namespace. Each of the three sends one call at a time: a second click while the first is in flight sends nothing.
- **The quota change (#301)** is `PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}` with `tier`, or, for custom sizes, `PATCH .../namespaces/{ns}/quota` with `hard` (story #22), as the mockup's size hint says. Its dry run (`?dryRun=true`) and its submit each send `If-Match`: the `etag` of `GET .../namespaces/{ns}/quota`, quoted (RFC 9110, section 8.8.3). Submit sends the plan on the page, with the etag that it was planned at: a form with no plan, or changed since its plan, is planned first. A 412 `precondition-failed` or 428 `precondition-required`, of the dry run or of the submit, reads the namespace again and plans the same change on its new etag (docs/04, If-Match); the stale etag is never sent again, and the next Submit sends the new plan with the same `Idempotency-Key`. Its `Idempotency-Key` belongs to the change (cluster, namespace and body): the same change sent again keeps it, a changed one gets a new one. One submit at a time, as above. The export (`GET /api/v1/quotas:export`) is audited by the API, so it is sent once for each click and not cached.
- **The expiry change (#318)** is `POST .../namespaces/{ns}/expiration:extend` with `days`, `:set` with `until` (a namespace with no date) or `:makePermanent`. It follows the quota change: a dry run (`?dryRun=true`) and a submit, each with `If-Match`, Submit sends the plan on the page and plans first when there is none, a 412 or 428 reads the namespace again and plans the same change on its new etag, the `Idempotency-Key` belongs to the change (cluster, namespace, route and body), and one submit at a time. The page computes no date or approval of its own for the write: the plan shows the date that it writes (`cmapi.net/expires-at` in its `namespace.yaml`) and the API's approval.
- **On the API today (#204, #300, #301, #318, #302):** the page frame and every tab of the mockup: Workflow, New namespace, Quotas, Expiration, Requests, Approvals, Policies, Capacity and KPIs. The New namespace form reads its labels and annotations from `GET /api/v1/metadata-keys` (#336, #368), and an operator protects or unprotects a namespace in the Quotas detail (#366, #378). The New namespace tab ranks and holds its cluster with `POST /api/v1/capacity:place` (#303). The Quotas detail reads `GET .../namespaces/{ns}/quota` and sends custom sizes with `PATCH .../namespaces/{ns}/quota`, and the Expiration detail reads `GET .../namespaces/{ns}/expiration`, as the mockup's footnotes and size hint name them (stories #22 and #25). The Quotas detail's Service accounts card lists, creates, grants, removes, deletes and issues tokens (stories #23 and #24). The Admin tab, the KPIs tab's Reports card and the Policies tab's Bundle on each cluster card are built (#26, #27): "Where the portal's Admin tab differs from the mockup" below.
- **The permission of each tab** is `needs` in `TABS` of `src/portal/PortalApp.tsx`, taken from `src/api/permissions.generated.ts`. A tab shows only to a person whose `access.permissions` holds it:

| Tab | Permission | Of the call |
|---|---|---|
| Workflow | `requests:read` | `GET /api/v1/requests/{request_id}/events` |
| New namespace | `namespaces:create` | `POST /api/v1/clusters/{cluster_id}/namespaces` |
| Namespaces | `objects:read` | `GET /api/v1/clusters/{cluster_id}/namespaces` (the change box needs `namespaces:write` in the cluster's environment, from `access.roles`) |
| Quotas | `objects:read` | `GET /api/v1/quotas` |
| Expiration | `objects:read` | `GET /api/v1/expirations` |
| Requests | `requests:read` | `GET /api/v1/requests` |
| Approvals | `requests:approve` | `POST /api/v1/requests/{request_id}:approve` (the list itself is `GET /api/v1/requests`, `requests:read`) |
| Policies | `objects:read` | `GET /api/v1/policies/results` |
| Capacity | `capacity:read` | `GET /api/v1/capacity` |
| KPIs | `reports:read` | `GET /api/v1/admin/kpi` |
| Clusters | `clusters:read` | `GET /api/v1/clusters` (each card asks its own permission in the cluster's environment, below) |
| Access | `objects:read` | `GET /api/v1/clusters/{cluster_id}/users` |
| Admin | `clusters:read` | `GET /api/v1/admin/plugins` (the owner's decision 24, answer 4: everyone with clusters:read; each card and action by its own permission) |

The states of the Requests tab:

| State | Cause | The page shows |
|---|---|---|
| Loading | No answer yet | "Loading requests…" as a status line, and a skeleton |
| Empty | 200 with no rows | The mockup's sentence |
| Forbidden | 403 | "You do not have permission to see requests." and the problem's `detail`. No action |
| Error | 5xx, or no answer from the network | "The requests did not load." with the problem's `detail`, and "Try again" |
| 401 | The token ended | Nothing: one renewal with the refresh token, then the same call. If Keycloak refuses, or the API answers 401 again, "Sign-in did not complete." with "Sign in again" |

The states of the Workflow, New namespace and Approvals tabs (#300) follow the same rules: a status line and a skeleton
while loading, `EmptyState` with `LockIcon` and the problem's `detail` for a 403, a danger `Alert` with the `detail` and
"Try again" for a 5xx or no answer, and the client's renewal for a 401.

| Tab | Loading | Empty | Forbidden | Error |
|---|---|---|---|---|
| Workflow | "Loading the request…" | "No requests on the {instance} instance yet." with no request in the address; "No events yet." (the mockup's) for a request with none | "You do not have permission to see this request." | "The request did not load." (a 404 too: its detail names the request) |
| New namespace | "Loading the form…" | none: the form | "You do not have permission to request a namespace." (a 403 of the clusters, the tiers or the rules) | "The form did not load." (also when `GET /api/v1/metadata-keys` answers another shape: "The metadata rules of this instance are not in the form this portal reads: …", never a form with fields missing) |
| Approvals | "Loading approvals…" | The mockup's "Nothing waiting for you" card | "You do not have permission to see approvals." | "The approvals did not load." |
| Quotas | "Loading quotas…" | The mockup's "No namespace on the {instance} instance matches these filters." | "You do not have permission to see quotas." | "The quotas did not load."; a 400 `invalid-cursor` is the mockup's "This page link is out of date" callout instead |
| KPIs | "Loading the KPIs…" | none: the API always answers with its figures | "You do not have permission to see the KPIs." | "The KPIs did not load." |
| Expiration | "Loading expirations…" | The mockup's "No namespace matches this state and search." | "You do not have permission to see expirations." | "The expirations did not load."; a 400 `invalid-cursor` is the "This page link is out of date" callout |
| Policies, results | "Loading the policy results…" | The mockup's "Nothing failing for this selection." | "You do not have permission to see policy results." | "The policy results did not load."; a 400 `invalid-cursor` is the "This page link is out of date" callout |
| Policies, refusals (a panel of its own: it loads and fails apart from the results) | "Loading the refusals…" | "Nothing refused in the last 7 days." | "You do not have permission to see the refusals.", in that panel only | "The refusals did not load." |
| Capacity | "Loading capacity…" | "No cluster of your environments is known to this instance." | "You do not have permission to see capacity." | "Capacity did not load." |
| Admin (each card apart: #26) | "Loading this instance…", "Loading the plugins…", "Loading the auto-approval switch…", "Loading the operations…", "Loading the steps…", "Loading the commit log…" | The mockup's "No operation has run on this instance." | A card that the person may not read says "Not shown: <permission> is not granted" (the mockup's for Operations and the commit log), and sends no call | "This instance did not load.", "The plugins did not load.", "The auto-approval switch did not load.", "The operations did not load.", "The steps did not load.", "The commit log did not load." (502 `git-unavailable`), each with Try again |
| KPIs, Reports (#27) and Policies, Bundle on each cluster (#26) | "Loading the KPI export…", "Loading the namespaces created…", "Loading the quota efficiency…", "Loading the unmanaged namespaces…"; "Loading the bundle of each cluster…" | "No month is exported yet" | "Not shown: reports:read is not granted"; "Not shown: objects:read is not granted" | "The KPI export did not load." (a month with no export, 404), and the same for each report; "The bundle of each cluster did not load." |

A refusal of a write is the API's decision, not an error: it shows as the mockup's "Refused: {code}" callout with the
problem's `detail` (a refused dry run, a 409 `self-approval`), or "Not submitted" for the create. A refused quota change
shows the mockup's "{status} {code} · nothing written" with "No request was stored and nothing was written to Git." and the
`detail` (a 412 `precondition-failed`, a 409 `change-pending`). A 5xx of a write says "Not submitted" and that the same
submit can be sent again.

### Where the portal's Requests tab differs from the mockup

| Difference | Why |
|---|---|
| "Where it is" shows the last event of the request and who made it | The mockup's step number comes from its sample scenarios. The API has events, and no step count |
| "Open at current step" opens the Workflow tab on that request (`#workflow?request=<id>`) | The mockup opens a sample scenario at its step |
| No "Replay a policy rejection" and no "Replay a wrong-instance request" | They open sample scenarios of the mockup |
| No instance buttons | The mockup says "Mockup only": each instance is its own deployment |
| "Sign out" in the page frame | A signed-in person needs it. The mockup has no session |
| The name and the roles in the page frame come from `GET /api/v1/me` | The mockup shows its sample person |
| A tab that the person has no permission for is not shown | `docs/02`: the portal shows only the actions that a person can take |
| Words for loading, forbidden and error | The mockup's model cannot wait and cannot fail, so it has no words for them |
| The address is `#requests?q=...&state=...` | One portal serves one instance, so the address has no instance |

### Where the portal's Workflow tab differs from the mockup

| Difference | Why |
|---|---|
| A step is one event of `GET /api/v1/requests/{id}/events`: its name, its actor as the lane, its note, its status and its time | The mockup's steps are scripted scenarios. The API records events, the same for every plugin (docs/01, "The workflow is generic") |
| The current position is always the last event, and no step comes after it | The API knows what happened, not what will happen next |
| The scenario buttons are the five newest requests, and the one in the address | The mockup's scenarios are samples |
| No "Systems involved" strip, no "Capacity · cmapi-capacity" panel and no "Argo CD" panel | The API has no per-system state and no capacity or Argo CD data for a request. `docs/diagrams/portal-architecture/README.md`, row 8: "The design names no call for the Capacity, Pull request and Argo CD panels" |
| The Pull request panel shows the PR number as a link, its branch and each file with added or changed, and no check list or reviewers | `PrView` has the number, URL, branch and head. The files come from the request |
| "No pull request. Nothing was written to Git." for a finished request with no PR | The mockup's sentence says "rejected at plan time", which is true of its sample only |
| An open request is read again every 5 seconds until it ends | So that the tab follows a request to `synced` or `merge_failed` (#286) |
| "No requests on the {instance} instance yet." | The mockup always has a scenario |

### Where the portal's New namespace tab differs from the mockup

Since #479 (Phase 4) the New namespace tab follows its own mockup, `mockups/portal/new-namespace-479.html` (the owner's
approved artifact of design section 10), not the `isNew` block of `Main.dc.html`. The design is
`docs/reviews/2026-11-20-issue-479/namespace_metadata.md`, section 7 (P1 to P12). The form keeps the mockup's sections and
order (Where, Name, Labels, Annotations, Expiration, Why, Additional labels and annotations), its words, its live preview
and its Check (dry run) before Submit; PatternFly gives the look. `tests/api/portal.test.mjs` check 6 compares the page with
the mockup's strings in both directions on an instance with the configuration of design section 3.1
(`tests/api/metadata-keys.company-479.json`, the service's answer for `examples/cluster-configs/policies/metadata-keys.company-479.yaml`).

| Difference | Why |
|---|---|
| Where: the Environment buttons, then Region, then the Tier buttons with their sizes. No Cluster field: the Placement preview card above the Preview ranks the environment's clusters for the team, tier and region (`POST /api/v1/capacity:place?dryRun=true`), and the first is the one checked and held, as `Main.dc.html`'s isNew block. The Preview's Cluster reads "CRC (dev), placed" | #303. The 479 mockup's Cluster select predates the placement call; `Main.dc.html` ranks and reserves. The clusters' regions are `GET /api/v1/clusters`'s, the tiers `GET /api/v1/tiers`'s |
| The Placement preview has the mockup's words and rows (rank, cluster, "cpu 128 → 120 cores · memory 320 → 304 Gi · p95 …", score; an excluded cluster dashed with its reason). The pill is the first cluster's snapshot ("snapshot 17:00 · 5 min old"). Until the team is a label value it says "Enter the team to rank this environment's clusters for it."; a p95 that no snapshot measured is "p95 not measured" | The ranking needs the team (`PlacementRequest.team`). It is asked 600 ms after the team, tier or region stop changing and kept a minute, because each ranking spends the caller's `:place` bucket (10 a minute) |
| Submit holds the planned cluster (`POST /api/v1/capacity:place`) and then sends the create with its `placementId`. A Submit again after a refusal or a lost answer reuses the placement while it lasts, so the body and its `Idempotency-Key` stay the same. When placement now holds another cluster, nothing is sent and the page says "Placement now holds X, not Y."; a refused hold reads "Not placed" with its code | docs/02: "The create request then carries the placementId, which turns that reservation into the request's own". The plan on the page is of one cluster (P7), so a moved placement is checked again before anything is sent |
| The labels and annotations are the instance's own keys, from `GET /api/v1/metadata-keys` (#336): their titles, descriptions, rules, examples (placeholders) and order. Operator-only keys are not offered as fields; an operator's protection is the "Deletion protection" box (#366) | P1: nothing about a company is in the portal's code. A test fails on a company's domain or sample value in `src/portal` (direct test 479-P1) |
| Name: the key with `x-cmapi-namespace-prefix` first (Mnemonic), then the Namespace field, a PatternFly `InputGroup` with the start (`<mnemonic>-`) and the end (`-<cluster env>`, the key with `x-cmapi-namespace-suffix`) as locked `InputGroupText` with a lock icon. With both values present, the hint uses them to say “Leave empty for a team-wide namespace: abc-dev.” Under it: "Will be created as <name> (N of 63 characters)" | P2. An instance whose keys make neither end keeps one input for the whole name, prefilled with the suggestion of #336; one end alone locks that end |
| The name is checked as typed: with both ends set, typing `payments` gives `abc-payments-dev` and leaving the middle empty gives `abc-dev`. “Will be created as”, the YAML preview and the request body use the same name. The whole name is a DNS-1123 label of 2 to 63 characters. The API refuses `abc--dev` and accepts `abc--x-dev` | C7: the form never refuses what the API accepts |
| The keys that cmapi sets (`x-cmapi-derived-from`) are read-only inputs with the value it will write and an "automatic" label; their hint is the API's words, not the mockup's "A copy of the namespace name." | P3. The words are the instance's (`metadata-keys.yaml`) |
| A key with `x-cmapi-default-from` (Team) copies its source until the person edits it, marked "from Mnemonic" meanwhile; its hint ends "Filled from Mnemonic; you can change it." An unedited default is not sent: cmapi fills it in, and the dry run says `default from company.net/mnemonic` | P4 and plan R5: once edited, never written over. Not sending it lets the dry run show where the value comes from (A7) |
| The optional declared keys are fields in their section, as the mockup shows them, not in a collapsed "Optional labels (n)" group | The mockup of #479. The collapsed group of #336 is gone |
| A field's label is its title, then "(required)" or "(optional)"; the mockup marks required fields with "*" only. An empty optional select is "—", the mockup's "(none)" | WCAG 2.2, 3.3.2: required or optional in words |
| Each field, the name and each additional row are checked as typed, with the API's rules and words; an empty required field shows its error only after the first Check (WAI-ARIA 1.2, `aria-invalid`) | P5. The patterns run in a Web Worker with a 200 ms limit (#336) |
| The preview: Namespace, Cluster, Expires, Quota ("medium: 16 cores · 32Gi · 100 pods"), Approval, and a `CodeBlock` with the Namespace as the form describes it, each value with where it comes from ("automatic", "from Mnemonic", "additional", "from Expires", "required, not set yet"). After a passing check it shows the plan's own `namespace.yaml` ("From the dry run: <path>") and "Lands in Git" | P6 and P7: the API's answer replaces the preview. The mockup's quota and approval ("1 from approver-platform") are computed in its browser; the approval is the API's (docs/02), so it reads "Check (dry run) asks cmapi which approval applies." until a check. The preview is sticky beside the form at PatternFly's `md` width (48rem, 768 px) and above; below 48rem it stacks under the form |
| Check (dry run) first checks the form; with a problem it sends nothing and lists each problem as a link to its control ("The check did not run. Fix these:"); the mockup says "The check failed (422)" for its own checks | The portal's own checks are not a 422 of the API. An API refusal reads "The check failed: <code>", with its errors on their fields and in a list that takes the focus (WCAG 2.2, 3.3.1) |
| A passing check: "The check passed (dry run, 200). Nothing is written yet.", the plan's checks (Environment served, Capacity, Expiry, Approval), the capacity line, "cmapi will set:" with each value and its source from the plan's `metadata` (A7), the approval in words and "Plan hash xxxx…" | The mockup lists three keys; the API gives every key with its source |
| Submit request is `isAriaDisabled` (focusable, described by the status) until a check passes, and again after any change, which says "Changed since the last check. Press Check (dry run) again." | P7 and plan R1. PatternFly's accessibility guidance for a disabled action that keeps its focus |
| A Check (dry run) made again is no pass until it answers, and that includes the Placement preview's ranking it waits for first: while either is in flight the status says "Checking with cmapi…"; made while the browser is offline, the check (and a ranking older than a minute) is held, not sent, and the status says "The browser is offline: this check waits for a connection, and is sent when the browser is online again." Either way the pass of the check before is not shown and Submit request stays off; online again the held ranking and then the check are sent, once each (#1016) | TanStack Query keeps the last answer while it asks again ("a query in `success` status will usually be in `idle` fetchStatus, but it could also be in `fetching` if a background refetch is happening"); its network mode `online`, the portal's: "`paused`: The query is not executing - it is `paused` until you have connection again", and "Paused queries will then continue to run once you re-gain network connection." The mockup's model is never offline and answers at once |
| A Check (dry run) plans the write that Submit request sends: it ranks the form first (from the Placement preview's cache when the ranking is fresh), then runs the form's own checks and the browser's on the body, with its name, on the cluster that its own ranking names first (the page shows that ranking before the browser checks it), which can differ from the one on the page (a name end copied from the cluster); with a problem it sends no dry run and lists it. Each Check is its own question: while it runs no plan is shown and an earlier dry run, in flight or held offline, is let go; a Check of a write checked before asks cmapi again; a Check that ranks no cluster leaves no plan. A change of the form ends the Check that runs and the pass before, also when the form comes back to the one checked: the status says "Changed since the last check. Press Check (dry run) again." and Submit request stays off until a new Check passes. The calendar day is part of the form only when it has an expiry date (reviews of #1032) | P7: "Submit stays off until the check passes and is off again after any change". TanStack Query v5: a query that no observer holds is cancelled, and a stale query that an observer comes to is fetched (staleTime 0). Offline, a ranking older than a minute waits for a connection before the form's checks run. The mockup ranks one cluster and never changes it under a Check |
| Expiration: a PatternFly `DatePicker`, empty by default (permanent), whose calendar offers no day up to today; "No expiry" clears it. Under it: "Expires on <date>, in N days." and, past `maxLifetimeDays`, "More than 180 days: needs one more approval." as a warning; the check runs and cmapi decides. The rules are the environment's entry of `x-cmapi-expiration` | P12, D15: the limit never sets a date. The mockup's date is 25 days out as a sample. Its warning names approver-platform; the answer does not name a group |
| The hint is "Notices to the team DL 14, 7 and 1 days before. It keeps running 7 days after the date.", from `notifyDaysBefore` and `graceDays`. The mockup's "then a delete request is opened" is not said | `x-cmapi-expiration` does not carry `deleteAfterGrace` |
| Where the environment's entry is `enabled: false` or missing, there is no date field: "Expiration is turned off for this environment (expiration.yaml: enabled: false). The namespace is permanent." Where it is enabled with `allowedAtCreate: false`, the note says the date is set later from the Expiration tab | P12. The flag decides, never the environment's name |
| Days are counted from today's UTC date, as the rest of the portal counts them | Plan R7 asks for the server's `today`; `GET /api/v1/metadata-keys` does not carry one. cmapi checks the date again (`expiration-in-past`), so a browser on the wrong day can only be refused, never let through |
| Additional labels and annotations: a PatternFly `ExpandableSection`, closed and empty by default, its toggle counting the rows ("none", "1 label, 0 annotations"); inside, two compact `Table`s (Key, Value, a remove button), "+ Add label", "+ Add annotation", the counters "N of 50" and "N of 50 · B of 65536 bytes", and the allowed prefixes. A new row has placeholder text only ("e.g. example.company.net/key", "e.g. value") | P9 to P11. The answer has no example of an extra key, so the placeholder is built from the first allowed prefix. The mockup names reserved prefixes in its hint; the answer lists them only where an allowed prefix meets one |
| Each row is checked against the answer's `propertyNames` (key syntax; a declared key: "This key has its own field above."; an operator-only key; the allowed prefixes; the keys cmapi refuses there), its value against `additionalProperties` (a label value) or the bytes of `x-cmapi-other-keys`, and a duplicate in its table. The bytes are UTF-8, of the values, as cmapi counts them | P10, C7: `propertyNames` is sound, so the form refuses nothing that cmapi accepts. The mockup counts keys and values; cmapi counts values |
| Closing the section keeps its rows: they are sent in the same `labels` and `annotations` maps and shown in the preview. A Check with a problem in a closed section opens it | P11 |
| The Justification is optional | The API takes a create without one; the mockup marks it required |
| An operator has a "Deletion protection" group with a "Protect from deletion" checkbox (#366) | The mockup has no protection |
| The links to the other portals come from `otherInstances` of config.json, named "{instance} portal" | The mockup's links are samples |
| Submit opens the Workflow tab on the new request; the mockup shows "Request … submitted (mock)" | The Workflow tab follows the request |
| When the rules change while the form is open, the fields follow them, a removed key's value is not sent, and a warning says "The label and annotation rules of this instance changed. Check the fields below." | A config change restarts the pods; a form open across it would send the old keys |

### Where the portal's Namespaces tab differs from the mockup

The Namespaces tab (#484) follows its own mockup, `docs/reviews/2026-11-20-epic-481-metadata-patch/mockup-namespaces-tab.html`,
and the design beside it (`design.md`, sections 3 to 6, T1 to T9), not `Main.dc.html`. It keeps the mockup's order (the
cluster, the mnemonic chips and the lookup; the status strip; the Git | Live | Your change table; the closed "Add labels and
annotations" section; the change box with the Justification, Check (dry run) and Submit request) and its words; PatternFly
gives the look. The workflow, step by step, with the function of each step, heads `src/portal/NamespacesTab.tsx`.

| Difference | Why |
|---|---|
| The cluster is a `FormSelect` of every cluster of `GET /api/v1/clusters` ("CRC (dev)"), with no permission filter | Design T1, the owner (2026-11-20): "don't complicate this". The PATCH checks the caller's permission |
| The chips are a `ToggleGroup` named by the title of the key with `x-cmapi-namespace-prefix` ("Mnemonic" on the instance of design section 3.1), from the `facets` of `GET .../namespaces?limit=10`, most namespaces first, after "All N" (`total`). They keep their counts while the person types. An instance with no such key has no chips | P1 of #479: no company word in the portal's code. The facets come from the call that has no text, so a chip's count is the cluster's |
| The lookup is a PatternFly typeahead (`TextInputGroupMain` with a `Menu` listbox), with the ARIA APG combobox keys (↑ ↓ Enter Escape, `aria-activedescendant`). An option shows the name, "team <team>" and the state of the list's `sync` ("pending <request>", or "unknown": the list reads no Git); the mockup shows "✓ in sync" and "⚠ drift" | The list answers `pending` or `unknown` only (router.py, `list_namespaces`). The tab shows what the API says. The footer is a `MenuFooter`: "N of total in CRC · Mnemonic abc · ↑↓ Enter" |
| The name in the lookup is not highlighted (the mockup's `<mark>`) | `MenuItem` has no slot for it; the text matches by itself |
| "Recent in <cluster>" is kept in this browser's `localStorage` (three per cluster), read and written in `try`; with no storage there is none. The address is `#namespaces?cluster=CRC&ns=abc-payments-dev` | Design T1: "from the browser". A shared address opens the same namespace |
| The status strip is an inline `Alert`: success "In sync", warning "Drift" (the count of `driftedKeys`, or "The cluster does not have this namespace"), info "Pending" ("<request> (<status>) holds <ns>.", with "Open at current step"), custom "Unknown". "Reload" is its action link | Design T3. The mockup has no Unknown; the API has (`sync.state`) |
| The table is a compact PatternFly `Table` with `gridBreakPoint="grid-lg"`: its rows stack below 62rem, where the table has half the width beside the change box | Four columns in 7 of 12 grid columns. On the mockup the table scrolls sideways at 820 px |
| Each key: its title (else its key), "(required)" in words, "fixed", "sensitive" and "additional" as `Label`s, and "label <key>" under it. A drifted key's live value has a warning "drift" `Label`; the others "✓ <value>" when the strip compared them | WCAG 2.2, 3.3.2, as the New namespace form. The marks come from `sync.driftedKeys`, never from the page's own comparison |
| A locked key shows the lock and the reason of its `x-cmapi-edit`. The declared keys' rules come from `GET /api/v1/metadata-keys`; the undeclared keys that Git holds have theirs in the read's `git.edits` (#528). The order is the mockup's: what cmapi fills in, the other locked keys, the required keys, the optional ones, then the undeclared keys | Design T2 and 4.3: no list of keys in the portal. Expires is a system key; its row shows while Git holds a date, with the reason the read gives ("Change it with Extend, Set expiry or Make permanent.") |
| Every optional declared key is a row, also one that Git does not hold, so it can be added | The mockup shows only the keys its sample has |
| An operator-only key (`cmapi.net/protected`, `do-not-delete`) is a value to type, every one of them, for a caller who holds `namespaces:protect` in the namespace's environment (`/me`'s `operator` and `operatorEnvironments`, as the Quotas tab's Protection control decides, #366). For anyone else it shows only where Git holds it, locked with the namespace read's `edits` reason ("Needs namespaces:protect in dev. Changing this key needs one more approval.", naming the cluster's environment, #532) | Design section 3, row 4. A key with no title that is a label and an annotation is named with its kind ("Value of label do-not-delete") |
| Of the undeclared keys of Git (the read's `git.edits`): a key that `allowOther` admits (optional) is an "additional" row to edit or remove; a key that no rule admits (`removable`) is locked with "Not allowed by this instance's rules." and offers Remove (and Undo) only, which sends `null`; cmapi's own keys, the platform's and the adoption labels (fixed) are locked rows with the read's reason ("Managed by cmapi."), and the expiry date's row is named "Expires" | Design section 3, rows 2 and 3, and the #492 M2 ruling. `GET /api/v1/metadata-keys` does not list the system keys, so the read says each undeclared key's rule (#528) |
| A key of the read's `sync.driftedKeys` that has no row above gets one, with no control: a key that only the cluster holds ("Only present on the cluster."), or an operator-only key that Git does not hold, for a caller without `namespaces:protect`. The Live tick shows only where the cluster's value is Git's | Design T3: "each drifted key marked ⚠ with both values", so the strip's count is the number of marked rows. The mockup's sample has no such key |
| A changeable key's input is the New namespace form's (`FieldInput`: a select for an enum, an email keyboard for an address), named by `aria-label`, with its error under it; it is checked as typed by the same functions (`checkField` as sent, `checkExtraValue`, `checkExtras`) | Design T4: one input and one set of checks for create and change |
| An enum key that Git holds offers no "—": its value can change, not empty. "Remove" stages `null` on an optional key that Git holds: the cell then shows the old value struck through, "removed" and "↺ Undo". A required key has no Remove | Design 4.1: JSON Merge Patch (RFC 7396, section 1: "Null values in the merge patch are given special meaning to indicate the removal of existing values in the target") |
| A changed row has a purple "changed" `Label`; the mockup tints the row | A colour alone does not say it (WCAG 2.2, 1.4.1) |
| A new key that Git already holds says "This key is already on the namespace: change it in the table." | The create form has no existing keys; a second row would be a second value for one key |
| The change box: before Check, each effective change ("label company.net/cl   1 → 2" with "+1 approval" on a sensitive key, "(new)", "(removed)"); after a passing Check, the plan's `metadataDiff` in its place, with the source where it is not the request | Design T6 and T7: the API's answer replaces the estimate |
| A passing Check: "The check passed (dry run, 200). Nothing is written yet.", the approval in words, and its rule with the `If-Match` it was planned at | The mockup's sentence; the approval is the API's (`approvalCard`, shared with the New namespace form) |
| Check (dry run) with an empty Justification, or a field in error, sends nothing and lists each problem as a link to its control ("The check did not run. Fix these:") | Design T6: the Justification is required here (the API takes a change without one) |
| An empty change is sent, and the API's 422 `no-change` is shown ("The check failed: no-change") | The mockup answers it itself; the API decides |
| Submit request is `isAriaDisabled` until a check passes, after any change, while a request holds the namespace, after a 409 until Reload, and while a key that both sides changed has no choice | Design T7 and T8 |
| A Check (dry run) made while the browser is offline is held, not sent: the status, which Submit request names, says "The browser is offline: this check waits for a connection, and is sent when the browser is online again.", the pass of the check before is not shown, and Submit request stays off until the held check is sent, once, when the browser is online again, and passes (#1016) | TanStack Query's network mode `online`, the portal's: "`paused`: The query is not executing - it is `paused` until you have connection again", and "Paused queries will then continue to run once you re-gain network connection." The mockup's model is never offline |
| A 409 `change-pending`: "409 change-pending. Not submitted." with the API's detail ("req-… holds abc-payments-dev"); the namespace is read again, so the strip shows the holder | Design T8. The holder can end before that read: Submit stays off until the person presses Reload |
| A 412, of Check or of Submit: the namespace is read again and the draft is put on the new Git (`rebase`). A key that only the person changed is kept; a key that Git changed to the same value is dropped; for each key that both changed: "<key>: now <Git>, yours <yours>" with "Use current for <key>" and "Keep my edit for <key>". Then "Press Check (dry run) again." | Design section 5: the only way to avoid a lost update (RFC 9110, section 13.1.1). The buttons name their key so each has its own accessible name |
| Reload discards the draft and reads the namespace again ("Make a change, then press Check (dry run).") | The mockup's Reload |
| A 202: "Request <id> submitted (202). The strip shows Pending until the cluster has the change." with "Open at current step" (the Workflow tab); the draft is cleared and the namespace read again | Design T9. "In sync" follows on Reload: no polling loop |
| A person without `namespaces:write` in the cluster's environment reads the table with no inputs and no change box: "Changing this namespace needs namespaces:write in <env>." | As the Quotas tab: the API's roles (`access.roles`) decide what the page offers; the PATCH checks it again |
| No "Simulate" buttons | They are the mockup's; the API gives the 409 and 412 |
| Check and Submit send the change to `PATCH .../namespaces/{ns}/metadata` (`?dryRun=true` with `If-Match`; the write with `If-Match` and an `Idempotency-Key`), not to the namespace PATCH that design 4.1 names. Nothing on the page changes: the body is the same merge patch of `labels` and `annotations` with the Justification, and the permission is the same `namespaces:write` | #930, the owner's decision 24 (answer 3, 2026-12-03): "The Namespaces tab stays the one editor, and #930 moves its labels-only change to PATCH …/metadata so the team-metadata auto-approval applies." The metadata route's request names the `metadata` plugin, which the reference rule `team-metadata` matches (`examples/config/approval-rules.yaml`); the namespace PATCH names `namespaces`, so a change of team keys waited for a person in an environment that needs one. A change with any other field (a tier, custom sizes) stays on the namespace or quota PATCH, and so does the Quotas detail's protection control, whose key is operator-only and never matches `team-metadata`. Check 930. Where `plugins.yaml` turns the `metadata` plugin off (left out of `enabled`, so the route does not exist, or stopped in the namespace's environment, 422 `plugin-disabled`), the tab reads that from `GET /api/v1/admin/plugins` and sends the change to the namespace PATCH, which still takes it (`cmapi/tests/service/test_plugins_switch.py`); a caller who cannot read the plugins sends it to `.../metadata`, and the API decides. Check 930-P |

### Where the portal's Adopt view differs from the mockup

The Adopt view of the Namespaces tab (story #26) follows its own mockup, `docs/reviews/2026-11-14-issue-26-adoption/mockup-adopt.html`,
which `Main.dc.html` has no screen for, and the adoption design beside it (D1, D10, D13, D16). It keeps the mockup's order (the
Managed | Adopt choice; the cluster; the candidates and the labelled namespaces that are skipped; then the plan of one adoption
beside the Justification, Check (dry run) and Submit adoption request) and its words; PatternFly gives the look. The workflow, step
by step, heads `src/portal/AdoptView.tsx`. Its calls are `GET .../adoption/candidates`, `GET .../adoption/skipped` and
`POST .../namespaces/{ns}:adopt` (`useAdoptionList`, `useAdoptPlan`, `useSubmitAdoption`); `tests/api/portal.test.mjs` checks 26-A,
26-R, 26-P, 26-6 and 26-L prove it on the stand-in, which answers from the recorded samples.

| Difference | Why |
|---|---|
| The Managed | Adopt choice is a `ToggleGroup`, shown only to a person whose `/me` `access.permissions` holds the permission of `:adopt` (`namespaces:write` since #739, self-service); the address is `#namespaces?view=adopt&cluster=CRC&adopt=abc-rnd` | The API checks the permission in each cluster's environment (403 outside it); the page does not guess a role |
| The candidates, the skipped list, the objects read, the findings and the files are the API's answer, not the mockup's sample rows | The mockup's rows stand in for the API (`26-6` compares the headings, labels and buttons; `26-A` the rows of the stand-in) |
| The findings are one list of `code` and message, as the plan gives them; the mockup shows five of the owner's sample | The plan lists every finding with the design's codes (D6, D17, `policy-ratcheted`) |
| Each file is a closed `ExpandableSection` with a `CodeBlock` | A plan has four files or more, and the mockup shows one open |
| "Write why, then press Check (dry run)." before the first check, and "Changed since the last check. Press Check (dry run) again." after an edit | The mockup shows the states after a check only |
| A Check (dry run) made while the browser is offline is held, not sent: the status, which Submit adoption request names, says "The browser is offline: this check waits for a connection, and is sent when the browser is online again.", the pass of the check before is not shown, and Submit adoption request stays off until the held check is sent, once, when the browser is online again, and passes (#1016) | As the Namespaces tab's change: TanStack Query's network mode `online` holds a query made offline ("`paused`") and continues it online. The mockup's model is never offline |
| "Open at current step" after a submit opens the Workflow tab on the request | As the Namespaces tab's change does |
| A "Missing metadata" panel below the plan, which the mockup does not have: one field for each required key that the candidate lacks (its `missingKeys`), the optional ones behind "More", and the keys that cmapi fills in or that start the name read-only with the API's value | The owner's decision of 2026-11-26 on #26 (#739): the team supplies the required metadata in the same form. Fields left empty add nothing, and each key stays a finding (decision 2). The same panel opens from the Namespaces tab's "Add missing metadata" alert as a change. Checks 739-A, 739-B, 739-H, 739-N, 739-F and 739-L |
| "Keys this adoption adds" above the findings, from the plan's `metadataDiff` | The approver reads what the request adds beside what it keeps |

### Where the portal's Approvals tab differs from the mockup

| Difference | Why |
|---|---|
| The list is `GET /api/v1/requests?status=pending_approval&approver=me` | docs/diagrams/portal-architecture/README.md, row 23 |
| No "Live usage" table and no "How approvers were told" | The API has neither |
| "Recently decided" is `GET /api/v1/requests?decidedSince=7d&limit=10`: each row is the request's ID, then "{namespace} {action} · {auto: policy, no approval needed, approved by …, or rejected by …} · {where it is now}", "you" for the person; "No request was decided in the last 7 days." when there is none | Built by #304: the mockup's card, from the API's decisions (the `approved`, `plan_auto_approved` or `rejected` event) of the last week, newest first. The mockup shortens the ID ("req-…81bd"); the page shows it whole, as the other tabs do |
| "Your eligibility" shows the person's roles that grant `requests:approve`, and whether they opened the request | Group membership is decided by the API: `approver=me` lists only what the person's groups can approve |
| Approve stays on for the person's own request, and the API's refusal shows ("Refused: self-approval") | The API decides who may approve (docs/14). The page does not compute a permission |
| A decision stays on its card, with the mockup's callout, until the tab is left | The mockup's behaviour. The list is read again when the tab opens next |
| "Approved by you · N of M" says "Your approval is recorded: N of M. Nothing is in Git yet." | The mockup's sentence names its sample groups |

### Where the portal's Quotas tab differs from the mockup

The usage verdicts and a plan's live 14-day usage are the API's (#310): `QuotaRow.verdict`, `verdictResources`, `verdictReason`
and `verdictDay` from the latest daily sweep, the facets `quota-tight`, `oversized`, `idle` and `needs-attention`, and
`PlanView.usage`. The recommendation (docs/03's phase 6) is the Usage and analysis card's, below the detail ("The Quotas and Capacity cards of the round of #936").

| Difference | Why |
|---|---|
| No "Recommendation" chip | The API's `facets` of `GET /api/v1/quotas` have no recommendation count (#310). The recommendation, with Apply and Dismiss, is in the Usage and analysis card under the detail; "Use this size" is gone from the mockup (the owner's decision 24, answer 2) |
| The Verdict pill writes "{verdict} · {resource}" when the verdict holds for one resource, CPU too; the mockup writes the resource for memory only | `verdictResources`: the API says which resource, and the page does not pick one |
| `insufficient-data` is a verdict of its own, a grey pill, with the API's sentence of why under "Usage verdict": no usage source on the instance, no sweep yet, too few samples, or a failed sweep | docs/03's "insufficient-data" verdict; the mockup's sample has none |
| Under "Usage verdict", "From the usage sweep of {day}." | docs/02: "A missed daily sweep leaves the previous day's verdicts in place, marked with their date" |
| The attention chips are the mockup's (Quota tight, Near limit ≥ 80%, Oversized, Idle, Open request) and "Tier outdated" | The API's `facets` and `state`. "Tier outdated" is the API's own facet, which the mockup does not have |
| The heading's "{N} need attention" is the API's `needs-attention` count | The rows whose severity is 1 or more (`cmapi/src/cmapi/core/listquery.py`), the mockup's `severity(x) > 0` |
| The footnote says "verdicts from the daily usage sweep", not "the 02:00 usage sweep" | The worker's `usage_sweep` runs every 24 hours from its start, not at a set hour (#310) |
| For an ok answer, the live usage's footnote says "Read live from {cluster}'s Thanos for this plan; cached 10 minutes and not stored. Cluster headroom comes from the watch cache's committed quota, with no Thanos call." | cmapi-capacity and its snapshots are not built: the usage is read in the API (embedded mode), and the capacity check is the watch's (#302) |
| With insufficient data the table shows "—" for each figure and an "Insufficient data" callout with the API's reason; when Thanos does not answer, a "Live usage unavailable" callout | docs/03: "Missing is not zero"; docs/01: "the plan carries usage: unavailable and the change needs a platform approval" |
| "New quota vs 14-day peak" warns only when the API's approval names `requestToPeakRatio`; the mockup's "threshold 3×" is not written | The threshold is the instance's `approval-rules.yaml`; the page computes no rule |
| The plan's checks are Environment served, If-Match matches the current ETag, Capacity on {cluster}, New quota vs 14-day peak (with a quota change) and Approval | `PlanView` has no Kyverno result and no headroom before and after; the capacity check gives its status, its share of CPU and memory and the binding resource |
| The change form offers the custom tier only to a caller with `quotas:write` | Custom sizes are `PATCH .../quota`, whose permission is `quotas:write` (docs/14); the named tiers are the namespace's PATCH (`namespaces:write`) |
| The sizes are the catalog's tiers of the namespace's environment (`GET /api/v1/tiers`), the Tier filter the catalog's tier names, and the custom fields take the catalog's `custom` min, max and step | The mockup's sizes and bounds are its sample. The browser refuses a value outside them, and so does the API |
| The Cluster filter lists `GET /api/v1/clusters` | The mockup lists the clusters of its sample rows |
| A suggestion shows its cluster and why it matched | `Suggestion` has the name, the cluster and why; no environment, team or tier |
| The lock says "{request} holds this namespace in cmapi" and "409 change-pending" | The row has the request's ID only, and the API's code for a held namespace is `change-pending` (`cmapi/src/cmapi/core/db/repo.py`) |
| The 202 shows the request's ID, status, cluster, namespace, approval rule and remaining approvals, and links | The answer of the API, not the mockup's sample body |
| The export has a Download button: the file of the API's CSV | A person needs the file. The callout and the first rows are the mockup's |
| A page size change keeps the first namespace in view only when sorted by name; another sort starts at the first page | The API places a page by name only (`startsWith`) |
| An address that names a namespace (`#quotas?ns={cluster}/{name}`) opens on the page that starts with it | So that a shared link shows the namespace |
| The change form is shown only to a person with `namespaces:write` | docs/02: the portal shows only the actions that a person can take |
| The detail shows a "Protected" label (a lock) and "cmapi refuses a delete request for this namespace (422 namespace-protected): {protectedBy}." to everyone, from the API's `protected` and `protectedBy` of `GET .../namespaces/{ns}`; with an expiry, "Its expiry will not delete it: the delete after its grace is held while it is protected." (#366) | The mockup has no protection and no delete. The API decides which labels protect (approval-rules.yaml), from Git, the input of a delete. "A delete request": no Kyverno rule reads the label, so a delete outside cmapi is not stopped |
| An operator in the namespace's environment who may change it has "Protect from deletion", or "Remove protection" (warning), which opens a dialog: what the request does, a Justification, the plan's If-Match check and approval, then "Submit request". The body is `{"labels": {"cmapi.net/protected": "true"}}` or `null` to remove, with the justification, If-Match and one Idempotency-Key; a 412 reads the namespace again and plans again. Removing names what still protects (`do-not-delete=true`). The 202 is a status message with "Open at current step" (#366) | A button and a confirmation, not a switch: the change is a request that may wait for an approval (removing adds one approver-platform approval, `sensitiveKeys`). The body names the label only, so the control cannot carry another change |
| "Searching…" in the type-ahead while the matches load, and "The matches did not load." for a failed one | The mockup's model cannot wait and cannot fail |
| Plan change asks cmapi again each time, also on the change that is planned: the plan of the dry run before is not reused (#527, #1016) | The mockup plans in the browser; cmapi's plan moves with Git, capacity and the lock |
| A plan of the change form, or of the protection dialog, made while the browser is offline is held, not sent: in place of "Planning…" the page says "The browser is offline: this plan waits for a connection, and is sent when the browser is online again.", no plan is shown, Submit change sends nothing and the dialog's Submit request stays off; the held plan is sent once when the browser is online again (#1016) | TanStack Query's network mode `online`, the portal's: "`paused`: The query is not executing - it is `paused` until you have connection again", and "Paused queries will then continue to run once you re-gain network connection." The mockup's model is never offline |

### Where the portal's Service accounts card differs from the mockup

Stories #23 and #24, built from the owner's approved round of 2026-12-02 (PR #906; decisions D1 to D3 below). The card is
`src/portal/ServiceAccountsCard.tsx` on the API, rendered by `src/components/serviceAccounts.tsx`, the same components the demo
build renders the mockup's `qsa` with, so the parity test holds both to the mockup. Its workflow, step by step, heads
`ServiceAccountsCard.tsx`. `tests/api/portal.test.mjs` checks 23-L, 23-S, 23-P, 23-C, 23-R, 23-G, 23-U, 23-D, 23-E, 23-K, 23-F, 23-A, 23-W,
23-H, 23-B, 23-6, 23-V, 24-T, 24-C, 24-R, 24-D, 24-P and 24-E prove it on the stand-in, which answers as the routes do (`tests/api/standin.mjs`, `serviceAccountsOf`).

| Action or view | Where the mockup puts it | Endpoint | Permission, in the object's environment | Offered when | Refusals the mockup shows, in the API's words |
|---|---|---|---|---|---|
| List a namespace's ServiceAccounts | The Quotas tab's namespace detail, a "Service accounts" card under Delete namespace | `GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts`, one call: each item carries its `grants` and `sccs` (the owner's D1, 2026-12-02) | `objects:read` | With objects:read in the environment. Only a ServiceAccount that cmapi manages (`managed`) has actions. The platform's (default, builder, deployer) and one made by hand are listed and left alone | 503 `cluster-unreachable` (never an empty list) |
| Create service account | The card's primary button, then a form built into the card: Name, the governed keys (`cmapi.net/team`, `cmapi.net/team-dl`, filled from the namespace), Justification; Check (dry run), then Submit request | `POST .../serviceaccounts` with `Idempotency-Key`, no `If-Match`; the check is `?dryRun=true` | `serviceaccounts:write` | The person holds it in the environment and no open request holds the namespace | 422 `reserved-serviceaccount`, 409 `serviceaccount-exists`, 409 `serviceaccount-exists-unmanaged`, 422 `policy-violation` "Metadata refused" (`missing_required_key`, `invalid_value`, `invalid-team-dl`), 409 `change-pending` |
| Add role grant | A managed row's kebab menu: Kind (ClusterRole or Role), the role's name, Justification; Check (dry run), then Submit request | `POST .../serviceaccounts/{sa}/grants` (`kind`, `name`) | `grants:write` | As Create | 422 `validation-failed` (a name the RBAC API refuses); 422 `policy-violation` with `not_allowlisted` (cluster-admin), `role_not_found` or `role_unsafe`; 409 `grant-exists`; 409 `change-pending`. The ClusterRole allowlist is view, edit and admin (the owner, 2026-12-02); admin adds one approval (`when: '"admin" in clusterRoles and action != "remove"'`) and its plan says its risk |
| Add SCC grant | The same menu: the SCC's name, Justification; Check (dry run), then Submit request | `POST .../serviceaccounts/{sa}/scc` (`scc`) | `grants:write` | As Create. anyuid adds one approval (`when: scc == "anyuid" and action != "remove"`) | 422 `validation-failed` (not a DNS-1123 subdomain); 422 `policy-violation` with `not_allowlisted` or `scc_role_unusable`; 409 `grant-exists` |
| Remove a grant or an SCC grant | The ✕ on a managed grant's label; a confirmation in the card with its dry run | `DELETE .../serviceaccounts/{sa}/grants/{grant}`, `DELETE .../serviceaccounts/{sa}/scc/{scc}`, with `If-Match` (the namespace's ETag) and `Idempotency-Key` | `grants:write` | As Create | 412 `precondition-failed`, 428 `precondition-required`, 409 `change-pending` |
| Delete service account | The menu's last item, in the danger style; a confirmation in the card (no typed name) that lists the grants that go with it and says its tokens stop working | `DELETE .../serviceaccounts/{sa}` with `If-Match` and `Idempotency-Key` | `serviceaccounts:write` | As Create | 412 `precondition-failed`, 409 `change-pending` |
| Issue token | The menu's "Issue token"; a panel in the card: lifetime (10 min, 1 hour by default, 8 hours, 24 hours), optional audiences; the token shown once in a read-only field with Copy | `POST .../serviceaccounts/{sa}/tokens` (`expirationSeconds` 600 to 86400, `audiences`); no `Idempotency-Key`, no dry run; the answer has `Cache-Control: no-store` | `serviceaccounts:token` (requester, operator, admin) | A managed ServiceAccount, and `sa-tokens` is not turned off in the environment (off in prod, docs/02's example). Offered while a request holds the namespace: a token is not a change request | 422 `validation-failed` for invalid audiences, 422 `plugin-disabled`, 422 `serviceaccount-not-managed`, 422 `token-issuer-not-bound`, 422 `token-issuer-not-imported`, 503 `token-issuer-unavailable` |

The ServiceAccount actions (#23, #24) confirm in the card, never with `window.confirm`. A create or a grant has Check (dry run)
and Submit request, which stays `aria-disabled` until a check passes and again after any change of the form; the portal's own
checks (an empty or invalid name, a missing governed key) send nothing and say "The check did not run. Fix these:". A removal
and a delete show their dry run in the confirmation and confirm with the action's verb; the delete uses the danger style and
needs no typed name (the owner's rule: the typed name is for irreversible cluster deletes only). The token is shown once, in a
read-only field with Copy; the page keeps it only while the panel is open, and says when the browser refuses the copy. The
mockup's token is the sample text "mockup-sample-token · not a credential", never a real or token-shaped value. The owner's
decisions on the round (2026-12-02): the list answer carries each row's `grants` and `sccs` (one call); the role and SCC
fields are free text that the dry run refuses with the allowlist named; the token's lifetime is four presets (10 min, 1 hour by
default, 8 hours, 24 hours); and a ServiceAccount may be granted view, edit or admin in its namespace, admin with one more
approval and its risk in the plan. The shipped rule adds one approval from `approver-platform`. This mockup calls its sample platform group `platform-leads`.

| Difference | Why |
|---|---|
| A row's menu is PatternFly's actions column: a plain `MenuToggle` ("Actions for <sa>", `aria-haspopup="menu"`, `aria-controls` while open) and a `Dropdown` appended to the document's body; the mockup opens it in a row of its own under the ServiceAccount | The mockup's own note: the table's scroll box would clip a menu over it, and "PatternFly puts its menu in the body for the same reason". PatternFly's table guidelines: "keep the action in the row's kebab/options menu" and "always … in the final column". `tests/parity-read.mjs` reads the open menu as text and leaves the mockup's menu row out of the table's rows |
| The table's rows stack below PatternFly's `lg` breakpoint (62rem), as the Namespaces tab's do | At 820 px the six columns are wider than the card; in a scroll box of its own, a row's kebab, focused at the right, scrolled the names out of view (check 23-V measures the box) |
| The kebab's ⋮ and a grant's ✕ are PatternFly's icons, named by their `aria-label`; the mockup's glyphs are `aria-hidden` | The glyphs are decoration of buttons that `aria-label` names (the mockup's markup marks them so since this pull request) |
| `managedBy: other` of the API reads "by hand", as the mockup's dataset calls it (#920) | The API's `other` is "made outside cmapi, by hand or by another tool"; the words are the mockup's |
| Create service account: the governed keys are the required keys of `GET /api/v1/metadata-keys` that the requester sets (not those cmapi derives), labelled "<title> · <kind> <key> (required)" and filled from the namespace in Git. Each hint is "Filled from the namespace; you can change it. The same rule as the namespace's <kind>.", and one line under them says "The keys and their rules are this instance's (GET /api/v1/metadata-keys)." | P1 of #479: no key of a company in the portal's code. On the reference instance the fields are the mockup's Team and Team DL; the mockup's second hint joins the two sentences |
| The portal's own checks put each problem under its field (`aria-invalid`) and in the "The check did not run. Fix these:" alert, as a list | PatternFly's form guidelines: "Default to presenting error states on a form using field level errors whenever possible" |
| After a passing check, the list names what the dry run checked (a 200 means each passed: the routes refuse otherwise), "Labels and annotations" lists the plan's `metadata`, and the approval is the plan's: its rule, its reasons and `selfApproval`. The file is each file the plan changes, "From the dry run: <path> (added)", not "(one document added; nothing else in the folder changes)" | The API's plan: a create also changes namespace.yaml, whose `cmapi.net/token-serviceaccounts` lists the ServiceAccounts for the token issuer (#24) |
| "On the dev allowlist" notes "access.yaml clusterRoles" (or "sccs") without the list | The portal does not read access.yaml; a refusal names the list in the API's words (D2) |
| "admin: its risk" is said from the request (ClusterRole admin), beside the plan's approval, which names the rule that adds one. It reads the mockup's sentence, "admin can create Roles and RoleBindings in this namespace outside Git" | The owner, 2026-12-02: admin "with one more approval and its risk in the plan". Kubernetes' user-facing roles: admin "allows read/write access to most resources in a namespace, including the ability to create roles and role bindings within the namespace". No clause about drift: `GET .../namespaces/{ns}/drift` covers only what cmapi creates, the objects of Git's folder (`core/plan_read.py`, `read_plan`), and reports no Role or RoleBinding cmapi did not create (the owner's decision 28, 2026-12-04; #973) |
| A removal plans at once, and its confirm stays `aria-disabled` until that dry run passes ("Checking…" meanwhile). Its list is the caller's permission and roles from `/me`, "If-Match matches the ETag" with the plan's etag, "Removes RoleBinding …" for each grant cmapi wrote (the list's `managed` grants), each warning of the plan (`binding-kept`), and the approval | The mockup's removal is always planned; the API's can be refused or held |
| A check of a create, a grant or an SCC grant, or a removal's plan, made while the browser is offline is held, not sent: the panel's live line says "The browser is offline: this check waits for a connection, and is sent when the browser is online again.", the confirm's status says "This check is waiting for a connection. <confirm> stays off until it passes.", the pass of a check before is not shown, and the confirm stays off until the held check is sent, once, when the browser is online again, and passes (#1016) | As the Quotas round's confirmations of #1013: TanStack Query's network mode `online` holds a query made offline ("`paused`: The query is not executing - it is `paused` until you have connection again") and continues it online. The mockup's model is never offline |
| A 412 or 428, of a removal's dry run or of its confirm, reads the list again and plans the removal on the new etag; the confirm keeps its Idempotency-Key | docs/04, If-Match; the key belongs to the removal (plugins/namespaces/router.py, `_replay` compares the body) |
| A refusal at submit keeps the panel's actions, so the person can confirm again; a 5xx or a lost answer says "Not submitted" and that the same submit can be sent again | The mockup's model has two answers per action and a "Mockup only" switch between them |
| No "Mockup only: show the …" buttons. "Open at current step" follows every 202 to the Workflow tab | The mockup's buttons switch its sample answers; it opens its one example scenario |
| "Read only for <username>" names the 403's code ("forbidden", or "environment-forbidden" when the person holds the permission in another environment), not its detail | The detail is the API's text; the page reads `/me` |
| Issue token is offered where `GET /api/v1/admin/plugins` (clusters:read) says sa-tokens is on in the environment; a caller who cannot read it is offered it, and the API's 422 plugin-disabled shows. The foot line drops "(docs/02's example)" | The mockup reads its sample plugins.yaml |
| The token is a read-only `TextInput` and a "Copy token" `Button` in an `InputGroup`, with the result as a status line, not PatternFly's `ClipboardCopy` | `ClipboardCopy` 6.7.0 calls `navigator.clipboard.writeText` without waiting for it and then always shows "Successfully copied to clipboard!"; the mockup says when the browser refuses (writeText rejects with `NotAllowedError`, and there is no Clipboard API outside a secure context) |
| The token lives in its panel's state only (`useIssueToken`), never in Query's caches, storage, the address or a log; Done, Cancel, another panel or leaving the namespace drops it | Skill rule: "Show a new token one time, then drop it from memory. Do not keep it in the Query cache." RFC 9111, no-store |
| A token refusal other than the audiences' shows the API's detail; a 503 is "No token issued." with Try again | The mockup has the two refusals of its sample |
| Loading, empty ("No ServiceAccount in <ns> on <cluster> yet."), forbidden ("You do not have permission to see the service accounts.") and error ("The service accounts did not load.", with Try again; 503 cluster-unreachable is never an empty list) | The mockup's model cannot wait or fail |
| The card shows to a person with objects:read in the namespace's environment (`/me` `access.roles`), under the detail; the mockup's Delete namespace card above it is #150's and not built | docs/14: a role limited to some environments reads nothing elsewhere |
| A picked action moves the focus into its panel: Name, the role, the SCC, or the panel itself (a removal, a delete, a token); a write's answer and an issued token take the focus | The skill's success state, and WCAG 2.2, 2.4.3 |
| A panel that closes (Cancel, Keep grant, Keep service account, Done, Close) gives the focus back to the control that opened it: Create service account, the row's kebab (its menu item is gone with the menu) or the grant's ✕; when that control is no longer on the page, the card takes it (`tabIndex` -1). The mockup's model closes the section and leaves the focus where the browser puts it | WAI-ARIA APG, Dialog pattern: "When a dialog closes, focus returns to the element that invoked the dialog unless either: The invoking element no longer exists. Then, focus is set on another element that provides logical work flow." Check 23-F |
| The panel's Checking… line, its note and the token's answer are each said in a `role="status"` region that is in the panel from its first render, empty until there is a message (`.cp-live`); a token that the API did not answer ("No token issued.", Try again) is in the same region. The mockup's `role="status"` callout comes with its message | WCAG technique ARIA22, test 1: "Check that the container destined to hold the status message has a role attribute with a value of status before the status message occurs." PatternFly, Alert accessibility: "Ensure the alert group exists in the DOM on page load when one is intended or expected to be rendered." Checks 23-A and 23-B |
| While a submit is in flight the form's fields are read-only, a change of the form is not taken and Check (dry run) sends nothing | The answer belongs to the form that was sent: a change or a check in flight would hide the 202 of a request that then holds the namespace. The mockup's model answers at once. Checks 23-W and 23-H |
| The 200 of Issue token says the lifetime and audiences of the call that was sent, not the form's, which can change while it is in flight; when the expiry is more than five minutes earlier than the lifetime asked, "Valid until <expiry> (the cluster granted less than the <lifetime> asked)" replaces the mockup's "Valid for <lifetime>" | k8s.io/api authentication/v1, TokenRequestSpec.ExpirationSeconds: "The token issuer may return a token with a different validity duration so a client needs to check the 'expiration' field in a response." The five minutes allow for the browser's clock. The mockup's model grants what was asked. Check 24-E |
| Until `GET /api/v1/admin/plugins` answers, Issue token is not offered and the foot line does not say that plugins.yaml turns sa-tokens off | The page has not read plugins.yaml yet. Check 24-P |

The owner's decisions on the round (2026-12-02): D1, the list answer carries each row's `grants` and `sccs` (one call); D2, the role
and SCC fields are free text that the dry run refuses with the allowlist named; D3, the token's lifetime is four presets (10 min,
1 hour by default, 8 hours, 24 hours).

New state in the model for #23 and #24: `saMenu` (the ServiceAccount whose kebab menu is open) and `saAct` (the open panel: its
action, ServiceAccount, grant, fields, and whether it was checked, sent or refused). New datasets: `PLATFORM_SAS`, `SA_HAND`,
`NS_ROLES`, `SA_ALLOW`, `SA_TOKENS_OFF`, `TOKEN_LIVES`, `SA_CREATE_RULE`, `SA_SELF`; `ROLE_PERMS` gains `objects:read` for every
role, and `serviceaccounts:write`, `grants:write` and `serviceaccounts:token` for the requester and the operator. A nonprod Workflow
scenario, "ServiceAccount · dev", follows the sample create (payments-ci in payments-dev, by ola: Open at current step); any other
nonprod create opens it as the example ("View ServiceAccount · dev example").

### Where the portal's Clusters and Access tabs differ from the mockup

Stories #15, #21 and #26, built from the owner's approved round of 2026-12-03 (PR #936; decisions 24 and 25). The tabs are
`src/portal/ClustersTab.tsx` and `src/portal/AccessTab.tsx` on the API, drawn by `src/components/clusters/` (`ClustersView`,
`AccessView`, and the table, offer and confirmation of `parts.tsx`), the same components the demo build draws the mockup's `cl`
and `ac` with, so the parity test holds both to the mockup. Each tab's workflow, step by step, heads its file. The hooks are
`src/api/hooks/clusters.ts`; `tests/api/portal-clusters.test.mjs` checks CL-L, CL-H, CL-D, CL-C, CL-P, CL-O, CL-S, CL-N, CL-LN,
CL-A, CL-SC, AC-L, AC-G, AC-D, CL-X, CL-T and CL-API prove it on the stand-in, which answers as the routes do
(`tests/api/standin-clusters.mjs`).

| Action or view | Where the mockup puts it | Endpoint | Permission, in the cluster's environment | Offered when | Refusals shown, in the API's words |
|---|---|---|---|---|---|
| The clusters list | The Clusters tab, first card, a row per cluster with Open | `GET /api/v1/clusters`; each row's Delivery is its `delivery.mode`, from configuration, with no call per cluster (#968) | `clusters:read` | Always | A cluster that does not answer keeps its row, "unreachable since HH:MM", and its mode |
| Import and health | The open cluster, "Import and health · <cluster> · <env>" | `GET /api/v1/clusters/{cluster_id}`, `GET .../health` | `clusters:read` | Always | Its findings; nodes "unknown: <the API's detail>" |
| Probe now | The same card; a confirmation in it | `POST /api/v1/clusters/{id}:probe`: no dry run, no Idempotency-Key | `operations:run` | The permission in the environment | 429 `rate-limited`; off: 403 `forbidden`, or 404 `cluster-not-found` for a role limited to other environments (routers/me.py `probe`) |
| Delivery | "Delivery · <mode>", the mode from the cluster's `delivery.mode` | `GET .../{cluster_id}/sync` | `objects:read` | Always | `not-applicable` (apply); 503 `cluster-unreachable` shown as its state under the cluster's mode, never as no Application |
| Capacity snapshot | "Capacity snapshot · <cluster>": by scope, and today's commitment by hour | `GET .../capacity`, `GET .../capacity/history?scope=cluster&resolution=1h&from=<today 00:00Z>` | `capacity:read` | Always | "No fresh snapshot" when it is stale, incomplete or none |
| Run snapshot now | The same card; a confirmation in it | `POST .../capacity/snapshots:run`: no dry run, no key | `operations:run` | The permission in the environment | 422 `plugin-disabled`; off: as Probe now |
| Namespaces on the cluster | "Namespaces on <cluster>", a search and Open in Quotas | `GET .../{cluster_id}/namespaces?q=&limit=10` | `objects:read` | Always | None |
| Adoption scan | "Adoption scan · <cluster>": the candidates, the skipped, Scan for adoption | `GET .../adoption/candidates`, `GET .../adoption/skipped`; `POST .../adoption:scan`, `dryRun=true` first, then `dryRun=false` with the Justification and one Idempotency-Key | `namespaces:write` to read; `adoption:write` to scan | The lists to a holder of `namespaces:write`; the scan on a cluster with candidates | A candidate refused by its plan (`namespace-not-adoptable`); 400 `idempotency-key-required`; 409 `idempotency-replay`; 503 `cluster-unreachable` |
| Access lists | The Access tab: cluster chips, ClusterRoles · ClusterRoleBindings · SCCs · Users · Groups, the filter. Each object as it is, a binding with who made it: no Findings column, and no mark on an object that cmapi did not create, an SCC's Privileged included (the owner's decision 29, #986) | `GET .../clusterroles`, `/clusterrolebindings`, `/sccs`, `/users`, `/groups`, with `q` and the API's cursors | `objects:read` | Always | 503 `cluster-unreachable`: "The cluster did not answer", never an empty list |
| A subject's grants | Show grants, then the subject and every grant with its path | `GET .../users/{name}` and `/bindings`; `GET .../groups/{name}` and `/bindings` | `objects:read` | Always | 404 `object-not-found` for the subject: its grants are still listed |
| Find a person | "Find a person", then their grants | `GET /api/v1/directory/users?q=` (from 2 characters), `GET /api/v1/directory/users/{username}`, then `GET .../users/{username}` on the cluster | `objects:read` | From 2 characters | The employee ID to an operator only; 404 for their User: "has no User on <cluster> yet" |

| Difference | Why |
|---|---|
| The capacity history call carries `from=<today 00:00 UTC>`; the footnote keeps the mockup's words | "Commitment by hour · today": the API's default span is seven days (`plugins/capacity/router.py` `_span`), so the page asks for today and shows every point of the answer |
| A snapshot that is incomplete or missing reads "No fresh snapshot" with the API's `detail`; a stale one has the mockup's sentence, "older than two intervals" from `staleAfterSeconds / intervalSeconds` | The mockup has the stale case only |
| Run snapshot now answered `queued: false` reads "202 Accepted · already queued" | The worker's queue keeps one pending run per cluster (`JobRepo.enqueue`); the mockup has the first run only |
| The scan's plan names each candidate's `problem` as "<code>: <detail>", without a status | `AdoptionScanProblem` carries the code and detail only; the mockup's sample adds a status |
| Open adoption requests sends `namespaces`: the candidates whose plan passed in the check on the page; with no plan that passed it stays off ("The check did not pass") | The send opens what was checked, as every other write of the portal sends the plan on the page; the scan of every candidate could open one the check never planned |
| The off reasons are the API's own sentences, built from `/me` as `core/authz.py` writes them: 403 `forbidden` when no role grants the permission, 403 `environment-forbidden` when a role grants it elsewhere, and 404 `cluster-not-found` for `:probe` and `snapshots:run`, which hide a cluster outside the caller's environments | Decision 24: every action gated by its own permission in the object's environment. The mockup's sample person has all-environment roles, so it shows the 403 only |
| A card whose read permission the person lacks in the cluster's environment says "Not shown: <permission> is not granted" and what the API answers, as the mockup's adoption card does; its call is not sent | Decision 24. The mockup's people hold every read permission but `namespaces:write` |
| Words for loading ("Loading clusters…", "Loading the cluster…", "Loading the delivery…", "Loading the snapshot…", "Loading the namespaces…", "Loading the candidates…", "Loading the list…", "Loading the grants…", "Searching…", "Loading the person…"), forbidden ("You do not have permission to see …") and error ("… did not load." with Try again) | The mockup's model cannot wait or fail |
| A confirmation's busy line ("Sending…", "Checking…") and a lost answer's note ("No answer": the same call can be sent again; the scan keeps its key) | As the Service accounts card's; the mockup answers at once |
| No "Mockup only: show the …" buttons | They switch the mockup's sample answers |
| An Access list longer than one page of the API (50) has Previous and Next; the range is the API's page ("1–50 of 61") with the listed kind's watch | The list contract (docs/01, Lists); the mockup's lists fit one page |
| "What it allows" of a ClusterRole is written from its `rules`: "<verbs> on <resources> <names>", "every non-resource URL", "(aggregated)" | The API gives the rules; the mockup's sentences are its sample's |
| A user or group with no object on the cluster still shows its grants, with "<cluster> has no User <name>; the grants that name it are listed" | identity_read: "The name need not be a User object: a binding can name a person who has not logged in yet" |
| A found person whose User is not read yet, or whose read failed, says so under the person ("Looking for …", "… did not load: …") | The mockup reads its sample at once |
| The row buttons are named "Show grants: user pdoe" and "Open in Quotas: payments-dev", in the mockup too (changed by this build from "Show the grants of user pdoe" and "Open payments-dev in Quotas") | axe `label-content-name-mismatch` (serious) on the built tab: WCAG 2.2, 2.5.3 Label in Name, "the name contains the text that is presented visually". The visible words come first, then what tells the rows apart |
| The open cluster and the Access tab's cluster and kind are in the address (`#clusters?cluster=CRC`, `#access?cluster=CRC&view=groups`) | So that a shared link shows the same cluster |
| A confirmation takes the focus when it opens (the Justification for the scan), its answer takes it when it comes, and Close or Cancel gives it back to Probe now, Run snapshot now or Scan for adoption; Close of a subject's grants gives it back to the button that opened them: the row's Show grants, or Find a person's "Show <name>'s grants" (reviewer 1 of #981 found that it went to the row) | WAI-ARIA APG, Dialog pattern: "When a dialog closes, focus returns to the element that invoked the dialog". The note and the answer are said in a `role="status"` region that is in the panel before them (WCAG technique ARIA22) |

### Where the portal's Admin tab differs from the mockup

Story #26 (the Admin tab and the Policies tab's Bundle on each cluster card) and story #27 (the KPIs tab's Reports card), built
from the owner's approved round of 2026-12-03 (#936; decision 24, answer 4: the tab shows to everyone with `clusters:read`, each
card and action gated by its own permission; decision 25: the screens approved as shown). On the API: `src/portal/AdminTab.tsx`
(its workflow, step by step, heads the file), `src/portal/admin.ts`, `ReportsCard.tsx` and `BundleCard.tsx`, with the hooks of
`src/api/hooks/admin.ts`. They render through `src/components/admin/AdminCards.tsx` and `RoundPanel.tsx`, which the demo build
draws from the mockup's `adminView()`, `reportsView()` and `bundleView()`, so the parity test holds both to the mockup
(`tests/parity-admin.mjs`). `tests/api/portal-admin.test.mjs` checks A-F, A-T, A-W, A-S, A-L, A-I, A-R, A-P, A-O, A-C, A-G, A-E,
R-K, B-1, A-6 and A-V prove it on the stand-in, which answers as the routes do (`tests/api/standin-admin.mjs`).

| Action or view | Where the mockup puts it | Endpoint | Permission | Offered when | Refusals shown, in the API's words |
|---|---|---|---|---|---|
| This instance | The Admin tab's first card | `GET /api/v1/version`, `GET /api/v1/admin/integrations` | none; `clusters:read` | Always: the tab needs `clusters:read` | The card's states |
| Plugins | Beside it | `GET /api/v1/admin/plugins` | `clusters:read` | Always: every plugin the API lists (21 on this build), the core parts first | A plugin off in an environment ("off in prod"), or not enabled ("off") |
| Reload rules | "Reload the rules" | `POST /api/v1/admin/reload`: no dry run, no Idempotency-Key | `admin:reload` (cmapi-admin) | `/me`'s `access.permissions` holds it; else the button is off with the API's 403 | 409 `reload-needs-restart` with its `files`; 422 `config-invalid`; 403; 429 |
| Pause or resume auto-approval | "Auto-approval", with a reason | `GET /api/v1/admin/auto-approval`; `POST …/auto-approval:pause`, `:resume` with `{reason}` | `requests:read`; `approvals:pause` (cmapi-admin) | As Reload | 422 `validation-failed`; 429 `rate-limited`; 403 |
| Operations and one run's steps | "Operations": the runs, Open, the selected run's steps | `GET /api/v1/operations?limit=25` (by cursor), `GET …/operations/{operation_id}` | `operations:run` | The card shows to a holder of `operations:run`; the others see "Not shown: operations:run is not granted" and no call is sent | 403 `environment-forbidden` of a run elsewhere: the list leaves it out |
| Start tiers-rerender, cluster-onboard | The Start chips, then the template's parameters | `POST /api/v1/operations` with an Idempotency-Key | `operations:run` in each environment the run names | `operations:run` | 400 `idempotency-key-required`; 403 `environment-forbidden`; 409 `idempotency-replay`; 422 `validation-failed`, `environment-not-served`, `tier-unknown`; 503 `operations-engine-unavailable` |
| Start reconcile | The Start chip; no parameter | `POST /api/v1/operations` with `{"template": "reconcile", "parameters": {}}` | `operations:run` and `approvals:pause`, each in every environment (`scope: instance`) | A role of every environment grants both (cmapi-admin); else the chip is off with the API's 403 | 403 `forbidden` "Missing permission approvals:pause in every environment: …" |
| Cancel operation | Under the steps of a run that has not ended | `POST /api/v1/operations/{operation_id}:cancel` | `operations:run` | The run is Pending or Running and no cancel is asked | 409 `invalid-transition` ("op-… ended Succeeded") |
| Recent commits | "Recent commits · cluster-configs" | `GET /api/v1/admin/git-log` | `reports:read` | The lines to a holder; the others see "Not shown: …" and no call is sent | 502 `git-unavailable`: an error with Try again |
| Reports | The KPIs tab, its last card | `GET /api/v1/reports/kpis?month=`, `/reports/namespaces?createdSince=30d&limit=25`, `/reports/quota-efficiency?sort=efficiency&limit=10`, `/reports/unmanaged-namespaces` | `reports:read` | The KPIs tab needs `reports:read` | 404 `object-not-found` for a month with no export; a value not measured is null; a cluster not read is "not measured" with why |
| Bundle on each cluster | The Policies tab, after Clusters, closed at first | `GET /api/v1/policies` | `objects:read` | Always, with its count while closed | A cluster whose policies are not known: its state and "—", never zeros |

| Difference | Why |
|---|---|
| No confirmation here has Check (dry run) | None of these calls has a dry run: each answers 400 `dry-run-not-supported` (`core/docs.py`, `refuse_dry_run`). The mockup's specs set none; only its shared panel holds the button |
| "Hash in use" reads "—" until a reload answers on this page; then each file's hash of `ReloadView.hashes`, and "absent" for a file that is not there | No read of the API gives the hashes without a reload (#969). The files' two lists are in `src/portal/admin.ts`, held to `core/reload.py` by check A-F |
| Delivery reads "{mode} by default · syncSignal {default} every {pollInterval}", with no cluster's own mode | `GET /api/v1/admin/integrations` names no cluster's delivery; the mockup's "· OCP_GF15: apply" is its sample `DELIVERY` |
| Instance is config.json's instance and the environments of the integrations' `policy` (those the instance serves) | The API's words; the mockup's are its sample `INSTANCES` |
| A plugin that plugins.yaml does not enable reads "off", its version "—" | The API lists it with `enabled: false` and `version: null`; the mockup's sample enables every plugin |
| A reload of files that did not change: "200 OK · unchanged" and "No file changed: the files are the running ones." | `outcome: unchanged` (`ReloadView`); the mockup's sample always reloads |
| The 409's sentence names the problem's `files`; a 422 `config-invalid` says "Nothing changed: the running rules stay." with the problem under it | The API's extension members (`routers/admin.py`, `reload`) |
| reconcile's reason when it is off quotes the API's 403 of a run of the whole instance, "Missing permission approvals:pause in every environment: this operation acts on the whole instance or on a cluster with no environment"; the mockup quotes the 403 of a permission held nowhere | `routers/operations.py`, `_require` with no environment; check A-W holds the words. An operator of some environments only is off too: the run needs `operations:run` in every environment |
| The start's hints: tier from `GET /api/v1/tiers` ("small, medium or large"); environments from the served ones; cluster-id "an imported cluster: the ID that its import Secret's cmapi.net/cluster-id names" | No sample cluster in the portal's code (the mockup's OCP_GF9; P1 of #479); the words of `ops/templates/cluster-onboard.yaml` |
| The runs page by cursor, 25 a page, with ‹ Previous and Next › when there is more than one page | The list contract; the mockup lists its few samples |
| Parameters list every parameter the API stored, defaults too ("· batchSize: 20 · maxOpenPerCluster: 5"); Outputs are the step's `note`, else each output | `OperationSummary.parameters` holds "the parameters it was started with, with their defaults"; `OperationStep.outputs` is an object |
| The phases' tones: Pending and Stopped none, Waiting info, Error and Failed danger | The API has more phases than the mockup's sample |
| A locked confirm is `isAriaDisabled` and its status line says what it needs ("Before Pause auto-approval: Reason: say why."); the mockup's "Not sent. Fix these:" after a click on it is not reached | PatternFly's `isAriaDisabled` keeps the button focusable and stops its click, as in the Service accounts card |
| A lost answer keeps the question, with "No answer" and "Nothing is known to have changed: confirm again to send the same call."; a start sent again carries the same Idempotency-Key, so the API starts it once; once the API answered it, the same template and parameters confirmed again are a new run with a new key (check A-O) | The request actions' words (#922); `start_key`: "The same caller retrying the same body with the same key gets the original request in its current state" |
| A run that has not ended is read again at 5-second intervals, its row and its steps, until it ends; a page whose runs all ended is read no more (check A-N) | The mockup's runs are samples that do not move. `GET /api/v1/operations/{operation_id}` is "the status of record of one operation" and nothing pushes a step's change to the page; the interval is the Workflow tab's for an open request (`FOLLOW_MS`) |
| Auto-approval reads "Not shown: requests:read is not granted", with no switch and no call, to a person whose roles hold `clusters:read` and not `requests:read` (a site's own role of authz-roles.yaml; check A-L). The tiers of the start's hint are read only by a holder of `operations:run` and `objects:read` | Decision 24, answer 4: each card by its own permission. Every built-in role with `clusters:read` holds `requests:read` (`core/authz.py`, `_VIEW`), so the mockup has no such person |
| A refusal ends the question with Close: "{status} {code} · not sent", the mockup's sentence for its codes or the API's detail, and the problem as the API sent it. No "Mockup only" buttons | The mockup's switch shows its two sample answers |
| An opened confirmation takes the focus (its first field, or itself); its answer is said in a live region that is there from its first render and takes the focus; Close, Not now, Cancel and Keep it running give the focus back to the control that opened it, or to the Operations card when Cancel operation is gone | WCAG technique ARIA22; the WAI-ARIA APG dialog pattern; as #934's review fixed the Service accounts card (checks A-R, A-P, A-C) |
| Each card has loading, an error with Try again, and on a 403 "Not shown: <permission> is not granted" with the API's detail | The mockup's model cannot wait or fail |
| Reports: a null value reads "null: not measured"; Scope reads "instance" or "cluster CRC"; Source is `GET /api/v1/admin/kpi`'s `source` of that KPI | `KpiExportItem` has no source; the mockup's sources are its sample metric names |
| Reports: "No month is exported yet" and "The worker exports a month after it ends." when none is; a month that fails keeps its chips | The API's `month: null`, and the words of its 404 |
| Reports: the namespaces created 25 a page and the quota efficiency 10, the least efficient first, each with its pager when longer | The list contract; the mockup lists ten efficiencies and every creation of its sample |
| Reports follows the KPI cards: the portal has no Dashboards card (above). Its "Not shown: reports:read is not granted" never shows, because the KPIs tab needs `reports:read` | The tab's permission |
| Bundle: the pill is the API's `hashState` (current, drift, behind, unknown, off); Missing and Differing name the API's lists, with "and N more" past the 20 it names; Reports is the Clusters section's state words | `GET /api/v1/policies` (`PolicyBundleCluster`) |

### Where the portal's KPIs tab differs from the mockup

`GET /api/v1/admin/kpi` gives each api and worker process that sampled itself, with its CPU rate between its last two samples,
the database, and every KPI of `docs/17-kpis.md` over the last 30 days with its result against the target. #147 and #311 built
them; what is left is listed here.

| Difference | Why |
|---|---|
| One component card for each process that reports (`cmapi-api`, `cmapi-worker`, one per pod), and a `cmapi-capacity` card whose figures read "unavailable", with the API's reason (its jobs run in the worker) | `components` and `absentComponents` (#147). cmapi-capacity is not a process of this build |
| A component's line is its pod, the seconds the rates cover ("rates over the last 30 s", or "one sample, no rate yet") and when it was measured, not replicas, restarts and OOM kills | The API has no replica, restart or OOM figure: docs/17 moved restarts and OOM kills to the alert `CmapiPodRestarting` |
| Event-loop lag p99, Volume, Volume trend and Last backup read "unavailable" | No code measures them (docs/17: the event loop is an alert, and the volume and the backup come from outside cmapi; #897). "unavailable" is the mockup's word for a figure that nothing reports |
| The KPI cards are every KPI of docs/17, in its order, the p50 and p90 of the approval turnaround on two cards. The pill is the API's `result` in the mockup's words; a KPI not measured reads "unavailable" with the pill "tracked", as the mockup's "Backup freshness" does, and the API's reason under it ("Unavailable: …") | `kpis` has one row for each KPI, measured or not (#147), and the result against the target (#311). The reason says what would measure it |
| "Target: … (proposed)" | docs/17: no target is agreed yet; `targetStatus` says so |
| The lede names each component's memory, CPU and throttling, not the event loop, and "the service KPIs over the last 30 days", not "from the recording rules" | cmapi computes the KPIs from its database and the watch caches; no event loop is measured |
| The database's size is one figure, "Size", with the WAL; "Pools" is the answering process's pool | `sizeBytes` is the whole database, and the pool is the process's own |
| The database footnote says the figures are measured when the page asks | The API reads them on each call; no worker measures them every 30 s |
| No Dashboards card | No PersesDashboard ships in `deploy/` yet, and docs/17 says the dashboards are not proven on a cluster |
| The API's `unavailable` sentence is under the cards | It is how to read a null value |

### Where the portal's Expiration tab differs from the mockup

The list is `GET /api/v1/expirations` (#318). It reads `cmapi.net/expires-at` from the watch cache; the writes plan from Git
under `If-Match`. The PR of #318 records why the two agree.

| Difference | Why |
|---|---|
| The numbers of the lede (30, 180, 14, 7 and 1, 7) and the actions' limits come from the API's `rules`; the lede says "approver-platform approves" and ends at "an operator confirms" | `rules` is per environment (config/expiration.yaml). The approving group of the API is approver-platform, and the mockup's "platform-leads" is its sample. The prune confirmation is in Argo CD only in argocd mode |
| "Make permanent" says "adds approver-platform"; "Set a date" says "at most 30 days from today", and its date field takes tomorrow to 30 days out | The API's rules: `:set` takes a date at most maxExtensionDays away (`rules.py`, plan_set), not "within 180 days of creation" |
| "Today" is the API's `today`, not the browser's clock | The days left, the states and the plan are counted from the day the API plans from |
| A row past grace reads "-9 (grace over)" | The mockup's formula gives a negative count of grace days left |
| No "Extensions" row in the detail | The API does not count extensions yet |
| "Notices sent" is what the database records; no `expire_check` job sends notices yet, so it reads "none yet" | The job is not built (docs/08) |
| "Plan change" beside the Submit button, and the plan's checks "If-Match matches the current ETag" and "The plan writes cmapi.net/expires-at: {date}" (or "no cmapi.net/expires-at"), with the API's approval | As the Quotas tab: the person sees the plan of the API before anything is written. The mockup computes the approval in the browser |
| Plan change asks cmapi again each time, also on the change that is planned and on a change planned before another action was picked: no plan is reused from the cache (#527, #1016) | As the Quotas tab's change: Git, capacity and the lock move between two plans |
| A plan is no pass until it answers: while it is in flight the page says "Planning…"; made while the browser is offline it is held, not sent, and the page says "The browser is offline: this plan waits for a connection, and is sent when the browser is online again." Either way the plan before is not shown and the Submit button sends nothing; the held plan is sent once when the browser is online again (#1016) | TanStack Query keeps the last answer while it asks again, and its network mode `online`, the portal's, holds a query made offline ("`paused`: The query is not executing - it is `paused` until you have connection again") and continues it online. The mockup's model is never offline and answers at once |
| The lock is "Open request: {id}", "{id} holds this namespace in cmapi. One open request per namespace, so another change waits until it closes.", with "Open at current step" | The row has the request's ID only |
| The 202 shows the call, the request's ID and status, the date that the plan writes and the approval's rule and remaining approvals | The answer of the API, not the mockup's sample body |
| The footnote shows the call that the page sent, with its `limit` and `q`, and "today is" the API's day | The mockup's footnote is its sample |
| An address that names a namespace shows it when it is on the page; the search narrows the list to it | The list is sorted by urgency, and the API places a page by its cursor only |
| The change form is shown only to a person with `namespaces:write` | docs/02: the portal shows only the actions that a person can take |
| On an instance where no namespace can expire (the API's `rules` is empty), the mockup's prod callout, with "{instance} · never expires" and no sample rows | The mockup's prod rows name its sample policies and clusters |

### Where the portal's Policies tab differs from the mockup

The tab is `GET /api/v1/policies/results` and `GET /api/v1/policies/rejections?since=7d` (#302). The designs and their
arbitration are in `docs/reviews/2026-11-17-issue-302-policies/`.

| Difference | Why |
|---|---|
| "Pinned for this instance:" names the Kyverno CLI that the image pins and each environment's mode ("Kyverno v1.20.0; audit in dev, rnd"), from the API's `policy` object | The owner, #302: the tab shows the engine, each environment's mode and the pinned version. cmapi renders the bundle from its configuration and has no bundle tag |
| A Mode column (the configured mode; "audit (cluster: Deny)" when the cluster's copies carry other actions) | The owner, #302: a reader must know whether a Kyverno result was a warning (audit) or a denial (enforce). The mode is never guessed from fail or warn: Kyverno reports the fail of an unscored policy as warn |
| "Bundle running" is "current", or what is off ("1 missing, 3 differ", "N with other actions"), by `cmapi.net/policy-digest`; the head's pill says "off the bundle" | No bundle tag exists (design B, M8); a digest per rendered policy says whether the cluster runs what cmapi renders |
| Each cluster's state: ok, Kyverno not installed, no access to the reports, not imported, unreachable since, stale since, N rows not listed, off the bundle, loading, mode off, Kyverno off; the API's `stateDetail` under the table | The API's states (design A and B). The mockup's "breaker: 140 results dropped" needs Kyverno's breaker metric from Thanos, which cmapi does not read yet (deferred by the arbitration) |
| The clusters' footnote says what the states are, and that a cluster off the bundle is one whose policies differ from the render; it does not name CmapiPolicyBundleDrift | That alert is not built, and there is no tag to compare |
| "What it checks" is index.json's rule ("label cmapi.net/team: pattern"), or a hand-written policy's description | The bundle names what each rendered policy checks; the mockup's sentences describe its sample policies |
| The footnote of the policies is the hidden counts: results on namespaces that cmapi does not manage, of other policies, and of policies no longer on the cluster | Design B: what the caller does not see is counted, never named. The mockup's line on legacy ClusterPolicies is one case of "other policies" |
| A row's Policy cell has its rule ("rule prefix") | The owner, #302: Kyverno's findings with policy, rule and message |
| The rows page by cursor ("1–25 of 30 · by namespace", Previous and Next) | The list contract; the mockup shows its six sample rows |
| The refusals have a By column: the username only | The owner, 2026-11-17: a stored refusal shows the username, never the email, the employee ID or the justification, to anyone who can read that environment |
| A refusal's Detail lists each further finding as a line ("warning: <policy> <rule>: <message>"), and "(N times that day)" | Design B: Kyverno's findings beside cmapi's errors; one row per refusal per day |
| The stages are "plan (422)", "plan, warned" and "CI" | The API stores Kyverno's warnings on a plan that went on to a request as `warned` (design B, D7) |
| With `policy.engine: none`, an info callout "Kyverno is off on this instance" and the refusals only | The owner, #302 |
| No "Replay a policy rejection" | It opens a sample scenario of the mockup |
| Each section's toggle is PatternFly's expandable Card toggle beside the title, named by the title and its count; the page shown is a primary button | PatternFly's card accessibility (#537, `docs/reviews/2026-11-21-issue-537-policies-paged/decisions.md`). The mockup has a disclosure button in the heading and an outlined current page; the words, the order, the counts and what is open are the same |
| Results by policy is paged in the browser, and its page and page size are not in the address | The API gives every policy in one answer (#537); as the cursors, the page belongs to one view, and a new cluster or page size starts at page 1 |

### Where the portal's Capacity tab differs from the mockup

The tab is `GET /api/v1/capacity` (#302), live from each cluster's watch of its quotas and nodes, with each cluster's stored
snapshot beside it (#21). With capacity.yaml `usage.source: none` the snapshots measure no use, so the API lists `requested`,
`usedAvg` and `usedPeak` with `history` in `notMeasured`. The designs and their
arbitration are in `docs/reviews/2026-11-18-issue-302-capacity/`; the owner's decisions of 2026-11-18 are in the arbitration.

| Difference | Why |
|---|---|
| The lede says the figures come from "each cluster's watch of its quotas and nodes and its latest complete snapshot", and that CPU and memory are "committed and checked separately", not "measured" | The commitment is live from the watch; the snapshot gives the freshness that placement reads. The rest of the lede is the mockup's |
| The head's pill is the newest snapshot of any cluster and the interval ("snapshot 17:00 · every 30 min"), or "no snapshot yet · every 30 min" | The API's `snapshot.takenAt` and `snapshotIntervalSeconds` |
| The Snapshot column is the newest complete snapshot's minute, or "stale HH:MM", "incomplete" or "none yet" as a pill; a snapshot that placement cannot use has its reason under the table ("X snapshot: …; placement leaves it out.") | The API's `snapshot` (#21): the state placement reads |
| Each meter has its size under it: the basis first, then the other ("simulated 64 cores · nodes 7.8 cores") | The owner, 2026-11-18: the check keeps `simulatedCapacity` until #21; the tab labels it "simulated" and shows the nodes' real allocatable beside it |
| A commitment over 100 % fills the bar in the danger tone and says its figure ("462%"); a negative headroom says "over by 694.2 cores"; the status is "over · cpu" | The API's `over` status (design B). The mockup has no cluster over 100 % |
| An unknown commitment draws no bar and says "—", with no `aria-valuenow` | The mockup draws a 0 % bar for its stale cluster, which a screen reader reads as 0. Unknown is never 0 (#393) |
| A stale cluster keeps its last figures, marked "stale since HH:MM", and is left out of its group | The owner, 2026-11-18. The mockup shows "—" for it |
| The other states are words: loading, not imported, unreachable since HH:MM, no access to the quotas, no size; the API's `stateDetail` and `nodesDetail` are lines under the table, and a cluster that is not connected has its one detail once | The API's named states (designs A and B); `not-imported` for a cluster that clusters.yaml names and no import Secret does (#404) |
| A cluster whose clusters.yaml has `writes: false` keeps its figures, says so under the table, and is "placement off" in its group's meta line | The mockup's OCP_GF14 "placement off": a read-only cluster takes no placement (design B) |
| The group's meta line always gives the coverage, then each cluster left out with its reason | docs/02 "Freshness and alignment": coverage and the excluded clusters with their reason |
| Largest placement names each resource's cluster when they differ ("cpu on CRC · memory on OCP_GF15") | Design A: one figure per resource, with its cluster, so two clusters are never read as one placement |
| A group's note gives each of its environments' overcommit, and names the clusters sized by `simulatedCapacity` | The mockup's notes are prose about its samples; these are what the API knows |
| The footnote is built from the API's `targets`, says "(not in capacity.yaml)" for an environment that falls back to 1.0, and a second line defines what is committed and lists `notMeasured` | The mockup's footnote reads its OVERCOMMIT and TARGETS constants |
| No cluster that is not in clusters.yaml, and no "OCP_GF9 not registered yet" | A cluster with no clusters.yaml entry has no environment to scope it by, so the API does not return it (designs A and B) |
| "N clusters of environments where your roles do not read capacity are not shown." | The API's `hiddenClusters`: a count, never a name (docs/14) |

### On CRC

Deployed on CRC from main 130ff6c on 2026-11-16 (OB1 run 13) and walked through `https://cmapi.apps-crc.testing` with TLS
verified, signed in through Keycloak's own form. Screenshots: `screenshots/slice-2-crc/`; measured results:
`docs/09-portal-ui-testing.md`, "Live on CRC".

| Tab | What ran on CRC | Result |
|---|---|---|
| New namespace | Two creates as `cmapi.requester`: `cmapi-live-d` (small) and `cmapi-live-e` (large) | Each dry run showed the plan's checks and the approval that applies (auto by baseline-rnd-namespace; 1 from approver-platform). Each Submit sent one create with one Idempotency-Key, got 202 and opened the Workflow tab |
| Approvals | `cmapi.approver-platform` approved `req-20261116-0003` | "Approved · 1 of 1"; the request went on to `synced` |
| Workflow | Followed both requests with the 5 s re-read | `applied` (info) then `synced`, finished at the last event |
| Requests | Both requests listed; "Open at current step" | Opened the Workflow tab on the request |
| Permissions | `cmapi.viewer`, `cmapi.noaccess` | No New namespace or Approvals for the viewer; no data tab for noaccess |

Open from that walk: #306 (`ProgressStep` with no `id`) and #307 (the scenario button's stale status).

The Quotas and KPIs tabs were deployed on CRC from main 525ca27 on 2026-11-16 (OB1 run 15) and walked the same way, in
Chromium 156 and Chrome 157. Screenshots: `screenshots/slice-3-crc/`; measured results: `docs/09-portal-ui-testing.md`,
"Quotas and KPIs live on CRC".

| Tab | What ran on CRC | Result |
|---|---|---|
| Quotas | The list as `cmapi.requester`: filters, sort, A–Z, paging, type-ahead, export | The 5 namespaces `cmapi-live-a` to `cmapi-live-e`; each control sent its API parameter (`tier`, `env`, `q`, `sort`, `startsWith`, `limit`, `cursor`) and showed the API's rows. The type-ahead called `:suggest` and picked by keyboard. The CSV downloaded with 5 rows, the list's total |
| Quotas, the change | `cmapi-live-e` large to medium (Chromium), then medium to large (Chrome) | The plan and the Submit each sent `If-Match` with the namespace's ETag; "No approval needed" (`dev-change`); 202, then `synced`. The cluster's ResourceQuota changed each time (`requests.cpu` 32 to 16 and back) |
| KPIs | As `cmapi.operator`; the tabs of `cmapi.requester` | The API's figures, and "unavailable" for its one null (`walBytes`) and for the figures it does not give. The requester has no KPIs tab, and the API answers it 403 |

Open from that walk: the 202 callout's "Argo CD re-stamps the quota" on an `apply` instance, added to #309.

The Expiration tab was walked on CRC on 2026-11-17 (OB1 run 17, main 9ba33b2; `docs/09-portal-ui-testing.md`, "Expiration live on CRC"). The Policies and Capacity tabs and the protection control are recorded in `docs/09-portal-ui-testing.md` at the stage built-mocked, against the built portal, the stand-in issuer and the stand-in API: no walk of them on CRC is recorded there. `HANDOVER-AND-RESUME.md` records them on CRC: the protection requests in OB1 run 20 (row #366, #374), the Policies tab at 1440 and 390 px in run 21 (row #302 (Policies)), and the Capacity tab in run 23 ("Where it stands", row "Portal").

The demo build has none of these differences. The sections below describe it.

## The demo build: the mockup's logic stands in for the API

The API is built for a part of the mockup. `docs/diagrams/portal-architecture/README.md` maps each action of the mockup to its endpoint. Until each tab calls the API, the demo build keeps the mockup's logic class as the stand-in, and the parity and behaviour suites compare it with the mockup. Components take view-model props from `renderVals()`.

Consequences in the demo build:

- Sample data ships in its bundle.
- There are no loading or error states, because the model is synchronous and cannot fail. Each list has its empty state.
- There is no sign-in. The user shown is the mockup's.
- Paging, filters and search run in the browser inside the model, not as server parameters.
- `src/model/types.ts` infers types from the JavaScript, with gaps typed `any`.

## Tabs

| Tab | State in the model | Datasets, and the API behind each | Actions |
|---|---|---|---|
| Workflow | `tab`, `inst`, `scn`, `i`, `pos`, `playing`, `act`, `evNamesOpen`, `who` (#150, #840) | `wf`: `GET /api/v1/requests/{id}/events`; `evNames`: the event labels | Scenario, step, Back, Next, Reset, Play; Cancel, Retry, Revert, Confirm prune |
| New namespace | `env`, `tier`, `team`, `region`, `name`, `nsExp`, `dry` | `place`: `POST /api/v1/capacity:place?dryRun=true`, and without dryRun at Submit (#303); `appr`: `POST ...?dryRun=true`; `GET /api/v1/tiers`; the regions: `GET /api/v1/clusters`; the labels and annotations: `GET /api/v1/metadata-keys` | Dry run, Submit |
| Quotas | `qq`, `qsugOpen`, `qsugIdx`, `qapplied`, `qenv`, `qcluster`, `qtier`, `qstate`, `qsort`, `qlimit`, `qcursor`, `qstarts`, `qat`, `qexport`, `qns`, `qsize`, `qcpu`, `qmem`, `qcpuRaw`, `qmemRaw`, `qplan`, `qsent`, `deleted`, `saMenu`, `saAct` (#23, #24), `recState`, `tsel`, `tstate`, `ract` (the round of #936, built) | `quotas`: `GET /api/v1/quotas`, `:suggest`, `:export`; the detail: `GET .../namespaces/{ns}` and `GET .../namespaces/{ns}/quota`; the change: `PATCH .../namespaces/{ns}` or `PATCH .../namespaces/{ns}/quota`; `qdel`: `DELETE .../namespaces/{ns}`; `qsa`: `GET .../serviceaccounts`, `POST .../serviceaccounts`, `DELETE .../serviceaccounts/{sa}`, `POST .../grants`, `DELETE .../grants/{grant}`, `POST .../scc`, `DELETE .../scc/{scc}`, `POST .../tokens` (#23, #24); `nx`: drift, Roles and RoleBindings, usage, analysis and its recommendation, limits, labels; `tr`: the tier catalog (the round of #936, built) | Filter, sort, page, letter jump, type-ahead, export, plan, submit, protect, remove protection; Delete namespace; create, grant, SCC grant, remove, delete a ServiceAccount, issue a token (#23, #24); Apply and Dismiss a recommendation, Change some limits, Set every limit, the catalog's tier and state chips, Re-render outdated (#936) |
| Expiration | `xstate`, `xenv`, `xq`, `xcursor`, `xsel`, `xact`, `xuntil`, `xsent` | `exp`: `GET /api/v1/expirations`; the detail: `GET .../namespaces/{ns}/expiration`; the change: `POST .../expiration:extend`, `:set`, `:makePermanent` | Extend, set a date, make permanent |
| Requests | `filter`, `rq`, `rcursor`, `cancelled` | `requests`: `GET /api/v1/requests` (with `state=`, `q=` and `cursor=`); `reqAct`: the confirmation of an action | Open at current step, replay; Cancel, Retry, Revert, Confirm prune |
| Approvals | `apvDone`, `apvRejecting`, `apvComment` | `apv`: approvals on `/api/v1/requests?status=pending_approval&approver=me` | Approve, reject with a reason, open |
| Policies | `pcluster`, `ppolicy`, `popenClusters`, `popenFails`, `popenRefused`, `popenPolicies`, `ppage`, `prows` (#537), `popenBundle` (#26) | `pol`: `GET /api/v1/policies/results`, `GET /api/v1/policies/rejections?since=7d`; `pb`: `GET /api/v1/policies` (#26) | Choose cluster, choose policy, open or close a section, choose a page of Results by policy, 25, 50 or 100 a page |
| Capacity | `chk`, `repKind`, `anCl`, `anKind`, `ract` (the round of #936, built) | `groups`, `clusters`: `GET /api/v1/capacity` (live from the watch, each cluster's snapshot beside it, #21); `cx`: history, forecast, the size check, the reports, the usage analysis by cluster (built) | None; Check, the report kind, the cluster and verdict chips, Run sweep now |
| KPIs | `rmonth` (#27) | `sys`, `db`, `kpis`, `dashboards`: `GET /api/v1/admin/kpi`; `rp`: the reports of #27 | None; the report month |
| Clusters (#15, #21, #26; built) | `csel`, `cnsq`, `ract` | `cl`: `GET /api/v1/clusters`, `GET .../{cluster_id}`, `/health`, `/sync`, `/capacity`, `/capacity/history`, `/namespaces`, `/adoption/candidates`, `/adoption/skipped` | Open a cluster, search its namespaces, Probe now, Run snapshot now, Scan for adoption |
| Access (#15; built) | `acl`, `aview`, `aq`, `asel`, `dq`, `dsel` | `ac`: `GET .../clusterroles`, `/clusterrolebindings`, `/sccs`, `/users`, `/groups`, a subject's `/bindings`; `GET /api/v1/directory/users` | Choose a cluster and a kind, filter, Show grants, find a person |
| Admin (#26) | `paused`, `opsStarted`, `opSel`, `cancelReq`, `ract` | `ad`: `GET /api/v1/version`, `/admin/integrations`, `/admin/plugins`, `/admin/auto-approval`, `/operations`, `/admin/git-log` | Reload rules, Pause or Resume auto-approval, start and cancel an operation |

## Where the page differs from the mockup, and why

| Difference | Why |
|---|---|
| Look: colours, spacing, type, control shapes | PatternFly replaces them by design |
| Paging is `Button`s, not `Pagination` | These lists page by cursor; `Pagination` expects to jump to any page |
| Dates are `TextInput type="date"`, not `DatePicker`, except the New namespace form's Expires, which is PatternFly's `DatePicker` (#479 P12) | Keeps the mockup's `min` and `max` as native limits. PatternFly's `Form` sets `noValidate`, so each form here turns it off |
| The reject reason stays inline, not in a `Modal` | Keeps the mockup's flow, with the reason beside the request |
| Lane colours are PatternFly label colours | No hex in the page; each lane keeps one colour |
| Team DL can be edited | In the mockup it is a controlled field with no handler, so typing does nothing, which looks like a slip |
| The selected type-ahead suggestion shows a check mark | `MenuItem` draws it with `isSelected`, which also gives the option its `aria-selected` |
| The brand mark and avatar letter are gone | Both are decorative (`aria-hidden`) in the mockup |
| Light theme only, with no switch | As the mockup specifies |

## The actions of #150 and the API changes of #840: built, with one part still proposed

The owner approved this round of `mockups/portal/Main.dc.html` on 2026-12-02 (the decisions are on #150 and #840), and the
portal builds it (`feat/150-840-portal-actions`): the five actions, the event labels and the Event names table, the rebuilt
request and the approver=me foot. One part is still proposed, because the API cannot answer it yet (#915): why each other
pending request is not the caller's. It keeps its `data-proposed="840"` marker (#879), and the table below lists it.

The Service accounts round (#23, #24), approved the same day, is also built: its markers are gone, and
"Where the portal's Service accounts card differs from the mockup" above lists what differs.

### The `data-proposed` rule (#879)

A mockup round is approved before the portal is built, so the mockup is ahead of the page until the portal pull request
lands. The rule that keeps the parity checks on everything built meanwhile:

- An element of `Main.dc.html` that the portal does not build carries `data-proposed="<issue>"`, the issue's number alone.
  It marks the smallest element that holds the unbuilt part: a button, a card, a line under a label. Text the page already
  shows stays outside it. A wrapper that exists only to carry the marker has class `proposal` (`display: contents`), so the
  mockup looks the same.
- `tests/parity.test.mjs` (through `tests/parity-read.mjs`) and the mockup checks of `tests/api/portal.test.mjs` (through
  `tests/proposed.mjs`) leave out such an element and all inside it. They hold the page to everything else as before.
- Each issue that a marker names is listed in the table below. `tests/parity-proposed.test.mjs` fails on a marker with no
  issue number, or with an issue the table does not list.
- **The pull request that builds a region removes its marker**, and its issue's row when no marker names it any more. A
  region that the page builds while still marked fails the parity test: its text reads as added by the page.

| Issue | What is marked `data-proposed` in `Main.dc.html` |
|---|---|
| #840 | The Approvals foot's and the "Nothing waiting for you" card's list of the pending requests that `approver=me` leaves out, each with the refusal `:approve` would give (`listHidden`, `noneHidden`). The API does not say why it leaves a request out (#915). The call sentence before it is built |

Previously marked regions, now built (their `data-proposed` markers are removed):

| Issue | Built region |
|---|---|
| #15 | The Clusters and Access tab buttons and both tabs; in the Quotas detail, the "Drift from Git" and "Roles and role bindings" cards |
| #21 | Inside the Clusters tab: the "Capacity snapshot" card and its Run snapshot now |
| #22 | In the Quotas detail: the "Container limits" card, its PATCH and PUT |
| #26 | Inside the Clusters tab, the "Adoption scan" card; the Quotas "Tier catalog" card |
| #27 | In the Quotas detail, the "Usage and analysis" card; in the Capacity tab, the "CPU commitment · last 7 days" (with the forecast), "Check a size" and "Usage analysis · by cluster" cards |
| #29 | Inside the #27 card: the recommendation with Apply and Dismiss; in the Capacity tab, the "Stored reports" card |
| #481 | In the Quotas detail: the "Labels and annotations" card |

The demo build renders every region of the #150 and #840 round from the mockup's logic (`src/model/logic.generated.js`): the "Signed in as"
switch (ola, platform-operator, vic), each action with its confirmation step and its two answers, the event labels, the Event names
table, the Delete namespace card and the rebuilt Approvals card. The four new nonprod scenarios, their requests and events,
and the Approvals list for the selected person also come from that logic. The Workflow tab's Argo CD card takes its title
from `wf.argo.head`, so a cluster in `apply` delivery reads "Delivery · <cluster> · apply" as the mockup does. The demo also
shows the Service accounts card (#23, #24) from the logic's `qsa`, through the portal's own components
(`src/components/serviceAccounts.tsx`). `tests/parity.test.mjs` walks them: the person switch, Cancel
asked, confirmed and refused, Retry and Revert as the operator, Confirm prune before and after the name is typed, and Delete
namespace asked and requested.

The actions, as built (the portal's code is `src/portal/actions.ts`, `RequestActions.tsx` and `DeleteNamespace.tsx`):

| Action or view | Where the mockup puts it | Endpoint | Permission, in the object's environment | Offered when | Refusals the mockup shows, in the API's words |
|---|---|---|---|---|---|
| Cancel | A Requests row; the Workflow tab's "Actions on this request" | `POST /api/v1/requests/{request_id}:cancel` | `requests:cancel`, and the requester or an operator (`namespaces:protect`) | `pending_approval`, `approved`, or `pr_open` before an `apply_started` or `merge_started` event | 403 "Only the requester or an operator can cancel"; 409 `invalid-transition` "cancel is not allowed in state merged", "…an apply has started, so the cluster may be ahead of main; it can no longer be cancelled", or "…its merge was sent to the Git host, so main may hold the change; it can no longer be cancelled" (#858) |
| Retry | The same two places | `POST /api/v1/requests/{request_id}:retry` | `requests:retry` (operator, admin) | `failed`, `merge_failed`, `sync_failed` | 409 `change-pending` "req-… holds <ns>" (from `failed`); 409 `invalid-transition`; 422 `capacity-exceeded` (named in the step, not shown) |
| Revert | The same two places | `POST /api/v1/requests/{request_id}:revert` | `requests:retry` | `sync_failed` with a merge (not an adoption) | 409 `invalid-transition` "A revert of req-… is already queued", or "…was never merged: there is nothing in Git to revert; :retry applies it again" |
| Confirm prune | The same two places, on a delete | `POST /api/v1/admin/prune:confirm` with `namespace` and `clusterId` | `operations:run` | `awaiting_prune`, on a cluster in `apply` delivery. In `argocd` delivery the prune is confirmed in Argo CD, so it is not offered | 409 `nothing-to-prune` "No delete of <ns> is awaiting a prune" |
| Delete namespace | The Quotas tab's namespace detail, a card under Change quota | `DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}` with `If-Match` and `Idempotency-Key`; the confirmation shows its `?dryRun=true` plan | `namespaces:write` | No open request holds the namespace and it is not protected | 403 missing `namespaces:write`; 422 `namespace-protected` "Protected namespaces cannot be deleted"; 409 `change-pending` "req-… holds <ns>" |
| Event labels | The Workflow tab's Events list, and its "Event names" table | `GET /api/v1/requests/{request_id}/events` (`event`) | `requests:read` | Always: each event shows its label, and its name under it | None |
| A rebuilt request (#762) | An Approvals card, "Rebuilt after a database restore: its first approval was lost", with what Git still holds; the "Rebuilt after a restore" Workflow scenario | `GET /api/v1/requests/{request_id}` (`reason: rebuild`, the `rebuilt` event's note) and `:approve` | `requests:read`; `requests:approve` to decide | A `pending_approval` request whose events hold `rebuilt` | `:approve`'s refusals: 409 `self-approval` for the person the commit names and for the operation's starter |
| Approvals listed by `approver=me` (#829 item 3, #846, #857) | The Approvals tab; its foot names what waits and is not yours | `GET /api/v1/requests?status=pending_approval&approver=me` | `requests:read` | The tab lists only what `:approve` would accept from the caller | The empty card says why each pending request is not listed (403 missing `requests:approve`, 409 `self-approval`, 403 `not-eligible`) |

Each action's confirmation step is built into the page (no `window.confirm`). Cancel, Retry and Revert confirm with the action's
verb and a "Keep" or "Not now" choice; Confirm prune and Delete namespace use the danger style, and Confirm prune stays off until
the namespace's name is typed. After the call the page shows the API's answer: 200 (202 for the delete) with an excerpt of its
body, or the problem. In the mockup a button marked "Mockup only" switches between the two answers.

New state in the model: `who` (a mockup-only "Signed in as" switch: ola, platform-operator, vic; the portal reads `GET /api/v1/me`),
`act` (the action whose confirmation is open: `where`, `id`, `key`, `typed`, `done`, `refused`), `cancelled` and `deleted` (what a
confirmed action changed), and `evNamesOpen`. New datasets: `EVENT_LABELS` (51 names, each with its label, meaning and kind),
`PEOPLE`, `ROLE_PERMS`, `DELIVERY`, `DELETE_RULE` and `ACT_DEFS`. `tests/portal/logic.test.mjs` reads `cmapi/src` and fails when the
API writes an event name with no label.

### Where the portal's actions, labels and rebuilt card differ from the mockup

| Difference | Why |
|---|---|
| Who is offered which action comes from `GET /api/v1/me` (each role's permissions and environments, and `operatorEnvironments`), the request's state and events. There is no "Signed in as" switch | The API has no per-request list of actions; `/me` is its answer of what the person may do and where (docs/14), as for the change and protection controls. The API checks every call again, and the dialog shows its answer |
| An action that is not offered says why in the API's words: its 403, 409 or the states it needs | D1. `tests/api/actions.test.mjs` check 150-S fails when a quoted refusal is no longer in the service's source |
| Revert also says why not for an adoption: 409 "… is an adoption: it is never reverted …" | The API refuses it (`routers/requests.py`, revert); the mockup's sample has no adoption |
| Confirm prune follows the delivery of the request's cluster, read from its `prune_pending` event: the worker writes it as `cmapi-deliverer` (apply), `argocd` or `gitops` | A cluster's mode is its `clusters.yaml` `delivery`, else the instance's (`jobs/delivery.py`, `mode_of`), and no answer of the API but the request's own events names it (`jobs/watch_sync.py`, `ACTOR`). The mockup's `DELIVERY` is its sample. D2: offered in `apply` delivery only; `argocd` and `gitops` say who confirms it |
| The Workflow card's actions are those of the request now: "The request is {status} now." | An action applies to the request as it stands, not to the step in view; the mockup's steps are scripted |
| The Requests row's actions are a PatternFly kebab (`Dropdown` with a plain `MenuToggle`), each item with why it is offered as its description; a row with none has no menu | D5 |
| The confirmation step is a `Modal`, with the action's question, its call and permission, the typed name for Confirm prune (D4), then the answer and Close | `/mockup-to-page-react`, section 2: "A confirm or a reason → `Modal`"; the protection dialog (#366) is the same |
| The answer is the API's: "200 OK · {id} · {what}" with an excerpt of the request it returned, or "{status} {code} · not {done}" with the problem's detail. No "Mockup only" switch | The mockup's switch shows its two sample answers |
| No answer, or a 5xx: "No answer", and the same call can be confirmed again | `:cancel`, `:retry`, `:revert` and `prune:confirm` take no Idempotency-Key (docs/04); a call that did happen is refused the second time by state (409) |
| A refusal of a call sent again after "No answer" is titled "{status} {code} · the call before this one may have done it", in the warning style, and says the earlier answer was lost | The page cannot say "not cancelled" of a request that the lost call cancelled. The mockup has no lost answer |
| Under every refusal: "The request is {status} now.", from `GET /api/v1/requests/{request_id}` read after the refusal, by a query of its own, never the cached read from before the call | A refusal by state says the request moved on; the person sees to what without leaving the dialog. The cached read says the state before the call until it is read again, and the live region would say it first |
| One write in flight for each request and action, and for each namespace's delete: a confirmation closed while its call is in flight, opened again and confirmed, waits for that call's answer and shows it | `:cancel`, `:retry`, `:revert` and `prune:confirm` take no Idempotency-Key, and a delete from another dialog carries another key: a second call would be refused by the state the first one made, and read as not done |
| The confirmation of a Requests row belongs to the tab, not to the row, and a row of the Requests table is its request (`rowKey`), not its position | The list is read again after the answer, and a cancelled request leaves the Open filter with its row; the dialog still shows the API's answer, and the menu of the row that moves up is not the one that had focus |
| When a confirmation closes and the control that opened it is gone, focus goes to the next step: the row's "Open at current step" (or the search, when the row left the list), the heading "Actions on this request", or the Delete namespace card's "Open at current step" (or its "Not offered" reason) | WAI-ARIA APG, Dialog (Modal): "The invoking element no longer exists. Then, focus is set on another element that provides logical work flow." `src/portal/focus.ts` |
| Delete namespace: a 412 or 428 is shown, "{status} {code} · not deleted", with "Nothing was sent to Git. The namespace was read again and the delete planned again: check the plan, then confirm again." | "After the call the page shows the API's answer" (above). The delete at the new etag is another call, with its own Idempotency-Key |
| Delete namespace: a refusal other than a 412 or 428 ends the dialog's question: Close, and no Delete namespace to send it again | The mockup's confirmation asks only until it is answered (`asking: !a.done`), as the request actions do |
| Delete namespace: after a 409 `change-pending` the namespace is read again, and the card says who holds it | The dry run skips the lock (docs/04), so a request can take the namespace between the plan and the delete |
| Delete namespace: the confirmation's checks and rows are the dry run's; the Approval check is the plan's ("1 from approver-platform", or the policy that approves it at once) | The mockup's "never auto-approved" is its sample: `expired-namespace` approves an expired namespace's delete |
| Delete namespace: after the 202 the card says "Delete requested · {id} · {status}" with Open at current step | The request holds the namespace until it ends |
| Delete namespace: a confirmation opened while the browser is offline plans nothing yet: in place of "Planning…" it says "The browser is offline: this plan waits for a connection, and is sent when the browser is online again.", and Delete namespace stays off until the held plan is sent, once, when the browser is online again, and passes (#1016) | TanStack Query's network mode `online`, the portal's: "`paused`: The query is not executing - it is `paused` until you have connection again", and "Paused queries will then continue to run once you re-gain network connection." The mockup's model is never offline |
| The Workflow stepper and the step's heading show the label as well, with the name under the heading, and the banner names the label | D6: each event's label first, the API's name under it |
| The Event names table is `src/portal/eventLabels.generated.ts`, generated from the mockup's `EVENT_LABELS` (`npm run labels`; `npm test` checks it is current) | One source of the words; the portal cannot import the demo's model, which holds the mockup's sample data |
| The rebuilt card says "Rebuilt" (the `rebuilt` event's time and actor), not "Restored" with the backup's time | The API does not know which backup was restored |
| The rebuilt card has no "Requester … named by the commit" row; "Rebuilt by" names the operation (from the request's justification) and its starter, who is the request's requester | The view does not carry `plan.rebuilt.requester` (#916); `core/rebuild.py` files the request for the person who started the reconcile run |
| The Approvals foot and empty card give the call sentence only | Which other pending requests are not the caller's, and why, is not in the API (#915); that part is still `data-proposed` |

## The Quotas and Capacity cards of the round of #936: built

The owner approved the round of PR #936 on 2026-12-04 (decision 25, with decision 24's answers), and the portal builds its Quotas
and Capacity regions on the API (`feat/portal-quotas`; stories #15, #22, #26, #27, #29, #481). Their `data-proposed` markers are
gone, and "Use this size" is gone from the mockup with them: the recommendation card's Apply and Dismiss replace it (decision 24,
answer 2). The cards are `src/components/quotas/` (one renderer, which the demo build feeds from the mockup's `nsExtras()`,
`tiersView()` and `capExtras()`, so `tests/parity.test.mjs` holds the portal's markup to the mockup), and the portal builds their
view models from the API in `src/portal/QuotasRound.tsx` and `src/portal/CapacityRound.tsx`; the hooks are `src/api/hooks/quotas.ts`
and the confirmations `src/portal/rounds.tsx`. `tests/api/portal-quotas.test.mjs` proves them on the stand-in, whose routes answer as
the service's do (`tests/api/standin-quotas.mjs`).

| Action or view | Where the mockup puts it | Endpoint | Permission, in the object's environment | Offered when | Refusals the portal shows, in the API's words |
|---|---|---|---|---|---|
| Drift from Git (#15) | The Quotas detail: "Drift from Git" | `GET .../namespaces/{ns}/drift`, read live | `objects:read` | The card shows to a holder | `pending` while a request holds the namespace; 503 `cluster-unreachable` is an error with Try again, never "in sync" |
| Usage and analysis (#27) | The Quotas detail: the verdict, its reason, the 14-day figures | `GET .../namespaces/{ns}/usage?window=14d`, `GET .../namespaces/{ns}/analysis` | `capacity:read` | The card shows to a holder | A usage state that is not `ok` says why, and its figures read "—" |
| Apply a recommendation (#29) | Inside that card: Apply, Check (dry run), Apply recommendation | `POST .../recommendations/{rid}:apply`, `?dryRun=true` first; If-Match and an Idempotency-Key | `quotas:write`, and `namespaces:write` for the change it opens (`apply_recommendation`) | An open recommendation, no request holding the namespace | 409 `recommendation-not-open` and `recommendation-stale`; 412 and 428 read the namespace again and plan on its new etag; 409 `change-pending` |
| Dismiss a recommendation (#29) | Inside that card: Dismiss, a reason and an end date | `POST .../recommendations/{rid}:dismiss`, no dry run, no key | `quotas:write` | An open recommendation | 409 `recommendation-not-open`; 422 `validation-failed` for a date; the page's own check first |
| Container limits (#22) | The Quotas detail: Change some limits (PATCH) and Set every limit (PUT) | `GET .../limitrange`; `PATCH` and `PUT .../limitrange`, each with its dry run, If-Match and an Idempotency-Key | `objects:read`; `quotas:write` to change | No request holding the namespace | 422 `policy-violation` with `limits-with-named-tier` or `limit-exceeds-quota`; 412, 428; 409 `change-pending` |
| Labels and annotations (#481) | The Quotas detail, read only | `GET .../namespaces/{ns}/metadata` | `objects:read` | The card shows to a holder | A key whose two values differ is marked "(drift)" |
| Roles and role bindings (#15) | The Quotas detail | `GET .../namespaces/{ns}/roles`, `.../rolebindings` | `objects:read` | The card shows to a holder | None: each binding with who made it, no finding (decision 29); a kind the reader could not read is named with its state |
| Tier catalog (#26) | The Quotas tab, under the detail | `GET /api/v1/tiers/{tier}`, `GET /api/v1/tiers/{tier}/namespaces?state=&limit=10` | `objects:read` | Always | — |
| Re-render outdated (#26) | The tier catalog's button | `POST /api/v1/operations` (`tiers-rerender`), with an Idempotency-Key | `operations:run` in each environment of its parameters | Outdated namespaces | 503 `operations-engine-unavailable` ("Not sent"; the same start keeps its key) |
| Commitment history and forecast (#27) | The Capacity tab | `GET /api/v1/capacity/history?groupBy=environment&resolution=1d`, `GET /api/v1/capacity/forecast?groupBy=environment` | `capacity:read` | Always | `insufficient-history` under 30 days, with no figure |
| Check a size (#27) | The Capacity tab: a cluster and a tier, then Check | `POST /api/v1/capacity:check` | `capacity:read` | Always; it holds nothing, so no confirmation | `unknown` with the API's reason; 404, 422 in its words |
| Stored reports (#29) | The Capacity tab | `GET /api/v1/capacity/reports?kind=` | `reports:read` | To a holder; the others see which permission is missing, and no call is made | The empty state of each kind |
| Usage analysis by cluster (#27) | The Capacity tab | `GET .../clusters/{cluster_id}/analysis/namespaces?kind=&limit=10` (its `counts` give each kind over the other filters, for the chips: #971, #994), `GET .../analysis/recommendations?state=open` | `capacity:read` | Always | A cluster that does not answer is named; a cluster no sweep judged says why |
| Run sweep now (#27) | The same card | `POST .../clusters/{cluster_id}/analysis/sweeps:run`, no key | `operations:run` in the cluster's environment | To a holder | 422 `plugin-disabled`; a second run while one waits is "already queued" |

### Where the round's cards differ from the mockup

| Difference | Why |
|---|---|
| A drift row's object is the API's `Kind/name` ("ResourceQuota/payments-dev-quota"), a whole object's field is "—", and a value that is not text is its JSON | `DriftDifference`. The mockup's sample writes "ResourceQuota ledger-rnd-quota". The card shows only what the read returns: differences in what cmapi owns (the owner's decision 28, #973); no row, filter or acknowledgement for Roles or RoleBindings that Git does not hold |
| The drift foot says "compared on <the API's compared>, at Git's default branch @ <commit>", not "at main @ 41c7e9b" | The answer names the commit it read (`gitCommit`), not the branch |
| The analysis pill is "<kind> · <verdict>", with " · <resource>" when the verdict holds for one; with no verdict the state in words ("not swept yet", "not configured", "shadow period") | `VerdictHeadline` and `NamespaceAnalysis.state`; the Quotas list writes a one-resource verdict the same way |
| The day line is "Sweep of <day> · <status> · coverage <c> of 14 days · not measured: <the API's list>", or "No sweep yet: <reason>" | The analysis' `day`, `sweepStatus`, the verdicts' coverage and `notMeasured` |
| Requested and Quota are the watch's (`quotaUsed`, `quota`); when the live usage is not `ok`, its figures read "—" and the reason ends "Live usage <state>: <reason>" | The mockup's own note: "requested and quota are the watch's". docs/03: "Missing is not zero" |
| The recommendation's Why is its evidence's verdict reasons and Method the evidence's method; a mixed one says "Changes" with what each resource frees or adds | The API's `evidence`; the mockup's rows are its sample's words |
| "Not open any more" also names a superseded or expired recommendation | `Recommendation.state` has five states; the mockup's sample has two |
| Apply needs `namespaces:write` too, and its off reason says which the API refuses with ("403 forbidden" when no role grants the permission, "404 cluster-not-found" when a role grants `quotas:write` in another environment only, a 403 without `namespaces:write`) | `apply_recommendation`: `require("quotas:write")`, then `_scoped_cluster(…, "quotas:write")`, then `roles.require(who, "namespaces:write", …)` |
| The Apply lede ends "it is advice only: cmapi's weekly loop never applies it." for an advice-only recommendation; the mockup's "in prod … a person always approves it" is not said | `Recommendation.adviceOnly`; the approval rules decide who approves, and the page computes no rule |
| The plan's "New quota vs 14-day peak" is the plan's `usage.newOverPeak`; the 202's actions are Open at current step and Close | The API's plan; no "Mockup only" switch in the portal |
| A 412 or 428 of a dry run or of a send reads the namespace again and plans the same write on its new etag; the stale etag is sent once, and the send keeps its Idempotency-Key. The refusal says "Another change reached <ns>'s folder.", not the mockup's "Read it again and check again."; until the plan on the new etag is back, the status says the namespace is being read again and the write checked, and the confirm stays off (#1007). A read again that fails is said with the API's words, and Check (dry run) reads it again; one that finds the etag that was refused is said as such, and Check checks the same write again (#1008). While the refusal stands, a justification typed keeps it and Check sends nothing until the read again answers; a changed field that the check reads ends it, with the plan made on that etag; a late refusal of an etag the write has moved past is not shown (the review of #1009). A 202 stays on the page when the namespace is read again with a new etag, during the send or after it, and the write the API took is not checked again; with no etag, Check (dry run) reads the namespace first, and the status says so (reviewer 2 of #1009) | docs/04, If-Match, as the quota change does. The page reads and checks again by itself, so the status says only what has happened |
| The dismissal's dates are counted from today's UTC date in the browser; the API checks the date again (422) | As the rest of the portal counts days |
| The limits table also lists a PVC key that the tier, Git or the cluster holds; the note names the overrides, the storage switch and a watch that is not fresh; a custom tier's note says it takes values of its own | `LimitRangeView`; the mockup's sample is a named tier with no override |
| The limits' 202 says "its pull request changes the namespace's LimitRanges", not "limitrange.yaml" | The API writes one file for each resource (`limitrange-<ns>-limits-cpu.yaml`, …) |
| Labels and annotations lists every key of the answer, a key that only a controller sets as `unmanaged` and not marked; "The cluster's watch of namespaces is not fresh" when `liveFresh` is false | `MetadataView`, and the drift read leaves out the keys only the cluster writes |
| A Role's "What it allows" is its rules as the API reads them ("get, list pods"); the mockup's "writes RBAC: cannot be granted to a ServiceAccount" is not computed | Which Role may be granted is the grant's dry run's decision (`core/access.py`, unsafe_rules), not the page's |
| A binding has no Findings column, as the mockup now has none: its role, its subjects and who made it (`managedBy`: "cmapi" or "not cmapi") | The owner's decision 29 (#986, #987): the reads pass no judgement on a binding that cmapi did not create |
| The tier catalog's choice is named "Catalog tier" for a screen reader, its tiers are the catalog's named ones with their size in the first environment that offers them, its rows the environments that offer the tier, in the instance's order; a namespace whose quota was not compared reads "not compared" | Two groups named "Tier" on one tab could not be told apart. `TierView`, `TierNamespaceRow.state` null |
| The tier's "All" count, while a state chip is chosen, comes from the read with no state | `facets` counts current and outdated; a namespace not compared is in neither |
| Re-render's environments are those that offer the tier; it is off without `operations:run` in any of them, with the 403's code | `routers/operations.py`, `_require` in each environment of the run's parameters |
| The fleet history's columns are the last 7 UTC days; a day with no complete snapshot reads "—" | `FleetPoint`: a bucket with no included cluster has no point |
| The forecast says "not rising" for a null trend and "past critical" at 0 | `ForecastResource.daysToWarn`/`daysToCritical`: 0 when there, null when not rising |
| Check a size offers the tiers of the cluster's environment; the commitment before is the cluster's of `GET /api/v1/capacity`, after is the check's; a 404 or 422 shows in its words | `CapacityCheck` gives the commitment after the size only |
| A backtest's Target is "missed", "met: 0 breaches" or "not known yet"; rebalance reports have a table of their own (Period, Clusters, Above target, Candidates, With a destination, Skipped) | `capacity/backtest.py` summary_of (`met` null while a placement is not observed) and `capacity/rebalance.py` summary_of |
| A cluster that does not answer is named from `GET /api/v1/capacity`'s state (unreachable, not imported); a cluster that no sweep judged shows the API's reason in place of the rows | `CapacityCluster.state`; `AnalysisPage.state` and `reason` |
| Run sweep now's off reason says "The API answers 403 forbidden" when no role grants `operations:run`, and "404 cluster-not-found" when one grants it in another environment only; a second run while one waits says "already queued" | `run_sweep_now`: `require("operations:run")` (`test_sweeps_run_needs_operations_run_and_sweeps_that_cluster_now`: 403), then `_scoped_cluster(…, "operations:run")`; `SweepRun.queued` false |
| Loading, refused and error states of each card ("Loading …", "You do not have permission to see …", "… did not load." with Try again) | The mockup's model cannot wait or fail |
| An action opens its confirmation with the focus on its first field (else the panel); the check's "Checking…" and every answer are said in live regions that are in the panel before them; the answer takes the focus; a panel that closes gives the focus back to its button, else the card | WCAG ARIA22, WAI-ARIA APG Dialog, as #934's review fixed the Service accounts card |
| A Check (dry run) of Apply, Change some limits or Set every limit made while the browser is offline is held, not sent: the check's live line says "The browser is offline: this check waits for a connection, and is sent when the browser is online again.", the confirm's status says "This check is waiting for a connection. <confirm> stays off until it passes.", the plan of an earlier check is not shown, and the confirm stays off until the held check is sent, once, when the browser is online again, and passes (#1013) | TanStack Query's network mode `online`, the portal's: "`paused`: The query is not executing - it is `paused` until you have connection again", and "Paused queries will then continue to run once you re-gain network connection." The mockup's model is never offline |
| Each Check (dry run) of a confirmation is its own question, also of a write equal to the one checked before or from a form that makes the same write ("4" and "4 " of a quantity, which the write trims), and also when a check before it is still in flight; made offline it is held as any check is. A pass is of the write that the confirm sends: a recommendation read again that names another one turns Apply recommendation off until it is checked (reviews of #1032) | TanStack Query v5, Query Keys: "Query Keys are hashed deterministically"; the Check's number is in the key, so Query never answers one Check with another's request. The mockup sends what is typed |
| Re-render outdated keeps its Idempotency-Key with the start, not with the confirmation, until the API gives a final answer (a 202 or a refusal): a start whose answer was lost, sent again from a confirmation opened again, carries the same key and the API answers it with the run it started | #992. `routers/operations.py`, start: the second start with one key "finds the first one's run" |
| A confirm whose fields still need something (Dismiss recommendation without a reason or a date) is `aria-disabled` and takes no press, and its status line under it says what is left; the mockup's "Not sent. Fix these:" after a press of the locked button is not shown | PatternFly's `isAriaDisabled` keeps the button focusable and takes no click ("Include the isAriaDisabled prop if the button is disabled, but should still be focusable"); the status line, which `aria-describedby` names, carries the same words |
| Set every limit sends PUT, which the API's CORS policy does not list for a second origin | #970. The front door serves the portal and the API on one origin (#226), which needs no CORS |

## The round of 2026-12-03: mockup design, now built

**Built: the round of 2026-12-03.** The table below preserves the mockup design for both the Clusters and Access tabs
(#15, #21, #26) and the Quotas and Capacity cards (#15, #22, #26, #27, #29, #481); their `data-proposed` markers are removed.
The datasets have the shapes of the recorded answers in `cmapi/src/cmapi/contract/samples.json`; the values are the mockup's
sample fleet. The built behavior and its differences from those samples are documented above in the Clusters and Access
and Quotas and Capacity sections. The Admin tab, the KPIs tab's Reports card and the Policies tab's bundle card are also
built (#26, #27): their rows are in "Where the portal's Admin tab differs from the mockup" above.

Every write here opens a confirmation built into the page, never `window.confirm`: what the call does, the call and its
permission, the fields it needs, Check (dry run) where the API has a dry run, then the send and the API's answer, 200 or 202
with an excerpt of its body, or the problem in the API's words. A button marked "Mockup only" switches between the two
answers. An action a person may not take keeps its button, `aria-disabled`, with the API's reason in visible text that
`aria-describedby` names. A "Signed in as" person `ada` (cmapi-admin) joins the #150 switch, because only cmapi-admin holds
`admin:reload` and `approvals:pause` (docs/14).

| Action or view | Where the mockup puts it | Endpoint | Permission, in the object's environment | Offered when | Refusals the mockup shows, in the API's words |
|---|---|---|---|---|---|
| The clusters list (#15) | The Clusters tab (new, after KPIs): one row per cluster with Open | `GET /api/v1/clusters` | `clusters:read` | Always | A cluster that does not answer keeps its row, with its status and since when |
| A cluster's import and health (#15) | The Clusters tab, the cluster opened: "Import and health" | `GET /api/v1/clusters/{cluster_id}`, `GET .../health` | `clusters:read` | Always | Its findings, in the API's words |
| Probe now (#15) | The same card | `POST /api/v1/clusters/{id}:probe` | `operations:run` | Always to an operator or admin; no dry run (400 `dry-run-not-supported`) | 429 `rate-limited` |
| Delivery (#15) | The Clusters tab: "Delivery · argocd" or "· apply" | `GET .../clusters/{cluster_id}/sync` | `objects:read` | Always | `state` `not-applicable` (apply delivery); 503 `cluster-unreachable` for a cluster that does not answer, never an empty list |
| Capacity snapshot (#21) | The Clusters tab: "Capacity snapshot", by scope, and today's commitment by hour | `GET .../clusters/{cluster_id}/capacity`, `GET .../capacity/history?scope=cluster&resolution=1h` | `capacity:read` | Always | "No fresh snapshot" for a stale one |
| Run snapshot now (#21) | The same card | `POST .../clusters/{cluster_id}/capacity/snapshots:run` | `operations:run` | Always to an operator or admin | 422 `plugin-disabled` |
| Namespaces on a cluster (#15) | The Clusters tab: "Namespaces on <cluster>", with a search and Open in Quotas | `GET .../clusters/{cluster_id}/namespaces?q=&limit=10` | `objects:read` | Always | None |
| Adoption scan (#26) | The Clusters tab: "Adoption scan": the candidates and the skipped, Scan for adoption | `GET .../adoption/candidates`, `GET .../adoption/skipped`; `POST .../adoption:scan` (a dry run by default, then `dryRun=false` with a Justification and an Idempotency-Key) | `namespaces:write` to read, `adoption:write` to scan | The lists to a holder of `namespaces:write`, and the others see which permission is missing; the scan on a cluster with candidates, to an operator or admin | Per candidate 409 `namespace-not-adoptable`; the call 503 `cluster-unreachable` |
| Access lists (#15) | The Access tab (new): cluster chips, ClusterRoles · ClusterRoleBindings · SCCs · Users · Groups, a filter. Each object as it is, a binding with who made it: no Findings column, and no mark on an object that cmapi did not create, an SCC's Privileged included (#986) | `GET .../clusterroles`, `/clusterrolebindings`, `/sccs`, `/users`, `/groups` | `objects:read` | Always | 503 `cluster-unreachable`, never an empty list |
| A user's or a group's grants (#15) | The Access tab: Show grants, then the subject and every grant with how it reaches them (direct, group, scc-users, scc-groups, scc-rbac) | `GET .../users/{name}` and `.../users/{name}/bindings`; `GET .../groups/{name}` and `.../groups/{name}/bindings` | `objects:read` | Always | None. Each grant says how it reaches them and who made it, with no finding on a binding that cmapi did not create (the owner's decision 29, #986) |
| Find a person (#15) | The Access tab: "Find a person", then their user's grants | `GET /api/v1/directory/users?q=`, `GET /api/v1/directory/users/{username}` | `objects:read` | From 2 characters | The employee ID only to an operator |
| Drift from Git (#15) | The Quotas detail: "Drift from Git" | `GET .../namespaces/{ns}/drift` | `objects:read` | Always | `pending` while a request holds the namespace |
| Roles and role bindings (#15) | The Quotas detail | `GET .../namespaces/{ns}/roles`, `GET .../namespaces/{ns}/rolebindings` | `objects:read` | Always | None. Each binding says who made it (`managedBy`), with no Findings column: the reads pass no judgement on a binding that cmapi did not create (#986) |
| Usage and analysis (#27) | The Quotas detail: "Usage and analysis": the verdict, its reason and the 14-day figures | `GET .../namespaces/{ns}/usage?window=14d`, `GET .../namespaces/{ns}/analysis` | `capacity:read` | Always | None |
| Apply a recommendation (#29) | Inside that card: Apply, then Check (dry run), then Apply recommendation | `POST .../namespaces/{ns}/recommendations/{rid}:apply`, `?dryRun=true` first; If-Match and an Idempotency-Key | `quotas:write` | An open recommendation | 409 `recommendation-not-open` |
| Dismiss a recommendation (#29) | Inside that card: Dismiss, with a reason and an end date | `POST .../recommendations/{rid}:dismiss` | `quotas:write` | An open recommendation; no dry run (it changes no cluster) | 409 `recommendation-not-open`; the page's own check: a reason, and a date after today and at most 180 days away |
| Container limits (#22) | The Quotas detail: "Container limits", Change some limits and Set every limit | `GET .../namespaces/{ns}/limitrange`; `PATCH` and `PUT .../limitrange`, each with its dry run, If-Match and an Idempotency-Key | `objects:read`; `quotas:write` to change | Always to a holder of `quotas:write` | The dry run: 422 `policy-violation` `limits-with-named-tier`; the send: 412 `precondition-failed` |
| Labels and annotations (#481) | The Quotas detail: each key with its kind, owner, Git and live value | `GET .../namespaces/{ns}/metadata` | `objects:read` | Always | Drift marked on the key. Read only: the Namespaces tab changes them (#930) |
| Tier catalog (#26) | The Quotas tab, under the detail: the tier, its values per environment, its namespaces (current, outdated) | `GET /api/v1/tiers/{tier}`, `GET /api/v1/tiers/{tier}/namespaces` | `objects:read` | Always | None |
| Re-render outdated (#26) | The tier catalog's button | `POST /api/v1/operations` (`tiers-rerender`), with an Idempotency-Key | `operations:run` | Outdated namespaces, to an operator or admin | 503 `operations-engine-unavailable` |
| Commitment history and forecast (#27) | The Capacity tab | `GET /api/v1/capacity/history?groupBy=environment&resolution=1d`, `GET /api/v1/capacity/forecast?groupBy=environment` | `capacity:read` | Always | `insufficient-history` under 30 days |
| Check a size (#27) | The Capacity tab: a cluster and a tier, then Check | `POST /api/v1/capacity:check` | `capacity:read` | Always; it holds nothing, so no confirmation | A cluster with no fresh snapshot cannot be judged |
| Stored reports (#29) | The Capacity tab: placement backtests and rebalance reports | `GET /api/v1/capacity/reports?kind=` | `reports:read` | To an operator or admin; the others see which permission is missing | The empty state: no rebalance report stored yet |
| Usage analysis by cluster (#27) | The Capacity tab: cluster chips, verdict chips, the namespaces with Open in Quotas | `GET .../clusters/{cluster_id}/analysis/namespaces?kind=`, `GET .../analysis/recommendations?state=open` | `capacity:read` | Always | A cluster that does not answer keeps the last sweep's verdicts |
| Run sweep now (#27) | The same card | `POST .../clusters/{cluster_id}/analysis/sweeps:run` | `operations:run` | To an operator or admin | 422 `plugin-disabled` |

PatternFly 6 for each, read on 2026-12-03 (release 6.7.0): a list beside the detail of one item is the primary-detail pattern
(https://www.patternfly.org/patterns/primary-detail/design-guidelines: "A primary-detail layout is an interface that shows a
list of items and the corresponding details of the selected item"); the Access tab's kinds are a `ToggleGroup` ("can be used
when the user must select a single choice from a mutually exclusive set of options"); a detail is a `DescriptionList`
("particularly useful in context of detail pages, for a certain resource or item"); the confirmations are a `Modal` in the
portal ("Use a confirmation modal to validate user decisions and communicate their consequences"), kept in the page here as
the rounds of #150 and #23 keep theirs; pausing auto-approval is a button and a confirmation, not a `Switch`, because "When a
user toggles a switch, the change should save automatically" and a pause needs a reason; an action that is off is
`isAriaDisabled` ("Include the isAriaDisabled prop if the button is disabled, but should still be focusable") with its reason
in text. The other mappings are this contract's table under "Mapping" in `/mockup-to-page-react`.

New state in the model: `csel`, `cnsq` (the Clusters tab), `acl`, `aview`, `aq`, `asel`, `dq`, `dsel` (the Access tab),
`recState` (a recommendation applied or dismissed), `tsel`, `tstate` (the tier catalog), `chk`, `repKind`, `anCl`, `anKind`
(the Capacity tab), `popenBundle`, `paused`, `opsStarted`, `opSel`, `cancelReq` (the Admin tab), `rmonth` (the KPIs tab's reports) and `ract`, the one open
confirmation of this round (`where`, its fields `f`, and whether it was checked, sent or refused). New datasets: `CL_META`,
`ADOPT`, the `RB_*` objects of the Access tab, `DIRECTORY`, `DRIFT`, `TIER_LIMITS`, `BUNDLE`, `FORECAST`, `BACKTESTS`,
`PLUGINS`, `OPERATIONS`, `GIT_LOG`, `REPORT_MONTHS` and `NS_CREATED`; `ROLE_PERMS` gains `clusters:read` and `capacity:read` for every role, `quotas:write`
for the requester, `adoption:write` and `reports:read` for the operator, and `cmapi-admin`.

## Run it

`npm install`. `npm run dev:demo` runs the demo. `npm run dev` runs the portal: copy `config.example.json` to
`public/config.json` first, and name a real issuer and API in it.

`npm test` checks that `mockups/portal/dist/portal.html`, the generated model and the generated API types are current.
Then it runs the extractor and contract tests, the style check, the type check, the two builds, the portal's suites
(`tests/api`), the behaviour test and the parity test. The browser tests need `npx playwright install chromium`. The type
check of the API needs `npm ci --ignore-scripts` in `tools/openapi-types`. `npm run test:mutants` breaks the portal's
source 351 ways, one at a time, and each must fail the suite or the checks named with it.
