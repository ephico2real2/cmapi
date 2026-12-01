# Reviewer 2 (Fable 5.2) on PR #771 and on reviewer 1's fix

PR #771 (`Closes #256`, `Closes #258`), head `cff8b36c`, base `0030e34`. Reviewer 1 is Codex gpt-6.2-astra
(`codex-report.md`, `codex-fix.diff`). I did not write the PR or reviewer 1's fix.

## Read this first

1. **`export/` is not the PR head.** Reviewer 1 worked in it, so it already holds `codex-fix.diff`
   (`patch -p1 -F0 < codex-fix.diff` in a copy answered "Reversed (or previously applied) patch detected" for every
   file). I took the head from Git (`git -C cmapi-design archive cff8b36c`, in `head/`); `head/` plus `codex-fix.diff`
   is byte-identical to `export/`. **`final.diff` is against the PR head `cff8b36c`, not against `export/` as it is
   now.** It applies to a fresh `git archive cff8b36c` with `patch -p1 -F0`, and it will not apply to `export/`.
2. **The PR head fails CI.** `gh pr checks 771`: `service` fail. The job log: `2 failed, 3431 passed`, both in
   `tests/service/test_review_479_expiry.py`, `TypeError: cannot unpack non-iterable Mock object` at
   `pipeline.py:976` (`stale, last = cache.kind_stale(kind)`). Reviewer 1 did not see it and its fix does not repair it:
   the same 2 fail on `head/` plus `codex-fix.diff` (measured, `r2-outputs/before-ci-479-on-codex-tree.txt`). It is my
   finding R2-1, fixed in `final.diff`.
3. **The portal suites did not run here.** No `node_modules` of `cmapi-portal-ui` exists on this machine to link
   (`cmapi-design/cmapi-portal-ui/node_modules` is absent, and no worktree has one), and the brief forbids an install. So
   `tsc --noEmit`, `vite build`, `direct.test.mjs` and the browser suites were **not run** on `final.diff`. I ran what
   needs no package: `contract.test.mjs`, `standin.test.mjs`, `check-discipline.mjs`, and `api-types.mjs --check` with the
   generator's own `node_modules` linked from `wt-256`. Because of this I cut reviewer 1's portal change down to one
   lookup that is tested in Node (T3 below). CI's `portal-ui` job is the gate for the rest.

## Rulings on reviewer 1's findings

| ID | Reviewer 1 | Ruling | Severity as I rate it |
|---|---|---|---|
| Q1 | Only a lowered bound can be below | **Accept** | Medium |
| Q2 | A tighter short name in the target is a decrease | **Accept** | Medium (reviewer 1: High) |
| Q3 | A scoped quota's `status.used` is not the namespace's use | **Accept** | Medium (reviewer 1: High) |
| Q4 | A true fact always adds approver-platform | **Amend**: default closed when the file is silent; a rule that reads the fact stands | High as found, the fix was too wide |
| T1 | Deletes skip the team's daily allowance at submit | **Accept**, kept in this PR (one line) | Medium (reviewer 1: High); predates the PR |
| T2 | A revert to a Namespace with no team keeps the request's team | **Reject** here; issue text written | Low; predates the PR |
| T3 | The portal places with no team on a custom `teamKey` | **Amend**: the API key and one portal lookup accepted; the rest of the portal change rejected | High; introduced by the PR |
| T4 | Two API descriptions still name `cmapi.net/team` as the key | **Accept** | Low |

### Q1: accept

The design's sentence is about a decrease: docs/01:480, "A decrease below what pods already request is refused unless
approver-platform approve, because new pods would be rejected at admission." The PR head set the fact for any key whose
new value was under the use, also one kept or raised (a quota already below its use, approved earlier, then flagged again
on each label change), and for a key that the target drops (read as 0). A dropped bound is no bound: nothing is refused at
admission. Reviewer 1's condition (the key is in the target and its value is smaller) is right. Delta and percent are
unchanged.

### Q2: accept

