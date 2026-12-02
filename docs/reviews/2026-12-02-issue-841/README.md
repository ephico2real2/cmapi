# #841: the bot role; `cmapi-onboarding` is a person's role

Part of story #18, raised after #811. The implementer was Opus 5.5 at `high`, and wrote every commit of the pull request. This
record holds the owner's decisions, the choices left to the implementer and why, their sources, and what was tested and what
was not.

## What was wrong

`identity.automationRoles` defaulted to `[cmapi-onboarding]` (`cmapi/src/cmapi/core/identity/claims.py:20` on main
`be723fab`), and every shipped `instance.yaml` named it. docs/01, "Onboarding and automation accounts", gave
`cmapi-onboarding` both to people ("directly or through the group /cmapi/app-cmapi-rbac-onboarding") and to "the service
account of an automation client such as cmapi-automation". So a person who held onboarding was read as automation: no
employee ID needed, `onBehalfOf` allowed, and since #811 403 `person-required` on `:approve` and `:reject`, even in an
approving group. Two more readers of the setting named `cmapi-onboarding` themselves instead of the constant
(`core/pipeline.py`, `requester_for` and `revert_initiator`; `core/rejections.py`, `_store_refusal`).

Measured on main `be723fab` by the new `tests/service/test_bot_role_841.py`: 8 failed and 1 passed (the passing one checks
that an instance's own value is kept, which holds before and after). The run: `build-841/runs/before-service-test_bot_role_841.txt`.

## The owner's decisions (do not reopen)

1. **2026-12-02, answer 10** (`workbench/cmapi/decisions/2026-12-01-owner-answers.md`): "Separate bot role (Recommended)". A
   new role granted only to bot service accounts becomes the default `identity.automationRoles`; people keep
   `cmapi-onboarding` as an ordinary create-only role.
2. **2026-12-02, through the coordinator**: "The greater permission should supersede." Permissions from roles only add up:
   holding a lesser role (`cmapi-onboarding`, `cmapi-viewer`) never takes away a permission another role grants
   (`cmapi-approver`, `cmapi-requester`, `cmapi-operator`). Being automation comes only from the bot role, never from
   onboarding.
3. **#811 stands.** An account with the bot role decides no request. docs/01, "Approval of record": ":approve and :reject ...
   take the approver's own token". A bot's token is not a person's, so this is not a permission that a lesser role takes
   away: it is who may decide at all. The union rule decides what a person may do; #811 decides that a decision is a person's.

## Sources (fetched 2026-12-02)

| Source | What it says |
|---|---|
| Keycloak Server Administration Guide (26.8.2), "Client roles", <https://www.keycloak.org/docs/latest/server_admin/index.html#con-client-roles_server_administration_guide> | "Client roles are namespaces dedicated to clients. Each client gets its own namespace. Client roles are managed under the Roles tab for each client." |
| The same guide, "Core concepts and terms", client role | "Clients can define roles that are specific to them. This is basically a role namespace dedicated to the client." |
| The same guide, "Creating a realm role" | "Realm-level roles are a namespace for defining your roles." |
| The same guide, "Role mappings in the token" | "By default, the Realm roles are added to the access token into the realm_access claim. The Client roles are added by default to the resource_access claim." |
| The same guide, "Converting a role to a composite role" | "A composite role is a role that has one or more additional roles associated with it. When a composite role is mapped to a user, the user gains the roles associated with the composite role. This inheritance is recursive so users also inherit any composite of composites. However, we recommend that composite roles are not overused." |
| The same guide, "Assigning permissions using roles and groups" | "Roles define specific applications permissions and access control. A role typically applies to one type of user." |
| The same guide, the admin CLI chapter | "A client's service account is a user account with username service-account-CLIENT_ID." |
| Keycloak Admin REST API, <https://www.keycloak.org/docs-api/latest/rest-api/index.html> | `GET /admin/realms/{realm}/clients/{client-uuid}/roles/{role-name}/users`: "Returns a stream of users that have the specified role name." `.../groups`: "Returns a stream of groups that have the specified role name" |
| NIST RBAC FAQ, <https://csrc.nist.gov/Projects/role-based-access-control/faqs> | "all users receive permissions only through the roles to which they are assigned", and "RBAC requires all access through roles, and permissions are connected only to roles, not directly to users." |

The pages are saved under `workbench/cmapi/build-841/sources/`.

## The choices, and why

**The name: `cmapi-automation`.** The repository names a role by its holder: `cmapi-viewer`, `cmapi-requester`,
`cmapi-approver`, `cmapi-operator`, `cmapi-admin`, `cmapi-auditor`, `cmapi-approval-relay`. Its holder is what the code and the
docs already call an "automation account", and the setting is `identity.automationRoles`, so the role reads as what it does.
Rejected: `cmapi-bot`, because `cmapi-bot-rnd` is the example of a site's own role in every `authz-roles.yaml` (a pipeline
that inherits `cmapi-requester`), and a reader would take one for a variant of the other; `cmapi-service-account`, because it
is Keycloak's term for the account, not for a role, and `service-account-` is the username prefix cmapi already reads.

