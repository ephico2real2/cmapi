# PR 908 · Reviewer 1 · 2026-12-02

**Request changes.** All six new write handlers submit through the namespace pipeline. The material risks are authorization on reads and retries, the facts that permit automatic approval, and plans made against the wrong quota or expiry state. The patch and regression tests are in the appendix and in [codex-fix.diff](reviewer-1-codex-fix.diff). Locations below refer to the supplied `head/`. Python paths beginning with `core/` or `plugins/` are relative to `cmapi/src/cmapi/`.

**Verification.** Static review of the decision record, supplied PR diff, snapshot sources, contract, samples and portal types. The code graph reported a different checkout, a default-branch fallback and 30 stale files. Snapshot source takes precedence. **Every test below is not run.** The required `sysctl -n vm.loadavg` returned `Operation not permitted`. No load value was available, and no test or database work was started. The before/after outcomes below are predictions from the code.

## Findings and fixes

| ID | Severity and head location | Scenario, consequence and fix | Regression in the appendix |
|---|---|---|---|
| H1 | High · `plugins/namespaces/reads.py:53`, `plugins/namespaces/router.py:195` and `:236` | On an import without a clusters.yaml entry, the route dependency checks whether the caller has the permission *somewhere*. The environment check is skipped. A role limited to dev can receive Git metadata, live objects and the lock holder of an import with no established environment. Require an unrestricted read grant for these imports, using the existing empty-environment convention from `routers/me.py:95`. Apply it to the underlying namespace GET and list too. Configured and disconnected clusters retain their usual read behavior. | `test_an_import_without_an_environment_requires_unrestricted_read` expects 403 for the scoped reader and 200 for the unrestricted reader across six paths. |
| H2 | High · `plugins/namespaces/router.py:87`, `:397` | A retry by the original subject can return a request's **current** events, approval, PR and file list after the subject loses access to that environment but keeps a write grant elsewhere. The replay returns before the planner's scoped check. Recheck the new subresource's permission in the request's recorded environment and the cluster's current one, and the current plugin switch. Both early replay and the submit-race recovery use this lookup. | `test_replaying_a_quota_request_checks_todays_environment_grant` expects 403 after narrowing the role. |
| H3 | High · `core/metadata.py:1575` and `:1584`, `core/approvals.py:316` | Removing a legacy metadata key is allowed even when its spelling is disallowed today. GET correctly calls that key disallowed, but the approval facts classify the spelling by prefix without its kind or edit rule. A team-only policy can waive the environment's approval for removal of a key outside its team set. Compute the edit class for each changed kind and key before combining classes. | `test_removing_a_legacy_key_uses_its_edit_class_for_approval` expects the same disallowed classification used on the read. |
| H4 | High · `core/pipeline.py:498`, `:563`, `core/approvals.py:316` | An empty or already-satisfied metadata PATCH on a tier-outdated namespace can produce a quota-only diff. With fresh capacity, no warning or added threshold, the empty set of changed key classes matches the reference team-metadata policy, including in environments whose ordinary change needs a person. Refuse a metadata request that makes zero effective metadata changes after validation. A real metadata change still receives the normal capacity and approval checks. | `test_equal_metadata_cannot_open_a_quota_only_rerender` expects 422 no-change even when rendering would update the quota. |
| M1 | Medium · `core/pipeline.py:433`, `:445`, `:447` | When sizes resolve to the current named tier, normalization discards the explicit quota and the tier does not move. The planner can keep a lone adopted quota unchanged, or pass the ambiguity guard on a multi-quota folder. A partial PATCH without an identifiable base can also give a misleading missing-size error. Record sizing intent independently and refuse ambiguous folders before normalizing. | `test_sizing_with_several_quotas_refuses_before_normalising` and `test_sizing_a_lone_adopted_quota_can_restore_the_current_named_tier` cover both multi-object layouts and replacement of the lone quota. |
| M2 | Medium · `core/pipeline.py:638`, `core/tiers.py:93` | A pods-only PATCH over an adopted quota with the Kubernetes CPU alias either rejects a missing CPU or silently raises CPU when the alias binds more tightly than requests.cpu. Merge over the effective Git bounds using the same alias calculation as the capacity ledger. Apply the same values when deciding which sizes are grandfathered. | `test_a_pods_patch_preserves_the_binding_cpu_in_git` expects the smaller bound to survive in both layouts. |
| M3 | Medium · `core/pipeline.py:481` | A custom namespace can have marked LimitRanges while its ResourceQuota is missing. Sizing preserves the custom tier but drops the approved limit values because loading them depends on a nonempty quota. Read those values independently of quota presence. | `test_quota_sizing_preserves_approved_limits_when_the_quota_is_missing` expects the new quota with no LimitRange change. |
| M4 | Medium · `core/models.py:815`, `core/pipeline.py:1464`, `plugins/metadata/__init__.py:82` | Null works at limit leaves but the schema rejects removal of a whole container or max group. For metadata, an explicit null map is silently discarded, so sibling changes can succeed despite a request to remove required or protected keys. Support recursive removal in the limits override map and distinguish omitted metadata maps from null maps. Validate all requested metadata removals atomically against Git. The contract and client types accompany the fix. | `test_a_null_limit_group_removes_its_descendants` and `test_a_null_metadata_map_checks_its_removals_before_applying_sibling_changes`. |
| M5 | Medium · `core/pipeline.py:445`, `:477`, `core/tiers.py:624` | Empty limit PUT on a named tier bypasses the custom-only rule. The empty override map passes the flattened-values guard while replaceLimits marks the request as changing quota. It can rerender an adopted or outdated quota. Check the resolved tier for every limit subresource write, including an empty replacement. | `test_empty_limits_put_requires_custom_tier` expects the documented limits-with-named-tier refusal. |
| M6 | Medium · `cmapi-portal-ui/src/portal/QuotasTab.tsx:302`, `:469`, `:563`, `:578` | A quota-only editor loses the entire form. A namespace writer with quota rights in another environment sees custom sizing here, and a namespace already on custom can show editable custom fields after its button was filtered out. Use the detail's cluster environment, evaluate the two grants separately, and constrain the selected tier and rendered form to the permitted options. The backend still checks the write. | Portal case “Quota controls use the two write grants in the cluster environment”. |
| M7 | Medium · `cmapi-portal-ui/src/portal/QuotasTab.tsx:433`, `:561`, `:589` and `ExpirationTab.tsx:232`, `:272` in the same directory | The portal pairs a fresh Git ETag with the live list's sizes, date, actions and lock. Editing CPU can send stale memory back to Git. An expiry already removed in Git still offers Extend. Build details and forms from the response that supplied the ETag, preserve the list's verdict, and send only edited custom coordinates. | Portal cases “Custom sizing starts at Git and sends only edited resource values” and “Expiration uses the actions and date of the folder that supplied If-Match”. |
| M8 | Medium · `cmapi-portal-ui/src/portal/QuotasTab.tsx:584` | An explicit move from custom to a named tier can discard overrides while leaving all three sizable quantities equal. The form treats this as no change, preventing the named move that D2 reserves for namespace PATCH. Include tier identity when evaluating a named selection. | Portal case “An explicit named tier move can drop overrides even at the same size”. |

**Low · Quota scope display.** At `plugins/quotas/__init__.py:250`, a scopeSelector containing an empty matchExpressions list is truthy and displayed as scoped. The project's quota ledger explicitly treats this as unscoped at `core/capacity_ledger.py:66`. Reuse that predicate in the view. Report only.