`_plan_namespace` passed `binding_hard(old)` and the raw target, so a target that adds a tighter `cpu` beside an unchanged
`requests.cpu` was not a decrease. Kubernetes, Resource Quotas (https://kubernetes.io/docs/concepts/policy/resource-quotas/,
fetched 2026-12-01): "`cpu` | Same as `requests.cpu`" and "`memory` | Same as `requests.memory`". The capacity ledger
already folds the two names (`binding_hard`, #393, #710); `compare` now does the same on both sides. Moving `REQUEST_KEYS`
and `binding_hard` into `tiers.py` is needed (`capacity_ledger` imports `tiers`, not the reverse) and
`capacity_ledger` still exports both names. One side effect, which I accept and name: `quotaIncreasePct` of a target that
holds a short name is now computed from the binding value on both sides, where the head mixed a folded old value with a
raw new one. A shipped tier writes no short name, so no shipped configuration changes. I rate it Medium because it needs a
catalog that writes `cpu` or `memory` beside the long name.

### Q3: accept

ResourceQuota API reference (https://kubernetes.io/docs/reference/kubernetes-api/policy-resources/resource-quota-v1/,
fetched 2026-12-01), `spec.scopes`: "A collection of filters that must match each object tracked by a quota. If not
specified, the quota matches all objects." So a scoped quota's `status.used` counts only the pods of its scope, and it
cannot say that an unscoped target stays above the namespace's use. Unknown is the right answer, and a lowered key then
counts as below. It reuses the ledger's `is_scoped`. Reach: a lone adopted quota that is scoped (`own_quota`, #253).

### Q4: amend. The site's rule stands; a silent file does not open the gate

The question from the brief: is overriding a site's approval-rules.yaml right for the unknown case only, for the known
case too, or for neither? **Neither as an override. For both cases the engine supplies an approver only when no true
threshold reads the fact; a rule that reads it is the site's answer, with its group and count, `add: 0` included.**

The texts this rests on:

- docs/01:480: "A decrease below what pods already request is refused unless approver-platform approve". The design wants
  an approver for this change.
- docs/01:539 lists it among the thresholds: "Thresholds add approvers from the plan's facts: quota increase over 100%,
  ..., a decrease below what pods request, a custom-tier value beyond the tier, ...". So the site's file is where it is
  answered.
- docs/18:789: "`thresholds[].add` ... `add: 0` is a rule that answers and adds no approver."
- docs/18:835-836, the owner's rule from #211 for the fact next to it in that list: "When no true threshold reads one of
  those facts, cmapi adds one approver of `defaults.group` ... An instance that removes the rule does not open the gate by
  accident." and "A rule that means no extra approver says `add: 0`."
- The owner on #211: approval rules are the gate.

Why not "neither" in the plain sense (no engine default): before this PR the fact was always false, so a site that dropped
the dead rule from its file decided nothing by dropping it. On the PR head such a file turns a decrease below the use, and
a decrease whose use cannot be read, into `auto:<policy>` or `none-required` (reviewer 1's test shows `auto:updates`). That
is the accident that docs/18:835 names.

Why not reviewer 1's override: its guard adds approver-platform unless a rule adds a positive approver-platform slot. So
it overrides `add: 0`, which docs/18:789 and :836 define as the site's "no extra approver", and it adds a second slot to a
site whose rule sends the fact to another group. Both are explicit answers of the site's own policy file.

Why the unknown case gets no stricter rule than the known one: the PR already fails closed where the unknown is, in the
fact. docs/18, fact `quotaBelowRequested`: "A key that the change lowers and whose use cannot be read counts as below (fail
closed)". The PR cites OWASP for it: "a failure will follow the same execution path as disallowing the operation". With the
amendment an unknown use follows exactly the path of a known use below the target. A site that answers the known case with
`add: 0` has accepted the worst case that the unknown could be, so there is nothing stricter to fall back on. The docs/01
sentence "the plan carries usage: unavailable and the change needs a platform approval instead of failing" is about the
14-day usage read from Thanos (the fact `usage`), which #310 enforces on its own and this PR does not touch.

The group of the default is `defaults.group`, as for `beyondTier`, because that is what the shipped rule
(`when: quotaBelowRequested`, `add: 1`, no group) gives. It is approver-platform unless the site changed its default.

The code, in `ApprovalRules._added` (`cmapi/src/cmapi/core/approvals.py:160`), replacing reviewer 1's block:

```python
        if facts.get("quotaBelowRequested") and not any("quotaBelowRequested" in names for _, _, names in out):
            # The fact was always false before #256, so a file without the rule never answered it. A file that answers it,
            # with any group or with `add: 0`, is the site's policy and stands, also for a use that could not be read.
            g = self.defaults["group"]
            out.append((Slot(g, 1, "Quota below what pods request"),
                        f"quota below what pods request, and no rule reads quotaBelowRequested: +1 {g}",
                        frozenset({"quotaBelowRequested"})))
```

Tests (`cmapi/tests/core/test_quota_below_requested_256.py`), each for a known use above the target and for an unknown use:
`test_a_file_without_the_rule_does_not_open_the_gate` (no threshold; another `defaults.group`; a rule that is false for
the request) and `test_a_rule_that_reads_the_fact_is_the_sites_answer` (the shipped rule, 2 platform, another group,
`add: 0` with `auto:updates`). Measured on the PR head: both cases of the silent-file test fail (the request is auto-approved); the rule tests pass there, since the head adds nothing to a rule. Reviewer 1's guard fails the `add: 0` and other-group cases by its code (not run).

If the coordinator rules the other way for the unknown case, it needs one more fact, because the engine cannot tell
unknown from known today: `QuotaChange.facts()` would add `"quotaUseUnknown": bool(self.unknown_lowered)` and `_added`
would apply reviewer 1's guard to that fact only. I do not recommend it, for the reason above.

docs/02 (the Approval rules row of the tier catalog table) and docs/18 (the fact's row) say the amended rule. docs/02 is
an export of a live Claude Doc: the live doc needs the same sentence, by the coordinator.

### T1: accept, kept in this PR

History: `plan.action != "delete"` is in the first service commit (fd36e661, 2026-11-05), and #62 (832a90b5) only renamed
it into `decide_again`. No commit, review record or doc gives a reason for it. The `expired-namespace` policy was already
there on that day (`_auto` in fd36e661 has the `expiry_policy` exception), so the exclusion never matched the design:

- docs/01:561: "A team gets at most maxPerTeamPerDay auto-approvals (20 by default)."
- docs/01:563, "Guards no policy can switch off": "A matching request still goes to humans when it is a delete (other than
  expired-namespace, which has its own guards), ..., or when the team's daily allowance is used." The exception for
  expired-namespace is from the guard on deletes, not from the allowance.
- docs/18:794: "cmapi counts at submit, for a request with a team."
- `jobs/expire_check.py`, step 4: "the approval rules decide it (the expired-namespace policy, or the environment's delete
  rule with approvers)". A delete that falls to approvers is a designed outcome.

