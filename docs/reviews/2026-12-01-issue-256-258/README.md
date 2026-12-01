# PR #771 review: #256 (quotaBelowRequested reads live use) and #258 (teamKey)

Who did what:
- Implementer: Opus 5.5 at high.
- Reviewer 1: Codex (gpt-6.2-astra, xhigh). Its [report](reviewer-1-codex.md) has 8 findings.
- Reviewer 2: Fable. [report](reviewer-2-fable.md), with an addendum. The applied [final.diff](final.diff) was made against the pristine head `cff8b36c`.
- Coordinator: Opus 5.5. It read the production hunks line by line, added one finding (below), and confirmed the applied tree is byte-identical to reviewer 2's tested `verify-b/`.

| Finding | Ruling |
|---|---|
| Q1 to Q3 (only a lowered bound can be below the use; short-name aliases; a scoped quota cannot measure the use) | Accepted |
| Q4: an unknown or below decrease must need a person | Amended. One approver of `defaults.group` is added only when no rule reads `quotaBelowRequested`. A site rule, `add: 0` included, stands (#211, and docs/18's "a rule that answers and adds no approver") |
| T1: deletes skip the team's daily allowance at submit | Accepted. It predates the PR; no record gives a reason for it |
| T2 | Rejected: main's behaviour, kept on purpose in #719/#720. Filed #777 (Low) |
| T3: the company portal cannot place | Amended: an additive `x-cmapi-team-key`, and `teamFieldOf`. Codex's Submit rework was rejected; filed #778 (Low) |
| T4 | Accepted |
| R2-1: the PR read pod use on every change, which failed CI (`test_review_479_expiry.py`) | Fixed: the use is read only when a sizable bound is lowered |
| Coordinator: a bound added where Git held none was not "lowered" | Fixed by reviewer 2: an unbounded key counts as lowered. Its use is normally unknown, so it fails closed: a first quota on a running namespace gets an approver |

Tests, one file at a time on the Mac:
- After: core `test_quota_below_requested_256` 33 passed (the coordinator re-ran it), `test_review_771` 16, `test_review_479_expiry` 9, `test_catalog_drift_710` 8, `test_revert_sizing` 9, service `test_quota_below_requested_256` 5. The first round also passed `test_expire_check_263` (24), the metadata and approvals files and the Node-only portal checks.
- Before: core quota 13 failed, `test_review_771` 7 failed, `test_review_479_expiry` 2 failed.
- Not run: the portal browser suites (no node_modules locally), CRC and kind. CI is the gate.

**After the merge attempt: a retraction.** CI failed `test_first_quota_usage.py::test_the_first_quota_reads_no_live_usage`. That test is the #710 review's decision: a namespace's first quota reads no usage and adds no approver (docs/01, "Thanos on onboarding": "Never queried while creating a namespace or setting its first quota"). The coordinator's amendment, "a key Git did not bound counts as lowered", reopened that decided design, and the coordinator retracts it for the first quota. Reviewer 2's [amend2.diff](amend2.diff) narrows it: when Git bounds no sizable key at all, nothing is lowered. A Git quota that bounds some sizable keys still has its newly bounded key judged against the use. Results: `test_first_quota_usage.py` 2 passed (the coordinator re-ran it; it was 1 failed before), core quota 34, `test_review_771` 16, `test_review_479_expiry` 9.
