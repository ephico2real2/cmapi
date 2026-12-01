# Review of cmapi PR #785 at f19279d8

**Request changes.** The route serializes decisions, and its rejection row stays out of the request’s approval count. Two claims need qualification. On the PR head a rejection can be attributed to an already-filled group through hypothetical reassignment. The published self-rejection example also describes the wrong action. Both new regression tests failed on the PR implementation and passed with the patch.

Locations below refer to the supplied head unless marked otherwise. TokenSave served another checkout with 30 stale files. This review used the supplied source, PR diff and design record directly.

## Medium · A rejection can use an already-filled group

`cmapi/src/cmapi/core/approvals.py:381` and `cmapi/src/cmapi/core/db/repo.py:271`. A request needs one prod and one platform decision. Its first approver belongs to both groups and currently counts for prod. The ledger reports only platform remaining. When deciding a rejection, the matcher temporarily moves that approval to platform and assigns prod to the new person. The route can then record a reject for prod even though the stored approval still counts for prod. A rejecter who belongs to both groups can likewise be recorded against prod while platform remains open.

The design equates two different rules in this case. Exact approval parity permits the decision because a new approval could increase the matching. Requiring the rejection’s recorded group to have an open seat excludes it. The proposed fix follows the brief’s **currently open seat** requirement. It preserves approval reassignment, which the existing multi-group approval test requires. This choice narrows rejection eligibility only where hypothetical reassignment makes a difference.

The complete replacement decision logic and regression test follow. The test failed on head with `DID NOT RAISE Problem`. It verifies refusal, attribution of a permitted rejection, and the earlier approval’s group.

```python
    def _eligible(self, person: Identity, verb: str, permitted: bool | None, entry: dict[str, Any]) -> int:
        """The checks of a decision, approve or reject, in docs/14's order; returns the seat the person would fill.

        A rejection takes the checks of an approval (docs/01, "Approval of record"; #779): only a person whose approval could
        count now may veto the request, and a person decides a request once."""
        permission = f"requests:{verb}"
        ok = permitted if permitted is not None else permission in builtin_permissions(person)
        if not ok:
            raise Problem.forbidden(f"Missing permission {permission} for this environment")
        if person.sub in {e["sub"] for e in self.entries}:
            raise Problem.conflict("already-approved", "This person already approved the request"
                                   + ("" if verb == "approve" else ", and a person decides a request once"))
        if person.sub in self.client_owner_subs or person.sub == self.operation_starter_sub:
            raise Problem.conflict("self-approval", f"The operation starter or client owner cannot {verb}")
        if person.sub == self.requester_sub and not self.requirement.self_approval:
            raise Problem.conflict("self-approval", f"Requesters cannot {verb} their own request here"
                                   + ("" if verb == "approve" else "; :cancel withdraws it"))
        before = self._assign(self.entries)
        if verb == "reject":
            for si, group in enumerate(self._seats()):
                if si not in before and self.requirement.token_group(group) in person.groups:
                    return si
        else:
            after = self._assign(self.entries + [entry])
            if len(after) > len(before):
                return next(si for si, pi in after.items() if pi == len(self.entries))
        raise Problem.forbidden(f"Not in an approving group still needed: "
                                f"{[r['group'] for r in self.remaining()]}", code="not-eligible")
```

```python
def test_rejection_uses_an_open_seat_without_moving_an_approval(rules):
    req = rules.decide(facts(action="update", quotaIncreasePct=150))
    ledger = ApprovalLedger(req, requester_sub="sub-ola")
    prod = req.token_group("approver-prod")
    platform = req.token_group("approver-platform")
    assert not ledger.approve(person("amy", groups={prod, platform}, **APPROVER))
    assert ledger.remaining() == [{"group": "approver-platform", "needed": 1}]

    with pytest.raises(Problem) as refused:
        ledger.reject(person("bob", groups={prod}, **APPROVER))
    assert refused.value.code == "not-eligible"
    assert ledger.reject(person("cal", groups={prod, platform}, **APPROVER)) == "approver-platform"
    assert ledger.counted_for() == {"sub-amy": "approver-prod"}
```

## Low · The self-rejection example tells clients they tried to approve

`cmapi/src/cmapi/core/docs.py:52`, `cmapi/src/cmapi/core/docs.py:219` and `cmapi/contract/openapi.json:26166`. The reject operation inherits the approve operation’s 409 example. A requester looking up the refusal sees the wrong verb and misses the route’s guidance to withdraw with `:cancel`. The shared problem-help page already covers both actions.

The fix selects the requester example for the reject permission and updates that example in the checked-in contract. The test compares both the generator and the artifact to the ledger’s own refusal. On head it failed comparing “approve” with “reject … :cancel withdraws it”.

```python
def problem_example(code: str, permission: str | None = None) -> dict[str, Any]:
    status, detail = PROBLEMS[code]
    if permission is not None and code in PERMISSION_DETAILS:
        detail = PERMISSION_DETAILS[code].format(permission=permission)
    if permission == "requests:reject" and code == "self-approval":
        detail = "Requesters cannot reject their own request here; :cancel withdraws it"
    return Problem(status, code, detail, extra=dict(PROBLEM_EXTRAS.get(code, {}))).body()
```

