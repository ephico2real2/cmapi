# Review of cmapi PR 771

**Request changes on both #256 and #258.** On the supplied head `cff8b36c`, a decrease can miss platform approval, an expiry delete can exceed the team's daily allowance, and the company portal can reserve a placement that its own create cannot claim. The proposed patch fixes eight findings. All 200 targeted Python tests passed after the fixes. PostgreSQL integration and live cluster behavior remain unverified here.

Locations below refer to the **original PR head**, relative to `export/`. The full fixes and regression tests are in the [unified patch](codex-fix.diff) and reproduced in the appendix. The patch applies on top of the PR, whose base is `0030e34`.

## Kubernetes semantics used in this review

- The API defines `status.used` as “the current observed total usage of the resource in the namespace.” The comparable target is the proposed `spec.hard` value for that resource. The API defines quota scopes as filters over tracked objects. A scoped observation therefore cannot establish namespace-wide usage. Read 2026-12-01. [ResourceQuota API](https://kubernetes.io/docs/reference/kubernetes-api/core/resource-quota-v1/)
- Kubernetes lists `cpu` as “Same as `requests.cpu`” and gives the corresponding rule for memory. Requests, limits and object counts have distinct meanings. CPU quota usage is the sum of requests of non-terminal pods for a requests quota. It does not measure CPU consumption from metrics. Reducing a quota can prevent subsequent admission while running workloads remain. Read 2026-12-01. [Resource Quotas](https://kubernetes.io/docs/concepts/policy/resource-quotas/)
- “Quantity is a fixed-point representation of a number.” `qty()` converts both operands into Decimal base units. Thus `500m` and `0.5` compare equal, and `1536Mi` exceeds `1Gi`. The regressions exercise both CPU and binary memory quantities. Read 2026-12-01. [Quantity API](https://kubernetes.io/docs/reference/kubernetes-api/definitions/quantity-resource/)

## Findings

| ID and severity | PR-head file and line | Failure and fix | Regression and observed result |
| --- | --- | --- | --- |
| Q1 · Medium | `cmapi/src/cmapi/core/tiers.py:728–735` | With an old limit of 500m and observed requests of 1 CPU, keeping 500m or raising it to 750m still sets the fact. A revert removing the key also treats absence as a hard zero. Restrict the below-usage check to a bound present in the target that actually decreases. Preserve the existing delta and percentage accounting. | `test_only_a_lowered_bound_can_be_below_requested` failed for all three targets on the PR and passed for all three after the fix. |
| Q2 · High | `cmapi/src/cmapi/core/pipeline.py:441–445,474`, `cmapi/src/cmapi/core/tiers.py:728` | Git holds 2 CPU. The new tier keeps `requests.cpu: 2` and also writes `cpu: 500m`. With 750m requested, the effective bound falls below usage. The normal planner passes raw target hard values to compare. The smaller alias was already computed for placement and was lost for approval. Normalize both sides in the shared comparison with the existing binding-hard logic. | `test_tighter_alias_in_the_target_is_a_decrease` returned an empty list before for both CPU and memory. Both now identify the lowered resource. |
| Q3 · High | `cmapi/src/cmapi/core/pipeline.py:983–988` | A lone adopted ResourceQuota can be scoped. A tier change can replace it with an unscoped rendering. Its scoped use can fit under the lowered target while total namespace use exceeds it, even with a fully current cache. Recognize both Kubernetes scope forms with the ledger's existing predicate and treat the observation as unknown. A lowered key then follows the approval path. | Both cases of `test_scoped_status_cannot_measure_an_unscoped_target` returned a partial 1Gi observation before. Both return unknown after. |
| Q4 · High | `cmapi/src/cmapi/core/approvals.py:148–164,209–226` | Setting the fact alone does not require a person. With the quota threshold omitted or set to add zero, a site policy can approve an unknown decrease. With no matching policy and zero base slots, the engine can return `none-required`. Enforce a positive platform slot when the fact is true, preserving any configured positive platform threshold for it. | `test_unknown_decrease_requires_platform_approval_with_site_rules` returned `auto:updates` for the omitted and zero thresholds before. Both now require one platform approval. The two-platform-slot control stays at two. |
| T1 · High | `cmapi/src/cmapi/core/pipeline.py:837,851` | Submit skips the daily count on deletes. The shipped `expired-namespace` policy can consequently open another automatically approved delete for a team that has used its allowance. Prune confirmation is a later step. Re-evaluate team decisions under the submit lock for deletes too. | `test_team_expiry_delete_counts_prior_auto_approvals` recorded no fallback before. With one prior auto-approval and a cap of one, it now records `team-allowance` and requires approval. |
| T2 · Medium | `cmapi/src/cmapi/jobs/open_pr.py:115` | A revert restoring a Namespace without the configured label inherits the original request's team. For example, reverting the first assignment of a team leaves the restored object teamless but writes that team into the new request. Read the team from the chosen Namespace document for all revert actions. Existing historical rows need no change. | `test_revert_to_namespace_without_team_clears_the_requests_team` saw `abc` before and `None` after. |
| T3 · High | `cmapi-portal-ui/src/portal/NewNamespaceTab.tsx:84,317–323,503`, `cmapi/src/cmapi/core/metadata.py:1576–1580` | The company form sends its mnemonic on create, but the portal still looks up the literal default when placing. Its hold has no team and the API rejects the subsequent claim. Publish a custom team key on the create label schema, consume it when previewing, and use the dry run's resolved label when taking the hold. Optional or derived labels can be absent at preview time. The portal retains the legacy default for older servers. | `test_company_create_schema_identifies_the_placement_team` failed with a missing schema key before. The form contract assertion also failed before. Both pass for the amended contract, with coverage for the default and company schema. The placement test confirms the API accepts the company team and refuses a different one. |
| T4 · Low | `cmapi/src/cmapi/core/models.py:418,757` | The create input's placement description and the expiration output's team description still identify the literal default as the key. Both errors propagate into the generated client and contract. Correct the model descriptions and regenerate both artifacts. | Both cases of `test_public_team_field_names_the_configuration` failed before and passed after. The reference OpenAPI and portal type generation checks pass. |

For Q4 I interpreted the brief's “never auto-approve” and the platform-approval requirement in docs/01 as a minimum for all configurations. This is a policy change for a site that deliberately disabled the threshold. Q3 conservatively treats a scoped live observation as unknown even when a restore keeps the same scope.

## What the PR gets right

- **Planning and revert.** `core/pipeline.py:468–475` passes the selected Git quota to the watch lookup on an existing namespace. Label-only rerenders that pick up catalog drift and explicit tier changes share this path. `restore_facts:899–901,933–934` compares the current and restored Git objects and passes usage for an existing namespace. Reverting a delete into an absent Git folder follows create semantics. Reverting a create follows delete semantics. A normal create skips compare. Adoption snapshots the existing quota specs, and a metadata change that keeps the quota objects emits neutral facts. A later change that replaces an adopted quota uses the normal planner.
- **Watch and quantities.** The main cache retains the ResourceQuota object including status. It looks up the quota selected from Git by namespace and name. The lookup tests both watch kinds for an initial list, age and 401/403, and treats a missing live quota in a known namespace as unknown. A missing or unparsable individual quantity stays absent and a lowered key then counts as unknown. The object-level log does not cover every absent per-key observation. An absent namespace in a fresh cache supplies zero. With the shipped catalogs the fact covers the sizable request-CPU, request-memory and pod-count keys. It does not cover every hard resource such as PVC storage. That scope matches docs/18 and the glossary.
- **Residual cache risk.** Yes, the advisory read can yield a wrong automatic decision. The cache can still be within its 30-minute freshness window while a pod or namespace event is in flight, or the quota controller's status can lag. If a low observation fits the target, a zero-approval environment or matching policy can proceed. Submit rechecks capacity and team allowance but does not re-read quota usage. The explicitly stale-watch path marks usage unknown. Neither an unknown read on a pure raise nor ordinary create triggers the quota fact. Independent capacity, usage and validation checks still apply.
- **Shipped rules.** The reference, Helm and instance `approval-rules.yaml` files carry a positive quota threshold. In that configuration a true fact adds a platform slot. `ApprovalRules._auto` rejects policy auto-approval when rules added approvers, including after an environment's base requirement was waived. The configurable-rule exception on the original head is Q4.
- **Backend team readers.** The whole `cmapi/src` literal search found no remaining executable label lookup fixed to the old team key. `core/metadata.py:675–694` defaults an omitted stanza to the old key, even if undeclared. An explicit key must be a declared label. Required and named extra labels work. Annotation-only, undeclared and malformed keys are rejected. Remaining exact-name literals include the default, examples, descriptions and comments. The separately named team-DL annotation is a different input.
- **Storage, counts and placement.** The value in `change_requests.team` is the team name. `core/db/repo.py:144–148` matches that value, UTC day and a stored `auto:%` decision. A row written under the old key counts if its value matches the new label value. A historical null or renamed value does not acquire a new identity on upgrade. The daily ID lock serializes counting and insertion. The old-row regression executes the repository query against local SQLite with matching, other-team and non-policy rows. The backend checks the final merged team against the placement hold at `core/pipeline.py:445,505–511`. The atomic claim at `core/db/repo.py:468–476` retains the hold's team. Capacity's namespace count uses the configured key. The namespaces, quotas and expirations views read it, and the write rate limiter consumes the plan's team.
- **Configuration and generated files.** The reference and chart declare `cmapi.net/team`; the company example declares `company.net/mnemonic`. The Helm schema accepts an omitted key and validates the shape of an explicit one. Cross-field declaration validation belongs to the loader. The additional company-479 example declares the effective default and is covered explicitly in the patch. The PR's reference contract and generated portal types were in sync before the fixes, including the two stale descriptions. The revised docs/02, docs/18 and glossary describe the corrected decision; the reference contract, company form fixture, generated types, API examples and relocated source citations check clean.

## Reproduction and verification

Commands below run from `export/cmapi/` unless otherwise indicated. Supply the test database URL from the brief through the environment. The service's PostgreSQL-backed company-flow test stopped during fixture setup with `Operation not permitted` on 127.0.0.1:55432. Its assertions did not run. The 92 passing service-file tests below are database-independent checks, including Helm rendering. No full suite or live cluster was run.

```sh
CORE=/Users/olasumbo/gitRepos/workbench/cmapi/venv-ref/bin/python
SERVICE=/Users/olasumbo/gitRepos/workbench/cmapi/wt-655-outputs/venv-merged/bin/python

PYTHONPATH=src:tests/core "$CORE" -m pytest -q -W ignore -p no:cacheprovider \
  tests/core/test_quota_below_requested_256.py tests/core/test_team_key_258.py \
  tests/core/test_approvals.py tests/core/test_render_listquery_config.py \
  tests/core/test_metadata_form_336.py
# 108 passed

PYTHONPATH=src:tests/service "$SERVICE" -m pytest -q -W ignore -p no:cacheprovider \
  tests/service/test_review_771.py tests/service/test_helm_metadata_values.py \
  tests/service/test_openapi_render_337.py::test_the_packaged_reference_instance_renders_the_committed_contract
# 92 passed

PYTHONPATH=src:tests/service "$SERVICE" -m pytest -q -W ignore -p no:cacheprovider \
  tests/service/test_team_key_258.py
# PostgreSQL connection refused by sandbox before the test body
```

To reproduce the pre-fix assertions, copy the changed tests from the patch onto the supplied head without its implementation changes and use the same pytest commands. Q1, Q2 and Q4 failed in the core quota file; Q3, T1, T2 and T4 failed in the database-independent service file. T3 failed in both the Python company-schema test and the Node form-contract check. Existing controls, including a positive configured quota threshold, continued to pass.

From `export/cmapi-portal-ui/`, `node_modules/.bin/tsc --noEmit`, `node tests/contract.test.mjs` and `node scripts/api-types.mjs --check` passed. From `export/`, `python3 scripts/api-examples-doc.py --check` passed and `python3 scripts/doc-citations.py --check` reported zero problems. The citation checker used a temporary Git index because the export is a plain copy. The patch passed `git apply --check` and applied on a clean copy of the original affected files. The browser flow and live quota-controller timing were assessed from source.

The available TokenSave index served a different checkout and reported a detached-HEAD fallback with 30 stale files. The export has no index. Source locations and decisions in this report were verified against the provided files.

## Complete patch, including regression tests

```diff
diff --git a/cmapi-portal-ui/src/api/schema.generated.ts b/cmapi-portal-ui/src/api/schema.generated.ts
index 3de44ef..7e361fb 100644
--- a/cmapi-portal-ui/src/api/schema.generated.ts
+++ b/cmapi-portal-ui/src/api/schema.generated.ts
@@ -2620,7 +2620,7 @@ export interface components {
             state: "permanent" | "active" | "expiring" | "grace" | "pending_delete";
             /**
              * Team
-             * @description Team (`cmapi.net/team`)
+             * @description Team from the label named by metadata-keys.yaml `teamKey` (`cmapi.net/team` by default)
              * @example payments
              */
             team: string | null;
@@ -3381,7 +3381,7 @@ export interface components {
             onBehalfOf?: string | null;
             /**
              * Placementid
-             * @description The `placementId` of POST /api/v1/capacity:place: its hold becomes this request's own. The placement must be active and made for the path's cluster, its environment and the `cmapi.net/team` label sent here
+             * @description The `placementId` of POST /api/v1/capacity:place: its hold becomes this request's own. The placement must be active and made for the path's cluster, its environment and the team label named by metadata-keys.yaml `teamKey` (`cmapi.net/team` by default)
              * @example null
              */
             placementId?: string | null;
diff --git a/cmapi-portal-ui/src/portal/NewNamespaceTab.tsx b/cmapi-portal-ui/src/portal/NewNamespaceTab.tsx
index 722716a..c92a8aa 100644
--- a/cmapi-portal-ui/src/portal/NewNamespaceTab.tsx
+++ b/cmapi-portal-ui/src/portal/NewNamespaceTab.tsx
@@ -81,7 +81,6 @@ const CHECK_AFTER_MS = 150;
 /** How long the team, tier and region stay still before the Placement preview ranks them: each ranking spends the caller's
  * :place bucket (10 a minute), so typing a team name does not rank each prefix. */
 const RANK_AFTER_MS = 600;
-const TEAM_KEY = "cmapi.net/team";
 const LABEL_VALUE = /^[A-Za-z0-9]([-A-Za-z0-9_.]{0,61}[A-Za-z0-9])?$/;
 const GI = 2 ** 30;
 
@@ -314,13 +313,16 @@ export function NewNamespaceTab({ config, open }: TabProps) {
   const activeRegion = inEnv.some((c) => c.labels.region === region) ? region : ANY_REGION;
   const instance = me.state === "ok" ? me.data.instance : "";
   // The team the namespace is for, as the form shows it: placement ranks for it, and the create must carry the same label.
-  const teamField = form?.fields.find((f) => f.kind === "label" && f.key === TEAM_KEY) ?? null;
-  const team = form && teamField ? shownValues(form, typed, { namespace: "", environment: env, cluster: "", instance })[valueKey(teamField)] ?? "" : "";
+  const teamField = form?.fields.find((f) => f.kind === "label" && f.key === form.teamKey) ?? null;
+  const previewTarget = { namespace: "", environment: env, cluster: "", instance };
+  const team = form && teamField ? (teamField.derivedFrom ? previewTarget[teamField.derivedFrom]
+    : shownValues(form, typed, previewTarget)[valueKey(teamField)] ?? "") : "";
+  const derivedTeam = form && teamField && (teamField.derivedFrom || defaultSource(form, teamField)?.derivedFrom);
   // A label value (PlacementRequest.team), or the preview waits: the form's own check names what is wrong with it. An instance
   // whose keys have no team label places with no team.
-  const teamOk = teamField === null || LABEL_VALUE.test(team);
+  const teamOk = LABEL_VALUE.test(team) || (!team && (!teamField?.required || !!derivedTeam));
   const ask: PlacementRequest | null = form && env && teamOk && (current?.name ?? tier)
-    ? { environment: env, ...(teamField ? { team } : {}), tier: current?.name ?? tier, constraints: activeRegion === ANY_REGION ? {} : { region: activeRegion } } : null;
+    ? { environment: env, ...(team ? { team } : {}), tier: current?.name ?? tier, constraints: activeRegion === ANY_REGION ? {} : { region: activeRegion } } : null;
   const [settledAsk, settleAsk] = useSettled(ask, RANK_AFTER_MS);
   const preview = usePlacementPreview(settledAsk);
   // The planned cluster is the first of the ranking of the ask as it is now; a ranking of an older ask places nothing.
@@ -494,13 +496,15 @@ export function NewNamespaceTab({ config, open }: TabProps) {
    */
   const onSubmit = (e: FormEvent) => {
     e.preventDefault();
-    if (!canSubmit || !planned) return;
-    const request = JSON.stringify(planned);
+    if (!canSubmit || !planned || !planOk) return;
+    // A label derived from the namespace or cluster becomes known after the dry run.
+    const ask = planOk.metadata ? { ...planned.ask, team: planOk.metadata.labels[form.teamKey]?.value } : planned.ask;
+    const request = JSON.stringify({ ...planned, ask });
     setSubmitted(JSON.stringify(planned.body));
     setMoved(null);
     const last = held.current;
     const reuse = last?.request === request && Date.parse(last.result.expiresAt ?? "") > Date.now() + 30_000 ? last.result : null;
-    (reuse ? Promise.resolve(reuse) : placing.place(planned.ask)).then((placed) => {
+    (reuse ? Promise.resolve(reuse) : placing.place(ask)).then((placed) => {
       held.current = { request, result: placed };
       if (placed.clusterId !== planned.cluster) {
         setMoved(placed.clusterId);
diff --git a/cmapi-portal-ui/src/portal/metadataForm.ts b/cmapi-portal-ui/src/portal/metadataForm.ts
index 364829a..5bd0807 100644
--- a/cmapi-portal-ui/src/portal/metadataForm.ts
+++ b/cmapi-portal-ui/src/portal/metadataForm.ts
@@ -88,6 +88,7 @@ export interface ExpiryRules {
 
 /** What the form reads from one answer of GET /api/v1/metadata-keys. */
 export interface MetaForm {
+  teamKey: string;
   /** Inputs, then read-only fields, then optional inputs, for each kind; operator-only keys are not offered. */
   fields: MetaField[];
   /** A label value's syntax (labels.additionalProperties): Kubernetes' IsValidLabelValue, which cmapi checks first. */
@@ -124,7 +125,7 @@ type Json = Record<string, unknown>;
 export const KEYWORDS = {
   /** The members of the answer itself. */
   answer: { read: ["labels", "annotations", "x-cmapi-expiration"], ignored: {} },
-  map: { read: ["type", "properties", "required", "additionalProperties", "propertyNames", "x-cmapi-other-keys"], ignored: {} },
+  map: { read: ["type", "properties", "required", "additionalProperties", "propertyNames", "x-cmapi-other-keys", "x-cmapi-team-key"], ignored: {} },
   property: {
     read: ["type", "pattern", "allOf", "maxLength", "minLength", "enum", "title", "description", "examples", "readOnly", "x-cmapi-rule",
       "x-cmapi-derived-from", "x-cmapi-format", "x-cmapi-namespace-prefix", "x-cmapi-namespace-suffix", "x-cmapi-default-from",
@@ -295,7 +296,8 @@ export function fieldsOf(view: unknown): MetaForm {
     ];
     ordered.forEach((f, i) => fields.push({ ...f, id: `ns-${kind}-${i}` }));
   }
-  return { fields, labelValue, operatorOnlyLabels, operatorOnly, otherKeys, expiration: expirationOf(view), edits };
+  const teamKey = isObject(view.labels) ? textOf(view.labels["x-cmapi-team-key"]) : null;
+  return { fields, teamKey: teamKey ?? "cmapi.net/team", labelValue, operatorOnlyLabels, operatorOnly, otherKeys, expiration: expirationOf(view), edits };
 }
 
 /** The key of a field's value in the form's state: a key can be a label and an annotation, each with its own value. */
diff --git a/cmapi-portal-ui/tests/api/metadata-keys.company.json b/cmapi-portal-ui/tests/api/metadata-keys.company.json
index 07f9216..7c796ad 100644
--- a/cmapi-portal-ui/tests/api/metadata-keys.company.json
+++ b/cmapi-portal-ui/tests/api/metadata-keys.company.json
@@ -116,6 +116,7 @@
         }
       }
     },
+    "x-cmapi-team-key": "company.net/mnemonic",
     "required": [
       "name",
       "company.net/app-environment",
diff --git a/cmapi-portal-ui/tests/api/standin.mjs b/cmapi-portal-ui/tests/api/standin.mjs
index 8c2cf8f..e4ba927 100644
--- a/cmapi-portal-ui/tests/api/standin.mjs
+++ b/cmapi-portal-ui/tests/api/standin.mjs
@@ -820,7 +820,7 @@ export function missingKeysOf(keys, maps, sources) {
 /** NamespaceView of a record: the list's (no Git, no etag) or the detail's (router.py _namespace_view and get_namespace). */
 export function namespaceViewOf(keys, rec, withGit, environment = rec.env) {
   const live = rec.live ?? { labels: {}, annotations: {} };
-  return { clusterId: rec.clusterId, name: rec.name, env: live.labels["cmapi.net/env"] ?? null, team: live.labels["cmapi.net/team"] ?? null, tier: live.labels["cmapi.net/tier"] ?? null,
+  return { clusterId: rec.clusterId, name: rec.name, env: live.labels["cmapi.net/env"] ?? null, team: live.labels[keys.labels["x-cmapi-team-key"] ?? "cmapi.net/team"] ?? null, tier: live.labels["cmapi.net/tier"] ?? null,
     labels: live.labels, annotations: live.annotations, managed: live.labels["cmapi.net/managed"] === "true", expiresAt: live.annotations["cmapi.net/expires-at"] ?? null,
     etag: withGit ? recordEtag(rec) : null, openRequest: rec.openRequest?.requestId ?? null, mnemonic: prefixOf(keys, rec.live),
     git: withGit ? { ...rec.git, edits: gitEditsOf(keys, rec.git, environment),
@@ -1172,7 +1172,7 @@ export function apiHandler({ issuer, portalOrigin }) {
         const p = state.placements.get(body.placementId);
         if (!p || p.used) return problem(res, refuse(422, "placement-not-found", `No active placement ${body.placementId}: it expired, was used by another create, or never existed. Place again.`), cors);
         // The team that the namespace will carry: the request's, or the one cmapi fills in (a default), as facts["team"].
-        if (p.clusterId !== clusterId || p.env !== env || p.team !== (made.filled.label["cmapi.net/team"] ?? null)) {
+        if (p.clusterId !== clusterId || p.env !== env || p.team !== (made.filled.label[state.metadataKeys.labels["x-cmapi-team-key"] ?? "cmapi.net/team"] ?? null)) {
           return problem(res, refuse(422, "placement-mismatch", `Placement ${body.placementId} was made for another target`), cors);
         }
       }
diff --git a/cmapi-portal-ui/tests/contract.test.mjs b/cmapi-portal-ui/tests/contract.test.mjs
index 9517cd3..2ba2a77 100644
--- a/cmapi-portal-ui/tests/contract.test.mjs
+++ b/cmapi-portal-ui/tests/contract.test.mjs
@@ -30,7 +30,7 @@ console.log("ok - contract");
 // #336: the New namespace form evaluates or shows each keyword that GET /api/v1/metadata-keys sends, or lists it as
 // ignored with its reason (src/portal/metadataForm.ts, KEYWORDS). A keyword in neither list fails here: the generator
 // (MetadataKeys.json_schema) gained a rule that the form would silently check less than cmapi does.
-const { KEYWORDS } = await import("../src/portal/metadataForm.ts");
+const { fieldsOf, KEYWORDS } = await import("../src/portal/metadataForm.ts");
 const samples = JSON.parse(readFileSync(join(app, "..", "cmapi", "src", "cmapi", "contract", "samples.json"), "utf8"));
 const answers = { reference: samples.operations.core_metadata_keys.response.body,
   company: JSON.parse(readFileSync(join(app, "tests", "api", "metadata-keys.company.json"), "utf8")),
@@ -64,3 +64,6 @@ for (const [name, answer] of Object.entries(answers)) {
 }
 assert.deepEqual(unknown, [], "keywords of GET /api/v1/metadata-keys that the form neither evaluates nor lists as ignored");
 console.log("ok - the New namespace form reads each keyword of GET /api/v1/metadata-keys or lists it as ignored");
+
+assert.equal(fieldsOf(answers.reference).teamKey, "cmapi.net/team");
+assert.equal(fieldsOf(answers.company).teamKey, "company.net/mnemonic");
diff --git a/cmapi/contract/openapi.json b/cmapi/contract/openapi.json
index 943b974..bee4afe 100644
--- a/cmapi/contract/openapi.json
+++ b/cmapi/contract/openapi.json
@@ -3067,7 +3067,7 @@
                 "type": "null"
               }
             ],
-            "description": "Team (`cmapi.net/team`)",
+            "description": "Team from the label named by metadata-keys.yaml `teamKey` (`cmapi.net/team` by default)",
             "examples": [
               "payments"
             ],
@@ -4701,7 +4701,7 @@
                 "type": "null"
               }
             ],
-            "description": "The `placementId` of POST /api/v1/capacity:place: its hold becomes this request's own. The placement must be active and made for the path's cluster, its environment and the `cmapi.net/team` label sent here",
+            "description": "The `placementId` of POST /api/v1/capacity:place: its hold becomes this request's own. The placement must be active and made for the path's cluster, its environment and the team label named by metadata-keys.yaml `teamKey` (`cmapi.net/team` by default)",
             "examples": [
               null
             ],
diff --git a/cmapi/src/cmapi/core/approvals.py b/cmapi/src/cmapi/core/approvals.py
index bbaf57a..7287586 100644
--- a/cmapi/src/cmapi/core/approvals.py
+++ b/cmapi/src/cmapi/core/approvals.py
@@ -155,6 +155,12 @@ class ApprovalRules:
             # A site may still mount the policy shipped before live usage existed.
             out.append((Slot("approver-platform", 1, "Live usage unavailable"),
                         "live usage unavailable: +1 approver-platform", frozenset({"usage"})))
+        if facts.get("quotaBelowRequested") and not any(
+            "quotaBelowRequested" in names and slot.group == "approver-platform" and slot.count > 0
+            for slot, _, names in out
+        ):
+            out.append((Slot("approver-platform", 1, "Quota below requested"),
+                        "quota below requested: +1 approver-platform", frozenset({"quotaBelowRequested"})))
         if facts.get("beyondTier") and not any(names & BEYOND_FACTS for _, _, names in out):
             g = self.defaults["group"]
             out.append((Slot(g, 1, "Value beyond the tier"), f"beyond the tier, and no rule reads beyondTier: +1 {g}",
diff --git a/cmapi/src/cmapi/core/capacity_ledger.py b/cmapi/src/cmapi/core/capacity_ledger.py
index b521d1e..51c1f84 100644
--- a/cmapi/src/cmapi/core/capacity_ledger.py
+++ b/cmapi/src/cmapi/core/capacity_ledger.py
@@ -24,15 +24,9 @@ from dataclasses import dataclass, field
 from decimal import Context, Decimal
 from typing import Any, Iterable, Mapping
 
-from cmapi.core.tiers import qty
+from cmapi.core.tiers import REQUEST_KEYS, binding_hard as binding_hard, qty
 
 RESOURCES = ("cpu", "memory")
-# A quota's `cpu` and `memory` are the same resources as `requests.cpu` and `requests.memory`
-# (https://kubernetes.io/docs/concepts/policy/resource-quotas/): the pod evaluator charges a pod's requests to both names,
-# and quota admission refuses a pod that exceeds either hard value (kubernetes v1.34.0, pkg/quota/v1/evaluator/core/pods.go,
-# podComputeUsageHelper; staging/src/k8s.io/apiserver/pkg/quota/v1/resources.go, LessThanOrEqual). So a quota with both
-# lets the namespace commit the smaller of the two, and that is what is counted, once.
-REQUEST_KEYS = {"cpu": ("requests.cpu", "cpu"), "memory": ("requests.memory", "memory")}
 MANAGED = "cmapi.net/managed"
 
 
@@ -87,17 +81,6 @@ def _bound(hard: Mapping[str, Any], used: Mapping[str, Any], resource: str) -> B
     return Bound(value, None)
 
 
-def binding_hard(hard: Mapping[str, Any] | None) -> dict[str, str]:
-    """A quota's hard values with each short name (`cpu`, `memory`) folded into its long name, the smaller of the two: the
-    limit that admission enforces and the ledger counts (#393). The planner sizes a change from this, so a quota in Git that
-    bounds CPU by `cpu` alone, or by a `cpu` tighter than its `requests.cpu`, is not read as no bound (#710)."""
-    out = {k: str(v) for k, v in (hard or {}).items()}
-    for long, short in REQUEST_KEYS.values():
-        if short in out:
-            out[long] = min(out.get(long, out[short]), out[short], key=qty)
-    return out
-
-
 def quota_facts(obj: Mapping[str, Any]) -> QuotaFacts | None:
     """The facts of a quota that cmapi manages, or None for any other quota."""
     meta = obj.get("metadata") or {}
diff --git a/cmapi/src/cmapi/core/metadata.py b/cmapi/src/cmapi/core/metadata.py
index 7bafbd5..e731992 100644
--- a/cmapi/src/cmapi/core/metadata.py
+++ b/cmapi/src/cmapi/core/metadata.py
@@ -1608,6 +1608,8 @@ class MetadataKeys:
             # A character is one to four bytes in UTF-8, so a bound on bytes is at least this bound on characters.
             extra["maxLength"] = other.max_value_bytes
         schema: dict[str, Any] = {"type": "object", "properties": properties}
+        if kind == "label" and not patch and self.team_key != DEFAULT_TEAM_KEY:
+            schema["x-cmapi-team-key"] = self.team_key
         # A filled-in key is required too (#479, A1): a client sends its value or leaves it out, and cmapi fills it in.
         required = [key for key, rule in rules.items() if rule.required]
         if required and not patch:
diff --git a/cmapi/src/cmapi/core/models.py b/cmapi/src/cmapi/core/models.py
index 2829304..0b2d220 100644
--- a/cmapi/src/cmapi/core/models.py
+++ b/cmapi/src/cmapi/core/models.py
@@ -415,7 +415,7 @@ class NamespaceCreate(RequestBody):
     placement_id: str | None = Field(default=None, description="The `placementId` of POST /api/v1/capacity:place: its hold "
                                                                "becomes this request's own. The placement must be active and "
                                                                "made for the path's cluster, its environment and the "
-                                                               "`cmapi.net/team` label sent here", examples=[None])
+                                                               "team label named by metadata-keys.yaml `teamKey` (`cmapi.net/team` by default)", examples=[None])
     on_behalf_of: str | None = Field(default=None, description="Username or employee ID, for services and automation", examples=[None])
     justification: str | None = Field(default=None, description="Why the namespace is needed", examples=["Payments service dev namespace"])
 
@@ -754,7 +754,7 @@ class ExpirationRow(Api):
     name: str = Field(description="Namespace", examples=["sprint-dev"])
     cluster_id: str = Field(description="Cluster", examples=["CRC"])
     env: str | None = Field(description="Environment (`cmapi.net/env`)", examples=["dev"])
-    team: str | None = Field(description="Team (`cmapi.net/team`)", examples=["payments"])
+    team: str | None = Field(description="Team from the label named by metadata-keys.yaml `teamKey` (`cmapi.net/team` by default)", examples=["payments"])
     app: str | None = Field(default=None, description="`cmapi.net/app`", examples=[None])
     created: date | None = Field(description="The day the namespace was created on the cluster (its creationTimestamp), UTC",
                                  examples=["2026-10-01"])
diff --git a/cmapi/src/cmapi/core/pipeline.py b/cmapi/src/cmapi/core/pipeline.py
index 1c8b6dc..75c9a80 100644
--- a/cmapi/src/cmapi/core/pipeline.py
+++ b/cmapi/src/cmapi/core/pipeline.py
@@ -25,7 +25,7 @@ from cmapi.core.adoption import (ADOPT_PERMISSION, INSTANCE_LABEL, SYNC_OPTIONS_
                                  snapshot_hash, standing, unmanaged_phrase)
 from cmapi.core.approvals import BEYOND_FACTS, ApprovalLedger, Requirement
 from cmapi.core.capacity_backend import CapacityHold, SimulatedCapacity, capacity_exceeded
-from cmapi.core.capacity_ledger import REQUEST_KEYS, binding_hard, nano_units, quota_facts, totals_of
+from cmapi.core.capacity_ledger import REQUEST_KEYS, binding_hard, is_scoped, nano_units, quota_facts, totals_of
 from cmapi.core.clients.kube import BadResponse, ClusterUnreachable, KubeError
 from cmapi.core.config import InstanceConfig, environment_not_served
 from cmapi.core.db.models import ChangeRequestRow
@@ -834,7 +834,7 @@ class Pipeline:
     def submit(self, who: Identity, plan: Plan, repo: RequestRepo, jobs: JobRepo, *, idempotency_key: str | None,
                body_fingerprint: str, justification: str | None) -> ChangeRequestRow:
         rid = repo.next_id()              # takes the day's advisory lock: submits are serial from here to the commit
-        decide_again = plan.action != "delete" and bool(plan.facts.get("team"))
+        decide_again = bool(plan.facts.get("team"))
         if plan.hold is not None:
             # The cluster as it is now, under its lock, with every hold taken since the plan (#62): what the rules decide on.
             # A request that no longer fits is refused here and nothing is recorded.
@@ -984,6 +984,8 @@ class Pipeline:
         live = cache.get("ResourceQuota", ns, name) if isinstance(name, str) else None
         if live is None:
             return self._use_unknown(cluster_id, ns, f"the live namespace has no ResourceQuota {name}")
+        if is_scoped(live.get("spec") or {}):
+            return self._use_unknown(cluster_id, ns, f"ResourceQuota {name} measures only its scope")
         raw = (live.get("status") or {}).get("used") or {}
         used = {k: str(v) for k, v in raw.items() if nano_units(v) is not None}
         for long, short in REQUEST_KEYS.values():
diff --git a/cmapi/src/cmapi/core/tiers.py b/cmapi/src/cmapi/core/tiers.py
index ec763a4..519aef2 100644
--- a/cmapi/src/cmapi/core/tiers.py
+++ b/cmapi/src/cmapi/core/tiers.py
@@ -82,6 +82,25 @@ def qty(value: str | int | float) -> Decimal:
         raise ValueError(out_of_range) from None
 
 
+# A quota's `cpu` and `memory` are the same resources as `requests.cpu` and `requests.memory`
+# (https://kubernetes.io/docs/concepts/policy/resource-quotas/): the pod evaluator charges a pod's requests to both names,
+# and quota admission refuses a pod that exceeds either hard value (kubernetes v1.34.0, pkg/quota/v1/evaluator/core/pods.go,
+# podComputeUsageHelper; staging/src/k8s.io/apiserver/pkg/quota/v1/resources.go, LessThanOrEqual). So a quota with both
+# lets the namespace commit the smaller of the two, and that is what is counted, once.
+REQUEST_KEYS = {"cpu": ("requests.cpu", "cpu"), "memory": ("requests.memory", "memory")}
+
+
+def binding_hard(hard: Mapping[str, Any] | None) -> dict[str, str]:
+    """A quota's hard values with each short name (`cpu`, `memory`) folded into its long name, the smaller of the two: the
+    limit that admission enforces and the ledger counts (#393). The planner sizes a change from this, so a quota in Git that
+    bounds CPU by `cpu` alone, or by a `cpu` tighter than its `requests.cpu`, is not read as no bound (#710)."""
+    out = {k: str(v) for k, v in (hard or {}).items()}
+    for long, short in REQUEST_KEYS.values():
+        if short in out:
+            out[long] = min(out.get(long, out[short]), out[short], key=qty)
+    return out
+
+
 def _off_step(value: Decimal, step: Decimal) -> bool:
     """Whether value is not a whole number of steps. Decimal's % stops with DivisionImpossible when the integer quotient has
     more digits than the context's precision, 28 by default, and a requested value can have more. Both come from qty, so
@@ -718,21 +737,25 @@ class TierCatalog:
         and a key that a side does not hold is 0: a revert restores a folder as Git held it (Pipeline.restore_facts).
 
         used: what the namespace's pods request now, per sizable key (the live quota's status.used, Pipeline.quota_used);
-        None, or a key it does not hold, is a use that could not be read. A key whose new hard is below its use is
+        None, or a key it does not hold, is a use that could not be read. A lowered key whose new hard is below its use is
         below_used: Kubernetes keeps the pods that run and refuses new ones ("Neither contention nor changes to quota will
         affect already created resources", https://kubernetes.io/docs/concepts/policy/resource-quotas/). A key that the change
         lowers and whose use is unknown is unknown_lowered, and counts as below: an approval fact that cannot be read must
         not open the gate it guards (#256, fail closed). A key that the change does not lower cannot newly fall below."""
         pct, delta, below, unknown = {}, {}, [], []
+        current_hard, new_hard = binding_hard(current_hard), binding_hard(new_hard)
         for k in self.sizable:
-            old, new = qty(current_hard.get(k, "0")), qty(new_hard.get(k, "0"))
+            key = REQUEST_KEYS[k][0] if k in REQUEST_KEYS else k
+            old, new = qty(current_hard.get(key, "0")), qty(new_hard.get(key, "0"))
             delta[k] = new - old
             pct[k] = float((new - old) / old * 100) if old else (100.0 if new else 0.0)
-            if used is not None and k in used:
-                if new < qty(used[k]):
-                    below.append(k)
-            elif new < old:
+            if key not in new_hard or new >= old:
+                continue
+            usage = used.get(key, used.get(k)) if used is not None else None
+            if usage is None:
                 unknown.append(k)
+            elif new < qty(usage):
+                below.append(k)
         cur_c = self.file.tiers.get(current_tier, TierDef(order=0)).custom
         new_c = self.file.tiers.get(new_tier, TierDef(order=0)).custom
         if cur_c and new_c:
diff --git a/cmapi/src/cmapi/jobs/open_pr.py b/cmapi/src/cmapi/jobs/open_pr.py
index af114ae..42723c2 100644
--- a/cmapi/src/cmapi/jobs/open_pr.py
+++ b/cmapi/src/cmapi/jobs/open_pr.py
@@ -112,7 +112,7 @@ def open_revert(ctx: AppContext, s: Session, job: JobRow) -> None:
                                                      f"{row.request_id} was planned: plan the change again")
     ctx.pipeline.check_plugin_offered("namespaces", row.env)
     facts = {"plugin": "namespaces", "action": action, "environment": row.env, "namespace": row.namespace,
-             "clusterId": row.cluster_id, "team": ctx.cfg.metadata.team_of(labels) or row.team,
+             "clusterId": row.cluster_id, "team": ctx.cfg.metadata.team_of(labels),
              "clusterLabels": dict(policy.labels), "automated": True, "reason": "revert",
              "capacity": "fits", "capacityFresh": True, "warnings": []}
     cap, usage, beyond, hold = CapacityResult("fits", True, None, {"source": "revert"}), None, {}, None
diff --git a/cmapi/tests/core/test_quota_below_requested_256.py b/cmapi/tests/core/test_quota_below_requested_256.py
index dab5eed..7d691a8 100644
--- a/cmapi/tests/core/test_quota_below_requested_256.py
+++ b/cmapi/tests/core/test_quota_below_requested_256.py
@@ -52,3 +52,38 @@ def test_a_raise_whose_use_is_unknown_is_not_below(cat):
 def test_the_same_quota_whose_use_is_unknown_is_not_below(cat):
     small = cat.quota_for("prod", "small")
     assert cat.compare("prod", "small", small, "small", small, None).facts()["quotaBelowRequested"] is False
+
+
+@pytest.mark.parametrize("target", ["500m", "750m", None])
+def test_only_a_lowered_bound_can_be_below_requested(cat, target):
+    old = {"requests.cpu": "0.5"}
+    new = {"requests.cpu": target} if target is not None else {}
+    for used in ({"requests.cpu": "1"}, None):
+        change = cat.compare("dev", "small", old, "small", new, used)
+        assert change.facts()["quotaBelowRequested"] is False
+
+
+@pytest.mark.parametrize("thresholds,expected", [
+    ([], 1), ([{"when": "quotaBelowRequested", "add": 0}], 1),
+    ([{"when": "quotaBelowRequested", "group": "approver-platform", "add": 2}], 2),
+])
+def test_unknown_decrease_requires_platform_approval_with_site_rules(cat, thresholds, expected):
+    from cmapi.core.approvals import ApprovalRules
+
+    rules = ApprovalRules({"environments": {"dev": {"change": 0}}, "thresholds": thresholds,
+                           "autoApproval": {"enabled": True, "policies": [{"name": "updates",
+                                            "match": {"actions": ["update"]}}]}})
+    change = cat.compare("dev", "small", {"pods": "20"}, "small", {"pods": "10"}, None)
+    decision = rules.decide({**change.facts(), "action": "update", "environment": "dev",
+                             "plugin": "namespaces", "capacity": "fits", "capacityFresh": True})
+    assert decision.auto is None
+    assert [(s.group, s.count) for s in decision.slots] == [("approver-platform", expected)]
+
+
+@pytest.mark.parametrize("key,short,old,tighter,used", [
+    ("requests.cpu", "cpu", "2", "500m", "750m"),
+    ("requests.memory", "memory", "4Gi", "1Gi", "1536Mi"),
+])
+def test_tighter_alias_in_the_target_is_a_decrease(cat, key, short, old, tighter, used):
+    change = cat.compare("dev", "small", {key: old}, "small", {short: tighter, key: old}, {key: used})
+    assert change.below_used == [key]
diff --git a/cmapi/tests/core/test_team_key_258.py b/cmapi/tests/core/test_team_key_258.py
index c6e82c3..f5b42a0 100644
--- a/cmapi/tests/core/test_team_key_258.py
+++ b/cmapi/tests/core/test_team_key_258.py
@@ -71,3 +71,13 @@ def test_every_shipped_copy_names_a_declared_team_label(name):
     """A shipped file whose team label is not declared would give no namespace a team, and the allowance would apply to none."""
     keys = MetadataKeys(shipped()[name])
     assert keys.team_key in keys.rules["label"], (name, keys.team_key)
+
+
+def test_company_create_schema_identifies_the_placement_team(company):
+    labels = MetadataKeys(company).keys_view()["labels"]
+    assert labels["x-cmapi-team-key"] == "company.net/mnemonic"
+
+
+def test_additional_company_example_declares_its_effective_team_key():
+    keys = MetadataKeys.load(EX / "cluster-configs/policies/metadata-keys.company-479.yaml")
+    assert keys.team_key in keys.rules["label"]
diff --git a/cmapi/tests/service/test_review_771.py b/cmapi/tests/service/test_review_771.py
new file mode 100644
index 0000000..2c2af27
--- /dev/null
+++ b/cmapi/tests/service/test_review_771.py
@@ -0,0 +1,111 @@
+"""PR 771 decision boundaries that can be tested without a running cluster or database."""
+from types import SimpleNamespace
+from unittest.mock import Mock
+
+import pytest
+
+from cmapi.core.approvals import ApprovalRules
+from cmapi.core.clients.kube import WatchCache
+from cmapi.core.metadata import MetadataKeys
+from cmapi.core.models import ExpirationRow, NamespaceCreate
+from cmapi.core.pipeline import EXPIRY_REQUESTER, Pipeline, Plan
+from cmapi.core.ports import CapacityResult
+from conftest import EXAMPLES
+
+
+@pytest.mark.parametrize("spec", [{"scopes": ["BestEffort"]},
+                                  {"scopeSelector": {"matchExpressions": [{"scopeName": "Terminating",
+                                                                           "operator": "Exists"}]}}])
+def test_scoped_status_cannot_measure_an_unscoped_target(spec):
+    cache = WatchCache(Mock())
+    for kind, meta, fields in [
+        ("Namespace", {"name": "billing"}, {}),
+        ("ResourceQuota", {"name": "billing-quota", "namespace": "billing"},
+         {"spec": spec, "status": {"used": {"requests.memory": "1Gi"}}}),
+    ]:
+        cache._event(kind, {"type": "ADDED", "object": {"metadata": meta, **fields}})
+    pipeline = Pipeline.__new__(Pipeline)
+    pipeline.registry = Mock()
+    pipeline.registry.cache.return_value = cache
+    assert pipeline.quota_used("CRC", "billing", {"metadata": {"name": "billing-quota"}}) is None
+
+
+def test_team_expiry_delete_counts_prior_auto_approvals():
+    rules = ApprovalRules.load(EXAMPLES / "instances/nonprod/approval-rules.yaml")
+    rules.max_per_team = 1
+    facts = dict(action="delete", environment="dev", plugin="namespaces", team="billing", reason="expired",
+                 noticesSentAtLeast2=True, noOpenRequest=True, notProtected=True, noticesSent=2)
+    pipe = Pipeline.__new__(Pipeline)
+    pipe.cfg = SimpleNamespace(name="nonprod", allowed_environments={"dev"}, approvals=rules)
+    pipe.auto_paused = lambda session: False
+    plan = Plan("CRC", "ns", "dev", "delete", "namespaces", None, {}, {}, {}, rules.decide(facts),
+                CapacityResult("fits", True, None, {}), facts, Mock(), [], "head", reason="expired")
+    assert plan.requirement.auto == "auto:expired-namespace"
+    repo = Mock()
+    repo.auto_approvals_today.return_value = 1
+    row = pipe.submit(EXPIRY_REQUESTER, plan, repo, Mock(), idempotency_key=None, body_fingerprint="test",
+                      justification="expiry")
+    assert row.team == "billing"
+    assert row.requirement["autoFallback"] == "team-allowance"
+    assert row.requirement["auto"] is None
+
+
+@pytest.mark.parametrize("model,field", [(NamespaceCreate, "placement_id"), (ExpirationRow, "team")])
+def test_public_team_field_names_the_configuration(model, field):
+    assert "teamKey" in model.model_fields[field].description
+
+
+def test_revert_to_namespace_without_team_clears_the_requests_team(monkeypatch):
+    from importlib import import_module
+    open_pr = import_module("cmapi.jobs.open_pr")
+
+    path = "clusters/CRC/namespaces/ns/namespace.yaml"
+    previous = {path: "kind: Namespace\nmetadata: {name: ns}\n"}
+    current = {path: "kind: Namespace\nmetadata: {name: ns, labels: {company.net/mnemonic: abc}}\n"}
+    row = SimpleNamespace(status="sync_failed", plugin="namespaces", plan={"prev": previous}, action="update",
+                          cluster_id="CRC", namespace="ns", env="dev", team="abc", requester_sub="sub",
+                          requester_username="ola", request_id="original")
+    ctx, repo = Mock(), Mock()
+    monkeypatch.setattr(open_pr, "RequestRepo", lambda s: repo)
+    monkeypatch.setattr(open_pr, "JobRepo", lambda s: Mock())
+    repo.get.return_value = row
+    ctx.cfg.metadata = MetadataKeys.load(EXAMPLES / "cluster-configs/policies/metadata-keys.company.yaml")
+    ctx.git.read_folder.return_value = (current, "head")
+    ctx.pipeline.registry.writable.return_value.policy = SimpleNamespace(environment="dev", labels={})
+    ctx.pipeline.restore_facts.return_value = (CapacityResult("fits", True, None, {}), {}, None, {}, None)
+    ctx.pipeline.validator.validate.return_value = []
+    open_pr.open_revert(ctx, Mock(), SimpleNamespace(request_id="original", payload={}))
+    plan = ctx.pipeline.submit.call_args.args[1]
+    assert plan.facts["team"] is None
+
+
+def test_legacy_team_value_counts_after_configuring_another_label():
+    from sqlalchemy import create_engine, text
+    from sqlalchemy.orm import Session
+
+    from cmapi.core.db.repo import RequestRepo
+
+    keys = MetadataKeys.load(EXAMPLES / "cluster-configs/policies/metadata-keys.company.yaml")
+    # The pre-upgrade row's team came from cmapi.net/team. Exercise the repository query
+    # using the three columns it reads, including JSON ->> extraction, without a DB server.
+    with Session(create_engine("sqlite://")) as session:
+        session.execute(text("create table change_requests (team text, created_at timestamp, requirement json)"))
+        session.execute(text("insert into change_requests values (:team, CURRENT_TIMESTAMP, :req)"),
+                        [{"team": "abc", "req": '{"auto":"auto:create"}'},
+                         {"team": "abc", "req": '{"auto":"none-required"}'},
+                         {"team": "other", "req": '{"auto":"auto:create"}'}])
+        assert RequestRepo(session).auto_approvals_today(keys.team_of({"company.net/mnemonic": "abc"})) == 1
+
+
+def test_company_team_matches_placement_hold():
+    from cmapi.core.errors import Problem
+
+    keys = MetadataKeys.load(EXAMPLES / "cluster-configs/policies/metadata-keys.company.yaml")
+    pipe = Pipeline.__new__(Pipeline)
+    pipe.capacity = Mock()
+    pipe.capacity.placement.return_value = SimpleNamespace(cluster_id="CRC", env="dev", team="abc", cpu=2, memory=0)
+    body = {"placementId": "pl-test"}
+    team = keys.team_of({"cmapi.net/team": "old", "company.net/mnemonic": "abc"})
+    assert pipe._placement(body, "create", "CRC", "dev", team, {"requests.cpu": "500m"}) == "pl-test"
+    with pytest.raises(Problem, match="another target"):
+        pipe._placement(body, "create", "CRC", "dev", "old", {})
diff --git a/docs/02-technical-design-v2.md b/docs/02-technical-design-v2.md
index d9d6048..21bda1d 100644
--- a/docs/02-technical-design-v2.md
+++ b/docs/02-technical-design-v2.md
@@ -1362,7 +1362,7 @@ At startup an invalid catalog stops cmapi with every problem listed. On reload c
 | Plan a create or tier change | resolve(env, tier), quota\_for(env, tier, quota, approved), limits\_for(env, tier, limitRange, hard, approved) | The full spec.hard and the full LimitRange values; each custom value is checked against the bounds and step. A value that Git already holds (approved) is not checked against the bounds again |
 | Beyond the tier | beyond(env, tier, hard, limit range), rendered\_overrides(quota object, the LimitRange objects) | Each overridable value that differs from the tier, for the facts beyondTier and beyondTierKeys; and the approved overrides of a namespace, read from the annotation cmapi.net/beyond-tier |
 | Capacity and placement | the resolved requests.cpu and requests.memory | The size reserved; an increase reserves only the delta |
-| Approval rules | compare(env, old tier, old hard, new tier, new hard, used) | Facts tier, tierChange (up, down, same, to-custom, from-custom, custom), quotaIncreasePct and quotaBelowRequested. `used` is the live ResourceQuota's status.used from the watch cache (Pipeline.quota_used, #256); a key that the change lowers and whose use cannot be read counts as below (fail closed) |
+| Approval rules | compare(env, old tier, old hard, new tier, new hard, used) | Facts tier, tierChange (up, down, same, to-custom, from-custom, custom), quotaIncreasePct and quotaBelowRequested. `used` is the live ResourceQuota's status.used from the watch cache (Pipeline.quota_used, #256); a lowered sizable bound counts as below when its namespace-wide use exceeds the target or is unknown. This requires platform approval even without a configured threshold |
 | Render | render(namespace, cluster, instance, env, tier, request, quota, limits, approved) | The ResourceQuota and one LimitRange for each resource, called by core/render/manifests.py, which writes each to its own file. Each object names its own beyond-tier keys in cmapi.net/beyond-tier |
 | PATCH or PUT .../quota | normalise(env, hard) | The named tier when the values equal one exactly, otherwise custom |
 | Quota view | is\_outdated(env, tier, rendered hash) | State tier-outdated, a filter on GET /api/v1/quotas |
diff --git a/docs/14-authorization.md b/docs/14-authorization.md
index a0d9d7b..8dd53f4 100644
--- a/docs/14-authorization.md
+++ b/docs/14-authorization.md
@@ -200,7 +200,7 @@ The tests `test_environment_role_cannot_*` cover each route group (`test_review_
 
 ### Step 5: who can approve
 
-An approval has more checks than the permission (`approvals.py:337-364`). They are in this order:
+An approval has more checks than the permission (`approvals.py:343-370`). They are in this order:
 
 | Check | Refusal |
 |---|---|
@@ -283,7 +283,7 @@ When a person calls, cmapi records the request under the caller of the token. Th
 
 | Value | Where it comes from | Where it is kept |
 |---|---|---|
-| `sub` | The claim `sub` (`claims.py:70`) | The database. Self-approval compares it (`approvals.py:355-356`) |
+| `sub` | The claim `sub` (`claims.py:70`) | The database. Self-approval compares it (`approvals.py:361-362`) |
 | Username | The claim `preferred_username` (`claims.py:78`) | The database, and as a label of the namespace (`claims.py:3-5`) |
 | `email` | The claim `email` (`claims.py:74`) | The database |
 | `employee_id` | The claim `employee_id` (`claims.py:78`) | The database |
@@ -298,7 +298,7 @@ A person calls as themselves. If a person sends `onBehalfOf`, cmapi refuses with
 A shared human account, for example `cmapi.requester`, that submits for many people is not in the design. A person cannot use `onBehalfOf` (`checks.py:74-78`), so a shared account would be recorded as the requester. It would have three effects:
 
 - Attribution is lost. Each request would carry the `sub` and the username of the shared account, and not those of the person.
-- The self-approval check fails. The check compares `sub` values (`approvals.py:355-356`). The requester would carry the `sub` of the shared account. A person who submits through it and then approves with their own account has another `sub`, so the check would not refuse.
+- The self-approval check fails. The check compares `sub` values (`approvals.py:361-362`). The requester would carry the `sub` of the shared account. A person who submits through it and then approves with their own account has another `sub`, so the check would not refuse.
 - The employee ID record is lost. The token of the shared account has one `employee_id`, or none, and a person's write needs one when the instance requires it (`checks.py:79-81`).
 
 A tool that must act for people has its own path: see the next section.
@@ -321,7 +321,7 @@ A tool signs in with the client credentials grant. It is a service client, or an
 | The tool sends `onBehalfOf`: a username or an employee ID | cmapi looks the value up in the directory. The person must be enabled, or the answer is 422 `unknown-user`. The person is recorded as the requester and the tool as the caller. The request is recorded as automated | `checks.py:89-95` |
 | A person sends `onBehalfOf` | 422 `on-behalf-of-not-allowed` | `checks.py:74-78`; `problem_docs.py:104` |
 
-Self-approval uses the requester and the submitter. The ledger refuses the requester as approver: `requester_sub` is the `sub` of the named person (`checks.py:49-53`, `pipeline.py:866`, `approvals.py:355-356`). It also refuses the submitter, which is the `sub` of the tool, unless the approval rule has `selfApproval: true` (`cmapi/src/cmapi/core/db/repo.py:247-249`, `approvals.py:353-354`). The record keeps the submitter in `submittedBySub`, and the response leaves it out (`checks.py:59-64`, `views.py:25-27`).
+Self-approval uses the requester and the submitter. The ledger refuses the requester as approver: `requester_sub` is the `sub` of the named person (`checks.py:49-53`, `pipeline.py:866`, `approvals.py:361-362`). It also refuses the submitter, which is the `sub` of the tool, unless the approval rule has `selfApproval: true` (`cmapi/src/cmapi/core/db/repo.py:247-249`, `approvals.py:359-360`). The record keeps the submitter in `submittedBySub`, and the response leaves it out (`checks.py:59-64`, `views.py:25-27`).
 
 With `onBehalfOf`, cmapi trusts the tool to name the person. The directory proves that the person exists and is enabled. It does not prove that the person signed in.
 
@@ -370,7 +370,7 @@ The code `forbidden` has two more causes. Each is a refusal of the code, not of
 | A caller cancels a request that is not theirs and does not hold `namespaces:protect` in its environment | "Only the requester or an operator can cancel" | `cmapi/src/cmapi/core/lifecycle.py:125`, `cmapi/src/cmapi/routers/requests.py:211` |
 | A write sets or removes an operator-only label or annotation (`cmapi.net/protected`, `do-not-delete`) and the caller does not hold `namespaces:protect` in the environment | "Needs namespaces:protect in <environment>. Keys: <keys>." (the cluster's environment, #532) | `cmapi/src/cmapi/core/metadata.py:1434` |
 
-The ledger also refuses a relay client without `approvals:relay` with this code ("Relay client lacks approvals:relay", `cmapi/src/cmapi/core/approvals.py:347`), but no route can reach it: the approve route in `routers/requests.py` passes no relay to `ApprovalLedger.approve` (see "What is not built").
+The ledger also refuses a relay client without `approvals:relay` with this code ("Relay client lacks approvals:relay", `cmapi/src/cmapi/core/approvals.py:353`), but no route can reach it: the approve route in `routers/requests.py` passes no relay to `ApprovalLedger.approve` (see "What is not built").
 
 A sample 403, taken from a run of the service suite's app on 2026-11-13. A caller with the role `cmapi-viewer` sent `POST /api/v1/admin/auto-approval:pause`:
 
@@ -394,7 +394,7 @@ A sample 403, taken from a run of the service suite's app on 2026-11-13. A calle
 |---|---|
 | Routes for quotas, service accounts, grants, configuration, cluster onboarding, reload, events and audit export | Not built. Their permissions exist in `authz.py`, and no route uses them |
 | `adoption:write`: the scan of a cluster and the unmanaged-namespaces report (#252's admin operations) | Not built. The adoption of one namespace is self-service: its three routes need `namespaces:write` in the cluster's environment, and the approval rules gate it (#739, the owner's decision of 2026-11-26 on #26). The routes declare and enforce the same permission (`cmapi/src/cmapi/plugins/adoption/router.py`, `ADOPT_PERMISSION`) |
-| The approval relay for email, ServiceNow and chat (`approvals:relay`) | The check exists in `approvals.py:344-347`. No route accepts a relayed approval |
+| The approval relay for email, ServiceNow and chat (`approvals:relay`) | The check exists in `approvals.py:350-353`. No route accepts a relayed approval |
 | A scope by team or by namespace name | Not designed. A role with `namespaces:create` can ask for each name that is not reserved (`authz.py:8-10`) |
 
 ## Proof
diff --git a/docs/18-configuration.md b/docs/18-configuration.md
index 26f1060..ad1e814 100644
--- a/docs/18-configuration.md
+++ b/docs/18-configuration.md
@@ -437,7 +437,7 @@ The rules for the labels and the annotations that a requester sets on a namespac
 | `adoptionLabels` | mapping of key to `{recognise: [values]}` | `{}` | Labels that mark a namespace that another tool made. A requester cannot set them: the class of such a key is `reserved`. Today cmapi reads only the keys, for that class. The adoption (story #26) reads the values: a namespace that carries one is listed as `recognised` among the candidates, and the plan reports it as `adoption-label` |
 | `sensitiveKeys` | list of keys | `[]` | A change of the value of one of these keys adds the fact `sensitiveKeyChanged`, once per request: a value that Git holds changes or goes, or a change of an existing namespace adds a required or extra key (#481). The first value of a create, and the first set of an operator-only key, are not a change. The shipped files list `cmapi.net/protected` and `do-not-delete`: protecting a namespace needs no extra approval, and removing the protection adds one approver-platform approval (#366) |
 | `emailDomains` | list of domains | `[]` | The mail domains for a key with `format: email-in-domains`. A key of that format needs at least one domain |
-| `teamKey` | a label key | `cmapi.net/team` | The label that names a namespace's team (#258). Placement (`POST /api/v1/capacity:place`, whose `team` the create's label must match), the approval fact `team`, the daily allowance `maxPerTeamPerDay`, the team's rate-limit bucket, `change_requests.team` and the `team` of the namespace, quota and expiration lists read it. A key that the file names here must be a label that `requiredLabels` or `extraLabels.keys` declares, or the file is refused (`teamKey: <key> is not a label that requiredLabels or extraLabels.keys declares`): a key read on no namespace would leave the allowance applying to none, silently. Without the stanza it is `cmapi.net/team`, declared or not, as before the stanza. The company example names `company.net/mnemonic` |
+| `teamKey` | a label key | `cmapi.net/team` | The label that names a namespace's team (#258). Placement clients read a custom key from `labels.x-cmapi-team-key` in `GET /api/v1/metadata-keys`. Placement (`POST /api/v1/capacity:place`, whose `team` the create's label must match), the approval fact `team`, the daily allowance `maxPerTeamPerDay`, the team's rate-limit bucket, `change_requests.team` and the `team` of the namespace, quota and expiration lists read it. A key that the file names here must be a label that `requiredLabels` or `extraLabels.keys` declares, or the file is refused (`teamKey: <key> is not a label that requiredLabels or extraLabels.keys declares`): a key read on no namespace would leave the allowance applying to none, silently. Without the stanza it is `cmapi.net/team`, declared or not, as before the stanza. The company example names `company.net/mnemonic` |
 | `liveOnlyKeys` | list of key globs | `[kubernetes.io/metadata.name, "openshift.io/*", "argocd.argoproj.io/*", app.kubernetes.io/instance]` | Keys that the cluster or its controllers write on a live namespace and Git never holds. `GET .../namespaces/{ns}` compares each governed, extra and operator-only key of Git with the live namespace (`sync`, #481) and leaves these out, so they are never drift. `*` matches as in `fnmatch`. Without the stanza, the default applies; an empty list compares every such key. System and reserved keys are never compared |
 
 Where `emailDomains` is set: in each deployment's metadata configuration. On CRC it is `deploy/manifests/environments/crc/20-config.yaml`, key `emailDomains`; on kind it is the same key in `deploy/manifests/environments/kind/20-config.yaml`. The examples are `examples/cluster-configs/policies/metadata-keys.yaml` (`[ephico2real.com]`, a placeholder) and the company profile `metadata-keys.company.yaml` (`[company.net]`). To change it on CRC, edit that key, apply the ConfigMap, then `oc rollout restart deploy/cmapi-api deploy/cmapi-worker -n cmapi`. The domain is checked for format only: cmapi never looks a DL up.
@@ -803,7 +803,7 @@ A `when` line reads these facts. The names are fixed in the code. An unknown nam
 | `plugin`, `action`, `environment`, `namespace`, `clusterId`, `reason`, `team`, `tier` | The request | `core/pipeline.py` |
 | `tierChange` | `up`, `down`, `same`, `to-custom`, `from-custom` or `custom`. Set for a change of an existing namespace only | `TierCatalog.compare` |
 | `quotaIncreasePct` | The largest increase of a sizable key, in percent. Set for a change of an existing namespace only | `QuotaChange.quota_increase_pct` |
-| `quotaBelowRequested` | On a change of an existing namespace's quota (a plan, or a revert): a sizable key's new hard value is below what the pods request now, so Kubernetes would refuse new pods (#256). The use is the `status.used` of the live ResourceQuota that Git's quota is, from the cluster's watch cache. A key that the change lowers and whose use cannot be read counts as below (fail closed): the watch has not listed, is stale (no good read for 30 minutes) or is refused (401, 403), or the live namespace has no such quota. A namespace that the watch does not hold has no pods. A key that the change does not lower is not below for want of a read. The planner logs `quota_used_unknown` with the reason | `Pipeline.quota_used`, `TierCatalog.compare` |
+| `quotaBelowRequested` | On a change of an existing namespace's quota (a plan, or a revert): the change lowers a sizable key's hard value below what the pods request now, so Kubernetes would refuse new pods (#256). The use is the `status.used` of the live ResourceQuota that Git's quota is, from the cluster's watch cache. A key that the change lowers and whose use cannot be read counts as below (fail closed): the watch has not listed, is stale (no good read for 30 minutes) or is refused (401, 403), or the live namespace has no matching unscoped quota or usable value for that key. A namespace that the watch does not hold has no pods. Removing a bound or keeping or raising its value does not trigger this fact. A true fact requires a positive platform approval even if the site has omitted the threshold. The planner logs `quota_used_unknown` when it cannot use the quota object | `Pipeline.quota_used`, `TierCatalog.compare` |
 | `requestToPeakRatio` | On a change of an existing namespace's quota, with `usage` `ok`: the largest planned hard limit over the namespace's 14-day peak, of a resource the change raises (#310). Absent otherwise, so a rule that reads it adds nothing | `plan_usage`, `capacity/usage.py` |
 | `usage` | On a change of an existing namespace's quota: `ok`, `insufficient-data` (no usage source, or under 80% of the window's samples) or `unavailable` (Thanos did not answer, or the cluster's import check found the reader without its own Thanos grants, #724). The shipped rule adds approver-platform on `usage == "unavailable"`. If the active policy has no matching usage threshold that adds that group, the planner supplies one platform slot (#310) | `plan_usage`, `capacity/usage.py` |
 | `capacity`, `capacityFresh` | `fits`, `warn`, `exceeded` or `unknown`, and whether the data is fresh. `unknown`, not fresh, when the cluster has neither `simulatedCapacity` nor fresh counted node allocatable, no watch cache, ResourceQuotas not listed yet, ResourceQuota reads refused (401 or 403), or a ResourceQuota watch with no good read for 30 minutes (#393). What is committed comes from the cluster's quota ledger: per namespace the smallest unscoped managed quota, scoped quotas left out (#302). The check adds the capacity that open requests hold (`capacity_reservations`, #62): each request with an increase holds it from submit until it leaves the holding states, and a hold stops counting once the ledger shows its quota. Submit checks again under the cluster's lock and takes the hold in the same transaction, so a request that fit when planned but not beside a hold taken since is refused (`exceeded`) or decided on the new answer; the last `:approve` and a `:retry` from `failed` check again and answer 422 `capacity-exceeded` when the request no longer fits | `core/capacity_backend.py`, `core/capacity_ledger.py` |
diff --git a/docs/GLOSSARY.md b/docs/GLOSSARY.md
index a970f31..702c565 100644
--- a/docs/GLOSSARY.md
+++ b/docs/GLOSSARY.md
@@ -111,7 +111,7 @@ Status: read from `main` at `afd1206` on 2026-11-23. Each row was read from the
 | `base_sha` (`baseSha`) | The Git commit that the plan was made against. | [core/models.py](../cmapi/src/cmapi/core/models.py) |
 | `request_events` | The table of one state change or note of a request, in order. `GET /api/v1/requests/{request_id}/events` reads it. Migration 0007 makes its time the insertion time. | [16-data-model.md](16-data-model.md) |
 | Approval | One approval of one request by one person, in `approvals`. A person counts once (migration 0002). Requesters cannot approve their own request (409 `self-approval`). | [16-data-model.md](16-data-model.md), [core/docs.py](../cmapi/src/cmapi/core/docs.py) |
-| `quotaBelowRequested` | The approval fact of a quota change whose new hard value of a sizable key is below what the namespace's pods request now (the live ResourceQuota's `status.used`, #256). A lowered key whose use cannot be read counts as below (fail closed). | [18-configuration.md](18-configuration.md), [core/tiers.py](../cmapi/src/cmapi/core/tiers.py) |
+| `quotaBelowRequested` | The approval fact of a quota change that lowers the hard value of a sizable key below what the namespace's pods request now (the live ResourceQuota's `status.used`, #256). A lowered key whose use cannot be read counts as below (fail closed). | [18-configuration.md](18-configuration.md), [core/tiers.py](../cmapi/src/cmapi/core/tiers.py) |
 | Auto-approval | An `auto:<policy>` rule of `approval-rules.yaml` that approves a plan with no person. A Kyverno warning keeps it from applying. `approvals:pause` stops it. | [18-configuration.md](18-configuration.md), [core/lifecycle.py](../cmapi/src/cmapi/core/lifecycle.py) |
 | `:cancel`, `:approve`, `:reject`, `:retry`, `:revert` | The verbs on `/api/v1/requests/{request_id}`, each with its permission (`requests:cancel`, `requests:approve`, `requests:reject`, `requests:retry`; `:revert` also needs `requests:retry`). | [14-authorization.md](14-authorization.md), [core/lifecycle.py](../cmapi/src/cmapi/core/lifecycle.py) |
 | In sync, Pending, Drift, Unknown | The state of a namespace in the portal and in the API field `state`. `pending`: an open request holds the namespace, also after the merge and before the cluster has it. `drift`: no request is open and a governed, extra or operator-only key differs between Git and the cluster, or the cluster does not have the namespace. `in-sync`: they are the same. `unknown`: cmapi cannot compare. | [schema.generated.ts](../cmapi-portal-ui/src/api/schema.generated.ts), [NamespacesTab.tsx](../cmapi-portal-ui/src/portal/NamespacesTab.tsx) |
diff --git a/docs/citations.lock.json b/docs/citations.lock.json
index 87fa178..22cbfac 100644
--- a/docs/citations.lock.json
+++ b/docs/citations.lock.json
@@ -1,5 +1,5 @@
 {
- "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|337-364": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|343-370": [
   "    def approve(self, approver: Identity, *, permitted: bool | None = None, relay: Identity | None = None,",
   "                relay_permitted: bool | None = None, comment: str = \"\") -> bool:",
   "        \"\"\"approver is the eligible person; relay is the channel client (approvals:relay) if any.",
@@ -29,20 +29,20 @@
   "        return self.met",
   ""
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|344-347": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|350-353": [
   "        if relay is not None:",
   "            ok = relay_permitted if relay_permitted is not None else \"approvals:relay\" in builtin_permissions(relay)",
   "            if not ok:",
   "                raise Problem.forbidden(\"Relay client lacks approvals:relay\")"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|347-347": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|353-353": [
   "                raise Problem.forbidden(\"Relay client lacks approvals:relay\")"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|353-354": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|359-360": [
   "        if approver.sub in self.client_owner_subs or approver.sub == self.operation_starter_sub:",
   "            raise Problem.conflict(\"self-approval\", \"The operation starter or client owner cannot approve\")"
  ],
- "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|355-356": [
+ "docs/14-authorization.md|cmapi/src/cmapi/core/approvals.py|361-362": [
   "        if approver.sub == self.requester_sub and not self.requirement.self_approval:",
   "            raise Problem.conflict(\"self-approval\", \"Requesters cannot approve their own request here\")"
  ],
```