And the count is already one-sided: an auto-approved expiry delete is an `auto:` row with a team, so
`auto_approvals_today` counts it against the team's later creates, while nothing limited the deletes themselves.

What the one line changes, checked case by case: an expiry delete of a team over its allowance goes to the environment's
delete rule; an expiry delete planned before a pause and submitted after it now sees the pause (read in the submit
transaction); every other delete matches no expiry policy and falls back on the guard `delete` before the allowance is
looked at, as at plan time, so its requirement is the same. `test_expire_check_263.py` (23 tests on main's behaviour)
passes unchanged with the fix.

Severity: Medium, not High. The four guards of the policy and the operator's prune confirmation still stand behind it.
It predates the PR; it stays here because the fix is one line in a function the PR's subject (#258, the allowance) runs
through.

I added a PostgreSQL test to reviewer 1's mock test: `test_the_expiry_delete_counts_against_the_teams_daily_allowance`
(`cmapi/tests/service/test_expire_check_263.py`), through the real `expire_check` job.

### T2: reject in this PR

`team_of(labels) or row.team` is main's `labels.get("cmapi.net/team") or row.team` (f109f618, #719/#720) with the key made
configurable: the PR keeps the behaviour. The review of #719/#720 measured this very case and kept it
(docs/reviews/2026-11-26-issue-719-720/review/reviewer-2-opus.md, row M5: "delete, team payments (row.team), the same as
base"). Reviewer 1's fix makes the case looser, not stricter: with no team, submit counts no allowance for the revert.
The approval policies do not match on team, so the only effects of the fallback are the recorded `team` and whose
allowance is counted. That is a question of meaning, Low, and not this PR's. `final.diff` keeps the PR's line and drops
reviewer 1's test for it. Issue text: `r2-outputs/issue-texts.md`, Issue A.

### T3: amend. The regression is real and the PR introduced it

On main the create's team with the company file was `None` (it read `cmapi.net/team`), which matched the portal's hold
with no team. The PR makes the create's team the mnemonic, and the portal still looks for a field `cmapi.net/team`, finds
none and places with no team. `Pipeline._placement` then refuses every portal create on a company instance: 422
`placement-mismatch` ("the placement's team is None, the create's 'abc'"). CI's `portal-ui` job passes on the head because
no browser test creates through the company answer.

Accepted from reviewer 1:

- **The API key.** `GET /api/v1/metadata-keys` and the create's label schema carry `x-cmapi-team-key` on the labels map
  when the team label is not `cmapi.net/team` (`metadata.py:1612`). It is additive: left out for the default, so the
  reference answer, `samples.json`, docs/04 and the committed contract do not change for it (the committed-contract test
  and `api-types.mjs --check` pass). The company fixture `metadata-keys.company.json` gains the key and
  `tests/core/test_metadata_form_336.py`, which holds the fixture to `keys_view()`, passes.
- `MetaForm.teamKey` in `metadataForm.ts`, `KEYWORDS.map.read`, the stand-in server's two readers.

Changed by me:

- **`NewNamespaceTab.tsx` is the head's file with one lookup changed**: `teamFieldOf(form)` in place of the constant
  `TEAM_KEY`. `teamFieldOf` is a new pure function in `metadataForm.ts`, so the lookup is tested in Node
  (`tests/contract.test.mjs`: the reference, company and company-479 answers, and an answer with no team field). For each
  answer whose team label is `cmapi.net/team`, which is every answer the browser suites serve, the tab computes what the
  head computes.
- **Rejected: the rest of reviewer 1's change to the tab** (a derived or optional team ranks with no team; Submit places
  with the dry run's team label). It goes beyond the defect: it changes Submit for every instance and what an optional
  empty team does. It also has a hole of its own: a ranking made with no team and a hold taken with the team can choose
  different clusters, the form then says "Placement now holds X", and Check ranks with no team again. And I could not
  type-check or run it. No shipped file has a derived or optional team label. Issue text: `r2-outputs/issue-texts.md`,
  Issue B (Low).
- **Documented**: docs/18 (the `teamKey` row, and a row in the table of schema keywords), docs/09 (the keyword check),
  GLOSSARY (`teamKey`). Reviewer 1 had one clause in docs/18.

### T4: accept

`NamespaceCreate.placement_id` and `ExpirationRow.team` named `cmapi.net/team` as the key. The model text, the contract
and the portal types are regenerated consistently (the committed-contract test passes; `api-types.mjs --check` passes).
I only wrapped the two source lines; the strings are the same.

## What reviewer 1 missed

### R2-1 (High, introduced by the PR): the pods' use is read on every change, and CI's service job fails

**Where.** PR head `cmapi/src/cmapi/core/pipeline.py:474-475` and `:933` call `quota_used` for every change of an existing
namespace; `:976` unpacks `cache.kind_stale(kind)`.

**Scenario.** A label change, a Make permanent, a raise: none can lower a bound, yet each reads the Namespace and
ResourceQuota watch state. Three effects: (1) CI: `tests/service/test_review_479_expiry.py`, whose cluster is a stand-in,
fails twice (`TypeError: cannot unpack non-iterable Mock object`), so the PR cannot merge; (2) on a cluster whose watch is
stale or refused, every label change logs `quota_used_unknown`, which says that a use could not be judged when no use was
needed; (3) work on the plan path of each change for nothing. After Q1 the use only ever matters for a lowered key, so
the read belongs behind that condition. Fixing the two tests' stand-in instead would have left (2) and (3).

**Fix** (in `final.diff`). `TierCatalog.lowered` names the sizable bounds that a change lowers; `compare` judges exactly
those keys, and the pipeline reads the use only when there is one.

`cmapi/src/cmapi/core/tiers.py`:

```python
def _long_name(key: str) -> str:
    """`requests.cpu` for `cpu` and `requests.memory` for `memory`: the name that binding_hard folds the short one into."""
    return REQUEST_KEYS[key][0] if key in REQUEST_KEYS else key
```

```python
    def lowered(self, current_hard: Mapping[str, str], new_hard: Mapping[str, str]) -> list[str]:
        """The sizable keys whose bound a change lowers: the new quota holds the key, with a smaller value than Git's. A
        short name (`cpu`, `memory`) is read with its long one, the smaller of the two (binding_hard). A change that
        removes a bound, keeps it or raises it lowers nothing. Only a lowered key can newly fall below what the pods
        request, so only a change with one reads their use (Pipeline.quota_used)."""
        old, new = binding_hard(current_hard), binding_hard(new_hard)
        return [k for k in self.sizable
                if (key := _long_name(k)) in new and qty(new[key]) < qty(old.get(key, "0"))]
```

and in `compare`, `lowered = self.lowered(current_hard, new_hard)` before the loop, `key = _long_name(k)`, and
`if k not in lowered: continue` in place of reviewer 1's `if key not in new_hard or new >= old: continue`.

`cmapi/src/cmapi/core/pipeline.py`, used by `_plan_namespace` and `restore_facts` in place of `self.quota_used(...)`:

```python
    def _use_if_lowered(self, cluster_id: str, ns: str, quota: Mapping[str, Any] | None, old_hard: Mapping[str, str],
                        hard: Mapping[str, str]) -> dict[str, str] | None:
        """quota_used for a change that lowers a sizable bound, None for any other: a change of a label, a raise or a quota
        kept as it is cannot fall below the use, so it reads no watch and logs no quota_used_unknown (TierCatalog.lowered)."""
        return self.quota_used(cluster_id, ns, quota) if self.cfg.tiers.lowered(old_hard, hard) else None
```

**Tests.** Before: `tests/service/test_review_479_expiry.py` 2 failed, 7 passed (CI on the head; here on `head/` plus
`codex-fix.diff`). After: 9 passed. New: `test_a_change_that_lowers_no_bound_does_not_read_the_pods_use` (a label change, a
raise) and `test_a_change_that_lowers_a_bound_reads_the_pods_use_once` (use 0, use above the target, unknown) in
`tests/service/test_review_771.py`; `test_lowered_names_the_sizable_bounds_that_a_change_lowers` (6 cases) in
`tests/core/test_quota_below_requested_256.py`.

### R2-2 (Low, docs): docs/16 still says `change_requests.team` is `cmapi.net/team`

`docs/16-data-model.md:104`: "The value of the label `cmapi.net/team` at plan time." The PR changed docs/02, docs/18 and
the glossary and left this row. Fixed in `final.diff` ("the label that metadata-keys.yaml names in `teamKey`,
`cmapi.net/team` by default (#258)"). No test: a sentence.

### R2-3 (process, no code): reviewer 1's export was edited in place

See "Read this first", 1. A reviewer that follows the brief's step 1 literally on this folder un-applies reviewer 1's fix
(BSD `patch` assumes `-R` without a terminal) and reviews the bare head as if it were the fixed tree. For the next review:
give each reviewer its own copy, or keep a read-only `head/` beside the working export.

### Not defects, said so the coordinator need not find them again

- docs/02:1953 says "Deletes are never auto-approved", which docs/01:563 and the `expired-namespace` policy contradict. It
  predates the PR and T1 does not change it. One sentence for a records PR.
- `usage == "unavailable"` (#310) overrides `add: 0`; `beyondTier` and now `quotaBelowRequested` honour it. See the note
  in `r2-outputs/issue-texts.md`.
- Reviewer 1's residual risk stands and is acceptable: within the watch's 30-minute window `status.used` can lag, and
  submit does not read it again. A wrong low reading can auto-approve a decrease where a policy matches; the result is
  pods refused at admission in that namespace, not a capacity or security breach.

## Tests

Trees: `head/` is `git archive cff8b36c`; `r2/` is `head/` plus `codex-fix.diff`; `verify/` is a fresh `head/` plus
`final.diff` (`patch -p1 -F0`, clean, and identical to my working tree `final/`); `before/` is `head/` with only the new
and changed test files of `final.diff`. One file at a time, load checked before each (`r2-outputs/run.sh` waits while the
1-minute load is 16 or more; the CRC VM held it above 16 for long stretches). PostgreSQL 16 on 127.0.0.1:55432, database
`cmapi_r771` (created). Never the full suite. Raw output: `r2-outputs/*.txt`.

Commands, from `<tree>/cmapi/`:

```sh
# service
CMAPI_TEST_DATABASE_URL=postgresql://cmapi:cmapi@127.0.0.1:55432/cmapi_r771 PYTHONPATH=src:tests/service \
  /Users/olasumbo/gitRepos/workbench/cmapi/wt-655-outputs/venv-merged/bin/python -m pytest <file> -q -W ignore -p no:cacheprovider
# core
PYTHONPATH=src:tests/core /Users/olasumbo/gitRepos/workbench/cmapi/venv-ref/bin/python -m pytest <file> -q -W ignore -p no:cacheprovider
```

**After: `verify/` (a fresh PR head plus `final.diff`), `r2-outputs/stage2-final-on-fresh-copy.txt`. All pass: 319 tests in 17 runs.**

| File | Result |
|---|---|
| `tests/core/test_quota_below_requested_256.py` | 27 passed |
| `tests/core/test_team_key_258.py` | 17 passed |
| `tests/core/test_approvals.py` | 36 passed |
| `tests/core/test_metadata_form_336.py` (the company fixture equals `keys_view()`) | 11 passed |
| `tests/core/test_metadata_schema_328.py` | 46 passed |
| `tests/service/test_review_771.py` | 12 passed |
| `tests/service/test_review_479_expiry.py` (CI's 2 failures) | 9 passed |
| `tests/service/test_team_key_258.py` (PostgreSQL; reviewer 1 could not run it) | 1 passed |
| `tests/service/test_quota_below_requested_256.py` | 5 passed |
| `tests/service/test_helm_metadata_values.py` | 83 passed |
| `tests/service/test_openapi_render_337.py` | 8 passed |
| `tests/service/test_api_docs.py::test_the_committed_contract_is_the_document_this_code_serves` | 1 passed |
| `tests/service/test_expire_check_263.py` (T1, with the new PostgreSQL test) | 24 passed |
| `tests/service/test_revert_inverse_policy.py` | 10 passed |
| `tests/service/test_metadata_company_358_api.py` | 12 passed |
| `tests/service/test_revert_sizing.py` | 9 passed |
| `tests/service/test_catalog_drift_710.py` | 8 passed |

**Before: `before/` (PR head production code, the new and changed tests), `r2-outputs/stage3-new-tests-on-pr-head-code.txt`.**

| File | Result on the PR head's code | Which fail |
|---|---|---|
| `tests/core/test_quota_below_requested_256.py` | 13 failed, 14 passed | Q1 (3), Q4 silent file (2), Q2 (2), R2-1 `lowered` (6) |
| `tests/core/test_team_key_258.py` | 1 failed, 16 passed | T3: no `x-cmapi-team-key` |
| `tests/service/test_review_771.py` | 7 failed, 5 passed | Q3 (2), T1 (1), T4 (2), R2-1 no read for a label change or a raise (2) |
| `tests/service/test_review_479_expiry.py` | 2 failed, 7 passed | R2-1, as CI |
| `tests/service/test_expire_check_263.py::test_the_expiry_delete_counts_against_the_teams_daily_allowance` | 1 failed | T1, through PostgreSQL |

The 5 that pass before in `test_review_771.py` are reviewer 1's two pins of what the PR gets right and the three cases of
`test_a_change_that_lowers_a_bound_reads_the_pods_use_once`, which hold the read that the head also makes.

**Reviewer 1's tree as given (`r2/`), `r2-outputs/stage1-codex-as-given.txt`:** core 14, 17 and 36 passed; service
`test_review_771.py` 8, `test_team_key_258.py` 1, `test_quota_below_requested_256.py` 5, `test_helm_metadata_values.py` 83,
`test_openapi_render_337.py` 8, the committed contract 1, `test_expire_check_263.py` 23, `test_revert_inverse_policy.py` 10,
all passed. `test_review_479_expiry.py`: 2 failed, 7 passed (`before-ci-479-on-codex-tree.txt`).

**Portal, Node only, in `verify/cmapi-portal-ui/`:** `node scripts/api-types.mjs --check` ok; `node tests/contract.test.mjs`
ok (3 lines, the new one included); `node tests/api/standin.test.mjs` 7 passed; `node scripts/check-discipline.mjs` ok.
Before, on the head's code: `contract.test.mjs` fails (the form does not know `x-cmapi-team-key`). **Not run:** `tsc`,
`vite build`, `direct.test.mjs`, `portal.test.mjs`, `behaviour.test.mjs`, `parity.test.mjs`, `mockup-pagination.test.mjs`.

**Docs checks, on `final/` with a scratch Git index:** `scripts/doc-citations.py --check` 0 problems after `--relocate`
moved 8 citations (`approvals.py` and `pipeline.py:866` shifted); `scripts/api-examples-doc.py --check` exit 0.

**Not tested:** the full service suite (CI is the gate; the head's CI failed only on the 2 tests above), Spectral, kind,
CRC, and a real quota controller's `status.used`.

## Files

- `final.diff`: one unified diff against the PR head `cff8b36c` (24 files). Apply: `patch -p1 -F0 < final.diff` in a
  checkout of the PR branch, or `git apply final.diff`.
- `r2-outputs/issue-texts.md`: the two issue texts (T2; the portal's derived or optional team label) and the #310 note.
- `r2-outputs/*.txt`: the test runs. `r2-outputs/run.sh`: the runner. `r2-outputs/mkdiff.sh`: how `final.diff` was made.
- Trees left in the folder: `head/`, `r2/`, `final/`, `verify/`, `before/`. `export/` is untouched.

Who wrote what in `final.diff`: reviewer 1 (Codex) wrote Q1, Q2, Q3, T1's line, T4, the API key and `MetaForm.teamKey` of
T3, and their tests; reviewer 2 (Fable 5.2) wrote the Q4 block and its tests, `TierCatalog.lowered`,
`Pipeline._use_if_lowered` and their tests, `teamFieldOf` and the Node test, the PostgreSQL test of T1, and the docs lines
for Q4, T1, T3 and docs/16.

## Addendum: the coordinator's amendment to R2-1 (a first bound is a lowering)

The coordinator found a gap in my `TierCatalog.lowered`: a key that Git's quota does not bound was read as 0, so a change
that gives it its first bound (an adopted quota without `requests.cpu`, moved to a tier) was not lowered and never read
the use. No bound is no limit. `lowered` now also names a key that the new quota holds and Git's does not:

```python
        old, new = binding_hard(current_hard), binding_hard(new_hard)
        return [k for k in self.sizable
                if (key := _long_name(k)) in new and (key not in old or qty(new[key]) < qty(old[key]))]
```

`compare`'s delta and percent are unchanged (an absent key still counts as 0 there). docs/18's fact row says it.

One consequence to know: a live ResourceQuota reports `status.used` only for the keys it bounds, so the use of a newly
bounded key is normally unknown, and such a change then counts as below (fail closed) and gets the approver. That covers
an existing namespace's first quota too (Git holds none: `quota_used` answers unknown). A known use is reached only when
the live quota already bounds the key and Git's does not.

Tests added: core `test_lowered_names_the_sizable_bounds_that_a_change_lowers` (the first-quota case corrected, two
adopted-quota cases added) and `test_a_first_bound_on_a_key_that_git_left_unbounded_is_judged_against_the_use` (use above,
use within, use not reported, unknown); service `test_an_unbounded_quota_moved_to_a_tier_reads_the_pods_use` (4 cases,
through `plan_namespace` with stand-ins).

After, on `verify-b/` (a fresh PR head plus the rewritten `final.diff`; `r2-outputs/stage4-amended-on-fresh-copy.txt`):
core `test_quota_below_requested_256.py` 33 passed; service `test_review_771.py` 16, `test_review_479_expiry.py` 9,
`test_catalog_drift_710.py` 8, `test_revert_sizing.py` 9, `test_quota_below_requested_256.py` 5, all passed.
Before, on `prev-b/` (the same tree with the earlier condition in `lowered`; `stage5-new-tests-on-previous-lowered.txt`):
core 6 failed, 27 passed; `test_review_771.py` 4 failed, 12 passed.

The other 11 files of the first run were not run again: the amendment changes one condition in `tiers.py`, tests and a
docs sentence. The counts above replace those of the same files in the tables. `verify/` and `verify2/` are the earlier
trees; a built-in safety check refused my `rm -rf` of scratch trees in a compound command, so they stay for you to delete.