```python
def test_documented_self_rejection_matches_the_ledger():
    who = Identity(sub="sub-ola", username="ola", kind="user", client_id="portal")
    ledger = ApprovalLedger(Requirement("review", (Slot("platform", 1, "review"),), False, 24, ()),
                            requester_sub=who.sub)
    with pytest.raises(Problem) as refused:
        ledger.reject(who, permitted=True)
    expected = refused.value.detail
    assert problem_example("self-approval", "requests:reject")["detail"] == expected
    spec = json.loads((Path(__file__).resolve().parents[2] / "contract/openapi.json").read_text())
    conflict = spec["paths"]["/api/v1/requests/{request_id}:reject"]["post"]["responses"]["409"]
    assert conflict["content"]["application/problem+json"]["examples"]["self-approval"]["value"]["detail"] == expected
```

## Other claims

| Area | Review result |
|---|---|
| Route order and refusal atomicity | Authentication and the generic verb permission run before the handler (`routers/__init__.py:48`). Inside `routers/requests.py:186` the sequence is blank comment (422), locked lookup (404 if missing), environment (403), pending state (409), then ledger. Permission is verb-specific. A prior approver gets 409 `already-approved` while the request is pending. Once terminal, state wins with 409 `not-pending`. All decision writes follow these checks. The decision row, state, request event, audit and job share the session that rolls back on exception (`core/db/__init__.py:44`). I found no refusal path that persists a decision or changes the request. |
| Concurrency | Both verbs acquire the same request lock before reading the ledger (`routers/requests.py:152,191`, `core/db/repo.py:74`). For two rejects, the second sees the committed terminal state. For a last approval against a reject, only the first successful decision commits. A partial approval can legitimately commit before another person’s rejection if that person still qualifies. These are conclusions from the transaction and transition code. The sandbox prevented live race verification. |
| Identity limits | The HTTP path supplies the requester and, where self-approval is disabled, the recorded delegated submitter. The shared ledger also accepts client-owner subjects, but the sole repository constructor never supplies them (`core/db/repo.py:249`, `core/approvals.py:295`). The pure tests inject owners directly. Thus an owner-specific rejection guarantee in the design is unverified and unenforced by either HTTP verb. This limitation predates the PR. The patch corrects the operator-facing description. Enforcing the separate ownership requirement needs a trusted source of owner subjects. |
| Decision persistence and views | `core/db/repo.py:268` stores the actor, groups, comment, decision and selected group. The approve-only predicate at line 88 feeds ledger reconstruction (252) and approval attribution updates (264). The single-request view, list, approver filter and notification view use that ledger. `core/pipeline.py:169` builds approval entries and remaining counts from it. |
| Other table readers | I searched all of `cmapi/src` for the table name and `ApprovalRow`, including raw SQL. Outside the repo and migration/schema code, the two direct subqueries are in `core/kpi.py:206,210`. They lack a decision predicate but only consider finished, synced requests. Rejection and its terminal state commit together, and the lifecycle has no outgoing edge from rejected (`core/lifecycle.py:61,94`). Neither subquery includes a rejection produced by the supported lifecycle. The admin KPI calls this function, the Git report reads Git history, and the quota export has no approvals query. |
| Audit, events and rollout | Request history reads request events (`routers/requests.py:107`, `core/db/repo.py:81`). A successful veto produces the rejected transition event and one `request.reject` audit record, without an approval event. No other report, export or audit reader under `cmapi/src` counts a rejection as an approval. This conclusion applies to the reviewed binary. During mixed-version operation an old reader can list a new rejection as an approval, as documented in `docs/12-existing-postgresql.md:168`. An old writer continues using its old rejection checks and produces no rejection decision row. |
| Migration and model | Revision 0014 revises 0012 with no dependency on 0013. The required revision is 0014. The migration and ORM agree on `varchar(10) NOT NULL DEFAULT 'approve'` and the named two-value check (`core/db/migrations/versions/0014_approval_decision.py:28`, `core/db/models.py:85`). Existing rows and old-style inserts read as approvals. Downgrade takes an exclusive table lock before checking for rejections or dropping anything. If #774 merges first, reparent 0014 to 0013. If #785 merges first, #774 must follow 0014. |
| Contract and help | I reversed the OpenAPI hunk of `pr.diff` on a temporary copy and compared parsed JSON. Only the reject POST differs, in its description and the 403 and 409 responses. There is no response-model change. The help in `core/problem_docs.py:40,43,109` explains the prior decision, requester cancellation and still-needed group. The example error above is in the generated operation. |

PostgreSQL 16 stores a non-volatile added-column default in metadata and uses it for pre-existing rows. Its ALTER TABLE notes say, “In neither case is a rewrite of the table required.” Validating the new check still scans the table under the migration lock. [PostgreSQL 16 ALTER TABLE notes](https://www.postgresql.org/docs/16/sql-altertable.html#SQL-ALTERTABLE-NOTES)

## Verification

| Test file | Supplied PR head | With regression tests and fixes |
|---|---|---|
| `tests/core/test_approvals.py` | 39 passed. Adding the new test alone gave 1 failed, 39 passed. | 40 passed. |
| `tests/service/test_reject_decision_779_780.py` | 1 passed, 6 fixture errors. Adding the new test alone gave 1 failed, 1 passed, 6 fixture errors. | 2 passed, 6 fixture errors. |
| `tests/service/test_decisions_story_18.py` | 3 fixture errors. | The fixture could not reach PostgreSQL. |

The requested PostgreSQL endpoint at `127.0.0.1:55432` returned `Operation not permitted` in this sandbox. Nine database-backed cases therefore provide no runtime verdict here, including upgrade/downgrade and the story’s full table snapshots. Each pytest invocation targeted one file. Both new regression tests run without a database.

The accompanying `codex-fix.diff` contains all source, contract, documentation and test edits against the pristine head. Forward application against `head/` and reverse application against `export/` passed `git apply --check`. The stored documentation citation excerpts also matched the patched source.
