# #950: the drift read honours `cmapi.net/unmanaged-exception`

Written by Opus 5.5, 2026-12-04. Reviewer 1 (Fable) wrote `cmapi/tests/service/test_review_966_r1.py` and the "two limits"
text that decision 26 then changed.

## What was asked

Since #948 (#935), `GET .../namespaces/{ns}/drift` lists each Role and RoleBinding of the namespace that Git does not hold,
and each one made the state `drift`. Adoption leaves a namespace's RoleBindings unmanaged (docs/02, adoption: "Not adopted:
ServiceAccounts, RoleBindings, SCC grants (they stay unmanaged ...)"), and cmapi has no route that adopts a RoleBinding, so an
adopted namespace with hand-made bindings never read `in-sync` again (reviewer 2 of #948).

The owner, decision 25 (2026-12-04), on #950: "honour cmapi.net/unmanaged-exception in the drift read, as docs/02's provenance
rule ('An exception is acknowledged by an annotation on the object itself (cmapi.net/unmanaged-exception), never by an
allowlist inside cmapi') and plugins/rbac_read already do. An acknowledged binding is listed but does not make the state
drift. Record-at-adoption is rejected (an allowlist inside cmapi)."

Reviewer 1 of PR #966 then proved that the acknowledgement was of the name alone: widening an acknowledged Role to
`secrets:*` left the namespace `in-sync`. The owner, decision 26 (2026-12-04): "**by name, plus a change flag.** The annotation
value carries a digest of the object's grants (a Role's rules; a RoleBinding's roleRef and subjects), written by whoever
acknowledges; the drift read marks an acknowledged object whose grants no longer match "changed since acknowledged", and that
counts as drift until it is acknowledged again. cmapi stores nothing (docs/02: "never by an allowlist inside cmapi")."

## What it does

- Each row of a Role or RoleBinding that Git does not hold carries `digest`, what the object grants now, so the portal or a
  person can copy it. A row with `cmapi.net/unmanaged-exception` carries the value as `exception`, and `acknowledgement`:
  `acknowledged` when the value starts with the object's digest now, `changed-since-acknowledged` when it starts with another
  digest, `no-digest` when it starts with none. Every other row has all three null.
- `state` is `drift` when a drifted key, or a difference whose `acknowledgement` is not `acknowledged`, is left. So an
  acknowledged object is listed and is no drift by itself; a changed one, or one acknowledged without a digest, is drift.
- The value's form is `sha256:<64 lowercase hex>`, whitespace, then the free-text reason (or nothing). The digest part is
  the OCI digest form: image-spec `descriptor.md`, https://github.com/opencontainers/image-spec/blob/main/descriptor.md (read
  2026-12-04): "digest ::= algorithm ":" encoded", and "When the _algorithm identifier_ is `sha256`, the _encoded_ portion MUST
  match `/[a-f0-9]{64}/`." It is the form people already copy from image references, and the reason stays free text.
- The annotation is read one way for both reads: `core/access.py`, `exception_of` (the value, or None when it is absent or
  empty). The digest and its parsing are `grants_digest` and `acknowledged_digest` beside it; `Difference.acknowledgement`
  in `core/plan_read.py` compares them. The constant moved from `core/clients/access.py` to `core/access.py`, because
  `plan_read` is pure (tests/core runs it without the Kubernetes client) and `core/clients/access.py` imports the client.
- What the annotation does not do: it acknowledges only the object it is on. On an object that Git holds it changes nothing;
  it never hides a difference of another object, a drifted key, or a list the cluster refused (`Role/*`, `RoleBinding/*`).
  The three RoleBindings OpenShift makes in every namespace stay left out, as before.
- `Difference.view()` is unchanged: the reads that end a request (`read_plan` in `jobs/watch_sync.py` and `ops/`) never set
  `exception` or `digest`, and their recorded differences keep their shape.

## The digest

`core/access.py` `grants_digest(kind, obj, namespace)`; its docstring gives the exact canonical form. In short:

- Role: `{"kind":"Role","rules":[...]}`, each rule with its five PolicyRule fields (`apiGroups`, `nonResourceURLs`,
  `resourceNames`, `resources`, `verbs`; kubernetes/api release-1.31 `rbac/v1/types.go`), an absent one `[]`. Each list sorted
  with each string once; the rules sorted by their canonical JSON with each once. Kubernetes, RBAC,
  https://kubernetes.io/docs/reference/access-authn-authz/rbac/ (read 2026-12-04): "Permissions are purely additive (there are
  no "deny" rules)." A rule matches when any element of each list does (`VerbMatches`, `APIGroupMatches`, as
  `core/live_read.py` cites), so neither order nor repeats change what is granted.
