# Portal architecture: each mockup action and the call behind it

This folder holds one figure set. It shows the architecture of cmapi as the portal mockup sees it.

The source is `mockups/portal/Main.dc.html`, read in full at commit `ecc5cb3`, with the rows of the later mockup rounds added from the file at `b8228655` and the round of 2026-12-03 (rows 65 on). The list of built endpoints is `cmapi/contract/openapi.json`, which has 112 operations. `cmapi/tests/service/test_portal_map.py` holds this map to that file: a row that says built names an operation of it, a row that says not built names none, and the counts and the list of unused operations are true.

The map is held to the contract by a test. A row whose note starts "Proposed (#N)" is an action of a mockup round marked `data-proposed`: approved or awaiting approval, and not built in the portal, which does not call its endpoint yet (`cmapi-portal-ui/MOCKUP-CONTRACT.md`, "The `data-proposed` rule (#879)"). The portal that calls these endpoints is measured in `docs/09-portal-ui-testing.md`, each result with the cluster or the stand-in it ran on.

**The figures are older than the code (#209).** The five PNG files and the text twins of figures 1 to 5 show the state of the mockup's demo build, before #204 (2026-11-14). They are not drawn again yet (#209 is open), and this README changes no PNG file. The table above and the lists below are true of `main` (2026-11-18). Where a figure says otherwise, the table decides:

- **The portal** (`cmapi-portal-ui`, built from `main`) signs a person in through Keycloak and calls the API for its tabs: Workflow, New namespace, Namespaces, Quotas, Expiration, Requests, Approvals, Policies, Capacity, KPIs, Clusters, Access and Admin (`TABS` in `cmapi-portal-ui/src/portal/PortalApp.tsx`). Each endpoint marked built that an action of a built tab needs is called by the portal; the endpoints of the rows marked "Proposed (#N)" are not called yet. The figures draw those arrows dashed, and the portal as sample data.
- **The API** also has the plugins `capacity`, `expiration` and `policies` (`cmapi/src/cmapi/plugins/`), which figure 1 does not list.
- **The worker** has the job kinds `push_branch`, `open_pr`, `open_revert`, `pr_checks`, `apply`, `merge`, `watch_sync`, `prune`, `git_cleanup`, `git_reconcile`, `approval_timeout`, `channel_notify` and `rejections_prune` (`HANDLERS` in `cmapi/src/cmapi/jobs/__init__.py`). Figure 1 lists fewer.
- **Keycloak realm `cmapi`** is on CRC: imported on 2026-11-15 (`docs/15-keycloak-integration.md`, "Proof"). Figure 1 says it is not.
- **cmapi runs on CRC** (`docs/09-portal-ui-testing.md`, "Live on CRC"): the API, the worker, the front door and the database, with CRC as the registered cluster and pull requests on `cmapi-cluster-configs`. Figures 1 to 5 say that no workload runs on a cluster and that no cluster or Git host is connected.

## The counts

| Item | Count |
|---|---|
| Tabs in the mockup | 12, and the page frame: all 12 built (Clusters, Access and Admin since the round of 2026-12-03); the portal also has Namespaces from its own approved mockup (#484) |
| Actions in the mockup | 120 |
| Actions that make no call | 20 |
| Endpoints that the actions need | 101 |
| Endpoints built, in `openapi.json` | 99 |
| Endpoints built, not in `openapi.json` (`/docs`, `/redoc`) | 2 |
| Endpoints not built | 0 |

Every endpoint that an action needs is built: the ServiceAccount routes of #23 merged in PR #901, and the token route of #24 before it. The proposed regions are portal screens still to build, not missing API routes.

## How to read the figures

- A solid box is built. Its code is merged and has tests. Keycloak and LDAP are solid because they exist as shared services.
- A dashed box is not built, or not installed for cmapi.
- A solid arrow is a call that the built code makes.
- A dashed arrow is proposed. Its label says so.
- A grey box shows actions that make no call.
- Red text is a finding.

When the figures were drawn, the portal was dashed in each one: the React app `cmapi-portal-ui` ran on sample data and made no API call, so each arrow from a portal action is dashed, even where the endpoint is built. This is no longer true (see the note above).

Three boxes were dashed because their state was not certain or not there. Argo CD was not installed for cmapi. No cluster was registered, because cmapi ran nowhere. No Git host was connected to cmapi, and the record did not say if a `cluster-configs` repository existed. The note above gives the state of `main`.

## The figures

| Figure | File name | Shows |
|---|---|---|
| 1 | `1-system-overview.light.png`, `1-system-overview.dark.png` | The portal, the API, the worker, the database, and the services outside cmapi |
| 2 | `2-new-namespace-workflow.light.png`, `2-new-namespace-workflow.dark.png` | The New namespace tab and the Workflow tab |
| 3 | `3-requests-approvals.light.png`, `3-requests-approvals.dark.png` | The Requests tab, the Approvals tab and the page frame |
| 4 | `4-quotas.light.png`, `4-quotas.dark.png` | The Quotas tab |
| 5 | `5-expiration-policies-capacity-kpis.light.png`, `5-expiration-policies-capacity-kpis.dark.png` | The Expiration, Policies, Capacity and KPIs tabs |

## One row for each action

"Open the tab" is the tab button. In the Endpoint column, a row with two endpoints has one status for each, in the same order.

| No. | Tab | Action | Endpoint | Endpoint status | Figure | Note |
|---|---|---|---|---|---|---|
| 1 | New namespace | Open the tab | `GET /api/v1/tiers`<br>`POST /api/v1/capacity:place` | built<br>built | 2 | The tier list and the placement preview: `dryRun=true` ranks and holds nothing (#303). |
| 2 | New namespace | Environment buttons | `POST /api/v1/capacity:place` | built | 2 | The preview changes with the environment. |
| 3 | New namespace | Tier buttons | `POST /api/v1/capacity:place` | built | 2 | The preview changes with the tier. |
| 4 | New namespace | Check (dry run) | `POST /api/v1/clusters/{cluster_id}/namespaces` | built | 2 | With `?dryRun=true`. Called "Dry run" before #479; Submit stays off until it passes, and again after any change. |
| 5 | New namespace | Submit request | `POST /api/v1/capacity:place`<br>`POST /api/v1/clusters/{cluster_id}/namespaces` | built<br>built | 2 | The create sends the `placementId` from the placement call (#303). |
| 6 | New namespace | Form fields: the keys of `GET /api/v1/metadata-keys`, Region, Namespace (its locked ends), Expires (calendar, No expiry), Justification, Additional labels and annotations | `GET /api/v1/metadata-keys` | built | 2 | The fields, the name's two ends, the team's default, the expiry rules (`x-cmapi-expiration`) and the extra-key rules come from the answer (#336, #479; the form of `mockups/portal/new-namespace-479.html`). Check and Submit send the values. |
| 7 | New namespace | Links to the other portals | None | No endpoint | 2 | Each link opens the portal of a different instance. |
| 8 | Workflow | Open the tab | `GET /api/v1/requests/{request_id}`<br>`GET /api/v1/requests/{request_id}/events` | built<br>built | 2 | For one request. The design names no call for the Capacity, Pull request and Argo CD panels. |
| 9 | Workflow | Scenario buttons | None | No endpoint | 2 | They choose sample data. Mockup only. |
| 10 | Workflow | Step buttons | None | No endpoint | 2 | Playback in the browser. |
| 11 | Workflow | Reset | None | No endpoint | 2 | Playback in the browser. |
| 12 | Workflow | Back | None | No endpoint | 2 | Playback in the browser. |
| 13 | Workflow | Next step | None | No endpoint | 2 | Playback in the browser. |
| 14 | Workflow | Play or Pause | None | No endpoint | 2 | Playback in the browser. |
| 15 | Workflow | Back to current step | None | No endpoint | 2 | Playback in the browser. |
| 16 | Requests | Open the tab | `GET /api/v1/requests` | built | 3 |  |
| 17 | Requests | Search box | `GET /api/v1/requests` | built | 3 | With `?q=`. |
| 18 | Requests | Status chips (All, Open, Closed) | `GET /api/v1/requests` | built | 3 | The built `state` parameter takes `open` or `closed`, and `status` takes one lifecycle state. The portal sends `state` (`cmapi-portal-ui/src/portal/RequestsTab.tsx`). |
| 19 | Requests | Previous and Next | `GET /api/v1/requests` | built | 3 | With `?cursor=`. |
| 20 | Requests | Open at current step (row) | `GET /api/v1/requests/{request_id}`<br>`GET /api/v1/requests/{request_id}/events` | built<br>built | 3 | Then the Workflow tab shows the request. |
| 21 | Requests | Replay a policy rejection | None | No endpoint | 3 | On the prod instance only. It opens a sample scenario. |
| 22 | Requests | Replay a wrong-instance request | None | No endpoint | 3 | It opens a sample scenario. |
| 23 | Approvals | Open the tab | `GET /api/v1/requests` | built | 3 | With `?status=pending_approval&approver=me`. |
| 24 | Approvals | Open at current step | `GET /api/v1/requests/{request_id}`<br>`GET /api/v1/requests/{request_id}/events` | built<br>built | 3 | Then the Workflow tab shows the request. An expiry request opens the Expiration tab instead. |
| 25 | Approvals | Confirm reject | `POST /api/v1/requests/{request_id}:reject` | built | 3 | The second click on Reject. It sends the reason. |
| 26 | Approvals | Approve | `POST /api/v1/requests/{request_id}:approve` | built | 3 |  |
| 27 | Approvals | Reject (first click) | None | No endpoint | 3 | It opens the reason field. |
| 28 | Page frame, on every | Swagger link | `GET /docs` | built | 3 |  |
| 29 | Page frame, on every | ReDoc link | `GET /redoc` | built | 3 |  |
| 30 | Page frame, on every | Instance buttons | None | No endpoint | 3 | Mockup only. Each instance is a separate deployment with its own URL. |
| 31 | Quotas | Open the tab | `GET /api/v1/quotas` | built | 4 |  |
| 32 | Quotas | Needs attention chips | `GET /api/v1/quotas` | built | 4 | With `state=`: `near-limit`, `tier-outdated` or `open-request`. The built endpoint has the `state` parameter. The mockup's other chips (Quota tight, Recommendation, Oversized, Idle) need the usage analysis, which is not built (#310). |
| 33 | Quotas | Pick a suggestion | `GET /api/v1/quotas` | built | 4 | The list jumps to the row and selects it. The design names no parameter for this jump. The portal uses `?startsWith=` and the address `#quotas?ns={cluster}/{name}` (`cmapi-portal-ui/MOCKUP-CONTRACT.md`). |
| 34 | Quotas | Show all matches | `GET /api/v1/quotas` | built | 4 | With `?q=`. |
| 35 | Quotas | Clear the match chip | `GET /api/v1/quotas` | built | 4 |  |
| 36 | Quotas | Env, Cluster and Tier chips | `GET /api/v1/quotas` | built | 4 | With `env=`, `clusterId=` and `tier=`. |
| 37 | Quotas | Sort and Per page chips | `GET /api/v1/quotas` | built | 4 | The built `sort` takes `name`, `used` or `severity` (`cmapi/src/cmapi/plugins/quotas/__init__.py`; the portal's sorts are in `QuotasTab.tsx`). |
| 38 | Quotas | A to Z letters | `GET /api/v1/quotas` | built | 4 | With `?startsWith=`. |
| 39 | Quotas | Previous and Next | `GET /api/v1/quotas` | built | 4 | With `?cursor=`. |
| 40 | Quotas | Back to the first page | `GET /api/v1/quotas` | built | 4 | After a 400 `invalid-cursor`. |
| 41 | Quotas | Type in the search box | `GET /api/v1/quotas:suggest` | built | 4 | After two characters. |
| 42 | Quotas | Export CSV | `GET /api/v1/quotas:export` | built | 4 |  |
| 43 | Quotas | Manage (row) | `GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}` | built<br>built | 4 | The quota in Git and on the cluster, with the namespace's ETag (story #22), and the namespace, for the protection (#366). |
| 44 | Quotas | Plan change | `PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}`<br>`PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota` | built<br>built | 4 | The design sends a tier to the namespace PATCH with `?dryRun=true` and a custom size to `…/quota`, and so does the portal (story #22). That Plan change is a dry run is inferred. |
| 45 | Quotas | Submit change | `PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}`<br>`PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota` | built<br>built | 4 | The design sends a tier to the namespace PATCH and a custom size to `…/quota`, and so does the portal (story #22), with `If-Match` and an `Idempotency-Key`. It also sends the protection label of an operator (`cmapi.net/protected`, #366) in the same PATCH. |
| 46 | Quotas | Open at current step (namespace with an open request) | `GET /api/v1/requests/{request_id}`<br>`GET /api/v1/requests/{request_id}/events` | built<br>built | 4 | Shown when a request is open on the namespace. |
| 47 | Quotas | Close (export preview) | None | No endpoint | 4 | It hides the preview. |
| 49 | Quotas | New size buttons and fields | None | No endpoint | 4 | Small, medium, large, custom, the cpu and memory fields, Justification. Plan and Submit send the values. |
| 50 | Expiration | Open the tab | `GET /api/v1/expirations` | built | 5 |  |
| 51 | Expiration | State chips | `GET /api/v1/expirations` | built | 5 | With `state=`. |
| 52 | Expiration | Search box | `GET /api/v1/expirations` | built | 5 | With `q=`. The design's parameter list had no search parameter; the API takes `q` as GET /api/v1/quotas does (#318). |
| 53 | Expiration | Env chips | `GET /api/v1/expirations` | built | 5 | With `env=`. |
| 54 | Expiration | Previous and Next | `GET /api/v1/expirations` | built | 5 | With `?cursor=`. |
| 55 | Expiration | Manage (row) | `GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration` | built | 5 | The date in Git with the namespace's ETag, which the expiry writes send (story #25). |
| 56 | Expiration | Submit: Request make permanent | `POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:makePermanent` | built | 5 |  |
| 57 | Expiration | Submit: Set expiry | `POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:set` | built | 5 |  |
| 58 | Expiration | Submit: Extend | `POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:extend` | built | 5 |  |
| 59 | Expiration | Action buttons and date field | None | No endpoint | 5 | Extend 7, 14 or 30 days, Make permanent, Set a date. Submit sends the choice. |
| 60 | Policies | Open the tab | `GET /api/v1/policies/results`<br>`GET /api/v1/policies/rejections` | built<br>built | 5 | The Clusters and Results by policy cards are in the answer of `/policies/results` (`clusters`, `policies`), from one read of the watch: the design's `GET /api/v1/policies` is folded into it (#302, both designs and the arbitration). |
| 61 | Policies | Cluster chips | `GET /api/v1/policies/results` | built | 5 | With `clusterId=`. |
| 62 | Policies | Show failures (row) | `GET /api/v1/policies/results` | built | 5 | With `policy=`. |
| 63 | Capacity | Open the tab | `GET /api/v1/capacity` | built | 5 | The tab has no other action. Live from each cluster's watch of its quotas and nodes (#302); usage and history wait for cmapi-capacity's snapshots (#21). |
| 64 | KPIs | Open the tab | `GET /api/v1/admin/kpi` | built | 5 | The tab has no other action. The built endpoint returns seven live KPIs from the database, the database's figures and the figures of one component (`cmapi/src/cmapi/core/kpi.py`). |
| 65 | Requests | Cancel, after its confirmation (row) | `POST /api/v1/requests/{request_id}:cancel` | built | — | Proposed (#150): mockup only, the portal does not call it. Offered to the requester or an operator before an apply or a merge starts. |
| 66 | Requests | Retry, after its confirmation (row) | `POST /api/v1/requests/{request_id}:retry` | built | — | Proposed (#150). `requests:retry`, on failed, merge_failed or sync_failed. |
| 67 | Requests | Revert, after its confirmation (row) | `POST /api/v1/requests/{request_id}:revert` | built | — | Proposed (#150). `requests:retry`, on a merged sync_failed request. |
| 68 | Requests | Confirm prune, after the typed name (row) | `POST /api/v1/admin/prune:confirm` | built | — | Proposed (#150). `operations:run`, on a delete awaiting its prune in apply delivery. |
| 69 | Workflow | Actions on this request: Cancel, Retry, Revert, Confirm prune | `POST /api/v1/requests/{request_id}:cancel`<br>`POST /api/v1/requests/{request_id}:retry`<br>`POST /api/v1/requests/{request_id}:revert`<br>`POST /api/v1/admin/prune:confirm` | built<br>built<br>built<br>built | — | Proposed (#150). The same four as the Requests row, on the request at the step in view. |
| 70 | Quotas | Delete namespace, after its confirmation | `DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}` | built | — | Proposed (#150). The confirmation shows the `?dryRun=true` plan; the send carries If-Match and an Idempotency-Key. |
| 71 | Workflow | Event names (open or close) | None | No endpoint | — | Proposed (#840). The table of event labels, in the browser. |
| 72 | Page frame, on every | Signed in as | None | No endpoint | — | Proposed (#150). Mockup only: it changes the sample person. The portal reads `GET /api/v1/me` (row of the page frame's load). |
| 73 | Quotas | Service accounts card (Manage, row) | `GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts` | built | — | Built (#23, #24): the portal's Service accounts card (PR #934) on the routes of PR #901. |
| 74 | Quotas | Create service account: Check (dry run), Submit request | `POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts` | built | — | Proposed (#23). |
| 75 | Quotas | Add role grant: Check (dry run), Submit request | `POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/grants` | built | — | Proposed (#23). |
| 76 | Quotas | Add SCC grant: Check (dry run), Submit request | `POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/scc` | built | — | Proposed (#23). |
| 77 | Quotas | Remove a role grant (✕ on its label) | `DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/grants/{grant}` | built | — | Proposed (#23). |
| 78 | Quotas | Remove an SCC grant (✕ on its label) | `DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/scc/{scc}` | built | — | Proposed (#23). |
| 79 | Quotas | Delete service account | `DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}` | built | — | Proposed (#23). |
| 80 | Quotas | Issue token, shown once with Copy | `POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/tokens` | built | — | Proposed (#24). No Idempotency-Key and no dry run: a retry is a new token. |
| 81 | Quotas | A service account's kebab menu (open or close) | None | No endpoint | — | Proposed (#23). In the browser. |
| 82 | Page frame, on every | Load: who is signed in, and the tabs they may open | `GET /api/v1/me` | built | — | The portal calls it (#204). Its row was missing. |
| 83 | Clusters | Open the tab | `GET /api/v1/clusters` | built | — | Built (#15): the Clusters tab (`src/portal/ClustersTab.tsx`). Each row's Delivery is its `delivery.mode`, from configuration: no call per cluster (#968). |
| 84 | Clusters | Open (row) | `GET /api/v1/clusters/{cluster_id}`<br>`GET /api/v1/clusters/{cluster_id}/health`<br>`GET /api/v1/clusters/{cluster_id}/sync`<br>`GET /api/v1/clusters/{cluster_id}/capacity`<br>`GET /api/v1/clusters/{cluster_id}/capacity/history`<br>`GET /api/v1/clusters/{cluster_id}/namespaces`<br>`GET /api/v1/clusters/{cluster_id}/adoption/candidates`<br>`GET /api/v1/clusters/{cluster_id}/adoption/skipped` | built<br>built<br>built<br>built<br>built<br>built<br>built<br>built | — | Built (#15, #21, #26): the cluster's import and health, delivery, snapshot, namespaces and adoption candidates; each card asks its own permission in the cluster's environment. |
| 85 | Clusters | Probe now | `POST /api/v1/clusters/{id}:probe` | built | — | Built (#15). `operations:run`; no dry run and no Idempotency-Key. |
| 86 | Clusters | Run snapshot now | `POST /api/v1/clusters/{cluster_id}/capacity/snapshots:run` | built | — | Built (#21). `operations:run`. |
| 87 | Clusters | Search the cluster's namespaces | `GET /api/v1/clusters/{cluster_id}/namespaces` | built | — | Built (#15). With `q=`. |
| 88 | Clusters | Scan for adoption: Check (dry run), Open adoption requests | `POST /api/v1/clusters/{cluster_id}/adoption:scan` | built | — | Built (#26). A dry run first; `dryRun=false` with the candidates that passed, a Justification and an Idempotency-Key. `adoption:write`. |
| 89 | Clusters | Open in Quotas (namespace row) | `GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota` | built | — | Built (#15). Opens the namespace's detail (`#quotas?ns=<cluster>/<ns>`), as Manage does. |
| 90 | Access | Open the tab, and the Cluster chips | `GET /api/v1/clusters/{cluster_id}/users` | built | — | Built (#15): the Access tab (`src/portal/AccessTab.tsx`). Users is the first view. |
| 91 | Access | Kind buttons and the filter | `GET /api/v1/clusters/{cluster_id}/clusterroles`<br>`GET /api/v1/clusters/{cluster_id}/clusterrolebindings`<br>`GET /api/v1/clusters/{cluster_id}/sccs`<br>`GET /api/v1/clusters/{cluster_id}/users`<br>`GET /api/v1/clusters/{cluster_id}/groups` | built<br>built<br>built<br>built<br>built | — | Built (#15). The filter sends `q=`; a list longer than a page has Previous and Next. Each object as it is, a binding with who made it: no Findings column (#986). |
| 92 | Access | Show grants (a user) | `GET /api/v1/clusters/{cluster_id}/users/{name}`<br>`GET /api/v1/clusters/{cluster_id}/users/{name}/bindings` | built<br>built | — | Built (#15). |
| 93 | Access | Show grants (a group) | `GET /api/v1/clusters/{cluster_id}/groups/{name}`<br>`GET /api/v1/clusters/{cluster_id}/groups/{name}/bindings` | built<br>built | — | Built (#15). |
| 94 | Access | Close (the grants) | None | No endpoint | — | Built (#15). In the browser. |
| 95 | Access | Find a person (typing) | `GET /api/v1/directory/users` | built | — | Built (#15). From 2 characters; docs/02's PeoplePicker. |
| 96 | Access | Pick a person | `GET /api/v1/directory/users/{username}` | built | — | Built (#15). Then the person's User on the cluster (`GET .../users/{username}`): a 404 says OpenShift has none yet. |
| 97 | Access | Show the person's grants | `GET /api/v1/clusters/{cluster_id}/users/{name}/bindings` | built | — | Built (#15). |
| 98 | Quotas | Manage (row): the built cards of the detail | `GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/drift`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/roles`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/rolebindings`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/usage`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/analysis`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/limitrange`<br>`GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/metadata` | built<br>built<br>built<br>built<br>built<br>built<br>built | — | Built (#15, #27, #22, #481): the portal's Drift from Git, Usage and analysis, Container limits, Labels and annotations (read only) and Roles and role bindings cards (`cmapi-portal-ui/src/portal/QuotasRound.tsx`), each read with its own permission. |
| 99 | Quotas | Apply a recommendation: Check (dry run), Apply recommendation | `POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/recommendations/{rid}:apply` | built | — | Built (#29): the Usage and analysis card's Apply, which replaces "Use this size" (the owner's decision 24, answer 2; row 48 is gone with it from the mockup). `?dryRun=true` first; If-Match and an Idempotency-Key. |
| 100 | Quotas | Dismiss a recommendation | `POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/recommendations/{rid}:dismiss` | built | — | Built (#29). A reason and an end date; no dry run. |
| 101 | Quotas | Change some limits: Check (dry run), Change limits | `PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/limitrange` | built | — | Built (#22). |
| 102 | Quotas | Set every limit: Check (dry run), Set limits | `PUT /api/v1/clusters/{cluster_id}/namespaces/{ns}/limitrange` | built | — | Built (#22). A second origin also needs `PUT` in the API's CORS policy (#970); the front door's one origin needs none. |
| 103 | Quotas | Tier catalog: tier buttons | `GET /api/v1/tiers/{tier}`<br>`GET /api/v1/tiers/{tier}/namespaces` | built<br>built | — | Built (#26): the Tier catalog card (`cmapi-portal-ui/src/portal/QuotasRound.tsx`). |
| 104 | Quotas | Tier catalog: state chips | `GET /api/v1/tiers/{tier}/namespaces` | built | — | Built (#26). With `state=`. |
| 105 | Quotas | Re-render outdated | `POST /api/v1/operations` | built | — | Built (#26). Starts tiers-rerender with an Idempotency-Key; `operations:run` in each environment of its parameters. |
| 106 | Policies | Bundle on each cluster (open or close) | `GET /api/v1/policies` | built | — | Built in the portal (#26): `src/portal/BundleCard.tsx`. Closed at first; its count is read with the tab. |
| 107 | Capacity | Open the tab: the built cards | `GET /api/v1/capacity/history`<br>`GET /api/v1/capacity/forecast`<br>`GET /api/v1/capacity/reports`<br>`GET /api/v1/clusters/{cluster_id}/analysis/namespaces`<br>`GET /api/v1/clusters/{cluster_id}/analysis/recommendations` | built<br>built<br>built<br>built<br>built | — | Built (#27, #29): the Capacity tab's cards (`cmapi-portal-ui/src/portal/CapacityRound.tsx`). The reports need `reports:read`. The verdict chips count from the kind's own answer (`counts` over the other filters, #971, #994). |
| 108 | Capacity | Check a size | `POST /api/v1/capacity:check` | built | — | Built (#27). Advisory: it holds nothing, so no confirmation. |
| 109 | Capacity | Report kind chips | `GET /api/v1/capacity/reports` | built | — | Built (#29). With `kind=`. |
| 110 | Capacity | Analysis: cluster and verdict chips | `GET /api/v1/clusters/{cluster_id}/analysis/namespaces`<br>`GET /api/v1/clusters/{cluster_id}/analysis/recommendations` | built<br>built | — | Built (#27). With `kind=`. |
| 111 | Capacity | Run sweep now | `POST /api/v1/clusters/{cluster_id}/analysis/sweeps:run` | built | — | Built (#27). `operations:run` in the cluster's environment. |
| 112 | Admin | Open the tab | `GET /api/v1/version`<br>`GET /api/v1/admin/integrations`<br>`GET /api/v1/admin/plugins`<br>`GET /api/v1/admin/auto-approval`<br>`GET /api/v1/operations`<br>`GET /api/v1/admin/git-log` | built<br>built<br>built<br>built<br>built<br>built | — | Built in the portal (#26): `src/portal/AdminTab.tsx`. The tab shows to everyone with `clusters:read` (decision 24, answer 4); each card is read with its own permission, and a card the person may not read sends no call. |
| 113 | Admin | Reload rules | `POST /api/v1/admin/reload` | built | — | Built in the portal (#26). `admin:reload`; no dry run. Its "Hash in use" needs a read the API lacks (#969). |
| 114 | Admin | Pause auto-approval | `POST /api/v1/admin/auto-approval:pause` | built | — | Built in the portal (#26). `approvals:pause`, with a reason. |
| 115 | Admin | Resume auto-approval | `POST /api/v1/admin/auto-approval:resume` | built | — | Built in the portal (#26). |
| 116 | Admin | Start an operation (template chips) | `POST /api/v1/operations` | built | — | Built in the portal (#26). With an Idempotency-Key. `reconcile` also needs `approvals:pause`, takes no parameter and pauses auto-approval first. |
| 117 | Admin | Open (operation row) | `GET /api/v1/operations/{operation_id}` | built | — | Built in the portal (#26). |
| 118 | Admin | Cancel operation | `POST /api/v1/operations/{operation_id}:cancel` | built | — | Built in the portal (#26). |
| 119 | Every proposed confirmation | Cancel, Not now, Close, and "Mockup only" switches | None | No endpoint | — | Proposed. In the browser; "Mockup only" switches the sample answer. |
| 120 | KPIs | Reports card (open the tab) | `GET /api/v1/reports/kpis`<br>`GET /api/v1/reports/namespaces`<br>`GET /api/v1/reports/quota-efficiency`<br>`GET /api/v1/reports/unmanaged-namespaces` | built<br>built<br>built<br>built | — | Built in the portal (#27): `src/portal/ReportsCard.tsx`, the monthly KPI export, the namespaces created in 30 days, the quota efficiency and the unmanaged namespaces by cluster. `reports:read`. |
| 121 | KPIs | Reports: month chips | `GET /api/v1/reports/kpis` | built | — | Built in the portal (#27). With `month=`. |

## Actions with no endpoint in the design

- **Placement preview.** The design has `POST /api/v1/capacity:place`, which also makes a reservation. It names no call that ranks clusters and reserves nothing. The built call takes `dryRun=true`, as every write of the API does, to rank without a hold (#303).
- **Pick a suggestion.** The mockup jumps to one row by its key. The design names no parameter for this jump.
- **Search box of the Expiration tab.** The design's parameter list for `GET /api/v1/expirations` has no search parameter. The built endpoint takes `q`, as `GET /api/v1/quotas` does (#318).
- **Clusters and Results by policy cards.** The mockup names no call for these two cards. The built `GET /api/v1/policies/results` answers them with its `clusters` and `policies`, so the counts and the rows come from one read (#302).
- **Capacity, Pull request and Argo CD panels of the Workflow tab.** The design names no call for them.
- **Instance buttons, scenario buttons and replay buttons.** These are mockup controls. They have no endpoint, and they need none.

## Built endpoints that no mockup action calls

The mockup has no action for these 13 operations of `openapi.json`, each for the reason given:

- `GET /api/v1/requests/{request_id}/approval-status`: the cmapi check in CI asks it whether a request is approved and which plan hash its pull request must carry; a person reads the same on the request itself
- `POST /api/v1/webhooks/git`: the Git host's webhook (#783). The host calls it, never a person, so no portal action ever will
- `POST /api/v1/webhooks/argocd`: Argo CD's notification (#26); Argo CD calls it, never a person
- `POST /api/v1/clusters/{cluster_id}/namespaces/{ns}:adopt`: one adoption; the portal's Adopt view calls it, from its own approved mockup (docs/reviews/2026-11-14-issue-26-adoption/mockup-adopt.html), and Main.dc.html's Clusters tab calls the scan of many
- `PUT /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota`: it sets every sizable value at once, for a client that holds the whole set; the Quotas tab's change sends only what changes (its PATCH, and the tier through the namespace PATCH, story #22)
- `PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/metadata` and `PUT /api/v1/clusters/{cluster_id}/namespaces/{ns}/metadata`: the portal's Namespaces tab changes labels and annotations, from its own approved mockup (#484), with that metadata PATCH; #930 records that its labels-only change names the metadata plugin
- `GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}`, `GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/grants`, `GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/scc`, and `GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/metadata`, `PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/metadata` and `PUT /api/v1/clusters/{cluster_id}/namespaces/{ns}/serviceaccounts/{sa}/metadata`: story #23. The Service accounts card (rows 65 to 77) reads one call for the namespace, each row with its grants and SCC grants (D1), so it needs none of the reads of one ServiceAccount; the approved mockup has no screen for a ServiceAccount's labels and annotations

## Text twins

Each block gives the same points as its figure.

```text
Figure 1: the whole system
PORTAL (dashed: not on the API)
  cmapi-portal-ui, a React app on sample data, with no sign-in
  nine tabs: Workflow, New namespace, Quotas, Expiration, Requests, Approvals, Policies, Capacity, KPIs
  - - proposed - -> cmapi-api (REST calls)
  - - proposed - -> Keycloak (sign-in, Authorization Code with PKCE)
CMAPI
  cmapi-api (built): core/auth.py, routers/requests.py, plugins/namespaces, routers/admin.py, core/pipeline.py,
    plugins/quotas and tiers, core/validate, plugins/directory, core/registry.py, routers/me and health
    not built: capacity snapshots, placement,
    service accounts, grants, tokens, the Argo CD webhook (operations: built, #26, with no portal action; the Git webhook: built,
    #783, called by the Git host)
    ------> Keycloak (JWKS, admin API)
    ------> PostgreSQL (requests, approvals, audit, jobs)
    - - proposed - -> cmapi-capacity
    - - proposed - -> managed cluster (watch)
  PostgreSQL 16 through CloudNativePG (built; proven on kind, not on CRC)
  cmapi-capacity (not built; capacity is simulated today)
  cmapi-worker (built): open_pr, pr_checks, watch_sync, prune, open_revert, approval_timeout, channel_notify,
    core/git (gitea, github), core/sync.py (apply or argocd)
    not built: expire_check, reservation_expiry, policy_report_sweep, import_clusters, reconcile, kpi_export,
    outbox_publish, operations
    ------> PostgreSQL (claims jobs with SKIP LOCKED)
    - - proposed - -> managed cluster (apply mode)
    - - proposed - -> Argo CD (read sync)
    - - proposed - -> Git host (bot PR)
OUTSIDE CMAPI
  Keycloak (exists, shared; realm cmapi is not on CRC yet)  - - proposed - -> LDAP (user federation)
  LDAP (exists, shared; the bind user cmapi-ldap-bind exists)
  Managed cluster (dashed: none registered yet)
  Argo CD (dashed: not installed for cmapi anywhere)  - - proposed - -> managed cluster (sync)
  Git host, cluster-configs (dashed: not connected to cmapi yet; the github adapter never ran against GitHub, #61)
```

```text
Figure 2: New namespace and Workflow
New namespace tab
  Open the tab, Environment buttons, Tier buttons
    - - proposed - -> GET /api/v1/tiers [built]
    - - proposed - -> POST /api/v1/capacity:place [not built]
    behind: plugins/tiers (built); Capacity plugin, cmapi-capacity (not built)
  Dry run, Submit request
    - - proposed - -> POST /api/v1/clusters/{cluster_id}/namespaces [built]
    behind: plugins/namespaces (built)
  Check (dry run): the button of #479, the same call
  Form fields (6)
    - - proposed - -> GET /api/v1/metadata-keys [built]: the keys, the name's ends, the defaults, the expiry and extra-key rules
  Links to the other portals
    no call: a link opens a portal
Workflow tab
  Open the tab
    - - proposed - -> GET /api/v1/requests/{request_id} [built]
    - - proposed - -> GET /api/v1/requests/{request_id}/events [built]
    behind: routers/requests.py (built)
  Scenario buttons, Step buttons, Reset, Back, Next step, Play or Pause, Back to current step
    no call: playback of data already loaded
```

```text
Figure 3: Requests, Approvals and the page frame
Requests tab
  Open the tab, Search box, Status chips (All, Open, Closed), Previous and Next
    - - proposed - -> GET /api/v1/requests [built]
    behind: routers/requests.py (built)
  Open at current step (row)
    - - proposed - -> GET /api/v1/requests/{request_id} [built]
    - - proposed - -> GET /api/v1/requests/{request_id}/events [built]
    behind: routers/requests.py (built)
  Replay a policy rejection, Replay a wrong-instance request
    no call: a sample scenario: mockup only
Approvals tab
  Open the tab
    - - proposed - -> GET /api/v1/requests [built]
    behind: routers/requests.py (built)
  Open at current step
    - - proposed - -> GET /api/v1/requests/{request_id} [built]
    - - proposed - -> GET /api/v1/requests/{request_id}/events [built]
    behind: routers/requests.py (built)
  Confirm reject
    - - proposed - -> POST /api/v1/requests/{request_id}:reject [built]
    behind: routers/requests.py (built)
  Approve
    - - proposed - -> POST /api/v1/requests/{request_id}:approve [built]
    behind: routers/requests.py (built)
  Reject (first click)
    no call: opens the reason field
Page frame, on every tab
  Swagger link, ReDoc link
    - - proposed - -> GET /docs [built]
    - - proposed - -> GET /redoc [built]
    behind: main.py (built)
  Instance buttons
    no call: mockup only: one portal per instance
```

```text
Figure 4: Quotas
Quotas tab
  Open the tab, Needs attention chips, Pick a suggestion, Show all matches, Clear the match chip, Env, Cluster and Tier chips, Sort and Per page chips, A to Z letters, Previous and Next, Back to the first page
    - - proposed - -> GET /api/v1/quotas [built]
    behind: plugins/quotas (built)
  Type in the search box
    - - proposed - -> GET /api/v1/quotas:suggest [built]
    behind: plugins/quotas (built)
  Export CSV
    - - proposed - -> GET /api/v1/quotas:export [built]
    behind: plugins/quotas (built)
  Manage (row)
    - - proposed - -> GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota [built]
    behind: plugins/quotas (built)
  Plan change, Submit change
    - - proposed - -> PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota [built]
    - - proposed - -> PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns} [built]
    behind: plugins/quotas (built); plugins/namespaces (built)
  Open at current step (locked)
    - - proposed - -> GET /api/v1/requests/{request_id} [built]
    - - proposed - -> GET /api/v1/requests/{request_id}/events [built]
    behind: routers/requests.py (built)
  Close (export preview), New size buttons and fields
    no call: in the browser; Plan and Submit send the values
```

```text
Figure 5: Expiration, Policies, Capacity and KPIs
Expiration tab
  Open the tab, State chips, Search box, Env chips, Previous and Next
    - - proposed - -> GET /api/v1/expirations [built]
    behind: plugins/expiration (built): the watch cache and rules.py
  Manage (row)
    - - proposed - -> GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration [built]
    behind: plugins/expiration (built): the date in Git under the namespace's ETag
  Submit: Request make permanent
    - - proposed - -> POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:makePermanent [built]
    behind: plugins/namespaces (built): plan from Git under If-Match
  Submit: Set expiry
    - - proposed - -> POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:set [built]
    behind: plugins/namespaces (built): plan from Git under If-Match
  Submit: Extend
    - - proposed - -> POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/expiration:extend [built]
    behind: plugins/namespaces (built)
  Action buttons and date field
    no call: the choice goes with Submit
Policies tab
  Open the tab, Cluster chips, Show failures (row)
    - - proposed - -> GET /api/v1/policies/results [built]
    - - proposed - -> GET /api/v1/policies/rejections [built]
    behind: plugins/policies (built): the watch of each cluster's policy reports, and policy_rejections
Capacity tab
  Open the tab
    - - proposed - -> GET /api/v1/capacity [built]
    behind: plugins/capacity (built): each cluster's quota ledger and node watch; cmapi-capacity's snapshots (not built)
KPIs tab
  Open the tab
    - - proposed - -> GET /api/v1/admin/kpi [built]
    behind: routers/admin.py, core/kpi.py (built)
```

## Diagram sources

`source.html` is the source of the five figures. The PNG files come from it. Do not edit a PNG file.

To render the figures again, run this command from the root of the repository:

```sh
diagram-render docs/diagrams/portal-architecture/source.html docs/diagrams/portal-architecture \
  1-system-overview,2-new-namespace-workflow,3-requests-approvals,4-quotas,5-expiration-policies-capacity-kpis
```

`diagram-render` comes with diagram-kit. The command writes a light and a dark PNG for each figure. It writes nothing if a check fails.

After each render, open each PNG and look at it. The checks do not find a line that crosses a label.

Change the page, the PNG files, the table and the text twins in the same commit. When an endpoint is built, make its box solid and change its row.
