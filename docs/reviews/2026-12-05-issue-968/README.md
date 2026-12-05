# #968: GET /api/v1/clusters carries each cluster's delivery mode

**Severity:** Medium. Parent: story #15. Found while building the portal's Clusters tab (PR #981).

## What was wrong

The approved Clusters tab (`mockups/portal/Main.dc.html`, the `clusterList` card) has a Delivery column, and the card's
footer names its one source: "GET /api/v1/clusters (clusters:read). A cluster that does not answer keeps its row with its
status and since when". `ClusterView` had no delivery mode. The only answer that named it was `GET .../sync`
(`ClusterSync.mode`), which needs `objects:read`, reads the Argo CD Application live in `argocd` mode, and answers 503
`cluster-unreachable` for a cluster that is not connected. So PR #981 filled the column with one `GET .../sync` per row
(`useClusterModes`), and showed "—" for an unreachable `argocd` cluster, although the mode is configuration.

## The fix

| File | Change |
|---|---|
| `cmapi/src/cmapi/core/sync.py` | `DeliveryConfig.mode_for(policy)`: the cluster's clusters.yaml `delivery`, else integrations.yaml `delivery.mode` |
| `cmapi/src/cmapi/jobs/delivery.py`, `jobs/watch_sync.py`, `routers/webhooks.py` | `mode_of`, `_mode` and the Argo CD webhook read the mode through `mode_for`: the same expression, three copies before |
| `cmapi/src/cmapi/core/models.py` | `ClusterDelivery` (`mode`: `argocd`, `gitops` or `apply`) and the required field `ClusterView.delivery` |
| `cmapi/src/cmapi/routers/me.py` | `GET /api/v1/clusters`, `GET /api/v1/clusters/{id}` and `POST .../{id}:probe` add `delivery` to each view (`_with_delivery`) |

`GET .../sync` is unchanged: it stays the live read of Argo CD's own state, under `objects:read`.

## Decisions

**D1: the list shows the mode from configuration, and the mode in effect.** docs/02, "Cluster connections and
auto-import": "**Connection comes from the import; policy comes from the configuration.** [...] The cluster's entry in clusters.yaml carries only policy fields:
clusterTokens, environment, gitopsPath, writes, delivery, labels, simulatedCapacity, syncSignal, thanosUrl, metadata and
placement". The list already showed `environment`, `gitopsPath`, `writes` and `labels` from that entry (the same
section, "Diagnostics"); `delivery` is the same kind of field. A cluster with no `delivery` key is delivered by the instance's
`delivery.mode` (docs/18; docs/02, "Delivery modes and the read that ends a request": "The default stays `argocd`, so a file
that names no mode keeps its behaviour"), so the list shows that default, never null. Kubernetes describes an object's spec
the same way: "The specification is a complete description of the desired state, including configuration settings provided
by the user, default values expanded by the system" (Kubernetes API conventions, "Spec and Status",
<https://github.com/kubernetes/community/blob/master/contributors/devel/sig-architecture/api-conventions.md>, fetched
2026-12-05).

**D2: one rule for the mode.** `jobs/delivery.py` `mode_of`, `jobs/watch_sync.py` `_mode` and `routers/webhooks.py` each
wrote `policy.delivery or the instance's mode`. They now call `DeliveryConfig.mode_for`, and so does the list, so the list
cannot show a mode other than the one the worker delivers with. The three expressions gave the same value for every input
(a policy or none, a `delivery` set or not), so no delivery behaviour changes.

**D3: an object, `delivery: {mode}`.** As the issue proposed. It mirrors the configuration key (`delivery.mode`) and the
list's `trust` object, and it can take another field later without a breaking change: "Existing fields and messages **must not**
have their type changed, even if the new type is wire-compatible" (Google AIP-180, "Changing the type of fields",
<https://google.aip.dev/180>, fetched 2026-12-05). The per-cluster sync signal (#767) is the likely next field; it is not
added here, because docs/02 reports it in `GET /api/v1/admin/integrations`.