- RoleBinding: `{"kind":"RoleBinding","roleRef":{...},"subjects":[...]}`. The apiGroups take the API server's defaults,
  kubernetes release-1.31 `pkg/apis/rbac/v1/defaults.go`: `SetDefaults_RoleBinding` sets an empty `RoleRef.APIGroup` to the
  RBAC group; `SetDefaults_Subject` sets `""` for a ServiceAccount and the RBAC group for a User or Group. A ServiceAccount
  subject with no namespace takes the binding's, as the authorizer does. Subjects are sorted, each once.
- The kind is given apart (`grants_digest("Role", ...)`): the items of a Kubernetes list carry no `kind`. It is part of the
  form, so a Role and a RoleBinding never share a digest.
- Canonical JSON: keys sorted, no whitespace, UTF-8. RFC 8785 (JSON Canonicalization Scheme),
  https://www.rfc-editor.org/rfc/rfc8785.txt (read 2026-12-04): "Whitespace between JSON tokens MUST NOT be emitted", and "JSON
  object properties MUST be sorted recursively". For these values (ASCII keys, strings and arrays only) Python's
  `json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=False)` gives RFC 8785's output; the arrays are sorted
  before, as a normalisation of their own, since RFC 8785 keeps array order. `test_the_digest_is_of_the_canonical_form` writes
  the form out, so anyone can compute the digest without cmapi.
- SHA-256 in full (71 characters with `sha256:`): an object's annotations may total 256 KiB (kubernetes/apimachinery
  release-1.31 `pkg/api/validation/objectmeta.go`, `TotalAnnotationSizeLimitB int = 256 * (1 << 10)`), so length costs nothing,
  and a cut digest would let someone who may write the object search for wider grants that share the cut part.

## Who may acknowledge, and what that means

