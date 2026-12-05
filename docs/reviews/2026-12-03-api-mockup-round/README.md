# Mockup round: screens for the built API that had none (2026-12-03)

Mockup round for the owner's approval; the portal is not built. Opus 5.5 built it on `mockup/live-reads-analysis-round` from
main `b8228655`: the regions of `mockups/portal/Main.dc.html`, their logic, `MOCKUP-CONTRACT.md`'s section "Proposed in the
mockup, not built: the built API with no screen", and the portal map. Every new region carries `data-proposed` with its story,
so the parity checks hold the portal to everything built as before (#879).

Before the round, 75 of the 99 operations of `cmapi/contract/openapi.json` (main `53725c25`, with #909's reports) had no action in the mockup. After it, 7 have none,
each with its reason in `docs/diagrams/portal-architecture/README.md`, "Built endpoints that no mockup action calls".

## The screens, where they go, and why

| Screen | Where | Story | Why there | The design it implements |
|---|---|---|---|---|
| Clusters: the list, then one cluster's import and health with Probe now, its delivery, its capacity snapshot with Run snapshot now, its namespaces, and the adoption scan | A new tab, after KPIs | #15, #21, #26 | The nine tabs are about namespaces and requests; nothing shows one cluster. A list beside one item's detail is the primary-detail pattern, as the Quotas tab already does | docs/02:193-194, "core \| GET /api/v1/clusters, GET /, GET /health" and "POST /api/v1/clusters/{id}:probe \| Read one cluster with its held credential (`operations:run`)"; docs/02:211, "sync \| GET /sync (ArgoCD Application)"; docs/02:210, "POST /capacity/snapshots:run"; docs/02:214, "POST /adoption:scan under the cluster path" |
| Access: ClusterRoles, ClusterRoleBindings, SCCs, users and groups of a cluster, every grant that reaches one user or group, and a person found in the directory | A new tab, after Clusters | #15 | Who can do what is asked across namespaces, by security and by support, and it is read only; folding it into Clusters would hide it under one cluster's other cards | docs/02:208-209, "rbac-read \| GET /namespaces/{ns}/roles, /rolebindings; GET /clusterroles, /clusterrolebindings; GET /sccs \| Read live" and "identity-read \| GET /users, /users/{name}, /users/{name}/bindings; GET /groups, …"; docs/02:2426, "PeoplePicker from GET /directory/users" |
| A namespace's drift, its live Roles and RoleBindings, its usage and analysis with the recommendation's Apply and Dismiss, its container limits, its labels and annotations | The Quotas tab's namespace detail, under Service accounts | #15, #22, #27, #29, #481 | Each is about the namespace already open there, as the quota change and the service accounts are | docs/02:211, "GET /namespaces/{ns}/drift (Git vs live)"; docs/02:210, "/namespaces/{ns}/usage, /namespaces/{ns}/analysis"; docs/03:133-138, "From recommendation to change" and "A team can dismiss a recommendation with a reason and an end date"; docs/02:200, "limitranges \| GET, PUT, PATCH /namespaces/{ns}/limitrange"; docs/02:198, "metadata \| GET, PATCH, PUT /namespaces/{ns}/metadata" |
| Tier catalog: a tier's values in each environment, its namespaces current or outdated, and Re-render outdated | The Quotas tab, under the detail | #26 | The Tier filter is there, and so are the namespaces a tier sizes | docs/02:207, "tiers \| GET /tiers, GET /tiers/{tier}, GET /tiers/{tier}/namespaces \| … re-rendering is the tiers-rerender operation" |
| Bundle on each cluster | The Policies tab, after Clusters | #26 | It is the policies' own view | docs/02:211, "the policies plugin adds GET /api/v1/policies" |
| CPU commitment over 7 days and the forecast; Check a size; Stored reports; Usage analysis by cluster with Run sweep now | The Capacity tab, under Clusters | #27, #29 | Fleet capacity over time and the day's verdicts are capacity views | docs/02:210, "capacity \| GET /capacity, /capacity/history, … /analysis/namespaces; POST /capacity/snapshots:run, /analysis/sweeps:run … POST /capacity:check" |
| Reports: the monthly KPI export, the namespaces created in 30 days, the quota efficiency, the unmanaged namespaces by cluster | The KPIs tab, after Dashboards | #27 | The KPI export and the efficiency are KPIs; the tab already needs `reports:read` in the portal | docs/02:212, "reports \| GET /api/v1/reports/namespaces?createdSince=30d, /api/v1/reports/quota-efficiency"; docs/02:214, "GET /api/v1/reports/unmanaged-namespaces" |
| Admin: version, integrations and plugins; Reload rules; the auto-approval switch; operations (start, steps, cancel); recent commits | A new tab, after Access | #26 | These are the instance's own controls, with permissions that only operators and admins hold | docs/02:196, "core \| GET /api/v1/me; GET /api/v1/admin/plugins; POST /api/v1/admin/reload; … POST, GET /api/v1/operations, GET /api/v1/operations/{id}, POST /api/v1/operations/{id}:cancel; GET /api/v1/admin/integrations"; docs/02:1934, "Kill switch \| POST /api/v1/admin/auto-approval:pause and :resume (cmapi-admin)" |

Every write opens a confirmation in the page, never `window.confirm`, with Check (dry run) where the API has a dry run, then
the send, and the API's answer: its success, or its problem in the API's words, switched by a button marked "Mockup only".
Actions follow the person's permissions (docs/14's table): an action that is off keeps its button, `aria-disabled`, with
the API's 403 in visible text. A fourth sample person, `ada` (cmapi-admin), joins the "Signed in as" switch of #150, because
only cmapi-admin holds `admin:reload` and `approvals:pause`.

## PatternFly 6, read on 2026-12-03 (the site's release 6.7.0)

| The mockup's part | PatternFly component, and the sentence it rests on |
|---|---|
| A list and the detail of the one picked (Clusters, Access, Operations) | Primary-detail, https://www.patternfly.org/patterns/primary-detail/design-guidelines: "A primary-detail layout is an interface that shows a list of items and the corresponding details of the selected item." |
| Every list | Table, https://www.patternfly.org/components/table/design-guidelines: "When columns no longer fit within the width of the viewport, they are stacked so that data in each row is displayed as sets of attribute-value pairs." |
| The Access tab's kinds, the tier buttons | Toggle group, https://www.patternfly.org/components/toggle-group/design-guidelines: "Toggle groups can be used when the user must select a single choice from a mutually exclusive set of options" |
| A cluster's import, a recommendation, the instance | Description list, https://www.patternfly.org/components/description-list/design-guidelines: "This is particularly useful in context of detail pages, for a certain resource or item" |
| The confirmations | Modal, https://www.patternfly.org/components/modal/design-guidelines: "Use a confirmation modal to validate user decisions and communicate their consequences." The mockup keeps them in the page, as the #150 and #23 rounds do |
| Cancel operation, pausing auto-approval | Button, https://www.patternfly.org/components/button/design-guidelines: "Use danger buttons for actions a user can take that are potentially destructive or difficult/impossible to undo" |
| Pausing auto-approval is a button, not a switch | Switch, https://www.patternfly.org/components/switch/design-guidelines: "When a user toggles a switch, the change should save automatically without the need for additional action". A pause needs a reason and a confirmation |
| An action that is off | Button accessibility, https://www.patternfly.org/components/button/accessibility: "Include the isAriaDisabled prop if the button is disabled, but should still be focusable" |
| Answers and refusals | Alert, https://www.patternfly.org/components/alert/design-guidelines: "Use bordered inline alerts to return feedback as the result of a user action within a page without blocking the user's workflow." |
| Bundle on each cluster | Card, expandable, https://www.patternfly.org/components/card/design-guidelines: "The header element can be made expandable in situations where you want to hide the card content and reduce its footprint." |
| No rebalance report yet | Empty state, https://www.patternfly.org/components/empty-state/design-guidelines: "An empty state is a screen that is not yet populated with data or information" |
| The API's answer bodies | Code block, https://www.patternfly.org/components/code-block/design-guidelines: "A code block contains 2 or more lines of read-only code" |

## Screenshots

`screenshots/`: 72 captures, light, of each new screen at 390, 820 and 1440 px, made by Chromium from
`mockups/portal/dist/portal.html` of the final mockup (`23ae0032`; nothing in the mockup changed after it). A whole tab is one page (`clusters`, `access`, `admin`); a screen
inside a built tab is its cards (`quotas-detail`, `capacity`, `policies-bundle`, `kpis-reports`), each in the state named:
an operator's cluster with a failed sync, a viewer's unreachable cluster with the actions off and their reasons, the adoption
scan's dry run, a user's grants, an admin pausing auto-approval, a recommendation's passing check, a named tier's refused
limits, the size check's answer, the bundle and the reports.

After the review fixes of `068644b1` (Fable): the same tool captured every screen again, and 26 captures were replaced or
added, those that differ from the earlier capture in size or in more than 0.5% of their pixels (the others differ by at most
0.42%, anti-aliasing): the Admin tab and its operations, where reconcile is offered only with `approvals:pause` and takes no
parameter (`admin-operations` for an operator, and the new `admin-reconcile`, its panel for an admin), the adoption card for a
viewer and an operator (its lists need `namespaces:write`), the cluster health and Access grants with the API's sample values,
and the KPIs reports at 390 px (`kpis-reports` for an operator, and the new `kpis-reports-admin`), whose pills wrap.

The mockup has one theme ("Light theme only, with no switch", `MOCKUP-CONTRACT.md`). Each screen was also captured with the
dark colour scheme: at most 0.31% of the pixels of a pair differ (anti-aliasing), so the dark captures are not kept here.
