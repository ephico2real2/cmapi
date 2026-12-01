# #789: the owners of a service client may not decide what it sends

Part of story #18. The implementer was Opus 5.5 at `high`, and wrote every commit of the pull request. This record holds the
design choices, their sources, and the options that were not taken. The choice of where owners come from is the owner's
(issue #789, comment of 2026-12-01); the research behind it is in the coordinator's record of that day. It is not reopened
here.

## What was wrong

docs/01, "Approval of record": the approver is "not an owner of the svc client that asked". `ApprovalLedger` had the check
(`client_owner_subs`), and `RequestRepo.ledger`, the only constructor outside the tests, gave it no owners, because cmapi had
no record of who owns a client. Where the rule has `selfApproval: false`, a person who holds a client's credentials could have
the client file a request for jane (`onBehalfOf`) and then approve or reject it with their own token.

## The owner's decision (2026-12-01)

1. Owners come from the instance configuration: `identity.clientOwners: {<clientId>: [usernames or groups]}`, reviewed in
   Git. Usernames are resolved to `sub` through the DirectoryProvider (view-users), so cmapi needs no new Keycloak privilege.
2. A client that sends `onBehalfOf` and has no entry keeps the rule from before: allowed, with a warning that names it.

## Sources

| Source | What it says | Fetched |
|---|---|---|
| Keycloak, `UsernameProhibitedCharactersValidator.java`, <https://github.com/keycloak/keycloak/blob/main/services/src/main/java/org/keycloak/userprofile/validator/UsernameProhibitedCharactersValidator.java> | `PATTERN = Pattern.compile("^[^<>&\"'\\s\\v\\h$%!#?§,;:*~/\\\\|^=\\[\\]{}()`\\p{Cntrl}]+$")`: a username holds no `/`, no white space and no control character | 2026-12-01 |
| Keycloak, `keycloak-default-user-profile.json`, <https://github.com/keycloak/keycloak/blob/main/services/src/main/resources/org/keycloak/userprofile/config/keycloak-default-user-profile.json> | The `username` attribute's `validations` hold `"username-prohibited-characters": {}`: the validator above is on by default (also on `release/26.0`) | 2026-12-01 |
| Keycloak, `GroupMembershipMapper.java`, <https://github.com/keycloak/keycloak/blob/main/services/src/main/java/org/keycloak/protocol/oidc/mappers/GroupMembershipMapper.java> | `full.path`, "Full group path": "Include full path to group i.e. /top/level1/level2". cmapi's `cmapi-identity` scope maps the groups this way (docs/15: `groups`, for example `/cmapi/app-cmapi-rbac-requester`) | 2026-12-01 |
| OWASP Secure Coding Practices, Quick Reference Guide, Checklist, "Access control", <https://owasp.github.io/www-project-secure-coding-practices-quick-reference-guide/stable-en/02-checklist/05-checklist.html> | "Access controls should fail securely"; "Deny all access if the application cannot access its security configuration information" | 2026-12-01 |
| RFC 9110, sections 15.6.1 and 15.6.4, <https://www.rfc-editor.org/rfc/rfc9110.txt> | 500: "the server encountered an unexpected condition that prevented it from fulfilling the request". 503: "the server is currently unable to handle the request due to a temporary overload or scheduled maintenance, which will likely be alleviated after some delay. The server MAY send a Retry-After header field" | 2026-12-01 |
| cmapi docs/14, "Step 5", and `RequestRepo` (`requirement_from_json`) | "A request keeps the path that it was decided under, so a change of the template does not move the approvers of an open request" | in the repository |

## Decisions

### 1. A username or a group, told apart by `/`

An entry that starts with `/` is a Keycloak group by its full path, compared with the `groups` claim of the person who
decides; any other entry is a username. Keycloak's default user profile refuses `/` in a username (the validator above), and
the token carries groups by full path (the mapper above, docs/15), so the two cannot be confused and the setting stays the
one list the owner chose. The start refuses an entry that cannot be either: not a string, empty, a username with white space
or a control character, or a group path that is only `/` or holds a control character. A group's name may hold a space in
Keycloak, so a space is allowed in a group path. `[]` is allowed: it says the client has no owners and silences the warning.

### 2. Resolved when the client sends the request, and stored with it

The owners are resolved when the request is planned (`Pipeline.requester_for` and the operations' `submitted_by` path, through
`Pipeline.with_client_owners`) and stored in the request's `requester` record as `clientOwners: {client, subs, groups}`, beside
`submittedBySub`. `RequestRepo.ledger` reads them back. Reasons:

- It is how cmapi already treats the other inputs of a decision: the requirement and the group path are stored with the
  request, so that a later change of the configuration does not move who may decide a request already filed (docs/14). The
  owners are the people who controlled the client when it filed, which is the conflict the check is about.
- Decision-time resolution would put a Keycloak call on every `:approve` and `:reject` and every view of a request. Submit
  time already needs the directory for `onBehalfOf`, so no route gains a dependency it did not have.
- The record is JSONB: no migration (none is added; the head stays 0014 on this branch).

A group is stored by name and compared with the decider's token at the decision, since membership is the token's. Requests
filed before this version have no `clientOwners`: they were filed when no owner was configured anywhere, and keep the rule of
that time until they are decided or time out (`timeoutHours`, 8 to 24 hours in the reference rules).

The check covers any request that a service client sends: for another person, in its own name, or as the operations' client
(`svc-cmapi-workflows`) when an entry names its owners. docs/01 says "an owner of the svc client that asked", without a
condition on `onBehalfOf`. Like the submitter, the owners may decide where the rule has `selfApproval: true`.

### 3. An unknown username is never dropped

A username that the directory does not know refuses each request of that client: 500 `internal-error`, since the fault is the
instance's configuration and not the caller's request (RFC 9110: "an unexpected condition that prevented it from fulfilling
the request"), and the log line `client_owner_unknown` (error) names the client and
the username with the answer's request ID. Dropping the name would turn the check off for that owner in silence, which is what
OWASP's "Access controls should fail securely" rules out. 500 `internal-error` is already a documented answer of every
operation, so the API document does not change, and its action ("give the `X-Request-Id` ... to the platform team: the log
line with that ID has the cause") is the right one. A 422 was not taken: it tells the caller to change the request, which it
cannot.

Two checks come earlier. Usernames with no directory (no `CMAPI_DIRECTORY_CLIENT_SECRET`, or `identity.directory` other than
`keycloak`) stop the start (`core/context.py`), since no request of those clients could be filed. And the API's start looks up
each username once and logs `client_owner_unknown` for each one it does not find, or `client_owners_unchecked` when the
directory cannot be reached; the start goes on, because whether a user exists is a fact of Keycloak, not of the files.

A directory that cannot be reached and has no cached answer answers 503 `idp-unavailable` with `retryAfter` 30, as
`GET /api/v1/directory/users/{username}` does.

### 4. A client with no entry: allowed, and named

What cmapi can know at the start is the clients that its configuration names (`approval-rules.yaml`, an auto-approval policy's
`requester.clients`) and the clients that have filed a request for another person before (`change_requests`, `requester_kind`
`service` with `submittedByClient`). The API's start names each one without an entry in one `client_without_owners` warning.
Any other client is unknown until it calls, so it is named the first time it sends `onBehalfOf`, once in each process, in a
`client_without_owners` warning with the same fields. A client in its own name with no entry is not logged: the client itself
is the requester and is refused as such.

### 5. The owners stay out of every response

`clientOwners` is the ledger's, as `submittedBySub` is: `public_record` (`core/identity/checks.py`) leaves both out of the
plan's answer and the request's view, so the API contract does not change.

## A defect found on the way

#798 (sev:low). A requester's `onBehalfOf` lookup with Keycloak down and the name not cached raised `DirectoryUnavailable` out
of every handler: 500 `internal-error`, logged as `unhandled`. It now answers 503 `idp-unavailable`, in the same lines that the owners' lookup uses
(`Pipeline.requester_for`). `test_a_directory_that_cannot_be_reached_is_idp_unavailable` failed before the change.

## Tests

`cmapi/tests/service/test_client_owners_789.py` (12 tests) and `cmapi/tests/core/test_client_owners_789.py` (15 tests). The
proof of #789 is `test_an_owner_of_the_client_cannot_approve_or_reject_what_it_filed_for_someone`, by username and by group, for
`:approve` and for `:reject`: four cases, each 200 before the fix and 409 `self-approval` after.
The output before and after the change is in `tests-before-after.md` beside this record.
