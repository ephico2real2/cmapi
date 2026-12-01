# Reviewer 2 (Fable) on cmapi PR #785 at f19279d8, and on reviewer 1's fix

**Request changes, with the fix in `final.diff`.** It is one unified diff against `head/` (11 files) and replaces
`codex-fix.diff`; do not apply both.

| Reviewer 1's item | Ruling | What `final.diff` does |
|---|---|---|
| Medium: a rejection must fill a seat open in the current assignment | **Rejected as an eligibility rule; its record half amended (Low)** | Who may reject stays who may approve (the PR head's rule). The group recorded for a rejection is now one that `remaining()` names when the rejecter is in one |
| Low: the reject operation's self-rejection example | **Amended** | Reviewer 1 fixed one of the two wrong examples. Both 409 examples of `:reject` that differ from `:approve` are fixed, from one table, with one test against the ledger |
| Inherited limitation: client-owner subjects never reach the ledger | **Accepted as a pre-existing Medium security gap: file it, do not fix it in this PR** | docs/14 says what is built and lists the gap under "What is not built". Reviewer 1's edit of docs/01 is dropped. Issue text below |

Everything below was run on this Mac against PostgreSQL 16 on `127.0.0.1:55432`, database `cmapi_t779`. No cluster.

## 1. Reviewer 1's Medium: rejected as written

### What the code does

Two slots, `approver-prod` then `approver-platform`, one seat each. amy is in both groups and approves first. The matching
gives her the prod seat because `approver-prod` is the rule's first slot (`approvals.py:301-315`, `_assign` tries seats in
order). `remaining()` then says `approver-platform`.

| Who acts next | `:approve`, head and reviewer 1 | `:reject`, head | `:reject`, reviewer 1 |
|---|---|---|---|
| bob, prod only | accepted (amy moves to platform) | accepted, recorded `approver-prod` | **403 `not-eligible`** |
| cat, platform only | accepted | accepted, recorded `approver-platform` | accepted |
| cal, prod and platform | accepted | accepted, recorded **`approver-prod`** | accepted, recorded `approver-platform` |

Measured: `tests/core/test_approvals.py::test_who_may_reject_is_who_may_approve_and_the_group_is_one_still_open` (new,
below) on head, on head plus `codex-fix.diff`, and on `final.diff`.

### Why reviewer 1's rule is not the design's rule

