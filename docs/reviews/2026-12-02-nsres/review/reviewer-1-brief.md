# Reviewer 1 (Codex) brief: cmapi PR #908 (Part of #25, #481): namespace quota, limitrange, metadata and expiration routes

Opus 5.5 built it. Write-path code: two reviewers; you are reviewer 1. Read `decision-record.md` (D1-D8 with sources), then
`pr.diff` (generated contract, samples, docs/04 and portal types left out) and each changed file in full in `head/`.

## Claims to confirm or refute (file:line in head/; quote primary sources with URL and date)
1. **One write path.** Every new write (quota PUT/PATCH, limitrange PUT/PATCH, metadata PATCH/PUT) goes through
   `Pipeline.plan_namespace` and `change_write`: the plugin switch, the approval rules' `match.plugin`, the permission in the
   cluster's environment, If-Match (428/412), Idempotency-Key (route in the fingerprint), `?dryRun=true`. Can any route write to
   Git without approval, skip the ETag check, or replay another route's idempotent answer?
2. **Behaviour preserved.** The rename `_expiry_write` → `change_write` and `Pipeline.plan_namespace`'s new parameters: does the
   existing namespace PATCH and the expiry routes behave exactly as on main?
3. **D2 quota semantics:** values equal to a named tier move the namespace to that tier (`TierCatalog.tier_for_sizes`,
   `normalise`); PATCH merges over Git; approved custom overrides stay. Any way to escape a tier's approval by sending sizes?
4. **D3/D4 merge semantics:** RFC 7396 (null removes), RFC 9110 §9.3.4 (PUT replaces); metadata PUT removes only governed and
   team keys (`replaced_by_put`): can a PUT remove a reserved or system key, or one another owner sets?
5. **D6** `CAPACITY_PLUGINS` gains `metadata`: correct for #710's fresh-capacity rule?
6. **Reads:** quota (Git vs live, tier hash, beyond-tier keys), limitrange, metadata (owners reserved/disallowed, live vs Git),
   expiration: any data the caller should not see? Authorization `objects:read` in the cluster's environment.
7. **Portal:** the Quotas and Expiration details now call these routes; the custom-size option shows only with `quotas:write`.
8. **Tests:** `test_namespace_subresources.py` (28) and the two core tests: does each fail when its guard is removed?

## Report
`codex-report.md` here: per finding the severity, file:line, scenario and the full code of the fix with a test that fails before
and passes after; `codex-fix.diff` against `head/`. Edit only `export/`.

**Tests:** run one only if `sysctl -n vm.loadavg` works and its first value is under 16 (database `cmapi_r1_908`). If `sysctl` is
refused, that refusal covers only running tests: run nothing, and do the whole review by reading the files, with each fix's test
written and marked "not run". The refusal is not a reason to stop the review.

## Rules
No secrets, no git, no pushes, no cluster access. Any other refused command is a denial: stop that line and report it. Fix High,
Medium and security findings in your diff; report Low findings only.