**D4: no call for it.** Filling a column with one request per row is the cost that resource expansion exists to avoid:
"Embedding related resources (also know as _Resource expansion_) is a great way to reduce the number of requests" (Zalando
RESTful API Guidelines, rule 158, `chapters/performance.adoc`, <https://github.com/zalando/restful-api-guidelines>, fetched
2026-12-05). Here the value is not even a related resource: it is the cluster's own configuration, so it is read with the
rest of the view and costs no call to a cluster or to Argo CD.

**D5: added by the routes, not by `ClusterState.view()`.** The view has no instance default: integrations.yaml is
`AppContext.delivery`, which the suite replaces in many tests, and about thirty tests call `view()` directly. The three
routes that answer a `ClusterView` add it, and the field is required in the model, so a route that left it out would fail
its response validation in the suite rather than show a wrong mode.

## Tests

`cmapi/tests/service/test_cluster_delivery_968.py`, on PostgreSQL 16 (`127.0.0.1:55432`), 2026-12-05, no cluster:

- `test_the_list_carries_each_clusters_delivery_mode_without_a_call`: two stand-in clusters, CRC on the instance's `apply`
  and KIND_B with clusters.yaml `delivery: argocd`. Each `get` and `pages` of both clients is recorded. Both connected:
  `GET /api/v1/clusters` answers `{"mode": "apply"}` and `{"mode": "argocd"}` and records nothing, while `GET
  .../KIND_B/sync` records its one get of the root Application, so the recorder sees an Argo CD read when there is one.
  KIND_B made unreachable: the list still answers `{"mode": "argocd"}` for it, with no Argo CD read and no call to KIND_B;
  `mode_of` agrees; `GET .../KIND_B` and `POST .../CRC:probe` answer the same; `GET .../KIND_B/sync` answers 503
  `cluster-unreachable`.
- `test_a_clusters_own_mode_wins_over_the_instances`: `mode_for` with no policy, a policy without `delivery` and one with
  it; the contract's enum equals `core/sync.py` `MODES`.

Before the fix (the test file on main 15c50ddb): the first test fails with `KeyError: 'delivery'` at line 33 (the list's
items have no `delivery`), the second with `ImportError` (no `ClusterDelivery`). After: both pass. Also passed after, one
file at a time: `test_live_reads_15.py` (34), `test_import_checks_15.py` (1), `test_api_contract.py` (7),
`test_api_samples.py` (3), `test_api_docs.py` (26), `test_doc_citations.py` (23), `test_portal_map.py` (6), and the mode's other
readers: `test_argocd_webhook_26.py` (20), `test_gitops_delivery_751.py` (24), `test_delivery_review_1130.py` (2),
`test_onboard_preflight_763.py` (21).

The samples: a `CMAPI_WRITE_SAMPLES=1` run, of which only the three samples whose shape changed are kept
(`core_clusters`, `core_get_cluster`, `core_probe`, the three answers of a `ClusterView`); every other sample stays as
committed. The contract (`CMAPI_WRITE_CONTRACT=1`), docs/04 (`scripts/api-examples-doc.py --write`) and the portal's types
(`npm run -s api:types`) are generated from them.

## What PR #981 should change

PR #981 reads the mode with one `GET .../sync` per row. After this lands:

- `src/api/hooks/clusters.ts`: drop `useClusterModes`; `useClusterSync` stays for the Delivery card.
- `src/portal/ClustersTab.tsx`: the Delivery cell reads `c.delivery.mode` from the list, for every listed cluster, with no
  `objects:read` filter: the list's `clusters:read` is enough, and an unreachable cluster shows its mode.
- `tests/api/standin-clusters.mjs`: `clusterOf` sets `delivery: { mode: state.clusterModes[clusterId] ?? "apply" }`, so the
  list and the stand-in's `GET .../sync` agree (the base item from the samples now carries CRC's `apply`).
- `tests/parity.test.mjs`: the mutant row "#15 the delivery mode is not read" (CL-L) names the new expression.
- `mockups/portal/Main.dc.html`: the `clusterList` dataset's `type ClusterView` comment gains
  `delivery: { mode: 'argocd'|'gitops'|'apply' }`, and `clusterView()` returns `delivery: { mode: c.delivery }`
  (`clustersOf` already computes it). Not changed here, because #981 edits the same file.