- docs/01, "Approval of record" (PR head): ":approve and :reject (a comment is required) take the approver's own token, and
  both take the same checks (#779)." The design record, decision 1: "**A slot still open**, the check of `:approve` itself
  (`ApprovalLedger._eligible`, shared by `approve` and `reject`)", and "A person whose approval can no longer count (their
  group's seats are filled) has no answer left to give." bob's approval can count: he can complete the request. Under
  reviewer 1's rule he can complete it and cannot stop it.
- The "current assignment" is not a fact about the request. It is one of several equal answers of the matching, picked by
  the order of the slots in `approval-rules.yaml`. With the two slots in the other order amy would hold the platform seat,
  and reviewer 1's rule would refuse cat and accept bob. Who may veto a request should not depend on the order of two lines
  of a rule file. The ledger's own docstring gives the reason approvals do not use first come, first served: "an approver in
  two approving groups would otherwise block a later approver who fits only one" (`approvals.py:288-290`). The same reason
  holds for a rejection.
- GitLab gives the two actions one prerequisite. "Approve or reject a deployment", Prerequisites: "You have permission to
  deploy to the protected environment." (<https://docs.gitlab.com/ci/environments/deployment_approvals/>, fetched
  2026-12-01.) GitHub: "You can approve or reject jobs awaiting review."
  (<https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/review-deployments>, fetched
  2026-12-01.) Neither has a narrower list for rejecting.
- It is not the simplest code. Head has one path for both verbs. Reviewer 1 adds a branch on the verb inside `_eligible`
  and a second way to pick a seat.
- The case the brief asked about is already refused on head: a prod-only approver holds the prod seat, another prod-only
  approver rejects, 403 `not-eligible` (`test_a_rejection_is_decided_for_the_group_still_needed`, in the PR). A group whose
  seat is held by a person who can sit nowhere else is satisfied. A group whose seat is held by a person who can move is not.

### What is right in reviewer 1's finding (Low, amended)

`cmapi/src/cmapi/core/approvals.py:354-362` (head). The record of a rejection, not who may make it. An approval stores the
new assignment for every row (`RequestRepo.record_approval`, `repo.py:264-265`). A rejection stores only its own row and
moves no approval. So on head cal's rejection is recorded for `approver-prod` while amy's stored approval also says
`approver-prod`, and `approver-platform`, the group the request still needed and that cal is in, appears nowhere. #780's aim
is "the approving group it was decided for".

The fix, complete (`ApprovalLedger.reject`; `_eligible` is the PR head's, unchanged):

```python
    def reject(self, rejecter: Identity, *, permitted: bool | None = None) -> str:
        """Checks a rejection as an approval is checked, and returns the approving group it is decided for (#779, #780).

        permitted: whether the instance's role policy grants requests:reject in this request's environment; None falls back
        to the built-in roles. The rejection fills no slot and is not added to the entries: one eligible rejection ends the
        request. Who may reject is who may approve. The group is one that remaining() names when the person is in one,
        because a rejection moves no approval; otherwise it is the group their approval would have counted for."""
        entry = {"sub": rejecter.sub, "username": rejecter.username, "groups": frozenset(rejecter.groups)}
        seat = self._eligible(rejecter, "reject", permitted, entry)
        still_open = [r["group"] for r in self.remaining() if self.requirement.token_group(r["group"]) in rejecter.groups]
        return still_open[0] if still_open else self._seats()[seat]
```

The test, complete (`cmapi/tests/core/test_approvals.py`; it replaces reviewer 1's
`test_rejection_uses_an_open_seat_without_moving_an_approval`, which asserts the rejected rule):

```python
def test_who_may_reject_is_who_may_approve_and_the_group_is_one_still_open(rules):
    """amy is in both groups and holds the prod seat only because approver-prod is the rule's first slot. Her approval can
    move, so a prod approver can still complete the request, and can then reject it too: the answer does not hang on the
    order of the slots. A rejection moves no approval, so a person of both groups is recorded for the group remaining() names."""
    req = rules.decide(facts(action="update", quotaIncreasePct=150))      # 1 approver-prod + 1 approver-platform
    prod, platform = req.token_group("approver-prod"), req.token_group("approver-platform")
    people = [person("bob", groups={prod}, **APPROVER), person("cat", groups={platform}, **APPROVER),
              person("cal", groups={prod, platform}, **APPROVER), person("dan", groups={"/cmapi/app-cmapi-rbac-approver-qa"}, **APPROVER)]

    def ledger():
        led = ApprovalLedger(req, requester_sub="sub-ola")
        assert not led.approve(person("amy", groups={prod, platform}, **APPROVER))
        assert led.remaining() == [{"group": "approver-platform", "needed": 1}]
        return led

    def refusal(act, who):
        try:
            act(who)
        except Problem as e:
            return e.code
        return None

    assert [(p.username, refusal(ledger().approve, p)) for p in people] == \
        [(p.username, refusal(ledger().reject, p)) for p in people] == \
        [("bob", None), ("cat", None), ("cal", None), ("dan", "not-eligible")]
    led = ledger()
    assert [led.reject(p) for p in people[:3]] == ["approver-prod", "approver-platform", "approver-platform"]
    assert led.counted_for() == {"sub-amy": "approver-prod"} and len(led.entries) == 1      # no approval moved
```

| Tree | Result |
|---|---|
| head + this test | 1 failed, 39 passed: `At index 2 diff: 'approver-prod' != 'approver-platform'` (cal's group) |
| head + `codex-fix.diff` + this test | 1 failed, 39 passed: `At index 0 diff: ('bob', None) != ('bob', 'not-eligible')` (approve and reject disagree) |
| `final.diff` | 40 passed |

bob's rejection is still recorded for `approver-prod`, the only group he is in, beside amy's `approver-prod` approval. That
is the truth of it: he decided for prod, and her approval was not moved. docs/14 and docs/16 now say both halves.

## 2. Reviewer 1's Low: amended

`cmapi/src/cmapi/core/docs.py:219-223` (head), `cmapi/contract/openapi.json` (the reject operation's 409). Reviewer 1 is right that
the reject operation showed `:approve`'s `self-approval` detail. It missed the same defect one example up: the reject
operation's `already-approved` example read "This person already approved the request", and the ledger raises "This person
already approved the request, and a person decides a request once" (`approvals.py`, `_eligible`). Its fix is also a string
literal inside `problem_example` for one code.

The fix, complete (`core/docs.py`; a table beside `PERMISSION_DETAILS`, and two lines in `problem_example`):

```python
# :reject shares two codes with :approve and words them for a rejection (ApprovalLedger._eligible). Its examples carry
# those words, so that a caller who looks the refusal up reads the action they tried and the way out (PR #785 review).
REJECT_DETAILS: dict[str, str] = {
    "already-approved": "This person already approved the request, and a person decides a request once",
    "self-approval": "Requesters cannot reject their own request here; :cancel withdraws it",
}


def problem_example(code: str, permission: str | None = None) -> dict[str, Any]:
    status, detail = PROBLEMS[code]
    if permission is not None and code in PERMISSION_DETAILS:
        detail = PERMISSION_DETAILS[code].format(permission=permission)
    if permission == "requests:reject" and code in REJECT_DETAILS:
        detail = REJECT_DETAILS[code]
    return Problem(status, code, detail, extra=dict(PROBLEM_EXTRAS.get(code, {}))).body()
```

`cmapi/contract/openapi.json`: the two `detail` values of the reject operation's 409 examples. The test
(`tests/service/test_reject_decision_779_780.py`; it replaces reviewer 1's `test_documented_self_rejection_matches_the_ledger`):

```python
def test_the_documented_refusals_of_a_rejection_are_the_ledgers_words():
    """The reject operation's 409 examples took :approve's details: a requester who looked up their refusal read "cannot
    approve", with no word of :cancel. Each example is now the detail that ApprovalLedger.reject raises."""
    who = Identity(sub="sub-ola", username="ola", kind="user", client_id="portal")
    amy = Identity(sub="sub-amy", username="amy", kind="user", client_id="portal", groups=frozenset({"/g/platform"}))
    rule = Requirement("review", (Slot("platform", 2, "review"),), False, 24, (), group_path="/g/{name}")
    ledger = ApprovalLedger(rule, requester_sub=who.sub)
    assert not ledger.approve(amy, permitted=True)
    spec = json.loads((Path(__file__).resolve().parents[2] / "contract/openapi.json").read_text())
    examples = spec["paths"]["/api/v1/requests/{request_id}:reject"]["post"]["responses"]["409"]["content"][
        "application/problem+json"]["examples"]
    for code, person in [("self-approval", who), ("already-approved", amy)]:
        with pytest.raises(Problem) as refused:
            ledger.reject(person, permitted=True)
        assert refused.value.code == code
        assert problem_example(code, "requests:reject")["detail"] == refused.value.detail, code
        assert examples[code]["value"]["detail"] == refused.value.detail, code
    # :approve keeps its own words.
    assert problem_example("self-approval", "requests:approve")["detail"] == "Requesters cannot approve their own request here"
```

| Tree | Result |
|---|---|
| head + this test | 1 failed, 7 passed: `self-approval`, "cannot approve" where the ledger says "cannot reject ... :cancel withdraws it" |
| head + `codex-fix.diff` + this test (the one test) | 1 failed: `already-approved`, the example lacks ", and a person decides a request once" |
| `final.diff` | 8 passed, and `test_api_docs.py` (the served document equals the checked-in contract): see the table below |

## 3. The inherited limitation: a pre-existing Medium security gap, to file

**What is true.** `ApprovalLedger` refuses `client_owner_subs` (`approvals.py:295`, and the check two lines into the
identity checks of `_eligible`). `RequestRepo.ledger` is the only constructor outside the tests and passes none
(`cmapi/src/cmapi/core/db/repo.py:249-251`). cmapi has no record of who owns a client: no table, no config key and no claim
(searched `cmapi/src` and docs/01, 02, 11, 14 for an owner of a client). Keycloak has none to read either: its
`ClientRepresentation` has no owner field, only free `attributes`
(<https://www.keycloak.org/docs-api/latest/rest-api/openapi.json>, fetched 2026-12-01; 44 properties listed, none of them an
owner).

**It is older than this PR.** `origin/main` 5d15e215 has the same constructor (`repo.py:249`) and the same check
(`approvals.py:353`), and docs/14 on main already claims "does not own the client that filed it" (line 209). `git log -S`
finds the field in the service tree since 72d082b6 (2026-11-05).

**What it allows.** Where the rule has `selfApproval: false`: a person who controls a service client's credentials has the
client file a request `onBehalfOf` another person, and then approves it under their own token, if they are in an approving
group that the request needs. The requester is the named person and the submitter is the client, so neither check refuses
the owner. One person has then started and approved a change in an environment that forbids it. The same person can also
reject what the client filed; that only stops a request. Each step is recorded (`submittedBy`, `submittedByClient`, the
approvals row, the audit event), so it is visible afterwards and not prevented. It needs a client secret and membership of
an approving group. **Medium, security (separation of duties; NIST SP 800-53 AC-5, quoted in the design record).**

**Why it is not fixed here.** The fix needs a source of owners, which is a design decision of the owner's ("Research, then
ask"), not a line in this PR: the PR makes `:reject` take `:approve`'s checks, and it does. What is in scope is that the
PR's documents repeat the claim. `final.diff` corrects docs/14 (step 5's table, the `self-approval` row of the problem
table, a new row under "What is not built", in the manner of the relay row beside it) and adds the finding to the design
record. docs/01 keeps its sentence: it is the design, and reviewer 1's edit turned a design statement into an as-built
note in the file that exports a live Claude Doc. Reviewer 1's rewording of docs/01 ("share permission and identity
checks", "A rejection requires a seat open in the current assignment") is dropped with its rule.

**The coordinator files the issue before the merge**, and puts its number where the design record says "it is filed as its
own issue" (`docs/reviews/2026-12-01-issue-779-780/design.md`, "What the review changed"). Issue text, in the `fix-defect`
format:

> **An owner of a service client can approve what that client filed for another person (Medium, security)**
>
> Parent: #779, story #18. Found in the review of PR #785.
>
> **What is wrong.** docs/01, "Approval of record": the approver is "not an owner of the svc client that asked".
> `ApprovalLedger` has the check (`core/approvals.py`, `client_owner_subs`), and `RequestRepo.ledger`
> (`core/db/repo.py:249-251`) never gives it owners, so `:approve` and `:reject` do not make it. cmapi has no record of who
> owns a client.
>
> **Where.** `cmapi/src/cmapi/core/db/repo.py:249-251`; the record of a request (`core/identity/checks.py:59-65`) holds
> `submittedBySub` and `submittedByClient` only.
>
> **How to prove it.** A service test in the manner of `test_the_submitter_on_behalf_of_someone_cannot_reject_what_it_filed`
> (`tests/service/test_reject_decision_779_780.py`): `strict(ctx)`; the client `bot` files for jane with `onBehalfOf`; a
> person named as the owner of `bot`, in the approving group, calls `:approve` and then `:reject` on a second request.
> Today both answer 200. After the fix both answer 409 `self-approval` and write nothing.
>
> **Research mandate.** Fetch and quote the primary sources before choosing where owners come from. Keycloak's
> `ClientRepresentation` has no owner field, only `attributes`. Options to weigh: a claim that a protocol mapper puts in
> the client's own token and that cmapi stores with `submittedBySub` at submit time; a key of `instance.yaml` that maps a
> client ID to its owners; a client attribute read through the Admin API (cmapi has no such access today, docs/11). State
> what an owner is identified by (`sub`, as every other self-approval check, `approvals.py`). The choice is the owner's:
> recommend one option and ask (`/decide`).
>
> **Until then.** docs/14, "What is not built", says so.

## 4. The migration chain (the author's flag)

Not changed, as asked. `0014_approval_decision.py` has `revision = "0014"`, `down_revision = "0012"`, and names nothing of
0013. PR #774 (read with `gh pr diff 774`, read-only) adds `0013_operations.py` with `down_revision = "0012"` and changes
the same line of `core/db/__init__.py` (`REQUIRED_REVISION = "0013"`), so the PR that merges second gets a textual conflict
there and cannot merge unnoticed with two heads. The author's rule for that moment is right: if #774 merges first, 0014
revises 0013; if this merges first, #774's becomes 0015 revising 0014.

Upgrade and downgrade on PostgreSQL 16, by the tests (results in the table below):

- `test_0014_reads_each_earlier_row_as_an_approval_and_its_downgrade_refuses_while_a_rejection_is_stored`: 0012 with a row,
  up to 0014 (the row reads `approve`; an insert naming no decision reads `approve`; `abstain` is refused by
  `ck_approvals_decision`), a refused downgrade with a rejection stored (rows and `alembic_version` unchanged), the
  operator's `DELETE`, the downgrade to 0012, and up to head again. That is the round trip.
- `test_models_match_migrations.py`: the models and the migrated schema agree, CHECK constraints included (so
  `ck_approvals_decision` is the same in both).
- `test_review_h_tools_migrate.py` and `test_migrate_log_614.py`: the migrate tool.

By reading: `env.py` runs every revision of a run in one transaction with `lock_timeout` 30 s, so the refused downgrade
rolls back whatever a longer downgrade did before it. PostgreSQL 16, ALTER TABLE, Notes: "When a column is added with ADD
COLUMN and a non-volatile DEFAULT is specified, the default is evaluated at the time of the statement and the result stored
in the table's metadata. That value will be used for the column for all existing rows. ... In neither case is a rewrite of
the table required." and "Adding a CHECK or NOT NULL constraint requires scanning the table to verify that existing rows
meet the constraint, but does not require a table rewrite." (<https://www.postgresql.org/docs/16/sql-altertable.html>,
fetched 2026-12-01.) docs/12 in the PR says both. The downgrade drops the check and then the column; DROP COLUMN alone
would drop the check too ("Indexes and table constraints involving the column will be automatically dropped as well"), so
the explicit drop is harmless.

## 5. What reviewer 1 missed

| # | Severity | Where | What | In `final.diff` |
|---|---|---|---|---|
| 1 | Medium (a defect of reviewer 1's fix) | `codex-fix.diff`, `approvals.py` `_eligible` | Its rule makes who may reject depend on the order of the rule's slots, and lets a person complete a request that they cannot stop. Section 1, with the failing test | Yes: the rule is not taken |
| 2 | Low | `core/docs.py`, `contract/openapi.json` | The reject operation's `already-approved` example is `:approve`'s too. Section 2, with the failing test | Yes |
| 3 | Low | `docs/01` in `codex-fix.diff` | An as-built gap written into the design text, and "share permission and identity checks" in place of "the same checks" | Yes: docs/01 is the PR head's |
| 4 | Low, pre-existing, not security | `cmapi/src/cmapi/routers/requests.py:80`, `_can_still_approve` | `GET /requests?approver=me` lists a request only when the caller is in a group that `remaining()` names. bob (section 1) can approve the request and does not see it in his list or in the portal's Approvals tab, which reads that list (`cmapi-portal-ui/src/portal/ApprovalsTab.tsx:1`). On `origin/main` too | **No**: `sev:low`, Backlog, by the owner's rule of 2026-11-25. Issue text and fix below |

No path was found where a refused reject writes a row, an event or an audit record; where a rejection row is counted as an
approval (`RequestRepo.approvals` is the only reader besides `core/kpi.py:206,210`, which reads `synced` requests, and
`rejected` has no outgoing edge in `lifecycle.py`); or where the two verbs race (both take `get_for_update` first). These
agree with reviewer 1's table and were read again, not taken from it.

### Finding 4, for the Backlog

> **`approver=me` hides a request that the caller can approve (Low)**
>
> Parent: story #18. `routers/requests.py:80` keeps a request when the caller is in a group of `ledger.remaining()`.
> `:approve` accepts a wider set: a person whose approval fills one more seat after an earlier approver of two groups moves
> (`ApprovalLedger._eligible`). Proof: the ledger of
> `test_who_may_reject_is_who_may_approve_and_the_group_is_one_still_open`; bob approves, and
> `any(token_group(r["group"]) in bob.groups for r in ledger.remaining())` is false.

```python
# core/approvals.py, in ApprovalLedger
    def could_count(self, groups: frozenset[str]) -> bool:
        """Whether a person of these groups would fill one more seat now: the last check of _eligible, for a list."""
        return len(self._assign(self.entries + [{"groups": frozenset(groups)}])) > len(self._assign(self.entries))

# routers/requests.py
def _can_still_approve(repo: RequestRepo, row, who: Identity) -> bool:
    ledger = repo.ledger(row)
    return bool(ledger) and ledger.could_count(who.groups)
```

```python
# tests/core/test_approvals.py
def test_the_approver_list_keeps_a_request_that_the_person_can_approve(rules):
    req = rules.decide(facts(action="update", quotaIncreasePct=150))
    prod, platform = req.token_group("approver-prod"), req.token_group("approver-platform")
    led = ApprovalLedger(req, requester_sub="sub-ola")
    led.approve(person("amy", groups={prod, platform}, **APPROVER))
    assert not any(req.token_group(r["group"]) == prod for r in led.remaining())      # today's list rule hides it from bob
    assert led.could_count(frozenset({prod})) and led.could_count(frozenset({platform}))
    assert not led.could_count(frozenset({"/cmapi/app-cmapi-rbac-approver-qa"}))
```

Run in a scratch copy of the final tree, `tests/core/test_approvals.py`: before the method, 1 failed (`ApprovalLedger`
has no `could_count`) and 40 passed; with it, 41 passed. The change of `_can_still_approve` itself was not run: it needs a
service test with a two-group request, which the issue's fix adds.

## 6. Tests

Each file alone, from `r2-final/cmapi/` (a fresh copy of `head/` with `final.diff` applied by `patch -p1 -F0`), with the
1-minute load read before each file. Three times it was 16 or more (16.22, 26.41, 19.90) and the runner waited until it was
below. No FAILED or ERROR line in any file.

| File | Result on `final.diff` | Load before |
|---|---|---|
| `tests/core/test_approvals.py` | 40 passed | 10.09 |
| `tests/service/test_reject_decision_779_780.py` | 8 passed | 13.92 |
| `tests/service/test_decisions_story_18.py` | 3 passed | 15.88 |
| `tests/service/test_models_match_migrations.py` | 15 passed | 15.95 |
| `tests/service/test_review_h_tools_migrate.py` | 24 passed | 10.37 |
| `tests/service/test_usage_verdicts_310.py` | 12 passed | 11.06 |
| `tests/service/test_review_c_authz.py` | 13 passed | 11.65 |
| `tests/service/test_flow.py` | 20 passed | 11.89 |
| `tests/service/test_review_a_concurrency.py` | 13 passed | 14.67 |
| `tests/service/test_review_i_crosscheck.py` | 12 passed | 15.17 |
| `tests/service/test_expire_check_263.py` | 23 passed | 14.45 |
| `tests/service/test_list_filters.py` | 4 passed | 13.31 |
| `tests/service/test_capacity_reservations_62.py` | 15 passed | 14.95 |
| `tests/service/test_kpis.py` (the only `test_kpi*.py`) | 5 passed | 15.94 |
| `tests/service/test_api_docs.py` (the served document equals `contract/openapi.json`) | 26 passed | 14.51 |
| `tests/service/test_data_model_doc.py` | 1 passed | 13.52 |
| `tests/service/test_migrate_log_614.py` | 9 passed | 13.52 |

Before-cases, on scratch copies (never `head/` itself):

| Tree | File | Result |
|---|---|---|
| head + the two new tests | `tests/core/test_approvals.py` | 1 failed, 39 passed |
| head + the two new tests | `tests/service/test_reject_decision_779_780.py` | 1 failed, 7 passed |
| head + `codex-fix.diff` + the two new tests | `tests/core/test_approvals.py` | 1 failed, 39 passed |
| head + `codex-fix.diff` + the two new tests | `tests/service/test_reject_decision_779_780.py -k documented` | 1 failed |
| head + `codex-fix.diff` (reviewer 1's own tests) | `tests/core/test_approvals.py` | 40 passed |

The PR's own seven tests of `test_reject_decision_779_780.py` pass on head (the 7 passed above), which reviewer 1 could
not run: its sandbox had no PostgreSQL.

`scripts/doc-citations.py --check` on a scratch `git init` copy of the final tree: `0 problems` (233 citations). Six
citations moved with the code and were relocated by the script; one is new (`approvals.py:378-379`, read, then `--write`).
`scripts/api-examples-doc.py --check`: exit 0.

## 7. For the coordinator

- Apply `final.diff` to the PR head with `patch -p1 -F0` (verified on a fresh copy of `head/`, `r2-final/`, which is
  byte-identical to the working copy `r2/` outside caches). Not `codex-fix.diff`.
- File the issue of section 3 before the merge, and put its number in the design record's "What the review changed".
- File finding 4 as `sev:low`, Backlog.
- The live Claude Doc of docs/01 is untouched by this review, as by the PR.
- Not run: the full suites; the portal suite and `api-types.mjs --check` (`cmapi-portal-ui/node_modules` is not in the
  export). `schema.generated.ts` holds no problem example detail (grep), and `final.diff` changes only two example strings
  of the contract, so it should not move; CI's portal job is the proof.
- Sources were fetched on 2026-12-01 through WebFetch (which returns the page through a small model; the quoted sentences
  were asked for verbatim) and, for Keycloak, by reading the downloaded OpenAPI document.