Whoever may write the object may write its annotations. Kubernetes, RBAC, "User-facing roles" (same page, read 2026-12-04):
admin "If used in a RoleBinding, allows read/write access to most resources in a namespace, including the ability to create
roles and role bindings within the namespace." So a ServiceAccount granted admin can make a Role or RoleBinding, or take any
other one of the namespace that Git does not hold, and acknowledge it with its digest, turning the state from `drift` to
`in-sync` (reviewer 1's first limit, which stands). It cannot hide the object: the row stays in `differences` with the value
it wrote. Since decision 26 a change of what the object grants that leaves the annotation as it was turns the state to
`drift` (reviewer 1's second limit; `test_an_acknowledgement_is_of_what_the_object_grants` was inverted).

The digest is a change flag, not a lock (reviewer 1, second pass, `cmapi/tests/service/test_review_966_r1_pass2.py`):

- Whoever may write the object can widen it and write the new digest in the same write; the state then stays `in-sync` at
  every read (`test_whoever_widens_the_object_can_acknowledge_it_again_in_the_same_write`). cmapi stores nothing, as decision
  26 says, so only the cluster's audit log shows that an acknowledgement was renewed.
- A RoleBinding's digest is of its roleRef and subjects, as decision 26 words it, not of the rules of the role it names. A
  Role of the namespace that Git does not hold has its own row and digest, so widening it is drift
  (`test_a_role_that_an_acknowledged_binding_names_is_its_own_row`). A ClusterRole is in no row: widening the one an
  acknowledged RoleBinding names leaves the row and the state the same
  (`test_a_bindings_digest_does_not_cover_the_clusterrole_it_names`). A namespace admin cannot write a ClusterRole; a
  cluster admin can, and an aggregated ClusterRole (admin, edit, view) widens when a ClusterRole with its label is added
  (Kubernetes, RBAC, "Aggregated ClusterRoles"). The members of a Group subject are in no row either.
cmapi does not check the reason; it says who acknowledged the exception and why only as far as its writer put that in.

This is the design's choice, not a gap: docs/02 puts the acknowledgement "on the object itself ... never by an allowlist
inside cmapi", and the owner rejected the allowlist (record at adoption). Argo CD makes the same trade with its own per-object
annotation. Argo CD, "Compare Options", "Ignoring Resources That Are Extraneous",
https://github.com/argoproj/argo-cd/blob/master/docs/user-guide/compare-options.md (last changed in a864d7052fa0, read
2026-12-04): "You may wish to exclude resources from the app's overall sync status under certain circumstances ... This can be
done by adding this annotation on the resource you wish to exclude: `argocd.argoproj.io/compare-options: IgnoreExtraneous`",
and "This only affects the sync status." cmapi goes further than that page states: the acknowledged object stays listed with
the value, and a change of its grants shows. docs/02's provenance rule says so plainly.

**The live RBAC reads keep their reading.** `binding_row` still drops a binding's User-subject findings for any non-empty
value, and its rows gain no digest. Decision 26 is about the drift read; changing the live reads would bring back the findings
of every acknowledgement written before it, a change of a read that no decision covers, and the subjects stay listed in the
row. #967 asks the owner whether the same rule should hold there (recommended: yes). Reviewer 1's tests pin the live reads
as they were (`test_binding_row_reads_the_annotation_as_main_did`, `test_the_live_rolebindings_read_shows_the_exception_as_before`).

## Proof

`cmapi/tests/service/test_drift_exception_950.py` (decision 25 and 26) and `test_review_966_r1.py` (reviewer 1, two tests
inverted for decision 26), on the two stand-in clusters of `test_live_reads_15.py`, PostgreSQL 16 `cmapi_fp_935`.

| Run | Before | After (decision 26) |
|---|---|---|
| `test_drift_exception_950.py` | decision 25 on origin/main b6fab6b0: 8 of 8 failed. Decision 26 on d55dde2a (only the new helpers of `core/access.py` present): 11 failed, 2 passed (the canonical-form test, and the git-held binding) | 13 passed |
| `test_review_966_r1.py` | on d55dde2a with the same helpers: 4 failed (the inverted by-name test `test_an_acknowledgement_is_of_what_the_object_grants`, the whitespace test, two rows without `digest`), 27 passed | 31 passed |
| `test_drift_unheld_rbac_935.py`, `test_live_reads_15.py` (rows carry `digest`, `acknowledgement`) | - | 7, 34 passed |
| tests/core `test_read_plan_751.py`, `test_removed_objects_754.py`, `test_read_plan_review_1130.py` | - | 17, 6, 4 passed |
| `test_api_contract.py`, `test_api_samples.py`, `test_api_docs.py`, `test_doc_citations.py` | - | 7, 3, 26, 23 passed |

The samples' scenario adds one RoleBinding, `vendor-support`, acknowledged with its digest, before the drift sample. Only
`sync_namespace_drift` was taken from a run with `CMAPI_WRITE_SAMPLES=1` (its `readAt` kept); every other sample is kept as
main has it, as #935 did. Then the contract (`CMAPI_WRITE_CONTRACT=1`, `-k committed_contract`), docs/04's examples
(`scripts/api-examples-doc.py --write`, `--check` ok) and the portal's types (`npm run -s api:types`, `--check` ok) were
written again. Citations: `scripts/doc-citations.py --relocate` moved the docs/16 citations of `core/access.py`; no cited text
changed; `--check` 0 problems. Evidence: `evidence/` (`before.txt` decision 25, `before-decision-26.txt`, `after.txt`).

**Not run:** CRC and kind (no cluster touched); the portal's `tsc` and its browser checks (the portal reads no drift field;
the generated types only gain fields); the full service suite (CI is the gate). The live Claude Doc "Technical Design v2"
needs the same docs/02 edits; the coordinator makes them.