**Why the name is safe beside the client `cmapi-automation`.** In Keycloak the role is a client role of the instance client
(`cmapi-nonprod`), and "Client roles are namespaces dedicated to clients. Each client gets its own namespace" (above). A client
ID is not a role in any namespace, and cmapi defines no realm role (realm roles are a separate namespace, in `realm_access`).
In the token the role is in `resource_access.cmapi-nonprod.roles`, the client in `azp`, and the service account's name is
`service-account-cmapi-automation` in `preferred_username`. cmapi reads each from its own claim (`Identity.from_claims`), and no
code compares a role with a client ID. A site that also defines a client role `cmapi-automation` on the client
`cmapi-automation` itself would not reach cmapi: cmapi reads only the roles of its own audience.

**The permissions: listed, not composed.** `ROLE_PERMISSIONS["cmapi-automation"]` is `frozenset(_ONBOARD)`, the same set as
`cmapi-onboarding`, not an `inherits` of it. Built-in roles in `authz.py` are flat sets; an `inherits` of onboarding would let a
site that narrows onboarding for people in `authz-roles.yaml` (say, `environments: [rnd]`) narrow its bots by accident. A site
that wants the bots to follow gives `cmapi-automation` its own entry: `inherits: [cmapi-onboarding]` copies onboarding's
permissions and never its `environments` (`RolePolicy`, `core/authz.py`), which the entry repeats (reviewer 2's correction:
the first text said that `inherits` alone made the bots follow). In Keycloak the role is not a
composite of `cmapi-onboarding` either: "When a composite role is mapped to a user, the user gains the roles associated with
the composite role", so every bot token would carry a person's role too, and the guide recommends "that composite roles are not
overused". A core test holds the two sets equal.

**Who holds it.** The service accounts of the two automation clients the realm import defines, `cmapi-automation` and the
sample pipeline `svc-payments-ci`, in the chart's realm template, the CRC import and the reference realm; and `bot-user` in
`examples/local`, which `keycloak_setup.py` describes as "a local automation account (an AI agent signs in as it through the
cmapi-automation client)" with the name "Onboarding Bot". No group holds it, so no person can join it. A service-account token
is automated by its kind already; the role matters for a bot that signs in as a user account and for a client whose token has
no `preferred_username` (no `profile` scope, `test_review_832_unnamed_client.py`), which reads as kind user.

**One reading of the setting.** `automation_roles_of(identity)` in `claims.py` is now the only place that reads
`identity.automationRoles` with its default. The two readers that wrote `["cmapi-onboarding"]` themselves drifted from the
constant; they and the decision routes now call it.

**The realm sync.** The import runs `--override=false`, so a realm imported before #841 has no bot role. `realm_sync.py`,
`bot_role`, creates the client role on the audience client when it is absent, grants it to each bot client's service account,
and only then takes back `cmapi-onboarding` from that account, so the account holds onboarding's permissions at every moment.
It touches no other holder of `cmapi-onboarding`. The take-back changes nothing the bot may do (the two roles grant the same),
and brings the account to what the import now describes: the CRC proof checks that `GET /api/v1/me` lists the bot role alone.

**An instance's own value is kept.** No code rewrites `identity.automationRoles`. The repository's own instances (the chart's
`values.yaml`, `environments/crc` and `environments/kind`, the examples, the reference instance) name `[cmapi-automation]`.
docs/18, "Upgrading to the bot role", tells an operator to give each bot the role before the upgrade, how to list who holds
which role in Keycloak, a SQL query for the accounts cmapi has read as automated by a role, and what to check after.

## What changed

- Code: `core/identity/claims.py` (default, `automation_roles_of`), `core/authz.py` (the role), `core/pipeline.py`,
  `core/rejections.py`, `routers/requests.py` (the one reader), `core/identity/checks.py` (docstring),
  `tools/realm_sync.py` (`bot_role`).
- Realm: `deploy/helm/cmapi/templates/keycloak-realm.yaml`, `deploy/manifests/environments/crc/realm/10-realm-import.yaml`,
  `examples/cmapi-sso/realm/ephico2real.yaml`, `examples/local/keycloak_setup.py`.
- Configuration: every shipped `instance.yaml` and `values.yaml` name `[cmapi-automation]`.
- Proofs: `deploy/crc-proof.sh` wants the bot role alone on the automation token; `deploy/tests/crc-scripts-test.sh` stops it on
  `cmapi-onboarding`; `deploy/tests/realm-test.py` checks both bot service accounts on a real Keycloak and the sync of a realm
  from before #841.
