# #811: a decision is a person's; `:approve` and `:reject` refuse a service

Part of story #18. The implementer was Opus 5.5 at `high`, and wrote every commit of the pull request. This record holds the
decision, its sources, the callers checked before the refusal, and the options that were not taken. docs/01 is not changed:
it is the design, and this change makes the code do what it says.

## What was wrong

`ApprovalLedger._eligible` (`cmapi/src/cmapi/core/approvals.py`, before this change lines 416-442) read the caller's `sub`,
`username` and groups, and never its kind. The routes passed the caller as it came (`routers/requests.py`, `approve` and
`reject`). So a token of a service client that held `cmapi-approver` and an approving group approved or rejected any pending
request, and so did an automation account (a role of `identity.automationRoles`).

Found by reviewer 1 (Codex) on PR #802 as its High 1 (`review-802/codex-report.md`), and shown by reviewer 2 (Fable) to hold
for every request, not only for a rebuilt one (`review-802/r2-report.md`, section 3, High 1, and the probes of section 5.4:
`:approve` with a `service-account-reviewer` token answered 200 and wrote the approvals row). Measured again here, on main
`e0a1eb14`, by `tests/service/test_person_decides_811.py`: 5 failed before the fix (`build-811/runs/before-service-811.txt`).

## The design, which is decided

| Source | What it says |
|---|---|
| docs/01, "Approval of record" (line 541) | "POST /api/v1/requests/{id}:approve and :reject (a comment is required) take the approver's own token, and both take the same checks (#779)." |
| docs/01, the lifecycle, step 7 (line 240) | "An eligible approver calls POST /api/v1/requests/{id}:approve, or :reject with a comment, with their own token" |
| docs/01, "Roles" (line 366) | "plus cmapi-approval-relay for channel integrations such as ServiceNow (approvals:relay only; the named person must be eligible)" |
| docs/01, the channel table (line 550) | servicenow: "the integration calls :approve as a svc client with approvals:relay, naming the person, who must be eligible; both identities are recorded" |
| docs/01, "Requester identity" (line 350) | "an automation account (a role in identity.automationRoles) needs none and is recorded as automated" |

So a decision is a person's, and a service takes part only as the relay that names an eligible person. The issue and the brief
state it as decided; this record does not reopen it.

## Sources for the refusal (fetched 2026-12-01)

| Source | What it says |
|---|---|
| RFC 9110, section 15.5.4, <https://www.rfc-editor.org/rfc/rfc9110.txt> | "The 403 (Forbidden) status code indicates that the server understood the request but refuses to fulfill it. A server that wishes to make public why the request has been forbidden can describe that reason in the response content (if any)." And: "If authentication credentials were provided in the request, the server considers them insufficient to grant access. The client SHOULD NOT automatically repeat the request with the same credentials. The client MAY repeat the request with new or different credentials." |
| RFC 9457, section 3.1.1, <https://www.rfc-editor.org/rfc/rfc9457.txt> | "Consumers MUST use the "type" URI (after resolution, if necessary) as the problem type's primary identifier." |
| RFC 9457, section 4 | "Likewise, truly generic problems -- i.e., conditions that might apply to any resource on the Web -- are usually better expressed as plain status codes. For example, a "write access disallowed" problem is probably unnecessary, since a 403 Forbidden status code in response to a PUT request is self-explanatory." |
| NIST SP 800-53 Rev. 5.2.0, AC-5 Separation of Duties, OSCAL catalog <https://raw.githubusercontent.com/usnistgov/oscal-content/main/nist.gov/SP800-53/rev5/json/NIST_SP-800-53_rev5_catalog.json> (catalog version 5.2.0, last modified 2026-10-22) | Discussion: "Separation of duties addresses the potential for abuse of authorized privileges and helps to reduce the risk of malevolent activity without collusion. Separation of duties includes dividing mission or business functions and support functions among different individuals or roles" |
| The same catalog, IA-2 Identification and Authentication (Organizational Users) | "Uniquely identify and authenticate organizational users and associate that unique identification with processes acting on behalf of those users." |
| docs/14, "Each 401 and 403 in one place" | The problem table: each refusal has one code and says what the caller does next. `forbidden` says "Ask for membership of the group that gives the role" |

AC-5 asks that a decision be divided among individuals; a service client is not one, and the person behind it is not known.
IA-2 is what the relay does: the service is the process, and it names the person it acts for, who is the one checked.

## Decision