**Low · PATCH media types (D7).** The route bodies use ordinary JSON declarations, accept object-shaped merge patches and return validation errors for operation arrays. The existing follow-up covers media-type dispatch, 415 and Accept-Patch. Report only.

## Decisions against the eight claims

1. **One write path, qualified.** Quota (`plugins/quotas/__init__.py:257`), limits (same file, line 374) and metadata (`plugins/metadata/__init__.py:78`) pass route-owned raw bodies, explicit plugin and permission, and six distinct route markers to `change_write`. Caller bodies cannot set internal flags or the plugin (`core/models.py:25`). The planner checks the writable cluster, served environment, scoped permission and plugin switch at `core/pipeline.py:363`, then checks the Git folder tag at line 396. The common comparison requires a strong match (428 absent or wildcard, 412 stale). Dry runs ignore the key and return before submission (`plugins/namespaces/router.py:77`, `:404`). Submissions carry the plugin in facts, plan and stored request. Only an approved requirement enqueues a branch job at `core/pipeline.py:1002`; pending requests enqueue a notification. H3/H4 affect which requests qualify for that approval. No separate handler writing directly to Git was found. Different routes conflict on a reused key. A recognized same-request retry intentionally checks presence/non-wildcard but does not compare the old tag to Git again; it performs no second write. H2 concerns authorization on that response. RFC 9110 allows success when the change “has already succeeded” (read 2026-12-02). [RFC 9110 §13.1.1](https://www.rfc-editor.org/rfc/rfc9110#section-13.1.1)
2. **Legacy routes.** Comparing the supplied main-to-head hunks, namespace PATCH retains its existing entry point, permission, plugin, fingerprints and status handling (`plugins/namespaces/router.py:293`, `:339`). The three expiry callers at lines 412, 435 and 448 keep their original raw/fingerprinted bodies, reasons and defaults, including `expiration:set`'s explicit marker. No reachable difference for their previously accepted request bodies from the rename or the added parameters was identified. The namespace body's string-valued limit leaves cannot exercise the new null branch. This is static parity for the PR as supplied. H1 and H3 intentionally strengthen shared authorization/classification in the proposed fix.
3. **D2.** The catalog enforces the complete set of sizable keys and compares quantities, including equivalent spellings, with offered named tiers (`core/tiers.py:720`, `:737`). The planning route uses the same classifier as normalise; it separately renders with approved Git values. Named sizes set the effective tier before compare produces tierChange and quota deltas (`core/pipeline.py:433`, `:575`). A rule on that resulting tier or transition still applies. A policy explicitly scoped to one plugin applies to that plugin only. With approved beyond-tier values the result stays custom, so this is genuinely a custom change. M1–M3 cover important mixed and incomplete Git layouts. The added service assertion installs a tierChange threshold and checks for a pending request and its actual reason. The catalog's primary design specifies “The named tier when the values equal one exactly, otherwise custom” (snapshot read 2026-12-02). [Project technical design, Tiers](https://github.com/ephico2real2/cmapi/blob/main/docs/02-technical-design-v2.md)
4. **D3/D4.** Limit PUT starts with an empty override set, PATCH starts with the marked Git overrides, and leaf null restores a tier default (`core/pipeline.py:483`). M4/M5 qualify this. Metadata PUT synthesizes omission removals only where both ownership and edit mode admit them (`core/metadata.py:1449`, `:1461`), then applies ordinary validation. Fixed, automatic, reserved, system, adoption, operator-only and removable-only keys are excluded from implicit removal. Required editable keys left out fail validation. Live-only keys never enter this calculation. Explicit values still pass through normal validation, including the operator check; the PUT model excludes explicit null values. RFC 7396 says “remove the Name/Value pair from Target”; RFC 9110 describes PUT as “created or replaced with the state defined by the representation” (both read 2026-12-02). [RFC 7396 §2](https://www.rfc-editor.org/rfc/rfc7396#section-2) · [RFC 9110 §9.3.4](https://www.rfc-editor.org/rfc/rfc9110#section-9.3.4)
5. **D6.** Including metadata at `core/approvals.py:76` is correct. A plan can rerender an outdated quota, calculates the delta from Git, and rechecks the reservation and freshness at submit (`core/pipeline.py:537`, `:969`). The auto-policy gate at `core/approvals.py:286` requires fits and fresh. A fallback still uses the ordinary environment/pattern/threshold requirement, which can itself require zero people. The patch adds a stale-but-fits regression specifically for metadata. The design says “increases go through the capacity check and reserve the delta” (snapshot read 2026-12-02). [Project technical design, Changing a tier](https://github.com/ephico2real2/cmapi/blob/main/docs/02-technical-design-v2.md)
6. **Reads.** H1 qualifies environment isolation. Otherwise the handlers bind the folder, cache lookup and lock to the requested cluster/namespace. Quota reads the chosen Git object's hard, tier hash and beyond-tier annotations, lists folder quotas, and fetches live hard and used by the same name (`plugins/quotas/__init__.py:231`). Limits names all folder LimitRanges and projects only cmapi-owned objects and their live counterparts (line 350). Metadata unions Git and live keys, uses edit rules for removable-only/disallowed and marks live-only keys unmanaged (`plugins/metadata/__init__.py:43`, `:63`). Expiration uses Git's date, shows live separately, and returns only threshold and send time from successful notices for this cluster, namespace and date (`plugins/expiration/router.py:177`, `:211`). Rules and possible actions describe the target, not a write authorization. Kubernetes notes that with multiple LimitRanges “it is not deterministic which default value will be applied” and that “Neither contention nor changes to quota will affect already created resources” (read 2026-12-02). [Kubernetes Limit Ranges](https://kubernetes.io/docs/concepts/policy/limit-range/) · [Kubernetes Resource Quotas](https://kubernetes.io/docs/concepts/policy/resource-quotas/)
7. **Portal.** The new GET hooks are called and custom plans and writes target PATCH …/quota (`cmapi-portal-ui/src/api/hooks.ts:438`, `:456`, `:504`). The permission claim and correspondence of the displayed write state to the ETag are only partially true on head. See M6–M8.
8. **Tests.** The 22 functions in the subresource module expand to 28 cases. The assertion audit below describes what a plausible guard removal can leave green. No mutation run was permitted.

## Original test assertions

All line numbers in the first column below are in `cmapi/tests/service/test_namespace_subresources.py`. Each row identifies the observable result the tests enforce and the gap when it matters.

| Head line(s) | Guard or behavior actually observed |
|---|---|
| 68 | GET's ETag, tier, name, hard and freshness. Git and live hard are identical in this fixture; either source can erroneously supply both. Empty beyond-tier keys and false outdated also pass constant defaults. Used and tier hash are unasserted. |
| 83, 93 | Named and custom rendering are checked down to quota values. Line 93 has the same starting quota in Git and the catalog; merging over the catalog can pass. Neither asserts the tier-specific approval. |
| 108 (four cases), 115 | Exact 422 policy codes constrain missing, unsizable and off-step sizes. Invalid quantity and null must yield validation-failed. Overlapping bounds/model validation can still reject malformed values if one layer is removed. |
| 123 | Missing/stale If-Match, viewer denial, absent idempotency key. Viewer lacks quota permission everywhere; removing only the environment-specific check stays green. Other route permutations and replay authorization are unobserved. |
| 136 | Real submit, same-key repeat, different-method conflict, lock conflict and eventual application. The loop approves however many seats the server reports, even zero. Removing a required approver or one of two distinguishing fingerprint fields can stay green. The new tierChange threshold test asserts a specific pending decision. |
| 163 | A custom tier with marked limits stays custom; unchanged limit paths are asserted. The fixture always has a quota. |
| 175 | Git/catalog limits, marked keys, live values and ETag. Git and live agree; the source distinction and exclusion of foreign limits require a divergent fixture. |
| 190, 200 | Leaf null preserves siblings; partial and empty PUT reset omitted overrides. These fail a simple merge/replace swap. Ancestor null is untested. |
| 214, 220 | Nonempty limits rejected on a named tier; custom submission stored under quotas. Empty writes on named tiers and actual policy matching are untested. |
| 228, 239 | Governed and system ownership and a deliberately live-only unmanaged key. The live-only case distinguishes the sources. No reserved/disallowed Git key or Git-only key appears. |
| 248, 256, 268 | Explicit null metadata leaf, omitted optional key, required omission/error and regenerated system labels. Regeneration can keep a system label even if an upstream removal filter is broken. Core tests add direct predicate coverage. |
| 276 | Stored metadata plugin. The test does not inspect which policy matched, freshness, or the human approval count. |
| 284, 300 | Date/state, rules, actions and ETag on active/permanent fixtures. Dates match in Git/live; notices are always empty. Replacing the notice query by an empty list stays green. |
| 310 (four cases) | Missing namespace, unauthenticated request and successful unrestricted viewer. A global authentication dependency can still return 401 with the route permission removed. No authenticated caller lacking objects:read or limited to the wrong environment is exercised. |

The exact dictionary in `cmapi/tests/core/test_metadata_stanzas.py:213` catches broad deletion, including the fixture's operator-only, fixed, automatic and reserved keys. It has no disallowed key whose prefix passes allowOther but whose edit rule says removable-only. The individual assertions in `cmapi/tests/core/test_tiers.py:123` catch name-only matching, equivalent-quantity errors, ignoring keep_custom and wrong validation codes. Neither core test runs the router, approval engine or ETag path. Separately, `cmapi/tests/service/test_plugins_switch.py:123` exercises all six methods against a plugin disabled specifically in the target environment.

## Full proposed changes and regression tests

The unified patch below uses paths relative to the snapshot root. All tests in it are **not run**.

```diff
--- a/cmapi-portal-ui/src/api/schema.generated.ts
+++ b/cmapi-portal-ui/src/api/schema.generated.ts
@@ -3667,8 +3667,8 @@
                 [key: string]: {
                     [key: string]: {
                         [key: string]: string | null;
-                    };
-                };
+                    } | null;
+                } | null;
             };
             /**
              * Onbehalfof
--- a/cmapi-portal-ui/src/portal/ExpirationTab.tsx
+++ b/cmapi-portal-ui/src/portal/ExpirationTab.tsx
@@ -227,9 +227,13 @@
 }
 
 /** The namespace's expiry, and the form that changes it. */
-function Detail({ row, rules, today, canChange, onOpen }: DetailProps) {
+function Detail({ row: listed, rules: listedRules, today: listDay, canChange, onOpen }: DetailProps) {
   // GET .../expiration (story #25), as the mockup's footnote names it: the date in Git that a change acts on, and its ETag.
-  const ns = useExpiration(row.clusterId, row.name);
+  const ns = useExpiration(listed.clusterId, listed.name);
+  const detail = ns.state === "ok" ? ns.data : null;
+  const row = detail ? { ...listed, ...detail, noticesSent: new Set(detail.notices.map((n) => n.thresholdDays)).size } : listed;
+  const rules = detail ? detail.rules : listedRules;
+  const today = detail?.today ?? listDay;
   const etag = ns.state === "ok" ? ns.data.etag : null;
   const [word, tone] = STATE_PILL[row.state];
   const d = row.daysLeft;
--- a/cmapi-portal-ui/src/portal/QuotasTab.tsx
+++ b/cmapi-portal-ui/src/portal/QuotasTab.tsx
@@ -10,7 +10,7 @@
 import { useEffect, useRef, useState } from "react";
 import type { FormEvent, KeyboardEvent } from "react";
 import { SUGGEST_MIN, useCatalog, useClusters, useExport, useMe, useNamespace, usePatchPlan, useQuota, useQuotas, useSubmitPatch, useSuggest } from "../api/hooks";
-import type { ChangeRequest, ExportQuery, NamespacePatch, NamespaceView, Outcome, Plan, PlannedChange, QuotaRow, QuotasQuery, TierCatalog } from "../api/hooks";
+import type { ChangeRequest, ExportQuery, Me, NamespacePatch, NamespaceView, Outcome, Plan, PlannedChange, QuotaRow, QuotasQuery, TierCatalog } from "../api/hooks";
 import { PERMISSION } from "../api/permissions.generated";
 import { Callout, Checks, Choices, Code, ComboBox, DataTable, Empty, Filter, Head, Hint, Meter, Pager, Panel, Pill, Small } from "../components/ui";
 import type { Check, Choice } from "../components/ui";
@@ -38,7 +38,6 @@
 type State = (typeof ATTENTION)[number][0];
 const LETTERS = "abcdefghijklmnopqrstuvwxyz".split("");
 const SEARCH_DELAY_MS = 300;
-const CUSTOM = "custom";
 /** The answers that say the etag of a change is not the folder's now (docs/04, If-Match): read the namespace again. */
 const PRECONDITION = new Set(["precondition-failed", "precondition-required"]);
 const outdated = (o: Outcome<unknown>): boolean => o.state === "refused" && PRECONDITION.has(o.code);
@@ -299,8 +298,7 @@
           row={shown}
           config={config}
           catalog={catalog.state === "ok" ? catalog.data : null}
-          canChange={me.state === "ok" && me.data.access.permissions.includes(PATCH_NAMESPACE)}
-          canSize={me.state === "ok" && me.data.access.permissions.includes(PATCH_QUOTA)}
+          access={me.state === "ok" ? me.data.access : null}
           canProtect={me.state === "ok" && operatorIn(me.data, shown.env) && grantsIn(me.data.access, PATCH_NAMESPACE, shown.env)}
           onOpen={(id) => open("workflow", { request: id })}
         />
@@ -415,21 +413,25 @@
   row: QuotaRow;
   config: TabProps["config"];
   catalog: TierCatalog | null;
-  canChange: boolean;
-  /** The caller may set custom sizes (PATCH .../quota); without it the change form offers the named tiers only. */
-  canSize: boolean;
+  access: Me["access"] | null;
   /** An operator in the namespace's environment who may change it (#366): the protection control is shown. */
   canProtect: boolean;
   onOpen: (requestId: string) => void;
 }
 
 /** The namespace's ResourceQuota, whether a delete request is refused for it, and the form that changes its quota. */
-function Detail({ row, config, catalog, canChange, canSize, canProtect, onOpen }: DetailProps) {
+function Detail({ row: listed, config, catalog, access, canProtect, onOpen }: DetailProps) {
   // The namespace's read gives its protection (#366); the quota's read gives the ETag that a change sends (story #22), as the
   // mockup's footnote names GET .../quota. Both ETags are the namespace's folder in Git.
-  const ns = useNamespace(row.clusterId, row.name);
+  const ns = useNamespace(listed.clusterId, listed.name);
   const view = ns.state === "ok" ? ns.data : null;
-  const quota = useQuota(row.clusterId, row.name);
+  const quota = useQuota(listed.clusterId, listed.name);
+  const detail = quota.state === "ok" ? quota.data : null;
+  const canChange = !!access && grantsIn(access, PATCH_NAMESPACE, detail?.env);
+  const canSize = !!access && grantsIn(access, PATCH_QUOTA, detail?.env);
+  const pair = (resource: string) => [detail?.live?.used[resource] ?? null, detail?.hard[resource] ?? null];
+  const row = detail ? { ...listed, env: detail.env, tier: detail.tier, openRequest: detail.openRequest,
+    tierOutdated: detail.tierOutdated, cpu: pair("requests.cpu"), memory: pair("requests.memory"), pods: pair("pods") } : listed;
   const s = sizesOf(row);
   const rows = [["requests.cpu", s.cpu, " cores"], ["requests.memory", s.memory, " Gi"], ["pods", s.pods, ""]] as const;
   const etag = quota.state === "ok" ? quota.data.etag : null;
@@ -444,7 +446,7 @@
             {row.tierOutdated && <Pill tone="warn">tier-outdated</Pill>}
           </Flex>
         )}>
-          <Small>{`${row.env ?? "—"} · tier ${row.tier ?? "—"} · ResourceQuota ${row.name}-quota · read from the watch cache, current to the second`}</Small>
+          <Small>{`${row.env ?? "—"} · tier ${row.tier ?? "—"} · ResourceQuota ${detail?.resourceQuota ?? "—"} · desired limits from Git, usage from the watch cache`}</Small>
           <DataTable
             label="ResourceQuota"
             cols={["ResourceQuota", "Used", "Hard", ""]}
@@ -466,7 +468,7 @@
           <Small>{`GET /api/v1/clusters/${row.clusterId}/namespaces/${row.name}/quota · ETag ${etag ?? "—"} · ResourceQuota and LimitRange for tier ${row.tier ?? "—"} live in the namespace folder in Git.`}</Small>
         </Panel>
       </GridItem>
-      {canChange && (
+      {(canChange || canSize) && (
         <GridItem md={12} lg={6}>
           <Panel title={`Change quota · ${row.name}`} pill={<Pill>{`${row.env ?? "—"} · ${row.clusterId}`}</Pill>}>
             {row.openRequest ? (
@@ -479,7 +481,7 @@
             ) : etag === null ? (
               quota.state === "loading" ? <span role="status">Loading the quota…</span> : null
             ) : (
-              <ChangeForm row={row} etag={etag} config={config} catalog={catalog} canSize={canSize} reread={reread} />
+              <ChangeForm row={row} etag={etag} config={config} catalog={catalog} canChange={canChange} canSize={canSize} reread={reread} />
             )}
           </Panel>
         </GridItem>
@@ -554,14 +556,16 @@
   };
 }
 
-function ChangeForm({ row, etag, config, catalog, canSize, reread }: { row: QuotaRow; etag: string; config: TabProps["config"]; catalog: TierCatalog | null; canSize: boolean; reread: () => void }) {
+function ChangeForm({ row, etag, config, catalog, canChange, canSize, reread }: { row: QuotaRow; etag: string; config: TabProps["config"]; catalog: TierCatalog | null; canChange: boolean; canSize: boolean; reread: () => void }) {
   const env = row.env ?? "";
-  const tiers = tiersOf(catalog, row.env).filter((t) => canSize || !t.custom);
+  const tiers = tiersOf(catalog, row.env).filter((t) => t.custom ? canSize : canChange);
   const bounds = boundsOf(catalog, row.env);
   const current = sizesOf(row);
-  const [size, setSize] = useState(row.tier ?? "");
-  const [cpuRaw, setCpu] = useState(current.cpu[1] === null ? "" : String(current.cpu[1]));
-  const [memRaw, setMem] = useState(current.memory[1] === null ? "" : String(current.memory[1]));
+  const [size, setSize] = useState(tiers.find((t) => t.name === row.tier)?.name ?? tiers[0]?.name ?? "");
+  const [cpuEdit, setCpu] = useState<string | null>(null);
+  const cpuRaw = cpuEdit ?? String(current.cpu[1] ?? "");
+  const [memEdit, setMem] = useState<string | null>(null);
+  const memRaw = memEdit ?? String(current.memory[1] ?? "");
   const [why, setWhy] = useState("");
   const [planned, setPlanned] = useState<PlannedChange | null>(null);
   // The change that the last Submit sent, so that its answer shows only while the form is that change.
@@ -576,18 +580,20 @@
   const plan = usePatchPlan(planned);
   const submit = useSubmitPatch();
 
-  const custom = size === CUSTOM;
-  const named = tiers.find((t) => t.name === size && !t.custom);
+  const selected = tiers.find((t) => t.name === size) ?? tiers[0];
+  const custom = selected?.custom === true;
+  const named = custom ? undefined : selected;
   const newCpu = custom ? parseFloat(cpuRaw) : named?.cpu ?? NaN;
   const newMem = custom ? parseFloat(memRaw) : named?.memory ?? NaN;
   const newPods = custom ? current.pods[1] : named?.pods ?? null;
-  const same = newCpu === current.cpu[1] && newMem === current.memory[1] && newPods === current.pods[1];
+  const same = (custom || named?.name === row.tier) && newCpu === current.cpu[1] && newMem === current.memory[1] && newPods === current.pods[1];
   // A tier is the namespace's PATCH; custom sizes are the PATCH of its quota (story #22), a merge patch over the values that Git
   // holds, so pods keeps its value. The API puts the namespace on the tier that the sizes equal, else on custom.
   const change: PlannedChange = custom
     ? { clusterId: row.clusterId, ns: row.name, etag, target: "quota",
-        body: { hard: { "requests.cpu": cpuRaw.trim(), "requests.memory": `${memRaw.trim()}Gi` }, justification: why || null } }
-    : { clusterId: row.clusterId, ns: row.name, etag, body: { tier: size, justification: why || null } };
+        body: { hard: { ...(cpuEdit === null ? {} : { "requests.cpu": cpuRaw.trim() }),
+                        ...(memEdit === null ? {} : { "requests.memory": `${memRaw.trim()}Gi` }) }, justification: why || null } }
+    : { clusterId: row.clusterId, ns: row.name, etag, body: { tier: named?.name, justification: why || null } };
   const body = change.body;
   // The key's fingerprint is the request: where and the body. If-Match is its precondition, so the same body sent again on
   // a newer etag keeps its key, as the API's replay compares the body only (cmapi/src/cmapi/plugins/namespaces/router.py).
@@ -636,7 +642,7 @@
   const sizes: Choice[] = tiers.map((t) => ({
     label: t.name,
     sub: t.custom ? "set cpu and memory" : `${t.cpuText} cores · ${t.memoryText}${t.name === row.tier ? " · current" : ""}`,
-    on: t.name === size,
+    on: t.name === selected?.name,
     pick: () => edit(setSize)(t.name)
   }));
   if (!tiers.length) return <Empty>{`The catalog has no tier for ${env || "this namespace's environment"}.`}</Empty>;
--- a/cmapi-portal-ui/tests/api/portal.test.mjs
+++ b/cmapi-portal-ui/tests/api/portal.test.mjs
@@ -2488,8 +2488,56 @@
     assert.match(await changeCard(page).locator(".pf-v6-c-code-block").innerText(), /"requestId": "req-\d{8}-8001",\s+"status": "pending_approval"/);
     assert.deepEqual(errors, []);
     await context.close();
+  });
+
+  await check("Quota controls use the two write grants in the cluster environment", async () => {
+    for (const quotaOnly of [false, true]) {
+      const row = { ...target, tier: "custom" };
+      const { context, page } = await quotaFresh({ quotas: [row] });
+      const me = SAMPLES.operations.core_me.response.body;
+      const read = ["objects:read", "clusters:read"];
+      const roles = [
+        { role: "local", permissions: [...read, quotaOnly ? "quotas:write" : "namespaces:write"], environments: [row.env] },
+        { role: "elsewhere", permissions: [quotaOnly ? "namespaces:write" : "quotas:write"], environments: ["rnd"] }
+      ];
+      api.state.answers.push({ route: "GET /api/v1/me", status: 200,
+        body: { ...me, access: { roles, permissions: [...read, "quotas:write", "namespaces:write"] } } });
+      await manage(page, row);
+      const choices = changeCard(page).getByRole("group", { name: "New size" });
+      await choices.waitFor();
+      assert.equal(await choices.getByRole("button", { name: /^custom/ }).count(), Number(quotaOnly));
+      assert.equal(await choices.getByRole("button", { name: /^medium/ }).count(), Number(!quotaOnly));
+      assert.equal(await changeCard(page).getByLabel("requests.cpu (cores)").count(), Number(quotaOnly));
+      await context.close();
+    }
   });
 
+  await check("An explicit named tier move can drop overrides even at the same size", async () => {
+    const row = { ...target, tier: "custom" };
+    const { page, context } = await quotaFresh({ quotas: [row] });
+    await manage(page, row);
+    const plan = page.waitForRequest((req) => req.method() === "PATCH" && req.url().includes("?dryRun=true"));
+    await planOf(page, "small");
+    assert.deepEqual((await plan).postDataJSON(), { tier: "small", justification: null });
+    await context.close();
+  });
+
+  await check("Custom sizing starts at Git and sends only edited resource values", async () => {
+    const { context, page } = await quotaFresh();
+    const sample = SAMPLES.operations.quotas_get_quota.response.body;
+    api.state.answers.push({ route: `GET /api/v1/clusters/${target.clusterId}/namespaces/${target.name}/quota`, status: 200,
+      body: { ...sample, clusterId: target.clusterId, namespace: target.name, env: target.env, tier: target.tier,
+        openRequest: null, hard: { "requests.cpu": "8", "requests.memory": "24Gi", pods: "50" } } });
+    await manage(page, target);
+    await changeCard(page).getByRole("button", { name: /^custom/ }).click();
+    assert.equal(await changeCard(page).getByLabel("requests.memory (Gi)").inputValue(), "24");
+    await changeCard(page).getByLabel("requests.cpu (cores)").fill("12");
+    const planned = page.waitForRequest((req) => req.method() === "PATCH" && req.url().includes("/quota?dryRun=true"));
+    await planOf(page);
+    assert.deepEqual((await planned).postDataJSON().hard, { "requests.cpu": "12" });
+    await context.close();
+  });
+
   await check("12 Quotas change: custom sizes within the catalog's bounds; a lock opens its request; a viewer has no change form", async () => {
     {
       const { context, page, errors } = await quotaFresh();
@@ -3105,6 +3153,17 @@
       change: () => panel(page).getByRole("group", { name: "Env" }).getByRole("button", { name: "rnd", exact: true }).click(),
       match: (q) => q.env === "rnd" && !q.cursor, after: /^1–25 of 30/
     });
+    await context.close();
+  });
+
+  await check("Expiration uses the actions and date of the folder that supplied If-Match", async () => {
+    const { context, page } = await expFresh();
+    api.state.answers.push({ route: `GET /api/v1/clusters/${dated.clusterId}/namespaces/${dated.name}/expiration`, status: 200,
+      body: { ...SAMPLES.operations.expiration_get_expiration.response.body, expiresAt: null, liveExpiresAt: dated.expiresAt,
+        clusterId: dated.clusterId, namespace: dated.name, state: "permanent", actions: ["set"], openRequest: null, notices: [] } });
+    await manageExp(page, dated);
+    await expCard(page).getByRole("button", { name: "Set expiry", exact: true }).waitFor();
+    assert.equal(await expCard(page).getByRole("button", { name: /^Extend/ }).count(), 0);
     await context.close();
   });
 
@@ -3612,7 +3671,7 @@
       // The mockup's logic builds these (quotaView()): chips, sizes, range, pager call, detail, change, the 202 and the export.
       // A letter button is matched whole: as a known text, each letter would erase every other text from the check.
       const FROM_LOGIC = [/^\d+$/, /^[a-z]$/, /^\d+(\.\d+)? \/ \d+( cores| Gi)?$/, /^\d+(\.\d+)?( cores| Gi)?$/, /^\d+%$/, /^\d+–\d+ of \d+( \(filtered from \d+\))? · (A–Z|most used first|most urgent first)$/, /^GET \/api\/v1\/quotas\?/,
-        /^[A-Z]: \d+ namespaces?$/, /^\d+ cores · \d+Gi( · current)?$/, /^[a-z-]+ on [A-Z_]+$/, /^(dev|rnd) · tier [a-z]+ · ResourceQuota [a-z-]+-quota · read from the watch cache, current to the second$/,
+        /^[A-Z]: \d+ namespaces?$/, /^\d+ cores · \d+Gi( · current)?$/, /^[a-z-]+ on [A-Z_]+$/, /^(dev|rnd) · tier [a-z]+ · ResourceQuota [a-z-]+-quota · desired limits from Git, usage from the watch cache$/,
         /^GET \/api\/v1\/clusters\/[A-Z_]+\/namespaces\/[a-z-]+\/quota · ETag [0-9a-f]{16} · ResourceQuota and LimitRange for tier [a-z]+ live in the namespace folder in Git\.$/, /^Change quota · [a-z-]+$/, /^(dev|rnd) · [A-Z_]+$/,
         /^202 Accepted · req-\d{8}-\d{4} · pending_approval$/, /^quotas-nonprod-\d{4}-\d{2}-\d{2}\.csv · \d+ rows$/, /^GET \/api\/v1\/quotas:export streams every row matching the current filters, not only this page, in the current sort order\. Capped at 10,000 rows and recorded in the audit log\.$/,
         /^Change in progress: req-\d{8}-\d+$/, /^[✓!✕]$/, /^\d+(\.\d+)? → \d+(\.\d+)?$/, /^[a-z]+ in \[rnd, dev\]$/, /^[0-9a-f]{16}$/, /^\d+ approvals? in cmapi from /, /^No namespace matches "[a-z]+"\.$/, /^matching "[a-z]+" ✕$/];
--- a/cmapi-portal-ui/tests/api/standin.mjs
+++ b/cmapi-portal-ui/tests/api/standin.mjs
@@ -1478,7 +1478,9 @@
         return res.end(JSON.stringify({ ...SAMPLES.operations.expiration_get_expiration.response.body, clusterId, namespace: ns, env: row.env,
           team: row.team ?? null, etag, expiresAt: row.expiresAt ?? null, liveExpiresAt: row.expiresAt ?? null, created: row.created ?? null,
           daysLeft: row.daysLeft ?? null, state: row.state ?? "permanent", graceEnds: row.graceEnds ?? null, lifetimeDays: row.lifetimeDays ?? null,
-          notices: [], actions: row.actions ?? [], openRequest: row.openRequest ?? null, today: state.today }));
+          rules: row.env === "prod" ? null : EXP_RULES.dev,
+          notices: EXP_RULES.dev.notifyDaysBefore.slice(0, row.noticesSent ?? 0).map((thresholdDays) => ({ thresholdDays, sentAt: state.today + "T00:00:00Z" })),
+          actions: row.actions ?? [], openRequest: row.openRequest ?? null, today: state.today }));
       }
       if (req.method === "GET") {
         const view = SAMPLES.operations.namespaces_get_namespace.response.body;
--- a/cmapi/contract/openapi.json
+++ b/cmapi/contract/openapi.json
@@ -4471,20 +4471,34 @@
           },
           "limitRange": {
             "additionalProperties": {
-              "additionalProperties": {
-                "additionalProperties": {
-                  "anyOf": [
-                    {
-                      "type": "string"
-                    },
-                    {
-                      "type": "null"
-                    }
-                  ]
+              "anyOf": [
+                {
+                  "additionalProperties": {
+                    "anyOf": [
+                      {
+                        "additionalProperties": {
+                          "anyOf": [
+                            {
+                              "type": "string"
+                            },
+                            {
+                              "type": "null"
+                            }
+                          ]
+                        },
+                        "type": "object"
+                      },
+                      {
+                        "type": "null"
+                      }
+                    ]
+                  },
+                  "type": "object"
                 },
-                "type": "object"
-              },
-              "type": "object"
+                {
+                  "type": "null"
+                }
+              ]
             },
             "description": "A JSON Merge Patch (RFC 7396) of the namespace's limit overrides: a value sets one, null removes it so the key takes the tier's value again, and a key left out keeps the value that Git holds. Custom tier only, with the keys and rules of PUT",
             "examples": [
--- a/cmapi/src/cmapi/core/metadata.py
+++ b/cmapi/src/cmapi/core/metadata.py
@@ -1570,18 +1570,22 @@
         before/after are the labels, and the annotations come apart: a key can be both (do-not-delete, any operator-only or
         team key), and one map merged over the other would hide a change in it, such as a protection label removed while an
         annotation of the same key stays (#378). existing: the namespace is in Git already, so this is a change of it."""
-        changed: set[str] = set()
+        classes: set[str] = set()
         sensitive: set[str] = set()
         for kind, b, a in (("label", before, after), ("annotation", before_annotations or {}, after_annotations or {})):
             moved = {k for k in set(b) | set(a) if b.get(k) != a.get(k)}
-            changed |= moved
+            for key in moved:
+                owner = self.classify(key, kind)
+                if owner == "team" and self.edit_rule(kind, key).get("removable"):
+                    owner = "disallowed"
+                classes.add(owner)
             for key in moved & self.sensitive:
                 # A value that Git held changes or goes. On an existing namespace, adding a required or extra key counts
                 # too (#481, design section 3); the first value of a create (every create sets cmapi.net/team) and the
                 # first protection of an operator-only key (#366) do not.
                 if key in b or (existing and self.classify(key, kind) in ("governed", "team")):
                     sensitive.add(key)
-        return {"keyClasses": sorted({self.classify(k) for k in changed}),
+        return {"keyClasses": sorted(classes),
                 "sensitiveKeyChanged": bool(sensitive)}
 
     def ordered(self, items: Mapping[str, str]) -> dict[str, str]:
--- a/cmapi/src/cmapi/core/models.py
+++ b/cmapi/src/cmapi/core/models.py
@@ -812,7 +812,7 @@
 
 SIZES_EXAMPLE = {"requests.cpu": "4", "requests.memory": "8Gi", "pods": "20"}
 # A JSON Merge Patch of the limits (RFC 7396): a value sets an override, null removes it.
-LimitRangePatchValues = dict[str, dict[str, dict[str, str | None]]]
+LimitRangePatchValues = dict[str, dict[str, dict[str, str | None] | None] | None]
 MetadataOwner = Literal["system", "operator", "reserved", "governed", "team", "disallowed", "unmanaged"]
 
 
--- a/cmapi/src/cmapi/core/pipeline.py
+++ b/cmapi/src/cmapi/core/pipeline.py
@@ -396,6 +396,13 @@
             check_if_match(if_match, etag, "change")
         cur_l, cur_a = self._kept_metadata(prev_ns, "label"), self._kept_metadata(prev_ns, "annotation")
         labels, anns = dict(body.get("labels") or {}), dict(body.get("annotations") or {})
+        if body.get("replaceMetadata") is False:
+            # A null map removes the entire member. Check each removal against its ownership rules.
+            held = metadata_of(prev_ns)
+            if "labels" in body and body["labels"] is None:
+                labels = dict.fromkeys(held["label"])
+            if "annotations" in body and body["annotations"] is None:
+                anns = dict.fromkeys(held["annotation"])
         if body.get("replaceMetadata"):
             # PUT .../metadata: the keys of the governed and team set that the body leaves out are removed, as if it sent null.
             labels = {**self.cfg.metadata.put_removals("label", cur_l, labels), **labels}
@@ -418,6 +425,8 @@
             labels, anns = filled["label"], filled["annotation"]
         labels = self.cfg.metadata.merge_patch(cur_l, labels)
         anns = self.cfg.metadata.merge_patch(cur_a, anns)
+        if plugin == "metadata" and refusal is None and labels == cur_l and anns == cur_a:
+            raise Problem.unprocessable("no-change", "The request changes no metadata")
 
         try:
             old_tier = (prev_ns or {}).get("metadata", {}).get("labels", {}).get("cmapi.net/tier")
@@ -429,11 +438,19 @@
             tier = body.get("tier") or old_tier or "small"
             quota, limits = body.get("quota"), body.get("limitRange")
             sent_named = bool(body.get("tier"))
-            if body.get("sizes") is not None:
+            sizing = body.get("sizes") is not None
+            held_limits = objects_of(prev_files, "LimitRange") if custom_before else []
+            held_sizes = old_quota or {}
+            if sizing:
+                if len(quotas) > 1:
+                    raise several_quotas(ns, quotas, kept=quotas_kept(quotas, ns))
                 # PUT or PATCH .../quota: the sizable values, the whole set or merged over Git's, decide the tier.
+                binding = binding_hard(old_quota)
+                held_sizes = {key: binding[name] for key in self.cfg.tiers.sizable
+                              if (name := f"requests.{key}" if key in ("cpu", "memory") else key) in binding}
                 tier, quota = self._sized_tier(env, body["sizes"], replace=bool(body.get("replaceSizes")),
-                                               held=old_quota or {}, custom_before=custom_before, quota_doc=old_rq,
-                                               limit_ranges=objects_of(prev_files, "LimitRange"))
+                                               held=held_sizes, custom_before=custom_before, quota_doc=old_rq,
+                                               limit_ranges=held_limits)
                 sent_named = True
             # A change that sends a tier to a namespace whose Namespace has no tier label moves it too; only the default
             # ("small", for a change that sends none) does not. A create is not a move (its documented answers have no such 409).
@@ -443,7 +460,7 @@
             # <ns>-quota, a lone one too. With several, the plan cannot tell which one a request means, and when none is
             # cmapi's own it keeps them all, so a change of the quota, the tier or (then) the limits is refused. A PUT of the
             # limits that sends none still changes them: it removes every override.
-            changes_quota = action == "create" or bool(quota) or moved or bool(limits) or bool(body.get("replaceLimits"))
+            changes_quota = action == "create" or sizing or bool(quota) or moved or bool(limits) or bool(body.get("replaceLimits"))
             quotas_held = quotas_kept(quotas, ns, changes_quota=changes_quota, existing_custom=custom_before)
             if len(quotas) > 1 and (quota or moved or (quotas_held and (limits or body.get("replaceLimits")))):
                 raise several_quotas(ns, quotas, kept=quotas_held)
@@ -475,12 +492,14 @@
                     expires = p.new_date
                 exp_facts = p.facts()
             resolved = self.cfg.tiers.resolve(env, tier)
+            if "replaceLimits" in body and not resolved.custom:
+                raise TierError("limits-with-named-tier", f"Tier {tier} fixes its container limits", tier=tier)
             # The custom values that Git holds: the sizable keys, and each key that the objects name as beyond the tier.
             # A change merges the request over them, key by key, so a change of one label keeps the approved sizes (#214).
             approved: dict[str, str] = {}
-            if custom_before and old_quota:
-                approved = {**{k: v for k, v in old_quota.items() if k in self.cfg.tiers.sizable},
-                            **self.cfg.tiers.rendered_overrides(old_rq, objects_of(prev_files, "LimitRange"))}
+            if custom_before:
+                approved = {**{k: v for k, v in held_sizes.items() if k in self.cfg.tiers.sizable},
+                            **self.cfg.tiers.rendered_overrides(old_rq, held_limits)}
             if resolved.custom and custom_before:
                 quota = {**{k: v for k, v in approved.items() if not k.startswith("limitRange.")}, **(quota or {})}
                 # A PUT of the limits replaces the overrides: what it leaves out goes back to the tier's value.
@@ -1461,16 +1480,30 @@
     """The request's limitRange over the approved limit values of the namespace, as the nested object that a request sends.
     A value of null (PATCH .../limitrange, a JSON Merge Patch, RFC 7396 section 2) removes the override, so the key takes the
     tier's value again; flatten_limits would write it as the text "None"."""
-    removed = {f"limitRange.{kind}.{part}.{res}" for kind, parts in (asked or {}).items() for part, vals in parts.items()
-               for res, v in vals.items() if v is None}
-    present = {kind: {part: {res: v for res, v in vals.items() if v is not None} for part, vals in parts.items()}
-               for kind, parts in (asked or {}).items()}
-    flat = {**{k: v for k, v in approved.items() if k.startswith("limitRange.") and k not in removed},
-            **flatten_limits(present)}
     out: dict[str, dict[str, dict[str, str]]] = {}
-    for key, value in flat.items():
-        kind, part, res = key.removeprefix("limitRange.").split(".", 2)
-        out.setdefault(kind, {}).setdefault(part, {})[res] = value
+    for key, value in approved.items():
+        if key.startswith("limitRange."):
+            kind, part, resource = key.removeprefix("limitRange.").split(".", 2)
+            out.setdefault(kind, {}).setdefault(part, {})[resource] = value
+    for kind, parts in (asked or {}).items():
+        if parts is None:
+            out.pop(kind, None)
+            continue
+        group = out.setdefault(kind, {})
+        for part, values in parts.items():
+            if values is None:
+                group.pop(part, None)
+                continue
+            resources = group.setdefault(part, {})
+            for resource, value in values.items():
+                if value is None:
+                    resources.pop(resource, None)
+                else:
+                    resources[resource] = value
+            if not resources:
+                group.pop(part)
+        if not group:
+            out.pop(kind)
     return out or None
 
 
--- a/cmapi/src/cmapi/plugins/metadata/__init__.py
+++ b/cmapi/src/cmapi/plugins/metadata/__init__.py
@@ -80,7 +80,7 @@
     raw: dict[str, Any] = {"namespace": ns, "clusterId": cluster_id, "replaceMetadata": replace}
     # Read from the model, not model_dump(exclude_none): in a merge patch null is what removes a key.
     for field in FIELDS.values():
-        if getattr(body, field) is not None:
+        if field in body.model_fields_set:
             raw[field] = getattr(body, field)
     if body.on_behalf_of:
         raw["onBehalfOf"] = body.on_behalf_of
--- a/cmapi/src/cmapi/plugins/namespaces/reads.py
+++ b/cmapi/src/cmapi/plugins/namespaces/reads.py
@@ -50,8 +50,7 @@
     folder-not-yaml for a folder that no plan could read either (Pipeline.read_folder)."""
     st = c.registry.get(cluster_id)
     env = st.policy.environment if st.policy else None
-    if st.policy:
-        c.cfg.roles.require(who, "objects:read", env)
+    c.cfg.roles.require(who, "objects:read", env or "")
     files, _ = c.pipeline.read_folder(cluster_id, ns)
     try:
         cache: WatchCache | None = c.registry.cache(cluster_id)
--- a/cmapi/src/cmapi/plugins/namespaces/router.py
+++ b/cmapi/src/cmapi/plugins/namespaces/router.py
@@ -92,6 +92,13 @@
         row = repo.by_idempotency(who.sub, key)
         if row is None:
             return None
+        # Replaying returns the current request, including events added since its submission.
+        permission = {"quotas": "quotas:write", "metadata": "namespaces:write"}.get(row.plugin)
+        if permission:
+            c.cfg.roles.require(who, permission, row.env)
+            env = c.registry.get(row.cluster_id).environment or ""
+            c.cfg.roles.require(who, permission, env)
+            c.pipeline.check_plugin_offered(row.plugin, env)
         if row.idempotency_fingerprint != fingerprint(body):
             raise Problem.conflict("idempotency-replay", "Idempotency-Key was used for a different request",
                                    requestId=row.request_id)
@@ -192,8 +199,7 @@
     namespaces of each mnemonic. Each item's `sync` is `pending` when a request holds it and `unknown` otherwise: the
     list reads no Git, so it compares nothing. With none of the three parameters the list is every namespace by name."""
     st = c.registry.get(cluster_id)
-    if st.policy:
-        c.cfg.roles.require(who, "objects:read", st.policy.environment)
+    c.cfg.roles.require(who, "objects:read", st.environment or "")
     cache = c.registry.cache(cluster_id)
     live_fresh = not cache.kind_stale("Namespace")[0]
     with c.db.session() as s:
@@ -233,8 +239,7 @@
     `drift` when a governed, extra or operator-only key differs (each in `driftedKeys`), `in-sync` when none does, and
     `unknown` when the cluster's watch is not fresh."""
     st = c.registry.get(cluster_id)
-    if st.policy:
-        c.cfg.roles.require(who, "objects:read", st.policy.environment)
+    c.cfg.roles.require(who, "objects:read", st.environment or "")
     files, _ = c.pipeline._read_folder(cluster_id, ns)
     live, live_fresh = _live_namespace(c, cluster_id, ns)
     if not files and live is None:
--- a/cmapi/tests/core/test_approvals.py
+++ b/cmapi/tests/core/test_approvals.py
@@ -444,3 +444,9 @@
             verb(person("ola", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER))
         assert e.value.code == "self-approval" and "rebuilt from Git" in e.value.detail
     assert led.approve(person("amy", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER))
+
+
+def test_team_metadata_policy_requires_fresh_capacity(rules):
+    request = facts(plugin="metadata", action="update", keyClasses=["team"], capacityFresh=False)
+    result = rules.decide(request)
+    assert result.auto is None and result.auto_fallback == "capacity"
--- a/cmapi/tests/core/test_metadata_stanzas.py
+++ b/cmapi/tests/core/test_metadata_stanzas.py
@@ -221,3 +221,10 @@
     assert keys.put_removals("label", git, {"company.net/lob": "x", "company.net/cl": "1", "team.company.net/role": "api"}) == {}
     annotations = {"company.net/app-environment": "rnd", **OPTIONAL}
     assert keys.put_removals("annotation", annotations, {}) == {k: None for k in OPTIONAL}
+
+
+def test_removing_a_legacy_key_uses_its_edit_class_for_approval(keys):
+    legacy = "/invalid"
+    assert keys.edit_rule("label", legacy)["removable"]
+    facts = keys.change_facts({legacy: "old"}, {}, existing=True)
+    assert facts["keyClasses"] == ["disallowed"]
--- a/cmapi/tests/service/test_namespace_subresources.py
+++ b/cmapi/tests/service/test_namespace_subresources.py
@@ -314,3 +314,123 @@
     assert missing.status_code == 404 and missing.json()["code"] == "object-not-found", missing.text
     assert client.get(f"{ONE}/{path}").status_code == 401
     assert client.get(f"{ONE}/{path}", headers=auth(keys, "vic", **VIEWER)).status_code == 200
+
+
+@pytest.mark.parametrize("path", [ONE, URL, *(f"{ONE}/{sub}" for sub in ("quota", "limitrange", "metadata", "expiration"))])
+def test_an_import_without_an_environment_requires_unrestricted_read(world, path):
+    from cmapi.core.authz import RolePolicy
+
+    client, ctx, _, _, _, keys = world
+    created(world)
+    ctx.cfg.roles = RolePolicy({"roles": {"dev-only": {"permissions": ["objects:read"], "environments": ["dev"]}}})
+    ctx.registry.get("CRC").policy = None
+    response = client.get(path, headers=auth(keys, "dev", roles=["dev-only"]))
+    assert response.status_code == 403 and response.json()["code"] == "environment-forbidden"
+    assert client.get(path, headers=auth(keys, "ola", **OLA)).status_code == 200
+
+
+def test_replaying_a_quota_request_checks_todays_environment_grant(world):
+    from cmapi.core.authz import RolePolicy
+
+    client, ctx, _, _, _, keys = world
+    etag = created(world)
+    headers = {**auth(keys, "ola", **OLA), "If-Match": f'"{etag}"'}
+    assert client.put(f"{ONE}/quota", json={"hard": MEDIUM}, headers=headers).status_code == 202
+    ctx.cfg.roles = RolePolicy({"roles": {"cmapi-requester": {"environments": ["rnd"]}}})
+    response = client.put(f"{ONE}/quota", json={"hard": MEDIUM}, headers=headers)
+    assert response.status_code == 403 and response.json()["code"] == "environment-forbidden"
+
+
+@pytest.mark.parametrize("keep_own", [False, True])
+@pytest.mark.parametrize("method", ["PUT", "PATCH"])
+def test_sizing_with_several_quotas_refuses_before_normalising(world, method, keep_own):
+    from test_multidoc_quota_250 import COMPUTE, EXTRA, one_file
+
+    created(world)
+    one_file(world, [EXTRA] if keep_own else [COMPUTE, EXTRA], keep_own=keep_own)
+    tag = get(world, "quota").json()["etag"]
+    r = write(world, method, "quota", {"hard": SMALL if method == "PUT" else {"pods": SMALL["pods"]}}, tag)
+    assert r.status_code == 409 and r.json()["code"] == "several-resource-quotas"
+
+
+def test_sizing_a_lone_adopted_quota_can_restore_the_current_named_tier(world):
+    from test_multidoc_quota_250 import COMPUTE, one_file
+
+    created(world)
+    one_file(world, [COMPUTE], keep_own=False)
+    tag = get(world, "quota").json()["etag"]
+    r = write(world, "PUT", "quota", {"hard": SMALL}, tag)
+    assert r.status_code == 200, r.text
+    hard = rendered(r.json(), RQ)["spec"]["hard"]
+    assert {k: hard[k] for k in SMALL} == SMALL
+
+
+def test_empty_limits_put_requires_custom_tier(world):
+    tag = created(world)
+    r = write(world, "PUT", "limitrange", {"limitRange": {}}, tag)
+    assert r.status_code == 422 and r.json()["errors"][0]["code"] == "limits-with-named-tier"
+
+
+@pytest.mark.parametrize("patch,default_cpu", [({"container": None}, "500m"), ({"container": {"max": None}}, "1")])
+def test_a_null_limit_group_removes_its_descendants(world, patch, default_cpu):
+    tag = created(world, {**NS, "tier": "custom", "quota": SIZES, "limitRange": LIMITS})
+    r = write(world, "PATCH", "limitrange", {"limitRange": patch}, tag)
+    assert r.status_code == 200, r.text
+    cpu = rendered(r.json(), f"limitrange-{NAME}-limits-cpu.yaml")["spec"]["limits"][0]
+    assert cpu["max"] == {"cpu": "2"} and cpu["default"] == {"cpu": default_cpu}
+
+
+def test_a_null_metadata_map_checks_its_removals_before_applying_sibling_changes(world):
+    tag = created(world)
+    r = write(world, "PATCH", "metadata", {"labels": None, "annotations": {"app.ephico2real.com/component": "api"}}, tag)
+    assert r.status_code == 422
+    assert any(e["code"] == "missing_required_key" and e["key"] == "cmapi.net/team" for e in r.json()["errors"])
+
+
+def test_quota_sizing_preserves_approved_limits_when_the_quota_is_missing(world):
+    _, _, git, _, _, _ = world
+    created(world, {**NS, "tier": "custom", "quota": SIZES, "limitRange": LIMITS})
+    del git.branches["main"][f"clusters/CRC/namespaces/{NAME}/{RQ}"]
+    git._sha("main")
+    r = write(world, "PUT", "quota", {"hard": SMALL}, get(world, "quota").json()["etag"])
+    assert r.status_code == 200, r.text
+    assert all("/limitrange-" not in path for path in r.json()["changes"])
+
+
+def test_equal_metadata_cannot_open_a_quota_only_rerender(world):
+    _, _, git, _, _, _ = world
+    created(world)
+    tree = git.branches["main"]
+    path = f"clusters/CRC/namespaces/{NAME}/{RQ}"
+    rq = yaml.safe_load(tree[path])
+    rq["spec"]["hard"]["requests.cpu"] = "6"
+    tree[path] = yaml.safe_dump(rq)
+    git._sha("main")
+    tag = get(world, "metadata").json()["etag"]
+    r = write(world, "PATCH", "metadata", {"labels": {"cmapi.net/team": "payments"}}, tag)
+    assert r.status_code == 422 and r.json()["code"] == "no-change"
+
+
+def test_sizing_to_a_named_tier_keeps_its_tier_change_approval(world):
+    from cmapi.core.expression import Expression
+
+    _, ctx, _, _, _, _ = world
+    tag = created(world)
+    ctx.cfg.approvals.thresholds.append((Expression('tierChange == "up"'), {"add": 1, "group": "approver-platform"}))
+    r = write(world, "PUT", "quota", {"hard": MEDIUM}, tag, dry_run=False)
+    assert r.status_code == 202, r.text
+    assert r.json()["status"] == "pending_approval"
+    assert any('tierChange' in reason for reason in r.json()["approval"]["reasons"])
+
+
+@pytest.mark.parametrize("cpu", [{"cpu": "4"}, {"cpu": "4", "requests.cpu": "8"}])
+def test_a_pods_patch_preserves_the_binding_cpu_in_git(world, cpu):
+    from test_multidoc_quota_250 import one_file, quota
+
+    created(world)
+    one_file(world, [quota("compute", {**cpu, "requests.memory": "16Gi", "pods": "50"})], keep_own=False)
+    tag = get(world, "quota").json()["etag"]
+    r = write(world, "PATCH", "quota", {"hard": {"pods": "60"}}, tag)
+    assert r.status_code == 200, r.text
+    hard = rendered(r.json(), RQ)["spec"]["hard"]
+    assert hard["requests.cpu"] == "4" and hard["pods"] == "60"
```
