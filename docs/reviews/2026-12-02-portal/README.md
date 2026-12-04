# Decision record: the approved #150 and #840 round, built in the portal

Part of #20 (#150) and #18, #19 (#840). Author: Opus 5.5 high (implementer), stream `portal` of the feature push of
2026-12-02. Branch `feat/150-840-portal-actions` from `origin/main` b9d8f8c2, which holds the approved mockup round (#880).

## What the owner decided (2026-12-02, recorded on #150 and #840; not reopened here)

- D1: all five actions (Cancel, Retry, Revert, Confirm prune, Delete namespace), each offered only where the person may take it,
  with the API's reason when it is not.
- D2: Confirm prune only on apply-mode clusters; on Argo CD clusters the prune is confirmed in Argo CD.
- D3, D4: a confirmation step on Retry; the typed namespace name only on Confirm prune.
- D5: row actions in a PatternFly kebab menu (`Dropdown` with a `MenuToggle variant="plain"`, PatternFly 6.7.0).
- D6: each event's label first, the API's event name under it.
- The rebuilt-request view (#840) as the mockup shows it.

## What is built

| Region of `Main.dc.html` | Portal (`src/portal/`) | Demo build (`src/tabs/`, parity) |
|---|---|---|
| Workflow: "Actions on this request" | `RequestActions.tsx` `ActionsOnRequest`, offers from `actions.ts` | `tabs/Workflow.tsx`, `components/confirm.tsx` |
| Workflow: the event labels, the name under each | `WorkflowTab.tsx` with `eventView.ts` | `tabs/Workflow.tsx` |
| Workflow: the "Event names" card | `WorkflowTab.tsx` `EventNames`, from `eventLabels.generated.ts` | `tabs/Workflow.tsx` |
| Requests: the actions of a row, the confirmation and its foot | `RowActions` (a kebab, D5) and `ActionDialog` | `tabs/Requests.tsx` |
| Quotas: "Delete namespace" | `DeleteNamespace.tsx` | `tabs/Quotas.tsx` |
| Approvals: the rebuilt card, the approver=me call | `ApprovalsTab.tsx` | `tabs/Approvals.tsx` |
| Instance bar: "Signed in as" | Not in the portal: it reads `GET /api/v1/me` | `App.tsx` |

Still marked `data-proposed="840"`: the list of pending requests that `approver=me` leaves out, and why. The API discards the
reason (`routers/requests.py:66-84`), so nothing in the portal can say it truthfully: #915.

## Decisions, with their sources

### 1. Who is offered an action is read from the API's answers; its words are the service's

The API has no per-request "may I" field. What it gives: `GET /api/v1/me`, each held role with its permissions and environments
and `operatorEnvironments` (docs/14, line 405: "The portal shows the operator's controls from these two fields; the API checks
each write in its environment"), and the request with its status and events. `src/portal/actions.ts` asks, in the service's
order, the same questions the routes ask: the permission in the request's environment (`core/authz.py` `RolePolicy.require`),
:cancel's marks of the open PR (`routers/requests.py` cancel, `repo.py` `delivery_mark`, #858), the requester-or-operator rule and
the states (`core/lifecycle.py` `transition`, `_T`), and :revert's adoption and never-merged refusals. A refusal is quoted in the
service's words, and `tests/api/actions.test.mjs` check 150-S fails when one of those words leaves `cmapi/src`. The API still
decides each call, and the dialog shows its answer, so a request that moved on meanwhile is refused with the API's 409.

Rejected: a per-request `actions` field in the API. It would be the better contract, and it is an API change outside this
stream (no database and no contract regeneration here); the portal's reading is from the API's own answers, as the change and
protection controls already are.

### 2. D2: the cluster's delivery is read from the request's own `prune_pending` event

I first read the delivery mode from `GET /api/v1/admin/integrations` (`delivery.mode`), on the belief that cmapi has one mode for
each instance. **I retract that**: `jobs/delivery.py` `mode_of` gives "`st.policy.delivery if st.policy and st.policy.delivery
else ctx.delivery.mode`", so a cluster's `clusters.yaml` `delivery` overrides the instance's, and `/admin/integrations` gives only
the default. No answer of the API names a cluster's mode, except the request's own events: `jobs/watch_sync.py` writes the
delete's `prune_pending` as `ACTOR[mode]`, with `ACTOR = {"apply": "cmapi-deliverer", "argocd": "argocd", "gitops": "gitops"}`.
The recorded sample confirms it (`cmapi/src/cmapi/contract/samples.json`: `"by": "cmapi-deliverer", "event": "prune_pending"`).
`actions.ts` `deliveryOf` reads that event, and check 150-S fails if the worker's actors change.

### 3. D5: the kebab is PatternFly's own

PatternFly, [Dropdown](https://www.patternfly.org/components/menus/dropdown), read 2026-12-02: "When there isn't enough space for
a labeled button, a kebab icon can be used to toggle the dropdown menu open or closed." Its example,
`packages/react-core/src/components/Dropdown/examples/DropdownWithKebabToggle.tsx` on patternfly-react `main` at 39455ce4
(2026-12-02): a `MenuToggle` with `variant="plain"`, an `aria-label`, `isExpanded`, `icon={<RhUiEllipsisVerticalFillIcon />}`,
and `shouldFocusToggleOnSelect` on the `Dropdown`. `RowActions` follows it, names the toggle "Actions on {request}", and gives each
item the reason it is offered as its `description`. A row with no action has no menu.

### 4. The confirmation step is a Modal; irreversible actions use the danger button, a warning icon and a typed name

`/mockup-to-page-react`, section 2: "A confirm or a reason → `Modal`". PatternFly,
[Modal design guidelines](https://www.patternfly.org/components/modal/design-guidelines), read 2026-12-02: "If the action carries
serious consequences, then use a danger button instead"; "If an action is difficult or impossible to undo, add a warning icon
beside the headline"; "When a text input field is added to a confirmation modal, the danger button will only become enabled once a
user enters the entire word or phrase." So Confirm prune and Delete namespace use `variant="danger"` and
`titleIconVariant="warning"` (I had first used the danger icon, which PatternFly keeps for error modals: corrected), and Confirm
prune stays disabled until the namespace's whole name is typed (D4).

### 5. Delete namespace follows the quota change's write rules

The dry run (`DELETE …?dryRun=true`, If-Match, no key) is shown before anything is sent, then the delete goes with the etag it was
planned at and one Idempotency-Key for that namespace at that etag, kept when the same delete is sent again after a lost answer
(docs/04, "Rules for each call"; RFC 9110, section 13.1.1, If-Match). A 412 or 428 reads the namespace again and plans again, as
the protection dialog (#366) does.

### 6. One source for the event labels

The words are the mockup's `EVENT_LABELS`, which `tests/portal/logic.test.mjs` holds to the names `cmapi/src` writes. The portal
cannot import the demo's model (it holds the mockup's sample data, which `tests/api/bundle.test.mjs` keeps out of `dist/`), so
`scripts/event-labels.mjs` extracts the table alone, parsed as JSON so the module can only hold data, and `npm test` runs it with
`--check`.

### 7. The node-only test loads the TypeScript sources with a resolve hook

`actions.ts` imports `./access` without an extension, as Vite resolves it. Node's type stripping does not add one, so
`tests/api/actions.test.mjs` registers a synchronous resolve hook that retries an extensionless relative specifier with `.ts`.
Node, [Modules: node:module API](https://nodejs.org/api/module.html), read 2026-12-02: `module.registerHooks` "Added in: v23.5.0,
v22.15.0", "Stability: 1.2 - Release candidate"; CI runs Node 24 (`.github/workflows/ci.yml`, `portal-ui`).

## Tests

The before and after of each, and the screenshots, are in `evidence/` and `screenshots/` and in the pull request.

## Defects filed

- #915 (sev:medium): `approver=me` gives no reason for the pending requests it leaves out.
- #916 (sev:low, Backlog): a rebuilt request's view lacks the requester its commit names.
- #917 (sev:low, Backlog): two mutants of `tests/api/mutants.mjs` name a text that occurs twice in `src/api/hooks.ts`, so they
  never run (on `origin/main` already).
