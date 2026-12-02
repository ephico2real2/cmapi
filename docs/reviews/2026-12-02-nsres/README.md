# One namespace's sub-resources: quota, limitrange, metadata, expiration (stories #22 and #25)

The feature push of 2026-12-02, stream `nsres`. Built by Opus 5.5. This record holds the decisions where the design left a
choice open, each with the primary source it rests on and the date it was read.

## What was built

| Endpoint | Plugin | Permission | What it does |
|---|---|---|---|
| `GET .../namespaces/{ns}/quota` | quotas | `objects:read` | The ResourceQuota that a change acts on, in Git (`hard`) and on the cluster (`live.hard`, `live.used`, from the watch cache); every ResourceQuota of the folder (`resourceQuotas`); tier, tier hash, tier-outdated, beyond-tier keys; the namespace's ETag |
| `PUT .../namespaces/{ns}/quota` | quotas | `quotas:write` | Every sizable value; the tier follows the values (named tier when equal, else custom) |
| `PATCH .../namespaces/{ns}/quota` | quotas | `quotas:write` | JSON Merge Patch of sizable values over Git's, then as PUT |
| `GET .../namespaces/{ns}/limitrange` | quotas | `objects:read` | cmapi's LimitRanges in Git and on the cluster, the tier's own values, the overrides, the overridable keys, the ETag |
| `PUT .../namespaces/{ns}/limitrange` | quotas | `quotas:write` | The whole set of overrides of a custom namespace; a key left out takes the tier's value |
| `PATCH .../namespaces/{ns}/limitrange` | quotas | `quotas:write` | JSON Merge Patch of the overrides: null removes one |
| `GET .../namespaces/{ns}/metadata` | metadata | `objects:read` | Each label and annotation with its live value, its Git value and its owner; `unmanaged` for a live key that Git lacks |
| `PATCH .../namespaces/{ns}/metadata` | metadata | `namespaces:write` | JSON Merge Patch of labels and annotations: the namespace PATCH with metadata only |
| `PUT .../namespaces/{ns}/metadata` | metadata | `namespaces:write` | The whole governed and team set; a key left out is removed |
| `GET .../namespaces/{ns}/expiration` | expiration | `objects:read` | The date in Git and on the cluster, state, days left, grace end, lifetime, the notices sent, the environment's rules, the writes it takes, the ETag |

Each write is a namespace change request: `Pipeline.plan_namespace` plans it as the namespace PATCH, with the route's plugin
(the `plugins.yaml` switch, and `match.plugin` of the approval rules) and the route's permission in the cluster's environment.
`plugins/namespaces/router.py`, `change_write`, is the one path of every such write: `:extend`, `:set` and `:makePermanent` used
it before as `_expiry_write`, unchanged. If-Match, Idempotency-Key and `?dryRun=true` are the namespace PATCH's.

## Decisions

### D1. The limit routes are the quotas plugin's, not a `limitranges` plugin

docs/02's endpoint catalog has a row `limitranges | GET, PUT, PATCH /namespaces/{ns}/limitrange`, and the same document says,
under "Routers and plugins": "The limitranges plugin is gone: the LimitRange now comes from the tier catalog, and its read sits
under quotas", and under "Review findings": "The limitranges plugin is folded into tiers and quotas". docs/08 already removed
the name `limitranges` from the sample `plugins.yaml` for that reason. So the three routes are built (the catalog and the
brief name them) in the quotas plugin, with `quotas:write`: the limits are a part of the namespace's size, as its quota is.

### D2. PUT and PATCH of the quota: the tier follows the sizes, and approved overrides keep a namespace custom

docs/02, Tiers: "PATCH or PUT .../quota | normalise(env, hard) | The named tier when the values equal one exactly, otherwise
custom", and "PATCH or PUT .../quota takes the sizable keys only". `TierCatalog.tier_for_sizes` does this, and `normalise`
uses it. Two cases the design does not state:

- **PATCH merges over Git.** RFC 7396, section 1 (read 2026-12-02, <https://www.rfc-editor.org/rfc/rfc7396>): "Null values in
  the merge patch are given special meaning to indicate the removal of existing values in the target." A sizable key cannot be
  removed (a custom quota names each one), so a null is refused as not valid. The values merged over are Git's, not the
  catalog's (#710: "every plan takes the old values from the quota that Git holds").
- **A custom namespace with approved overrides stays custom.** docs/02: "A change to a named tier drops each override." A call
  that sizes the quota does not ask to drop approved container limits or storage, so when the namespace holds beyond-tier
  values (`rendered_overrides`), equal sizes keep it custom. A move to a named tier stays the namespace PATCH with `tier`.

### D3. PUT of the limits replaces the overrides; PATCH merges them, null removes one

RFC 9110, section 9.3.4 (read 2026-12-02, <https://www.rfc-editor.org/rfc/rfc9110#section-9.3.4>): "The PUT method requests
that the state of the target resource be created or replaced with the state defined by the representation enclosed in the
request message content." The limitrange resource's state that a request owns is its set of overrides, so PUT replaces that
set: a key left out takes the tier's value again, and `{}` removes every override. PATCH is a JSON Merge Patch of the same
set (RFC 7396): a value sets an override, null removes it. `_merge_limits` drops a null key from Git's overrides; before this
change no caller could send one, since `NamespacePatch.limitRange` is typed `str`.

### D4. PUT of the metadata replaces the keys that a request names

docs/02, "Labels and annotations": "PUT .../metadata | Replaces the whole governed and team set; keys left out are removed".
`MetadataKeys.replaced_by_put`: a governed or team key whose x-cmapi-edit is `required` or `optional`. Kept when left out:
system keys, keys that cmapi fills in or that are part of the name (`automatic`, `fixed`: no request removes them), operator-only
keys (only an operator's explicit null removes one, #374), reserved, adoption and disallowed keys. A required key left out is
refused with `missing_required_key`, as a PATCH that removes it is.

### D5. The metadata read's owner names every class of the design's table

docs/02 sketches `KeyState.owner` as `system | operator | governed | team | unmanaged`; its class table has a fifth class,
"Platform reserved", and #492 M2 added keys that no rule admits. The read names them `reserved` and `disallowed`. It gives each
key's live value and its Git value (`value`, `git`): "keys on the cluster but not in Git show as unmanaged", and a key in Git
that the cluster lacks shows with `value: null`.

### D6. The approval rules see the sub-resource's plugin

The reference rules already have `team-metadata` with `match.plugin: metadata` (examples/config/approval-rules.yaml, the CRC
and Helm configurations), which no request matched before: the namespace PATCH is plugin `namespaces`. A metadata write is
plugin `metadata`, a quota or limit write plugin `quotas`. `CAPACITY_PLUGINS` adds `metadata`, so auto-approval of a metadata
change still needs fresh capacity: a change of a tier-outdated namespace renders its tier again and can raise its quota (#710).

### D7. PATCH media types: a JSON Merge Patch read from any JSON media type; no 415 yet

RFC 7396 registers `application/merge-patch+json`; RFC 6902 registers `application/json-patch+json` for a list of operations
(read 2026-12-02, <https://www.rfc-editor.org/rfc/rfc6902>). RFC 5789, section 2.2 (read 2026-12-02,
<https://www.rfc-editor.org/rfc/rfc5789>): an unsupported patch document "Can be specified using a 415 (Unsupported Media Type)
response", which "SHOULD" carry Accept-Patch. The built namespace PATCH documents `application/json` and reads a merge patch
from it, and the documentation standard (tests/service/test_api_standard.py, S5) admits one `application/json` body. The new
PATCH routes follow it: FastAPI reads `application/merge-patch+json` and `application/json` alike as JSON, and a JSON Patch
array is 422 `validation-failed` because the body must be an object. Declaring `application/merge-patch+json` in the document
and answering 415 with Accept-Patch for every PATCH route is filed as a Low follow-up.

### D8. Kubernetes facts the reads rely on

- LimitRange (read 2026-12-02, <https://kubernetes.io/docs/concepts/policy/limit-range/>): "If two or more LimitRange objects
  exist in the namespace, it is not deterministic which default value will be applied", and "LimitRange validations occur only
  at Pod admission stage, not on running Pods". So the limit read shows cmapi's own objects, one per resource (#253), and the
  live values after the API server's defaults.
- ResourceQuota (read 2026-12-02, <https://kubernetes.io/docs/concepts/policy/resource-quotas/>): "Neither contention nor
  changes to quota will affect already created resources", and `requests.cpu`: "Across all pods in a non-terminal state, the
  sum of CPU requests cannot exceed this value." So the read gives `live.used` beside `hard`: a lower quota keeps running pods,
  and the plan's `quotaBelowRequested` adds an approval.

## Not built, and why

- `.../serviceaccounts/{sa}/metadata`: the service-account plugins are another stream's.
- The derived numbers of #251's quota view (the smallest `hard` of the unscoped quotas, `uninterpreted-key`): the read lists every
  ResourceQuota with its `hard` and whether it is scoped; the arithmetic is #251's.
- 415 and Accept-Patch (D7): filed Low.

## Review and ruling

Write-path code, so two reviewers, neither of them the author. Reviewer 1 was Codex gpt-6.2-astra, on an export of head
`73da66fd`: its report is `review/reviewer-1-codex.md` and its patch is `review/reviewer-1-codex-fix.diff`. It ran no test, because
its sandbox refused `sysctl`. Reviewer 2 was Fable. It checked reviewer 1's patch against the design and the code, ran the
tests, and wrote the final patch, `review/reviewer-2-fable-fix.diff`, against the same head. Its report went to the coordinator,
and `review/reviewer-2-brief.md` is its brief. The coordinator accepted reviewer 2's rulings in full. Opus 5.5, the author,
applied the patch unchanged, as commit "Review of #908: reviewer 2's patch (Fable), as the coordinator ruled". Every file the
patch touches equals reviewer 2's copy, except `portal.test.mjs`, which also keeps main's `withoutProposed` lines.

| Finding | Ruling | Outcome |
|---|---|---|
| H1, reads of an import with no clusters.yaml entry skip the environment check | Medium | Fixed in reviewer 2's patch |
| H2, an Idempotency-Key replay returns the request without the route's permission in its environment | Low, security | Fixed in reviewer 2's patch (`_replay` takes the permission; `change_write` sends it, so `:extend`, `:set` and `:makePermanent` are covered too, as the coordinator decided) |
| H3, the approval facts classify a removed legacy key by its prefix, not its edit class | Medium | Fixed in reviewer 2's patch |
| H4, an empty metadata change on a tier-outdated namespace can re-render the quota under `team-metadata` | Medium | Fixed in reviewer 2's patch, together with N1 |
| M1, sizes equal to the current named tier skip the several-quotas guard | Medium | Fixed in reviewer 2's patch |
| M2, a pods-only PATCH ignores the binding `cpu` alias of an adopted quota | Medium | Fixed in reviewer 2's patch |
| M3, a custom namespace with no quota loses its approved limits | Low | Fixed in reviewer 2's patch |
| M4, null for a whole limit group, and null metadata maps | Rejected | Reviewer 2 rejected it and the coordinator accepted the ruling; reviewer 2's report gives the reason |
| M5, an empty limits PUT on a named tier is not refused | Low | Fixed in reviewer 2's patch |
| M6, the portal's quota controls use grants outside the cluster's environment | Medium | Fixed in reviewer 2's patch |
| M7, the portal pairs a fresh ETag with the list's sizes and actions | Low | Not applied; filed in #921 |
| M8, the portal's named-tier move from custom at equal sizes counts as no change | Low | Fixed in reviewer 2's patch |
| N1, reviewer 2: a metadata write that renders the quota again can be auto-approved as a quota raise | High | Fixed in reviewer 2's patch (`_beside_metadata`: the plan carries a warning, so no auto-approval covers it) |
| N2, reviewer 2: the citations of docs/14, docs/18 and docs/21 moved | | Relocated in reviewer 2's patch; `scripts/doc-citations.py --relocate`, `--write` and `--check` give 0 problems |
| N3, added by the coordinator: the replay checks the permission on the other write routes too | Security, fixed in session | `_replay` takes the permission in `create_namespace` (`namespaces:create`), `update_namespace` and `delete_namespace` (`namespaces:write`) and `adopt` (`ADOPT_PERMISSION`). The tests are `test_replaying_a_namespace_patch_checks_todays_environment_grant` and `test_replaying_a_namespace_create_or_delete_checks_todays_environment_grant` (`test_namespace_subresources.py`), and `test_replaying_an_adoption_checks_todays_environment_grant` (`test_self_service_adoption_739.py`). Each fails before the change and passes after |

The Low findings that were not applied are in #921.