1. **Who is refused.** A service client (a token whose `preferred_username` starts with `service-account-`, `kind: service`)
   and an automation account (a role of the instance's `identity.automationRoles`, default `cmapi-onboarding`). This is the
   rule that already decides who is automated and may send `onBehalfOf` (`resolve_requester`); it now lives once, as
   `is_automated` in `core/identity/claims.py`, used by the requester check, the rejection record and the ledger.
2. **Where.** In `ApprovalLedger._eligible`, after the permission check and before every other check of a decision, for both
   verbs and every request. The route passes the instance's answer (`automated`, read from `identity.automationRoles` as
   `Pipeline.requester_for` reads it). The ledger refuses a service client whatever the route passes. A tool gets the same
   answer on every request, so a request it filed for someone is refused with this code too, not with `self-approval`.
3. **The answer.** 403 `person-required`, with the detail "A person decides a request with their own token: <name> is a
   service client or an automation account, and cannot approve it" (or "reject"). 403, from RFC 9110 section 15.5.4: the
   credentials are understood and insufficient, and repeating with them does not help. Its own code, not `forbidden`: by
   RFC 9457 section 3.1.1 the type is what a client acts on, and the way out differs. `forbidden` says to ask for a role;
   here no role helps, and a person must decide. It is not a "truly generic" problem in RFC 9457 section 4's sense: it is
   cmapi's rule about who decides. Nothing is written: no approvals row, no audit event, no request event.
4. **The relay.** Unchanged. `ApprovalLedger.approve(person, relay=client)` checks the relay's `approvals:relay` and then the
   named person as before; a relay that names a service is refused with the same code. No route takes a relayed decision
   yet (docs/14, "What is not built"), so until one does a channel integration cannot take part in a decision.
