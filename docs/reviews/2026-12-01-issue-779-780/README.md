# PR #785 review: #779 (who may reject) and #780 (a rejection is an approvals row)

Who did what:
- Implementer: Opus 5.5 at high. The design and its sources are in [design.md](design.md).
- Reviewer 1: Codex (gpt-6.2-astra, xhigh): [report](reviewer-1-codex.md).
- Reviewer 2: Fable: [report](reviewer-2-fable.md); the applied [final.diff](final.diff) replaces Codex's fix.
- Coordinator: Opus 5.5. It read the production hunks line by line, confirmed the applied tree is byte-identical to reviewer 2's tested `r2-final/`, and filed #789 and #790.

| Finding | Ruling |
|---|---|
| Codex Medium: a rejection must fill a currently open seat | Rejected as an eligibility rule. Under it, who may reject would depend on the order of the slots in approval-rules.yaml, and docs/01 says both decisions take the same checks. Its record half is accepted (Low): a rejection is recorded for a group that `remaining()` names when the rejecter is in one |
| Codex Low: the self-rejection example in OpenAPI | Amended: both reject examples come from one table (`REJECT_DETAILS`) |
| Inherited: client owners never reach the ledger | A pre-existing Medium security gap, filed as **#789**, which waits on the owner's decision on where client ownership comes from. docs/14 says so under "What is not built" |
| Reviewer 2 finding 4: `GET /requests?approver=me` hides a request the caller could approve | Pre-existing, Low: **#790** |

Migration 0014 revises 0013: PR #774 merged first (390655af), so 0014 was re-chained onto 0013 (commit dc9eaff2); 0014 itself is unchanged. The round trip passes on PostgreSQL 16: 0012, up to 0014, a downgrade refused while a rejection is stored, the operator's DELETE, down, and up again.

Tests, by reviewer 2 on PostgreSQL 16, one file at a time, all passed: core `test_approvals` 40, `test_reject_decision_779_780` 8, `test_decisions_story_18` 3, `test_models_match_migrations` 15, `test_review_h_tools_migrate` 24, `test_flow` 20, `test_review_a_concurrency` 13, `test_review_c_authz` 13, `test_review_i_crosscheck` 12, `test_expire_check_263` 23, `test_capacity_reservations_62` 15, `test_kpis` 5, `test_api_docs` 26, and more (see the report). Before the fix: 1 failed in the core file and 1 in the service file. Not run: the portal suite (CI) and the full suites.
