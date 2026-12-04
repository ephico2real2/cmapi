# Reviewer 2 (Fable) on story #24, PR #890 head `0974e60d`: rulings (2026-12-02)

Saved by the coordinator from reviewer 2's hand-back (its own write of this file was refused by the tool). The full code of
every fix and test is in `r2-fixes.patch` (13 files) and `r2-m1-requester-default.patch` (M1, the owner's decision). Sources
fetched 2026-12-02 are in `r2-sources/`. No test was run by reviewer 2 (load never under 16); the CEL was not run on a cluster.

| Finding | Reviewer 1 | Ruling | Severity |
|---|---|---|---|
| A. Issuer mints for any ServiceAccount of a bound namespace | High; hand-kept Role per namespace | Confirmed. Fix changed to a ValidatingAdmissionPolicy on the issuer's TokenRequests | High |
| A. Issuer renews itself | no fix | Confirmed, accepted and recorded (as #398 did for the reader) | Medium, accepted |
| B. Prod not refused by default | High; hard-code prod off | Confirmed in part. Fix: the prod profile's override only | Medium |
| C. Granted expiry not bounded | Medium | Confirmed. Fix adds the 60 s CLOCK_SKEW allowance; empty audiences refused | Low |
| D. Any audience accepted | Medium; refuse all custom audiences | Fact confirmed, fix refused; the allowlist stays deferred (D7, Vault use) | Low, accepted |
| E. Insecure TLS on both issuer paths | High | Confirmed. Fix kept, plus a log line and retryAfter | Medium as shipped, High where opted in |
| Low: 403 diagnostic | neutral text | Confirmed, extended: the route reads the live Namespace's list first | Low |
| Low: record wording | three corrections | two confirmed, one fixed in code | Low |

## A: design
The RBAC escalation rule (kubernetes.io RBAC, "Restrictions on role creation or update"): creating a Role needs all its
permissions at that scope, or `escalate` on roles. The coordinator's rendered Role would make the deliverer a second
unrestricted minter or give it `escalate` ("users with this right can effectively escalate their privileges", RBAC good
practices). Reviewer 1's hand-kept Role does not follow Git. Chosen: the renderer writes `cmapi.net/token-serviceaccounts`
(sorted names from `serviceaccounts.yaml`, set after the caller's keys) on each Namespace; the baseline policy
`cmapi-issuer-declared-only` matches only the issuer's username and refuses any undeclared name and any workload token over
86400 s; its own renewal in `cmapi-system` is exempt. Premises read in release-1.31 source (TokenRequest passes validating
admission; `request.name` is the ServiceAccount; `namespaceObject`; `reason: Forbidden` gives 403; OpenShift project admins
cannot change namespace annotations). Weakness: it narrows the grant, so a cluster with the ClusterRole and no policy is as
PR #890 is; held by shipping the policy in the same baseline file before the grant (a new ClusterRole of this PR).
Follow-on: add the key to each `metadata-keys*.yaml` `system:` list; regenerate the Kyverno bundle (a cluster must hold it
before cmapi writes the key); update example namespace files and pinned tests; docs/02, 13, 20, glossary; the kind proof.

## What reviewer 1 missed
- **M1 (High in a shared environment; the owner's decision):** `cmapi-requester` holds `serviceaccounts:token` by default and
  issuance is direct (no approval), with no team scopes (docs/01), so any requester can mint a token of another team's
  ServiceAccount. Recommended: remove it from the requester default; operator and admin keep it; a site can grant it.
- **M2:** reviewer 1's C bound had no clock allowance.
- **M3 (Low, fixed in A):** the route now reads `serviceaccounts.yaml` only, as the renderer does.
- **M4 (Medium for the record):** the deliverer's `bind` now binds a ClusterRole that grants token creation; one clause of
  `cmapi-deliverer-managed-only` admitted `roleRef.name == "cmapi-token-issuer"` without `roleRef.kind`; fixed in the CRC copy
  and the chart.
- **M5 (High, closed by A):** cmapi's 86400 s ceiling does not bind a stolen issuer token; the policy does.
- The record: both reviews are dated 2026-12-02 and read the implemented head, so criterion 3's "before this story starts" was
  not met literally.

## Kind proof (not run)
In the hand-back; to be added to `deploy/kind-test.sh` by the author.