5. **`approver=me`.** `GET /api/v1/requests?approver=me` lists what the caller can still decide (docs/01, "Approval of
   record"), so it lists nothing for a service client or an automation account.
6. **The local reference app.** `examples/local/app.py` takes the same rule on `:approve`, `:reject` and `approver=me`. Its
   `:reject` checked the permission only and never reached the ledger, so it also lacked #779's checks: filed as #824
   (Medium, security) and fixed here, because the fix of #811 there is the ledger's call.

## The callers checked before the refusal

Every caller that decides, found by searching the repository for `:approve`, `:reject`, `.approve(`, `.reject(`,
`service-account-`, `kind="service"` and `cmapi-onboarding`:

| Caller | Identity that decides | Effect of the change |
|---|---|---|
| `routers/requests.py`, `approve` and `reject` | The caller's token | The refusal |
| The worker and the jobs | None decides: no job calls the ledger's `approve` or `reject` | None |
| The relay (`ApprovalLedger.approve(..., relay=)`) | The named person; no route reaches it | None; a named service is refused |
| `examples/local/app.py` | The caller's token | The refusal; `:reject` now takes the ledger (#824) |
| `examples/local/demo.py` | ola, opal, amy (people); `bot-user` only creates, changes and deletes | None |
| The portal and its stand-in (`cmapi-portal-ui`) | People only | None |
| `deploy/` scripts | None approves | None |
| `tests/service/test_reject_decision_779_780.py`, `test_the_submitter_on_behalf_of_someone_cannot_reject_what_it_filed` | `bot-user`, an automation account with `cmapi-approver` | **Changed**: 409 `self-approval` became 403 `person-required`; the test now also shows that the person named (jane) is refused as the requester |
| `tests/service/test_review_c_authz.py`, `test_submitter_cannot_approve_what_it_filed_on_behalf_of_someone` | `bot-user`, as above | **Changed**: 409 `self-approval` became 403 `person-required`; the person named is still refused with 409 |
| Every other test that decides | People (amy, bob, kim, opal, jane, lee, ...), and the relay test's person | None |

The two changed tests were the only ones in which a tool decided. Only a tool can file for another person, so the submitter
check of `onBehalfOf` is now behind this refusal; the submitter check still refuses a person who submitted (the caller of a
`:revert`, #807, `test_revert_initiator_807.py`) and the starter of an operation.

## Options not taken

| Option | Why not |
|---|---|
| Refuse only on a rebuilt request (reviewer 1's patch on #802) | A rule about who decides is one rule for every request (reviewer 2's ruling on #802), and the design has no exception |
| The code `forbidden` | Its remedy, "ask for membership of the group that gives the role", is wrong here, and a client tells the two apart by the type (RFC 9457, section 3.1.1) |
| 409, as `self-approval` | RFC 9110, section 15.5.10: 409 means "the request could not be completed due to a conflict with the current state of the target resource", in "situations where the user might be able to resolve the conflict and resubmit the request". This refusal depends on the caller only, whatever the request's state, and resubmitting with the same token never passes |
| Refuse by `kind` only | `bot-user`, a person-kind account with an automation role (examples/local, docs/01 "Onboarding and automation accounts"), would still decide |
| The check in the route only | The ledger is the one place every decision passes, the relay included; a second caller would have to remember it |

A consequence to know: an account that holds an automation role and an approving group cannot decide. docs/01 lets the
onboarding role go to people ("Onboarding is assigned to people, directly or through the group
/cmapi/app-cmapi-rbac-onboarding"), and the instance counts each of them as automated. No test user of the LDAP sample holds
both (`examples/cmapi-sso/ldap/cmapi-groups.ldif`). An instance whose people hold `cmapi-onboarding` and decide requests names
its own `identity.automationRoles` without it: `test_the_instance_names_its_automation_roles` shows the setting is read.

## After the review: a token that names no person

Reviewer 1 (Codex) found that the rule above reads the token's `preferred_username` only, and reviewer 2 (Fable) showed the
token. Keycloak writes `preferred_username` from the `profile` client scope. The client-credentials token of a client
without that scope has no such claim, so `Identity.from_claims` took its `sub` as the username and read it as `kind: user`.
With `cmapi-approver` and an approving group on its service account, it approved and rejected: measured on this head,
`:approve` answered 200 (`test_a_token_that_names_no_person_cannot_approve_or_reject`, before the fix).

| Source (fetched 2026-12-01) | What it says |
|---|---|
| Keycloak 26.6.4, `ClientCredentialsGrantType.java`, <https://raw.githubusercontent.com/keycloak/keycloak/26.6.4/services/src/main/java/org/keycloak/protocol/oidc/grants/ClientCredentialsGrantType.java> | The grant signs in the client's service account user: `UserModel clientUser = session.users().getServiceAccount(client);`. The session is transient unless the client takes a refresh token: "we don't want to store a session hence we mark it as transient" |
| Keycloak 26.6.4, `TokenManager.java`, `initToken`, <https://raw.githubusercontent.com/keycloak/keycloak/26.6.4/services/src/main/java/org/keycloak/protocol/oidc/TokenManager.java> | For a transient session `token.subject(user.getId());`, and for every token `token.issuedFor(client.getClientId());`. So `sub` is the service account's user ID, never the client ID, and `azp` is the client |
| Keycloak 26.6.4, `ClientManager.java`, `enableServiceAccount` and `addServiceAccountProtocolMappersViaScope`, <https://raw.githubusercontent.com/keycloak/keycloak/26.6.4/services/src/main/java/org/keycloak/services/managers/ClientManager.java> | The account is named `ServiceAccountConstants.SERVICE_ACCOUNT_USER_PREFIX + client.getClientId()` (`service-account-`). The claims `client_id`, `clientHost` and `clientAddress` come from the client scope `service_account`, and "Service account scope not added to client %s because it does not exist": cmapi's realm import (`deploy/manifests/environments/crc/realm/10-realm-import.yaml`) defines its own client scopes and not that one, and `RealmManager.isCreateDefaultClientScopes` creates the built-in ones only when the import names none (`return rep.getClientScopes() == null || Boolean.parseBoolean(createDefaultClientScopes);`). So by this code the tokens of its service clients carry no `client_id` claim (read from the source; not measured on a running realm) |
| Keycloak, upgrading guide, 25.0.0, <https://raw.githubusercontent.com/keycloak/keycloak/26.6.4/docs/documentation/upgrading/topics/changes/changes-25_0_0.adoc> | Of the `sub` mapper: "The mapper has no effects for service accounts, because no user session exists, and the `sub` claim is always added to the access token." |
| RFC 9068, section 2.2, <https://www.rfc-editor.org/rfc/rfc9068.txt> | "In cases of access tokens obtained through grants where no resource owner is involved, such as the client credentials grant, the value of "sub" SHOULD correspond to an identifier the authorization server uses to indicate the client application." The profile gives a resource server no claim that tells the two grants apart |

Decision: a token with no `preferred_username` claim, or an empty one, names no person (`Identity.named` is false), and the
ledger refuses it with 403 `person-required` on both verbs, whatever the route passes. `approver=me` lists nothing for it.
It stays `kind: user`: it still signs in and reads as before, and it is not an automation account, so it gets no
`onBehalfOf`. A person whose client lacks the `profile` scope gets the same answer until the scope is added.

| Option not taken | Why not |
|---|---|
| Decide only with a token of `cmapi-portal`, `cmapi-cli` or `cmapi-docs` (reviewer 1's patch) | An instance names its own clients, and the names are in no setting of cmapi. A person of a renamed client would be refused |
| Read the claim `client_id` as the mark of a service | It is a mapper of the scope `service_account`, which this realm does not have; and RFC 9068, section 2.2, makes `client_id` REQUIRED in every access token, so a later Keycloak may write it for people |
| Count such a token as `kind: service` | A service may send `onBehalfOf`. A person's token of a client without `profile` would gain that right |
| Refuse such a token at sign-in (401) | It changes every route, and this pull request is about who decides |
| A list of the clients that people sign in through, in `instance.yaml` | `azp` is the one claim that no mapper writes, so only such a list holds against a client whose mappers write a false `preferred_username`. That takes the right to change the realm's mappers, which is already the right to mint any token. Left for an issue, as a second line |

## Proof

Each run: one file at a time, `vm.loadavg` under 16, the service suite's PostgreSQL 16 on `127.0.0.1:55432` (`cmapi_t264`),
on this Mac. No cluster was used. Logs in `workbench/cmapi/build-811/runs/`.

| Test | Before the fix (main `e0a1eb14` plus the tests) | After |
|---|---|---|
| `tests/service/test_person_decides_811.py` | 5 failed: `:approve` by the service and by `bot-user` answered 200; the service's `:reject` answered 200; `approver=me` listed the request for the service | 5 passed |
| `tests/core/test_approvals.py`, the two new tests | 2 failed, "DID NOT RAISE Problem"; the relay test passed | 44 passed (the file) |
| `tests/core/test_local_person_decides_811.py` | 3 failed: each decision answered 200 | 3 passed |
| The review's three tests of a token that names no person, one in each file above | 3 failed on head `a68aa70e`: `:approve` answered 200 in the service and in the local app, and the ledger "DID NOT RAISE Problem" | Service 6 passed; core 45 passed and 4 passed (the files) |

The other files that the change touches, after the fix, one at a time: service `test_reject_decision_779_780.py` 8 passed, `test_review_c_authz.py` 13, `test_api_docs.py` 26, `test_api_standard.py` 177, `test_problem_type_docs.py` 16, `test_doc_citations.py` 12, `test_api_samples.py` 3, `test_flow.py` 20, `test_revert_initiator_807.py` 9, `test_client_owners_789.py` 18, `test_reconcile_rebuild_762.py` 24, `test_decisions_story_18.py` 3, `test_api_contract.py` 7, `test_pr40_convergence.py` 9; core `test_identity_metadata.py` 21, `test_client_owners_789.py` 21, `test_local_dry_run_613.py` 16, `test_review_479_local_create.py` 1, `test_fable_review_245.py` 1 (4 skipped), `test_configfile_review_781.py` 14, `test_adoption_findings_746.py` 18 (2 skipped). No failure. The full suite is CI's. `scripts/doc-citations.py --check`, `cmapi/contract/changelog.py --check`, `scripts/api-examples-doc.py --check` and `cmapi-portal-ui/scripts/api-types.mjs --check` pass.

## Not tested

- On CRC or on kind: not run. The proof is the service suite's app and the core tests.
- A relayed decision through a route: no route takes one (docs/14, "What is not built").
- The local app on a running local stack: tested with its Git and cluster replaced, as `test_local_dry_run_613.py` does.

## The coordinator's ruling (2026-12-02)

Reviewer 1: Codex, gpt-6.2-astra xhigh (no test run: its sandbox refused `sysctl`). Reviewer 2: Fable 5.2 (`r2-report.md`). The
coordinator read every production hunk of `final.diff` (`Identity.named`, the ledger's second refusal, `approver=me` in the
service and the local app), applied it with `patch -p1 -F0` and found the thirteen files byte-identical to reviewer 2's tree
(`cmp`).

| Finding | Ruling |
|---|---|
| R1 1: a machine token can read as a person | Accepted, fix narrowed: a token with no `preferred_username` names no person and gets 403 `person-required`. Measured on head: such a token's `:approve` answered 200. R1's fix, which trusts three client names, is rejected: a renamed client's people would be refused |
| R1 2-7: relay kind, `approver=me` by group only, local app gaps | Predate this PR: the local app's ledger and token-type gaps raised #809 to Medium, security; the rest filed as #829 (Low) |
| R1 8: docs/14 wording | Accepted |

Reviewer 2's runs (head then final): core `test_approvals.py` 44 then 45, `test_local_person_decides_811.py` 3 then 4; service
`test_person_decides_811.py` 5 then 6, `test_reject_decision_779_780.py` 8, `test_review_c_authz.py` 13,
`test_client_owners_789.py` 18. Seven mutants, all killed.