- Docs: docs/01 (the two paragraphs, "Roles" and "Onboarding and automation accounts"), docs/11, 13, 14, 15, 18, the GLOSSARY,
  the `rbac-identity` figure, and `examples/local`'s README and INSTALL.

## Tests, before and after

Before: main `be723fab` with the new tests copied in (`workbench/cmapi/wt-841-base`). After: this branch. Each file alone.

| File | Before | After |
|---|---|---|
| `tests/service/test_bot_role_841.py` (new) | 8 failed, 1 passed | 9 passed |
| `tests/core/test_identity_metadata.py` | 6 failed, 19 passed | 25 passed |
| `tests/core/test_approvals.py` | 2 failed, 44 passed | 46 passed |
| `tests/core/test_local_person_decides_811.py` | 2 failed, 3 passed | 5 passed |

A before-failure in a core file is either a new test (`test_onboarding_is_a_persons_role`, `test_the_greater_permission_supersedes`,
`test_a_person_with_onboarding_decides`, `test_a_person_with_onboarding_decides_locally`, `test_automation_roles_of_...`) or an
existing #811 test whose bot now holds the bot role, which main does not know. The PR body has every after-run, and the runs
are in `workbench/cmapi/build-841/runs/`.

## Not tested here

- `deploy/tests/realm-test.py` needs a Keycloak in containers; it runs in CI (`ci.yml`), not on this machine, since the brief
  allows no Keycloak to be changed.
- Nothing ran on CRC. The realm sync on CRC's realm (create the role, grant it, take onboarding back) is proven by the realm
  test's old-realm case on Keycloak 26.6.4 in CI, not on RHBK.
- `examples/local/keycloak_setup.py` was not run against a local Keycloak. `examples/local/transcript.txt` and the screenshot
  `kc-09-bot-user-roles.png` were recorded before #841 and still show `cmapi-onboarding`; INSTALL.md says so.
- The portal mockup's AI-agent scenario (`mockups/portal/Main.dc.html`, `mockups/cmapi-flow.html` and the generated
  `cmapi-portal-ui/src/model/logic.generated.js`) still shows `bot-user` with `cmapi-onboarding` and a password: filed as a Low
  defect, #843.

## The coordinator's ruling (2026-12-02)

Reviewer 1: Codex, gpt-6.2-astra xhigh (no test run: its sandbox refused `sysctl`). Reviewer 2: Fable 5.2 (`r2-report.md`). The
coordinator read every production hunk of `final.diff` (`automation_roles_of` refuses a value that is not a list of role names,
and `load_instance` turns that into a refused start; the `authz.py` comment corrected; the local app reads the setting through the
one reader), applied it with `patch -p1 -F0` and found the fourteen files byte-identical to reviewer 2's tree (`cmp`).

| Finding | Ruling |
|---|---|
| R1: a named bot's unexpired token still carries the old role after the migration (High) | Narrowed to a rollout order in docs/18 (grant, wait one token lifetime, 300 s plus 30 s leeway, then roll out the API). No code guard can tell that token from a person the owner decided may decide; a service-account token is refused by #811 whatever it holds; no shipped bot holds an approver role |
| R1: malformed `identity.automationRoles` (High) | Accepted as Medium: the text `cmapi-automation` was read as one role per letter |
| R1: an existing composite role; a group holding the bot role | Rejected as code; one sentence in docs/18 |
| R1: the Keycloak inventory in docs/18; the SQL listing a person who called `:revert` | Accepted, rewritten |
| R2: `inherits: [cmapi-onboarding]` does not carry environments | Fixed in the comment, docs/14, docs/18 and this record |
| R2: docs/13 gave the wrong upgrade order | Fixed: API first, then the realm sync (the chart's post-upgrade order) |
| R2: on existing realms the sync newly grants `svc-payments-ci` `namespaces:create` | Recorded here and in the PR body |
| Low items | Filed as #854 |

Merging main (with #846) into this branch: #846's `approver=me` tests modelled an automation account as one holding
`cmapi-onboarding`. Under this PR the default automation role is `cmapi-automation`, so the coordinator changed those fixtures
(`tests/core/test_approver_me_840.py:33`, `tests/service/test_approver_me_840.py:65,71`) to the bot role; their meaning is
unchanged. On the merged tree: `test_bot_role_841.py` 14, `test_approver_me_840.py` 10 and `test_person_decides_811.py` 6 passed;
core `test_identity_metadata`, `test_approvals`, `test_approver_me_840` and `test_render_listquery_config` 133 passed. The first of
these runs started at load 17.8, above the gate of 16 (coordinator's slip); the reruns waited for it.
