# Deploying cmapi on CRC (Wave 1)

This is the runbook for the first deployment of cmapi on CRC (OpenShift Local), issue #94. Follow it from the top, in order, in one bash. It is interim: `oc apply` by hand, with the image in CRC's internal registry by digest. Argo CD on CRC is planned for Wave 5. The owner’s decision on adoption of the existing folders is pending. In CRC’s current `delivery.mode: apply`, the bot writes the request branch to `ephico2real2/cmapi-cluster-configs`. For a create or change, the worker applies the approved branch folder and confirms it before merging. A delete merges first (#286). See [The full request flow](#the-full-request-flow).

**CRC is shared.** Other projects' realms live on the same Keycloak, which has one instance. The owner's requirement (2026-11-06): the other realms must not be affected, `inkcast` and `corp` must not be deleted, and a restart must not bleed long. So each step below has a stop. A stop means stop and report: no retry and no workaround.

**Status of this document.** CRC run 50c proved the cluster-onboard smoke test and a live token (#26, #24). Its guard stop still stands (decision 46). The [original proof gaps](#not-proven-before-the-run) describe the state before the first walk. The decisions and their reasons are in [`docs/reviews/2026-11-06-wave1-design/README.md`](reviews/2026-11-06-wave1-design/README.md).

cmapi targets **OpenShift 4.18 and later** on the hub and onboarded OpenShift clusters. The [compatibility audit](reviews/2026-11-26-issue-727/README.md) compares 4.18 source with the 4.23 development branch and documentation through 4.22. The only live OpenShift evidence is CRC 4.22.14. Intermediate releases and future releases have no independent deployment qualification here. Certified bundle metadata lists CloudNativePG 1.30.1 and 1.30.2 for 4.18–4.22. CRC ran 1.30.1. The 4.20–5.0 listing belongs to 1.31.0-rc1, which cmapi has never run. A production CNPG combination for 4.23 remains unverified. Alternatively, disable `database.cnpg.enabled` and configure an [existing PostgreSQL](12-existing-postgresql.md). Community Kyverno v1.20 covers Kubernetes 1.34–1.37. For 4.18 (Kubernetes 1.31), use `instance.policy.engine: none` to run without the Kyverno bundle and reports, or establish support separately for the chosen operator.

## What this adds to CRC

| Where | What |
|---|---|
| Namespace `cmapi` (exists, holding `cmapi-ldap-bind`) | A label, the workloads, the front door, the database, Routes `cmapi` and `cmapi-mockup`, the monitoring objects (ServiceMonitors, PrometheusRule `cmapi`, PersesDatasource `cmapi-thanos` and the eight PersesDashboards of `docs/17`, "The dashboards"), image streams `cmapi` and `cmapi-portal` (each tag imported from GHCR by digest, step 5), Secret `cmapi-ldap-test-users` (one password per test user). Secrets `cmapi-git-bot` and `cmapi-git-bot-ssh`, and ConfigMap `cmapi-git-bot-known-hosts`, the bot account's credentials, and Secret `cmapi-ghcr-pull`, the read-only GHCR credential, are the owner's: [steps 3 and 4 below](#steps-only-the-owner-can-take) |
| Namespace `cmapi-imports` (new) | The imports reader Role, Secret `cmapi-cluster-crc` (the reader's import), Secret `cmapi-issuer-crc` (the token issuer's import, #895) |
| Namespace `cmapi-system` (new) | ServiceAccount `cmapi-reader`. ServiceAccount `cmapi-issuer`, the token issuer of `POST .../serviceaccounts/{sa}/tokens` (#24), and Role and RoleBinding `cmapi-issuer-renew`: `create` on `serviceaccounts/token` named `cmapi-issuer` alone, so the worker renews the issuer's import with the issuer's own token |
| Cluster, the token issuer (#24, #895) | ClusterRole `cmapi-issuer`: `create` on `serviceaccounts/token` and nothing else, bound by no step of the run; each namespace a request delivers binds it there alone (below). ValidatingAdmissionPolicy and binding `cmapi-issuer-declared-only`, created before the ClusterRole, which refuse the issuer a token for a ServiceAccount the Namespace's annotation `cmapi.net/token-serviceaccounts` does not list, a token bound to an object, or one over 86400 seconds. Each labelled `app.kubernetes.io/part-of: cmapi`, which the rollback checks. From `examples/baseline/cmapi-issuer-rbac.yaml`, step 7 |
| Cluster | ClusterRole and ClusterRoleBinding `cmapi-reader`: `get, list, watch` on namespaces, resourcequotas and limitranges, `get, list, watch` on nodes for the Capacity tab's allocatable and zones (#302; without it the tab shows "nodes not readable" and the commitment against the simulated size only), `list` on pods and persistentvolumeclaims, and `get, list, watch` on Kyverno's `policyreports`, `clusterpolicyreports` and `validatingpolicies` for the Policies tab (#302). CRC runs Kyverno v1.20.0 since 2026-11-17 (chart 3.10.0, namespace `kyverno`, its webhooks scoped to `cmapi.net/managed=true`), and until its bundle is applied ("Kyverno", below, #428) none of cmapi's policies is on it: the tab shows CRC **off the bundle**, Bundle running "31 missing", Policies ready "0 / 31", the cluster's counts 0 (Kyverno answers and has no result of the bundle), and "—" for each policy's counts, since none runs there. Without this rule the tab shows "no access to the reports". All of this holds while CRC's discovery serves `wgpolicyk8s.io/v1alpha2` (`GET /apis/wgpolicyk8s.io/v1alpha2` as `cmapi-reader`, the request of the API's own probe, which the CRC proof makes: it stops when the group or either report kind is not served, and records whether `openreports.io` is); a Kyverno that writes only `openreports.io` reports reads as "Kyverno not installed" until that group is read (deferred by the arbitration). ClusterRole and ClusterRoleBinding `cmapi-deliverer` for the worker's ServiceAccount, and ValidatingAdmissionPolicy and binding `cmapi-deliverer-managed-only`, which contain it (step 7) |
| Namespace `openshift-monitoring` (the platform's) | Role and RoleBinding `cmapi-reader-thanos-route`: `get` on Route `thanos-querier` alone, so the reader finds the Thanos Querier (`capacity/thanos.py`). RoleBinding `cmapi-reader-metrics-api` of the platform's own Role `cluster-monitoring-metrics-api`, the Role that OpenShift 4.18 and 4.22 name for Thanos Querier API access, so the reader's token may query it (#310, `capacity.yaml` `usage.source: thanos`). Role and RoleBinding `cmapi-reader-grant-check`: `create` on `localsubjectaccessreviews` in `openshift-monitoring` alone, so cmapi's import check can ask whether the reader holds the two without `system:authenticated` (#724). Not `cluster-monitoring-view`, which is bound cluster-wide. Step 7; the sources are in [`docs/reviews/2026-11-26-crc-usage-thanos/`](reviews/2026-11-26-crc-usage-thanos/README.md) |
| Cluster, per request | Each namespace a request delivers, labelled `cmapi.net/managed=true`, with its ResourceQuota, its two LimitRanges `<ns>-limits-cpu` and `<ns>-limits-memory`, and RoleBinding `cmapi-issuer` of the token issuer (#24; `cmapi-token-issuer`, inert, before it), and the Namespace's annotation `cmapi.net/token-serviceaccounts`. A delete request removes it, after an operator's `POST /api/v1/admin/prune:confirm` |
| GitHub `ephico2real2/cmapi-cluster-configs` | The bot's branches, pull requests, commit statuses `cmapi/check` and merges under `clusters/CRC/namespaces/`. The repository's own Actions report `ci/kubeconform` and `ci/kyverno` |
| Namespace `keycloak` | Secret `cmapi-realm-secrets`, and `KeycloakRealmImport cmapi`, deleted once Done |
| Keycloak | Realm `cmapi`, with guesses limited (a temporary lockout, in this realm alone) and its default `admin-cli` client off, so no client takes a person's password without a secret. Creating any realm also adds a client `cmapi-realm` to `master` (measured). That is the one known change outside realm `cmapi` |
| LDAP (namespace `ldap-testing`) | The ten `app-cmapi-rbac-*` groups and 13 `cmapi.<role>` test users. It removes the ten old `cmapi-*` groups, each by its full `dn`. No other entry changes: steps 9 and 10 fail if one does |

The realm reads LDAP through the read-only `cmapi-ldap-bind`, and only the test users. See [`docs/11`](11-existing-identity-services.md).

**One host for the instance (#226).** `https://cmapi.apps-crc.testing` is the front door: nginx in the `cmapi-portal` image serves the portal at `/` and passes `/api/v1`, `/docs`, `/redoc`, the OpenAPI document and the problem pages to the API pods. The API has no Route of its own, and only the front door's pods reach its port. The CLI, the SDK and `/docs` use the same host. The standalone mockup stays on `https://cmapi-mockup.apps-crc.testing`, served by the same front door. The decisions are in [`docs/reviews/2026-11-14-issue-226/README.md`](reviews/2026-11-14-issue-226/README.md).

## Before the run

### What must already be there

| What | How to check, read-only |
|---|---|
| `oc`, `podman` (kind's provider; nothing is built on the Mac, #545), `kind`, `python3` with PyYAML for `deploy/release-crc.sh`, `curl`, `openssl`, `git` on the Mac | `command -v oc podman kind python3 curl openssl git && python3 -c 'import yaml'` |
| `oc` logged in as kubeadmin on CRC. If the session has expired, `oc login -u kubeadmin https://api.crc.testing:6443` and type the password at the prompt, never with `-p` | `oc whoami --show-server; oc config current-context` |
| A clean checkout of the merged commit | `git status --porcelain` prints nothing |
| No kind cluster, and none during the run | `KIND_EXPERIMENTAL_PROVIDER=podman kind get clusters` |
| CloudNativePG 1.30.1, the certified bundle from `certified-operators` (listed for OpenShift 4.18 to 4.22; #727) | `oc get crd clusters.postgresql.cnpg.io -o name` |
| Namespace `cmapi`, with Secret `cmapi-ldap-bind` in `cmapi` and `keycloak` | `oc get secret cmapi-ldap-bind -n cmapi -o name; oc get secret cmapi-ldap-bind -n keycloak -o name` |
| The bind user can read `ou=People` and `ou=Groups`, and the gate group `app-ssb-autobahnusers` exists | Step 9 reads both before it writes |

### Read-only facts, as read on 2026-11-06

The coordinator read these from CRC. Read them again if much time has passed.

| Question | Answer | Command |
|---|---|---|
| Does RHBK serve `spec.resources` on an import? | Yes. The field's text says "inherited from the Keycloak CR", while the Job measured there requests the operator's 1,700 Mi, so step 15's server dry run is the real check | `oc explain keycloakrealmimport.spec.resources --api-version=k8s.keycloak.org/v2beta1` |
| Can cmapi's pods reach Keycloak? | Yes. `keycloak-network-policy` allows 8443 and 9000 from anywhere | `oc get networkpolicy -n keycloak -o name` |
| Will federation work over this path? | Likely: `corp` uses the same `ldaps://ldaps-ldap-testing.apps-crc.testing:443`, `useTruststoreSpi: always`, `uid`, `inetOrgPerson`, and the truststore `ldap-root-ca` is on the Keycloak CR | `oc get keycloak keycloak -n keycloak -o jsonpath='{.spec.truststores}{"\n"}'` |
| How does the backup sign in? | `postgres-0` runs `registry.redhat.io/rhel9/postgresql-16:latest`, container `postgres`, with `POSTGRESQL_USER`, `POSTGRESQL_PASSWORD`, `POSTGRESQL_DATABASE` from Secret `keycloak-db`, read inside the pod. `pg_dump` and `pg_restore` 16.15. Limit 512 Mi, using 52 Mi | `deploy/crc-backup.sh --inspect`: names and sources, never a value |
| Can a test sign in through LDAP? | Only as a `cmapi.<role>` test user, made in step 9. No real person's password is available (`ldap-structure` holds five hashes and one value that was not printed, #35), and the realm cannot read a real person | Below |

### Steps only the owner can take

The first two are for the Chrome proofs of step 23, and neither blocks the steps before it. The third comes before step 11, and the fourth before step 5.

**1. Trust the two CAs in the login keychain.** Chrome refuses these sites otherwise, and clicking through a warning would be TLS verification off. Neither `LDAP Enterprise Root CA` nor `ingress-operator` is on this Mac (measured with `security find-certificate -c`), and macOS asks for a password to add one, which is why this is the owner's step.

Only `CA:TRUE` certificates are trusted, never a site's own. `default-ingress-cert`'s bundle holds the `*.apps-crc.testing` site certificate first and its CA second (measured, #109), so step 1 of the run writes each CA to its own file and leaves the site certificate out. Trusting that as a root would pin one site, and it would not be what signs the next one.

| File, from step 1 | Certificate | SHA-1, measured on 2026-11-06 |
|---|---|---|
| `keycloak-ca.pem` | `CN=LDAP Enterprise Root CA`, `CA:TRUE` | `58E4A0F4B51C06119EA25526330BEA85885B0FD8` |
| `ingress-ca.pem` | `CN=ingress-operator@1789448506`, `CA:TRUE, pathlen:0` | `C016211CBBB5CD072C3FFAC433221C38D1374E05` |

After step 1 of the run, in a bash with `$RUN` set. A fingerprint that differs means the CA changed: stop and report. It adds nothing.

```bash
# Each file: exactly one certificate, a CA, with the fingerprint above. A second CA trusted by mistake is one more thing that can mint for any site.
trust_ca() {
  local pem=$1 want=$2 text got
  [ "$(grep -c 'BEGIN CERTIFICATE' "$pem")" = 1 ] || { echo "STOP: $pem does not hold exactly one certificate"; return 1; }
  text=$(openssl x509 -in "$pem" -noout -text | awk '/X509v3 Basic Constraints/ { getline; print }')
  case "$text" in *CA:TRUE*) ;; *) echo "STOP: $pem is not a CA"; return 1;; esac
  got=$(openssl x509 -in "$pem" -noout -fingerprint -sha1 | sed 's/.*=//; s/://g')
  [ "$got" = "$want" ] || { echo "STOP: $pem is $got, not $want"; return 1; }
  security add-trusted-cert -r trustRoot -p ssl -k ~/Library/Keychains/login.keychain-db "$pem"
}
trust_ca "$RUN/keycloak-ca.pem" 58E4A0F4B51C06119EA25526330BEA85885B0FD8
trust_ca "$RUN/ingress-ca.pem" C016211CBBB5CD072C3FFAC433221C38D1374E05
```

Take them out when Wave 1's screenshots are done. Each CA can mint a certificate for any site, and both keys live on a test cluster. The trust setting comes off first: deleting only the certificate would leave the setting behind.

```bash
security remove-trusted-cert "$RUN/keycloak-ca.pem"
security delete-certificate -Z 58E4A0F4B51C06119EA25526330BEA85885B0FD8 ~/Library/Keychains/login.keychain-db
security remove-trusted-cert "$RUN/ingress-ca.pem"
security delete-certificate -Z C016211CBBB5CD072C3FFAC433221C38D1374E05 ~/Library/Keychains/login.keychain-db
```

**What the trust may not fix.** Measured on 2026-11-06: Keycloak's site certificate has no Extended Key Usage, so macOS's own `security verify-cert -p ssl` refuses it (`Invalid Extended Key Usage for policy`), while the ingress site certificate has `TLS Web Server Authentication` and passes. Chrome's result is not yet measured, so whether Chrome accepts Keycloak's sign-in page is the first thing this step shows. If it refuses, report it: the Chrome proofs that sign in are then not done, and clicking through is still not an answer. Not measured: this Mac's trust has not been changed.

**2. Sign in once as `cmapi.requester`,** in Chrome, with the password from the clipboard, so that it reaches nobody else and no screen. See [The issue's proofs](#the-issues-proofs).

**3. The bot account's credentials, before step 11.** The step-by-step guide, with rotation and troubleshooting, is [`docs/19`](19-setup-connections-to-git.md). cmapi writes through the Git protocol, and opens and merges the PR through the host's API (#286). The identity on every host is one machine user account, `cmapi-git-bot` (the owner's decision of 2026-11-15): its SSH key does the Git transport, and its API token does the PR. So every push and every PR is authored by `cmapi-git-bot`, and the commits name it, with `instance.git.commitEmail`.

| Object | Kind | Keys | Mounted in | For |
|---|---|---|---|---|
| `cmapi-git-bot` | Secret, Opaque | `token` | api and worker | The host API: the PR, its state, the merge, and the API process's reads. Git over HTTPS also uses the token when configured. CRC uses SSH |
| `cmapi-git-bot-ssh` | Secret, `kubernetes.io/ssh-auth` | `ssh-privatekey`, optional `ssh-publickey` | worker only | Git over SSH. An ed25519 key with no passphrase; cmapi refuses an encrypted or unparseable key, or an `ssh-publickey` that is not its own, at start, and logs the key's fingerprint |
| `cmapi-git-bot-known-hosts` | ConfigMap | `known_hosts` | worker only | The Git host's keys, every type it publishes. An SSH host not listed is refused, and nothing is ever added |

The mounts are folders (`components/cmapi/30-worker.yaml`), so a rotation reaches the pod with no restart: to rotate a host key, add the new one, then remove the old one. The SSH user is `git` (`git@github.com`): the key selects the account.

**CRC: SSH since 2026-11-15.** The owner added the bot's SSH key, so CRC's `instance.git.url` is `git@github.com:ephico2real2/cmapi-cluster-configs.git` (`environments/crc/20-config.yaml`). Git uses Secret `cmapi-git-bot-ssh` and ConfigMap `cmapi-git-bot-known-hosts`, and no longer sees the API token, which stays for the PR. How to make the key and switch: [`docs/19`](19-setup-connections-to-git.md), sections 3 to 5.

**The token, on GitHub.** The machine user `cmapi-git-bot` with write access to `ephico2real2/cmapi-cluster-configs`, and its fine-grained personal access token: repository access **only** that repository, and these repository permissions:

| Permission | Access | For |
|---|---|---|
| Contents | Read and write | `git fetch` and `git push` over HTTPS, and the API process's reads of a folder |
| Pull requests | Read and write | Opening, reading, merging and closing the PR, and its comments |
| Metadata | Read | Every call (GitHub sets it) |
| Actions | Read | Host CI (`instance.git.hostChecks: true`, CRC's setting since #60): the workflow jobs `ci/kubeconform` and `ci/kyverno` of the PR head |
| Commit statuses | Read and write | Posting `cmapi/check` on the PR head |

No Checks permission: a fine-grained token has none, and cmapi does not use the Checks API (BUG-69, #279). A token made before #60 lacks Actions and Commit statuses: add both before the worker runs with `hostChecks: true`, or every request fails at `pr_checks` with a 403. GitHub allows one machine user for automation ([Managing deploy keys](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/managing-deploy-keys), "Machine users", read on 2026-11-15).

To make the token, signed in as `cmapi-git-bot`:

1. Open <https://github.com/settings/personal-access-tokens/new>.
2. **Token name:** `cmapi-crc`. **Resource owner:** `ephico2real2`. **Expiration:** 30 days, or whatever you prefer.
3. Under **Repository access**, choose **Only select repositories**, then pick `ephico2real2/cmapi-cluster-configs`.
4. Under **Repository permissions**, set **Contents** and **Pull requests** to Read and write. **Metadata** → Read-only is set by GitHub.
5. Click **Generate token** and leave the page open. GitHub shows it only once.

Run this command from the repository's root in **Terminal.app**, because it prompts. When the hidden prompt appears, type the token, or copy it from GitHub and paste it at that prompt, then press Return. Input is invisible. The script sends the token to the Secret on stdin: on no command line, in no process's argv, in no shell history and on no screen. It stops on an empty token, an `oc` login failure, or an existing Secret; for an existing Secret it prints the delete command to use before rerunning.

```bash
python3 deploy/owner-secret.py git-bot
```

**The SSH key, when it is added.** An ed25519 key with no passphrase, its public key added to the `cmapi-git-bot` account's SSH keys, and GitHub's host keys checked against the fingerprints GitHub publishes (<https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints>):

```bash
ssh-keygen -t ed25519 -N '' -C cmapi-git-bot -f ./cmapi-git-bot
oc create secret generic cmapi-git-bot-ssh -n cmapi --type=kubernetes.io/ssh-auth \
  --from-file=ssh-privatekey=./cmapi-git-bot --from-file=ssh-publickey=./cmapi-git-bot.pub
ssh-keyscan -t ed25519,ecdsa,rsa github.com >./known_hosts    # then compare: ssh-keygen -lf ./known_hosts
oc create configmap cmapi-git-bot-known-hosts -n cmapi --from-file=known_hosts=./known_hosts
rm ./cmapi-git-bot
```

**On each host.** The bot account is the default; a deploy key is the alternative where the host allows writes with one. Read on 2026-11-15 at each source; a row marked *not verified* is not yet checked at its host's documentation:

| Host | Bot account (default): SSH | Bot account: API | Alternative | Source |
|---|---|---|---|---|
| GitHub | the machine user's SSH key | the machine user's fine-grained token: Contents and Pull requests read and write | a deploy key with write access, for SSH ("read-only by default, but you can give them write access"); the API still needs a token | [GitHub, deploy keys](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/managing-deploy-keys) |
| GitLab | the service account's SSH key | the service account's token | a read-write deploy key, made by the service account ("You should use a service account, and create the deploy key with the service account"); or a project access token for the API | [GitLab, deploy keys](https://docs.gitlab.com/user/project/deploy_keys/) |
| Bitbucket Cloud | the bot account's own SSH key | the bot's API token, or a repository access token | none for writes: repository and project access keys are read-only, and workspace keys write to every repository of the workspace | [Atlassian, access keys](https://support.atlassian.com/bitbucket-cloud/kb/difference-between-repository-project-and-workspace-access-keys/) |
| Bitbucket Data Center | the bot user's SSH key | the bot user's HTTP access token | a repository access key with write access | Atlassian's Data Center pages, *not verified* |

On every host `main` is protected, so that only a merged PR changes it: the host enforces "cmapi never pushes to `main`" too. CRC's repository cannot: it is private on GitHub's free plan, which refuses branch protection (#227).

**Upgrading from `cmapi-git`.** Before #286 the token was Secret `cmapi-git`. Nothing migrates it: the owner loads the bot account's new token into `cmapi-git-bot` with the command above, and deletes the old `cmapi-git` by hand (`oc delete secret cmapi-git -n cmapi`): the rollback leaves what the owner made (Rollback, #1044).

Rotate the token before it expires. An expired token causes authenticated host API calls to fail, including calls made while Git transport uses SSH. A refused host response increments `cmapi_git_operations_total{result="refused"}`. Follow the replacement block in docs/19, section 2, including its single rollout restart of the API and worker. Git over HTTPS reads the token file through its credential helper. Step 11 checks that the Secret contains the token key.

**4. A read-only GHCR credential, before step 5.** CI builds both images and pushes them to GHCR (#545), and GHCR makes a package private when it is first published ("When you first publish a package, the default visibility is private", [GitHub, Working with the Container registry](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry), read on 2026-11-21). So CRC needs a credential to read `ghcr.io/ephico2real2/cmapi` and `ghcr.io/ephico2real2/cmapi-portal`: Secret `cmapi-ghcr-pull` in namespace `cmapi`, of type `kubernetes.io/dockerconfigjson`. An import reads it ("During the import process, OKD picks up the secrets and provides them to the remote party", [OKD, Managing image streams](https://docs.okd.io/latest/openshift_images/image-streams-manage.html), read on 2026-11-21), and so does the integrated registry when a pod pulls ("`Local` allows the credentials used to pull this image to be managed from the image stream's namespace", the `TagReferencePolicy` type in [openshift/api `image/v1/types.go`](https://github.com/openshift/api/blob/master/image/v1/types.go), read on 2026-11-21). It is linked to no ServiceAccount: the pods pull from the integrated registry, never from GHCR. `deploy/crc-image.sh` stops when it is missing, and reads only its type.

GHCR takes only a classic token ("GitHub Packages only supports authentication using a personal access token (classic)", the same GitHub page). Signed in as an account that can read both packages:

1. Open <https://github.com/settings/tokens/new>.
2. **Note:** `cmapi-crc-ghcr-read`. **Expiration:** 30 days, or whatever you prefer.
3. Tick **`read:packages`** and nothing else: it reads, and cannot write or delete.
4. Click **Generate token** and leave the page open.

Put the token's account in place of `<github-user>`, then run this command from the repository's root in **Terminal.app**, because it prompts. When the hidden prompt appears, type the token, or copy it from GitHub and paste it at that prompt, then press Return. Input is invisible. As for `cmapi-git-bot`, the script sends the token to the Secret on stdin: on no command line, in no process's argv, in no shell history and on no screen. It stops on an empty token, an `oc` login failure, or an existing Secret; for an existing Secret it prints the delete command to use before rerunning.

```bash
python3 deploy/owner-secret.py ghcr '<github-user>'
```

A new token: `oc delete secret cmapi-ghcr-pull -n cmapi`, then the same command. `crc-image.sh` asks for the Secret even if the packages are later made public.

## The run

Run these in one bash, not zsh, from the repository's root. Keep every output: it goes in `docs/reviews/`, once checked for secret values.

**How a stop works.** Each step is a subshell with `set -euo pipefail`, as in `docs/12`: `set -e` in a terminal's own shell would close it on the first failure, and a pasted `exit` would lose the variables below and leave the next paste running somewhere else. `stopped` writes any failure to `$STOP`. So a stop ends that step, the terminal stays, and every later step refuses at its first line, however much later it is pasted. Keep `; stopped $?` on its own after the `)`: a list such as `( ... ) || stopped` turns `set -e` off inside the parentheses, which is bash's rule.

```bash
RUN=$PWD/deploy/rendered/wave1-run; mkdir -p "$RUN"; R=$PWD/deploy/rendered/crc; STOP=$RUN/stop
G=deploy/crc-guard.py; export CMAPI_CRC_CA=$RUN/crc-ca.pem
stopped() { [ "$1" = 0 ] && return 0; echo "STOP at step $2 (rc $1): report it. No retry and no workaround." | tee -a "$STOP"; return "$1"; }
( set -euo pipefail
  $G gate "$STOP"
  [ -z "$(git status --porcelain)" ]
  git rev-parse --short=10 HEAD                                    # the merged commit
); stopped $? 0
```

### Step 1: the trust file still verifies Keycloak

```bash
( set -euo pipefail
  $G gate "$STOP"
  deploy/crc-trust.sh --check
  deploy/crc-trust.sh --mac-ca "$RUN/crc-ca.pem"
); stopped $? 1
```

**Stops when** `30-trust.yaml` no longer verifies Keycloak: a real TLS handshake against the Route, with that file as the only CA. It reads no Secret. See [If the CA rotates](#if-the-ca-rotates).

### Step 2: this is CRC, and there is room

```bash
( set -euo pipefail
  $G gate "$STOP"
  $G preflight --needs 768 | tee "$RUN/preflight.txt"
  oc adm top node | tee "$RUN/top-before.txt"
  oc get pv -o name >"$RUN/pv-before.txt"
); stopped $? 2
```

**Stops when** the API server is not `https://api.crc.testing:6443`; the context is not `<namespace>/api-crc-testing:6443/kubeadmin`; `oc whoami` is not kubeadmin (`kube:admin` or `kubeadmin`); any kind cluster exists; request headroom minus 768 Mi is under 2 GiB; `keycloak-0` or `postgres-0` is not Ready.

### Step 3: nothing is there that this run did not make

```bash
( set -euo pipefail
  $G gate "$STOP"
  # The rollback keeps cmapi-imports and cmapi-system: each may be there only as an earlier run made it, by its receipt.
  deploy/kind-import/receipts.sh check crc Namespace//cmapi-imports Namespace//cmapi-system
  left=$(oc get clusterrole,clusterrolebinding cmapi-reader --ignore-not-found -o name)
  left+=$(oc get role/cmapi-reader-thanos-route rolebinding/cmapi-reader-thanos-route rolebinding/cmapi-reader-metrics-api -n openshift-monitoring --ignore-not-found -o name)
  left+=$(oc get clusterrole/cmapi-issuer validatingadmissionpolicy/cmapi-issuer-declared-only validatingadmissionpolicybinding/cmapi-issuer-declared-only --ignore-not-found -o name)
  [ -z "$left" ] || { echo "STOP: this run did not make: $left"; exit 1; }
  oc get ns cmapi -o jsonpath='{.metadata.labels}{"\n"}'
); stopped $? 3
```

**Stops when** anything is listed that this run has not made, or namespace `cmapi-imports` or `cmapi-system` is there without the receipt an earlier run recorded when it created it (below, "Receipts"): stop and ask whose it is.

### Step 4: realm `cmapi` does not exist

```bash
( set -euo pipefail
  $G gate "$STOP"
  rc=0; $G issuer || rc=$?
  [ "$rc" = 10 ]
  echo "absent: go on"
); stopped $? 4
```

**Stops on** anything but Keycloak's own 404. A timeout, a certificate failure or a router's 503 is not "absent".

### Step 5: the images, before anything touches Keycloak

```bash
( set -euo pipefail
  $G gate "$STOP"
  IMAGE=$(deploy/crc-image.sh | tail -1)
  PORTAL_IMAGE=$(deploy/crc-image.sh cmapi-portal | tail -1)
  deploy/render.sh crc "$IMAGE" --portal-image "$PORTAL_IMAGE"
  echo "$IMAGE" | tee "$RUN/image.txt"
  echo "$PORTAL_IMAGE" | tee "$RUN/portal-image.txt"
); stopped $? 5
```

**Stops on** a failure of any check in either script. It is finished before any Keycloak step. **It builds nothing on this Mac** (#545): in run 32 this step built both images here, the load went from 11.47 to 28.42, and 58 containers in 42 namespaces restarted. CI's job `images` (`.github/workflows/ci.yml`) built both on the push to `main` of this commit, pushed each to GHCR as `sha-<commit>`, the 10-character commit, labelled `org.opencontainers.image.revision` with it, and attested it by its digest. For each image, `crc-image.sh` checks that Secret `cmapi-ghcr-pull` is there ([owner step 4](#steps-only-the-owner-can-take)), asks GHCR for the tag's digest through CRC's own importer (an `ImageStreamImport` with `import: false`, which changes nothing), and imports that digest, never the tag, with `oc import-image --reference-policy=local`. It stops when the Secret is missing, when GHCR has no image for this commit (CI has not pushed it: `gh run list --commit <commit>`), when the image stream tag does not hold GHCR's digest or is not `Local`, and when either image is labelled with another commit. A tag left from before #545, built on this Mac, holds another digest and is refused with the command that deletes it. Two images, each in its own image stream: `cmapi` (the api, the worker and the realm sync) and `cmapi-portal` (the front door: nginx with the portal's build and the mockup, `cmapi-portal-ui/Containerfile`). `render.sh` takes each by digest only, as `image-registry.openshift-image-registry.svc:5000/cmapi/<name>@sha256:…`: with `referencePolicy: Local` the pods pull through the integrated registry, which reads GHCR with the namespace's Secret.

Who built an image can be checked from any machine signed in to GHCR: `gh attestation verify oci://ghcr.io/ephico2real2/cmapi@sha256:<digest> --repo ephico2real2/cmapi`. Not run yet: the first push to GHCR is the first push to `main` after #545.

### Step 6: the environment

Top-level files only. Never `-R` here: `reader/`, `deliverer/` and `realm/` are applied by name, in their own steps.

```bash
( set -euo pipefail
  $G gate "$STOP"
  for f in "$R/environment/"*.yaml; do deploy/kind-import/apply-in-order.sh --record crc "$f" cmapi-wave1 oc; done
  oc apply --server-side --field-manager=cmapi-wave1 -f "$R/environment/"
); stopped $? 6
```

Writes only to `cmapi` and `cmapi-imports`. Each file goes through `apply-in-order.sh --record` first, in name order, so namespace `cmapi-imports` is created first (`00-namespaces.yaml`): whatever is not there yet is created and its creation recorded, which is what the rollback later deletes it by (Rollback, "Receipts"; #1044). From here to step 21, every `oc apply` of the run has that line before it for the same files; the `oc apply` then changes nothing more, and stays as the run's one way of applying.

### Step 7: the reader, the token issuer, and the worker's one write with its containment

```bash
( set -euo pipefail
  $G gate "$STOP"
  deploy/kind-import/apply-in-order.sh --record crc "$R/environment/reader/00-cmapi-reader.yaml" cmapi-wave1 oc
  deploy/crc-reader-import.sh
  deploy/kind-import/apply-in-order.sh --record crc examples/baseline/cmapi-issuer-rbac.yaml cmapi-wave1 oc
  deploy/crc-issuer-import.sh
  deploy/kind-import/apply-in-order.sh --record crc "$R/environment/deliverer/00-cmapi-deliverer.yaml" cmapi-wave1 oc
  oc apply --server-side --field-manager=cmapi-wave1 -f "$R/environment/deliverer/00-cmapi-deliverer.yaml"
); stopped $? 7
```

**Renewal.** Step 7 writes the first CRC import. The worker then renews it automatically. With the default policy, renewal is due at 80% of the actual issued lifetime, clamped to no earlier than halfway through the lifetime and no later than ten minutes before expiry. This leaves at least ten minutes before expiry for credential propagation. The window is `renewBefore` if set, otherwise `renewBeforePercentage` (default 20) percent of the actual lifetime. If the server grants less than `duration`, an absolute `renewBefore` is replaced by 20% of the actual lifetime. The ten-minute minimum covers the five-minute registry relist plus the scan delay. The worker renews on its next scan. If `cluster_token_renew_failed`, an increase in `cmapi_cluster_token_renewals_total{outcome="failure"}`, or the `CmapiClusterTokenExpiring` alert signals a failure, log into CRC with `oc` and run `deploy/crc-reader-import.sh` again. Use the same token settings as the cluster policy (docs/18: duration at least 20m, renewBefore at least 10m and less than half the duration, or percentage 1–50). The manual fallback prints the expiry and the same renewal deadline that the worker computes; a full seven-day grant at 20% is due at 5.6 days, a one-hour grant at 48 minutes, and a twenty-minute grant at 10 minutes. It is safe to run the fallback while the worker runs. Both writers read the Secret version before issuance. A conflict leaves the newer import in place. The worker rescans automatically. Rerun the fallback if recovery is still needed. The script refreshes only CRC's reader import. The token issuer's import is renewed the same way, by the same policy, and `cluster_token_renewed` and `cluster_token_renew_failed` name it with `identity=system:serviceaccount:cmapi-system:cmapi-issuer`; its manual fallback is `deploy/crc-issuer-import.sh`, with the same token settings.

**The token issuer (#24, #895).** `POST .../serviceaccounts/{sa}/tokens` mints with an identity of its own, never the reader's (docs/02, "The token issuer"). Step 7 lays it down after the reader's import: `examples/baseline/cmapi-issuer-rbac.yaml`, the file every cluster's baseline applies, as it is (the ServiceAccount `cmapi-issuer`, the policy `cmapi-issuer-declared-only` before the ClusterRole `cmapi-issuer` it narrows, and `cmapi-issuer-renew`), one document at a time by `deploy/kind-import/apply-in-order.sh`, which stops at the first one refused: `oc apply -f` of the whole file would go on past a refused policy and create the ClusterRole all the same ("errs = append(errs, err)", `ApplyOptions.Run`, kubectl release-1.35), and "at least a `ValidatingAdmissionPolicy` and a corresponding `ValidatingAdmissionPolicyBinding` must be defined for a policy to have an effect" ([Kubernetes, Validating Admission Policy](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/)). It is applied from `examples/`, not copied into `environments/crc/`, because CRC needs all of it, unlike the reader's file, which CRC cuts: one file, so the policy that narrows the issuer cannot differ between CRC, kind and every other cluster. Then `deploy/crc-issuer-import.sh`, which writes Secret `cmapi-imports/cmapi-issuer-crc`: labelled `cmapi.net/secret-type: token-issuer` and `cmapi.net/cluster-id: CRC`, annotated `cmapi.net/managed-by: cluster-baseline` and `cmapi.net/token-expires-at`, with one key, `token`, a TokenRequest token of `cmapi-system/cmapi-issuer` for the same duration as the reader's. It holds no connection: cmapi sends it only to the `apiUrl` and CA of `cmapi-cluster-crc`. The token goes from `oc create token` to `oc apply -f -` through pipes and shell memory, as the reader's does; `import-secret.py --issuer` refuses a token whose subject is not the issuer's. Without the import, each issuance answers 422 `token-issuer-not-imported`.

The ClusterRole grants nothing until a RoleBinding names it, and no step binds it: each namespace a request delivers carries the RoleBinding `cmapi-issuer` in its folder (`token-issuer-rolebinding.yaml`), so the issuer mints only where cmapi manages the namespace. RBAC refers to the TokenRequest as the subresource `serviceaccounts/token` with the verb `create` (the API's `POST /api/v1/namespaces/{namespace}/serviceaccounts/{name}/token`, "create token of a ServiceAccount"), and "a RoleBinding can reference a ClusterRole and bind that ClusterRole to the namespace of the RoleBinding" ([Kubernetes, RBAC](https://kubernetes.io/docs/reference/access-authn-authz/rbac/)). Only the issuer's own renewal names a ServiceAccount, by `resourceNames: [cmapi-issuer]` in `cmapi-issuer-renew`, which RBAC allows for a subresource: "the **create** limitation applies only to top-level resources, not subresources". The ClusterRole is one for every managed namespace, so it names no ServiceAccount: narrowing the grant by `resourceNames` would take a Role per namespace, which the deliverer could write only holding that permission itself or `escalate` (docs/02, "The token issuer"). So `cmapi-issuer-declared-only` narrows it: it refuses the issuer every ServiceAccount the Namespace's annotation `cmapi.net/token-serviceaccounts` does not list, every workload token bound to an object, and every one over 86400 seconds. Bound, because the API server extends a Pod-bound token asked for 3607 seconds up to a year when `--service-account-extend-token-expiration` is on, its default ("If this flag is enabled, admission injected tokens would be extended up to 1 year", [kube-apiserver](https://kubernetes.io/docs/reference/command-line-tools-reference/kube-apiserver/)), while the answer's `expirationTimestamp` still says the seconds asked for (`pkg/registry/core/serviceaccount/storage/token.go`, release-1.35); an unbound token is never extended past them, only shortened to `--service-account-max-token-expiration`. cmapi asks for unbound tokens alone. Whether OpenShift 4.18 turns the extension off is not read here: the policy holds either way. The bundle that knows that annotation must be applied first ("cmapi's policy bundle on CRC" below): cmapi writes the annotation on every namespace it delivers from #24 on, and the dev bundle before #24 does not admit the key. A namespace delivered before #24 carries neither the annotation nor the RoleBinding until its next change, and its issuance answers 422 `token-issuer-not-bound` until then. Any change counts: a change of the namespace, or a ServiceAccount, grant or metadata request in it, writes both (`token_issuer_file` in `core/render/manifests.py`, #1103), so the ServiceAccount request that makes the account also binds the issuer.

The cluster may grant less than the duration asked for: `expirationSeconds` "is the requested duration of validity of the request. The token issuer may return a token with a different validity duration so a client needs to check the 'expiration' field in a response" (`k8s.io/api` `authentication/v1/types.go`, release-1.31), and `kubectl create token --duration` says "The server may return a token with a longer or shorter lifetime". So the script records the token's own expiry, never the request, and refuses a token whose lifetime is longer than it asked for, as the reader's does.

**Stops when** CRC cannot supply the API CA or issue either token within the requested duration, the issuer's token names another ServiceAccount, a Secret at an import's name is not one this baseline wrote (its cluster id, its type, `app.kubernetes.io/part-of: cmapi` and `cmapi.net/managed-by: cluster-baseline`, read in the same GET as its version, before any token is made), either import's apply fails, or the API refuses the admission policy or its binding, before the ClusterRole it narrows. Existing API and worker clients can hold the old credential until their next successful relist. Step 23 retires the legacy Secret after both targets report a connected CRC reader and a positive remaining lifetime for the bounded import.

**The live usage (#310).** `reader/00-cmapi-reader.yaml` also grants the reader its two reads of CRC's Thanos Querier, both in `openshift-monitoring`: `get` on Route `thanos-querier`, whose host `capacity/thanos.py` reads when `clusters.yaml` names no `thanosUrl`, and a RoleBinding of the platform's Role `cluster-monitoring-metrics-api`, which grants `get`, `create` and `update` on `prometheuses/api` named `k8s` in `openshift-monitoring` and nothing else. The Route's kube-rbac-proxy allows exactly that: a `GET` is `get` on that resource (cluster-monitoring-operator, `assets/thanos-querier/kube-rbac-proxy-web-secret.yaml`; read on CRC 4.22.14, 2026-11-26). With them, `capacity.yaml`'s `usage.source: thanos` gives each quota-change plan the namespace's live 14 days and the worker's daily `usage_sweep` its verdicts (docs/18). The query is verified with the import's own trust, `kube-root-ca.crt`, which holds the ingress CA ([the #310 review](reviews/2026-11-25-issue-310/README.md)). Step 23 proves both grants by cmapi's own bindings. The source setting applies to the CRC instance. When the read-only `KIND_CMAPI_TEST` import is connected, its daily sweep also tries Route discovery. With no OpenShift Route on kind, that sweep records a failure and its managed namespaces receive insufficient-data verdicts.

**The reader must hold these grants itself, on every cluster cmapi imports (#724).** A cluster may grant monitoring to every authenticated user, and then a query would work without cmapi's grants. cmapi never counts on such a grant: with `usage.source: thanos`, each import check asks the API server, by a LocalSubjectAccessReview in `openshift-monitoring` for the reader without `system:authenticated`, whether the reader holds `get` on the Route and on `prometheuses/api` `k8s` (`core/registry.py`). That needs the third grant of the file, Role and RoleBinding `cmapi-reader-grant-check`. A missing grant is a finding `usage: missing grant in openshift-monitoring: ...` on `GET /api/v1/clusters`; the cluster stays `connected`, and its usage is unavailable with that finding as the reason until the grant is applied. Every other OpenShift cluster gets the same five objects from the baseline, `examples/baseline/cmapi-reader-rbac.yaml`. Step 23 proves that CRC's import check finds no usage finding.

`deliverer/` is the chart's reviewed design for apply delivery on the hub (`deploy/helm/cmapi/templates/rbac.yaml`), held to it by `test_crc_deliverer_is_the_charts`. ClusterRole `cmapi-deliverer` gives the worker's own ServiceAccount `create`, `patch` and `delete` on the kinds cmapi renders, and `bind` on `cmapi-issuer` (#24) and the reserved `cmapi-token-issuer`, on the ClusterRoles that CRC's `access.yaml` allowlists (`view`, `edit`, `admin`) and those of its SCCs (`system:openshift:scc:nonroot-v2`, `system:openshift:scc:anyuid`), and on Roles (#898): a ServiceAccount grant binds a role the worker does not hold, which RBAC allows only with `bind` on it ([Kubernetes, RBAC, "Restrictions on role binding creation or update"](https://kubernetes.io/docs/reference/access-authn-authz/rbac/#restrictions-on-role-binding-creation-or-update)). A server-side apply that creates an object needs `create` as well as `patch` ([Kubernetes, Server-Side Apply, "Access control and permissions"](https://kubernetes.io/docs/reference/using-api/server-side-apply/#rbac-and-permissions)). RBAC cannot scope `create` to names that do not exist yet, so ValidatingAdmissionPolicy `cmapi-deliverer-managed-only` is what keeps the worker out of every other project: it may touch only a namespace labelled `cmapi.net/managed=true` (read from the old object on an update, so it cannot label one first), never create a reserved name (`default`, `openshift*`, `kube-*`, `cmapi`, `cmapi-system`, `cmapi-imports`, `ocp-*`, `kubernetes-*`), add or change no `kubernetes.io`, `k8s.io` or `openshift.io` key, and write only the RoleBindings cmapi writes: the token issuer's, and a ServiceAccount grant whose subjects are all ServiceAccounts of its own namespace and whose role is a Role of that namespace or one of the allowlisted ClusterRoles. `cluster-admin`, any other ClusterRole, a user, a group, another namespace's ServiceAccount and a ClusterRoleBinding stay refused; `deploy/tests/deliverer-policy-test.sh` measures each case as the worker on kind, in CI. The allowlist is `access.yaml` in `20-config.yaml`, the chart's values `access.clusterRoles` and `access.sccs`, and a change to it changes this file too (`test_crc_deliverer_binds_what_crc_access_allows`). The file creates the policy and its binding before the ClusterRole and its binding, so the worker never holds the write without the containment. The api's ServiceAccount gets nothing. Step 23 proves the containment with server dry runs as the worker.

### Step 8: the ServiceAccounts first, with their pull secrets

Admission copies an account's `imagePullSecrets` into a pod when the pod is created, so a pod made before the controller has filled them would never get them (inferred). So wait. The front door runs as the namespace's `default` account, as the chart's does, and pulls `cmapi-portal` from the same registry, so `default` is checked too.

```bash
( set -euo pipefail
  $G gate "$STOP"
  deploy/kind-import/apply-in-order.sh --record crc "$R/components/cmapi/00-serviceaccounts.yaml" cmapi-wave1 oc
  oc apply --server-side --field-manager=cmapi-wave1 -f "$R/components/cmapi/00-serviceaccounts.yaml"
  for sa in cmapi-api cmapi-worker cmapi-jobs default; do
    for _ in $(seq 1 60); do [ -n "$(oc get sa "$sa" -n cmapi -o 'jsonpath={.imagePullSecrets}')" ] && break; sleep 1; done
    [ -n "$(oc get sa "$sa" -n cmapi -o 'jsonpath={.imagePullSecrets}')" ] || { echo "STOP: $sa has no pull secret"; exit 1; }
    echo "$sa: pull secret there"
  done
); stopped $? 8
```

**Stops when** an account has no pull secret after 60 s.

### Step 9: the test users and the new groups in LDAP

```bash
( set -euo pipefail
  $G gate "$STOP"
  examples/cmapi-sso/ldap/apply-test-identities.sh | tee "$RUN/ldap-identities.txt"
); stopped $? 9
```

Before any Keycloak step, because the realm's federation reads these. It writes the ten groups of `cmapi-groups.ldif`, the 13 users of `test-identities.tsv`, and Secret `cmapi-ldap-test-users` in `cmapi`, with passwords only as hashes in LDAP. A second run changes nothing. `docs/11`, "The test users".

**Stops when,** before anything is written: the bind user cannot read `ou=People` or `ou=Groups`; the gate group `app-ssb-autobahnusers` cannot be read; OpenShift's login filter finds nobody, or finds a `cmapi.*` user; a `uidNumber` is held by another entry; an entry with one of these names is not what the script would write, or is a `cmapi.*` user or `app-cmapi-rbac-*` group it does not hold. **Stops when,** after: a digest of every other entry's name and non-password attributes under `ou=People` and `ou=Groups` moved; the gate's members moved; the bind user cannot read the 10 groups and 13 users, or can see a hash; a user cannot sign in to LDAP with the Secret's password. A stop after the write leaves what it wrote, and `apply-test-identities.sh --remove-test-identities` takes exactly that away.

### Step 10: the ten old groups out of LDAP

```bash
( set -euo pipefail
  $G gate "$STOP"
  examples/cmapi-sso/ldap/apply-test-identities.sh --remove-old-groups | tee -a "$RUN/ldap-identities.txt"
); stopped $? 10
```

Each by its full `dn`, from a list in the script: no filter, no `-r`, and it takes no name from outside. A look-alike such as `cn=cmapi-other` stays.

**Stops when** a new group or test user is not there, or is not what step 9 writes; an old name holds anything but a `groupOfNames`, before it deletes any; the digest of everything else moved. A real person who was a member loses `memberOf` for those groups if the server's overlay tracks `member`, which is the removal itself and is left out of the digest. Nothing puts these groups back: the rollback does not. If the listed new entries differ, stop and report their DNs to the directory owner. Have the owner review extra attributes and their ownership before any retry; do not strip attributes or delete entries to force migration.

### Step 11: the Secrets

```bash
( set -euo pipefail
  $G gate "$STOP"
  deploy/secrets.sh --issuer https://keycloak.apps-crc.testing/realms/cmapi --ca-file "$CMAPI_CRC_CA" --test-users --record crc
  [ "$(oc get secret cmapi-git-bot -n cmapi -o 'go-template={{if .data.token}}present{{end}}' 2>/dev/null)" = present ] || { echo "STOP: Secret cmapi-git-bot has no token: the owner's step 3"; exit 1; }
); stopped $? 11
```

This writes `cmapi-realm-secrets` in `keycloak`, by name, and `cmapi-keycloak`, `cmapi-keys` and `cmapi-test-users` in `cmapi`, and checks that the owner's `cmapi-git-bot` holds a token, reading no value out. `--record crc` keeps the uid of each Secret it creates, for the rollback (Rollback, "Receipts"). No read or create of a Secret shows the client's own messages: a client at `-v=8` or above logs the Secret there (#1044, #1145), so a failure says only which Secret could not be read or created. Before minting it asks the realm: a 200 stops it, since a realm exists whose client secrets nobody here knows, and anything but Keycloak's own 404 stops it too. A later run mints nothing, so it does not ask.

### Step 12: the snapshot, and the watch from here to the end

```bash
( set -euo pipefail
  $G gate "$STOP"
  $G snapshot "$RUN/s0.json"
  rm -f "$RUN/watch.log.done"
  nohup $G watch "$RUN/watch.log" "$STOP" "$RUN/s0.json" >"$RUN/watch.out" 2>&1 &
  $G watching "$STOP"
); stopped $? 12
```

**Stops when** a realm does not answer 200, or the watch did not begin. From here the watch runs in the background, with `CMAPI_CRC_CA` exported, and a breach writes `$STOP`. Every later step checks it, and also that the watch is still running and has looked within 120 s: a watch that is killed or hangs writes nothing, and nobody would be looking.

### Step 13: the backup, immediately before the import

```bash
( set -euo pipefail
  $G gate "$STOP"
  deploy/crc-backup.sh
); stopped $? 13
```

**A failed backup stops the run.** See [The backup](#the-backup).

### Step 14: the backup changed nothing

```bash
( set -euo pipefail
  $G gate "$STOP"
  $G snapshot "$RUN/s1.json"
  $G compare "$RUN/s0.json" "$RUN/s1.json"
); stopped $? 14
```

**Stops on** any difference.

### Step 15: the import, alone on the quietest cluster

```bash
( set -euo pipefail
  $G gate "$STOP"
  I=$R/environment/realm/10-realm-import.yaml
  $G headroom --needs 768
  $G check-import "$I"
  rc=0; $G issuer || rc=$?
  [ "$rc" = 10 ]
  oc apply --server-side --dry-run=server --field-manager=cmapi-wave1 -f "$I"
  deploy/kind-import/apply-in-order.sh --record crc "$I" cmapi-wave1 oc
  oc apply --server-side --field-manager=cmapi-wave1 -f "$I"
); stopped $? 15
```

**Stops when** the run is stopped; headroom is under the line; the file names anything but `cmapi`; the realm is not absent; the API refuses `spec.resources`.

If RHBK's Job needs more than the 1 Gi limit, it is killed, the wait in step 16 withdraws it, and the fallback is a pull request deleting the `resources` block: the operator's 1,700 Mi default fits alone at 2,318 Mi left (see [Memory](#memory)).

### Step 16: follow the import

```bash
( set -euo pipefail
  $G import-wait "$STOP" | tee "$RUN/import.txt"
); stopped $? 16
```

| What it sees | Bound | What it does |
|---|---|---|
| Our pod's container not started | 300 s from the apply. An earlier import here waited about 6.5 days | Deletes `KeycloakRealmImport cmapi` by step 15's receipt. Without a matching receipt it stops and prints the command for a person to use after checking |
| The run stopped, not started | At once | The same delete |
| Started, not done | 300 s after start; 79 s measured at this CPU limit | Reports. **Never interrupted** |
| `HasErrors` with a failed pod | At once | The same delete, which stops the Job's further attempts. `HasErrors` alone is not enough: the operator also sets it for an error of its own while a pod runs on (its 26.6.4 source; RHBK's is inferred) |
| A read that fails | Goes on, on what it last knew, to these same bounds | Logged. It does not leave a pending import unfollowed |
| `Done`, realm present | | rc 0, unless the watch stopped the run meanwhile |
| `Done`, realm absent | | Stops |

This step alone starts with no gate, since a stop is what it must act on. It has no bound on a running import, so if it stops without saying `withdrawn` or `Done`, read `oc get keycloakrealmimport cmapi -n keycloak`: an import still there can still start.

### Step 17: nothing else changed, with time for a late restart

```bash
( set -euo pipefail
  $G gate "$STOP"
  oc logs job/cmapi -n keycloak --tail=5 | tee "$RUN/import-log-tail.txt"
  sleep 120
  $G gate "$STOP"
  $G snapshot "$RUN/s2.json"
  $G compare "$RUN/s0.json" "$RUN/s2.json"
); stopped $? 17
```

**Stops on** any difference. 120 s because a restart could lag.

### Step 18: delete the import, keep the realm

The operator's guide says to delete it once the realm is imported. It removes the Job, the pod and the Secret holding the realm's JSON. The realm stays, because no code path in the controller calls Keycloak. Deleting also means it can never start again unattended. It goes by step 15's receipt, with that uid as the delete's precondition: an import of that name someone else made since stops the step and is left (#1153).

```bash
( set -euo pipefail
  $G gate "$STOP"
  deploy/kind-import/receipts.sh delete crc KeycloakRealmImport/keycloak/cmapi
  $G issuer
  echo "realm present"
  $G gate "$STOP"
  $G snapshot "$RUN/s3.json"
  $G compare "$RUN/s0.json" "$RUN/s3.json"
); stopped $? 18
```

**Stops when** the realm is not present afterwards, or on any difference.

### Step 19: the database

```bash
( set -euo pipefail
  $G gate "$STOP"
  $G headroom --needs 672
  deploy/kind-import/apply-in-order.sh --record crc "$R/components/database-cnpg/cluster.yaml" cmapi-wave1 oc
  oc apply --server-side --field-manager=cmapi-wave1 -f "$R/components/database-cnpg/cluster.yaml"
  oc wait cluster.postgresql.cnpg.io/cmapi-db -n cmapi --for=jsonpath='{.status.phase}'='Cluster in healthy state' --timeout=300s
); stopped $? 19
```

**Stops when** the run is stopped, headroom is under the line, or the database is not healthy.

### Step 20: the realm's mutable parts

The user profile, group mappings, read-only LDAP federation and local test users. Without it `employee_id` never reaches a token. One try and no retries: `requireSync` fails the Job when federation read nobody (#96), and `expectUsers` when it read anything but the 13 test users, which is what `usersFilter` lets it read (#110).

The sync runs before the workloads, so the API never serves a realm that is not complete. The Job needs no API and no database. Its trust file is from step 6, its ServiceAccount from step 8 and its Secrets from step 11. An earlier run's Job goes first, by its receipt and with its pods (a delete with `propagationPolicy: Background`, as `oc delete` sends); a Job of that name with no receipt stops the step with the command to delete it by hand (#1153). On a realm that was imported before #184 the sync also sets the client attribute for the header `typ: at+jwt`. This run imports a new realm, which has the attribute from the import. [`docs/15`](15-keycloak-integration.md#the-type-of-an-access-token) gives the order of an upgrade.

**Upgrading to the bot role (#841).** On a realm imported before #841 the sync also creates the client role `cmapi-automation` on `cmapi-nonprod` (log line `bot role cmapi-automation on cmapi-nonprod: created`), grants it to the service accounts of the clients `cmapi-automation` and `svc-payments-ci`, and then takes back their `cmapi-onboarding` (`cmapi-automation: cmapi-nonprod [cmapi-automation] granted, cmapi-onboarding taken back`). It touches no other holder of `cmapi-onboarding`: people keep it. Both clients sign in as service accounts, which cmapi reads as automation with either role, and the new API takes either role for a create. So on an upgrade, roll out the new API before this step: the API from before #841 does not know the bot role, and answers these bots 403 from this step until the new API serves. A bot account added by hand needs the role by hand. [`docs/18`](18-configuration.md#upgrading-to-the-bot-role) says how to find each one before the upgrade and check it after.

```bash
( set -euo pipefail
  $G gate "$STOP"
  deploy/kind-import/receipts.sh delete crc Job/cmapi/cmapi-realm-sync
  deploy/kind-import/apply-in-order.sh --record crc "$R/environment/realm/20-realm-sync.yaml" cmapi-wave1 oc
  oc apply --server-side --field-manager=cmapi-wave1 -f "$R/environment/realm/20-realm-sync.yaml"
  rc=0; oc wait job/cmapi-realm-sync -n cmapi --for=condition=Complete --timeout=600s || rc=$?
  oc logs job/cmapi-realm-sync -n cmapi | tee "$RUN/realm-sync.txt"      # whichever way it ended: the log says why
  [ "$rc" = 0 ]
); stopped $? 20
```

**Stops when** the Job fails, which includes a federation that read nobody, or read anyone but the 13. A failed Job is not Complete, so the wait runs out its 600 s; read the log.

### Step 21: the workloads, the policies first

The two policies go first by themselves: `-R` applies files in name order, `20-api` ahead of `40-networkpolicy`, and "started under the policy" must be true from the first moment. `cmapi-metrics` lets only the front door reach the API's port, and `cmapi-front-door` admits the ingress policy group on the portal port. With CRC's default HostNetwork router, this group includes node addresses.

```bash
( set -euo pipefail
  $G gate "$STOP"
  deploy/kind-import/apply-in-order.sh --record crc "$R/components/cmapi/40-networkpolicy.yaml" cmapi-wave1 oc
  oc apply --server-side --field-manager=cmapi-wave1 -f "$R/components/cmapi/40-networkpolicy.yaml"
  for f in "$R/components/cmapi/"*.yaml "$R/components/portal/"*.yaml; do deploy/kind-import/apply-in-order.sh --record crc "$f" cmapi-wave1 oc; done
  oc apply --server-side --field-manager=cmapi-wave1 -R -f "$R/components/cmapi" -f "$R/components/portal"
  for d in cmapi-api cmapi-worker cmapi-portal; do oc rollout status "deploy/$d" -n cmapi --timeout=600s; done
); stopped $? 21
```

**Stops when** a rollout is not done.

### Step 22: nothing else changed

```bash
( set -euo pipefail
  $G gate "$STOP"
  $G snapshot "$RUN/s4.json"
  $G compare "$RUN/s0.json" "$RUN/s4.json"
); stopped $? 22
```

### Step 23: the proofs

```bash
( set -euo pipefail
  $G gate "$STOP"
  since=$(head -1 "$RUN/preflight.txt" | cut -d' ' -f1)
  CMAPI_PROOF_SINCE=$since deploy/crc-proof.sh "$R" | tee "$RUN/proof.txt"
  echo 'No receipt for the legacy reader Secret. Check its type and ServiceAccount first.'
  echo "  oc get secret cmapi-reader-token -n cmapi-system -o 'custom-columns=TYPE:.type,ACCOUNT:.metadata.annotations.kubernetes\.io/service-account\.name' 2>/dev/null"
  echo 'Only if it is the old cmapi reader token and nothing still uses it, delete it by hand.'
  echo '  oc delete secret cmapi-reader-token -n cmapi-system 2>/dev/null'
); stopped $? 23
```

Then the Chrome proofs in [The issue's proofs](#the-issues-proofs). **Stops at** the first failure. Each call has 15 s, except the
dry-run namespace plan, the API's slowest call, which has as long as the Route gives it: 130 s, `CMAPI_PROOF_PLAN_SECONDS` (#275).

**A restart is the run's from the run's start on (#425).** `CMAPI_PROOF_SINCE` is the time on the first line of step 2's
`preflight.txt`, the run's first record, written before any step writes to the cluster (#157).
A container that restarted before it is printed with its pod, count, last termination's time, reason and exit code, and passes:
no step recreates `cmapi-db-1`, so a restart from before the run would otherwise stop every later run (run 24 stopped here on
one from 15:44:56Z, during the host stall of #157). A container running since that time or later, or not running at all, fails, and
so does any pod that is not Ready. A restart is dated by the container's `state.running.startedAt`, "the time at which the container
was last (re-)started" in the [Pod API](https://kubernetes.io/docs/reference/kubernetes-api/workload-resources/pod-v1/#PodStatus)
(read with `oc explain` on CRC, Kubernetes v1.35.6): `lastState` can be empty, and `restartCount` can go back to 0 after a node
restart. Not chosen: restart counts recorded before the rollout and compared after, which is new state and leans on that count; and
checking only the pods the run rolls, which would pass a database restart the run caused (step 19 applies its cluster). A resume
goes on from step 12, so it keeps step 2's time, and a restart since the run first began still fails. The proof compares the Mac's
clock with the node's; they agreed within the second on 2026-11-18 (`Date` of `https://api.crc.testing:6443/version`).

### Step 24: the end of the watch

```bash
( set -euo pipefail
  $G gate "$STOP"
  $G snapshot "$RUN/s5.json"
  $G compare "$RUN/s0.json" "$RUN/s5.json"
  touch "$RUN/watch.log.done"
  for _ in $(seq 1 90); do case "$(tail -1 "$RUN/watch.log")" in *"watch ended"*) break;; esac; sleep 1; done
  last=$(tail -1 "$RUN/watch.log"); echo "$last"
  case "$last" in *"watch ended rc=0") ;; *) echo "STOP: the watch did not end clean"; exit 1;; esac
  oc adm top node | tee "$RUN/top-after.txt"
); stopped $? 24
```

**Stops on** any difference, or a last line that is not `watch ended rc=0`.

### Step 25: delete the backup

Once the run is verified and the coordinator agrees. It is the owner's term.

```bash
( set -euo pipefail
  $G gate "$STOP"
  deploy/crc-backup.sh --delete
); stopped $? 25
```

## The issue's proofs

| Proof | How | Where |
|---|---|---|
| Admitted under `restricted-v2` and started under the policy | Each pod's `openshift.io/scc`, Ready, no container restarted since the run began (step 2's time; a restart before it is printed with its count, last termination time and reason, and passes, #425), `status.startTime` after its policy's `creationTimestamp`: the api and the worker after `cmapi-metrics`, the front door after `cmapi-front-door` | `crc-proof.sh` |
| The front door answers | `/healthz` 200 through the Route, `curl --cacert`; the front door's `imageID` holds the `cmapi-portal` digest | `crc-proof.sh` |
| `/api/v1/version` names the built commit | Through the front door; equals `git rev-parse --short=10 HEAD`; the api's and worker's `imageID` hold the digest | `crc-proof.sh` |
| Only the API's paths reach the API | `/metrics` and `/readyz` through the Route answer the portal's page (`200 text/html`), never the API's metrics or probe | `crc-proof.sh` |
| The headers are the front door's | The portal's page carries `Strict-Transport-Security`, `X-Content-Type-Options: nosniff` and the portal's `Content-Security-Policy` | `crc-proof.sh` |
| The Route through the policies | A Route that answers proves nothing unless something was blocked. A throwaway namespace's pod must reach a control pod in `cmapi` that no policy selects (made for the proof and deleted after), and must be blocked from the api's port and from the front door's: wget's own `download timed out`, what a dropped connection gives on the probe's image (measured), with the instance answering the router straight after each. A bad address, a refused connection or a failed `oc exec` fails the proof, since none of them says anything about the policy. OVN-Kubernetes's documentation describes a drop, not a reset; the first run measures it, and a reset would stop here to be read. Plain HTTP is redirected | `crc-proof.sh` |
| `/docs` signed in, `GET /api/v1/me` | Open `https://cmapi.apps-crc.testing/docs`, Authorize, sign in as local user `ola`, execute `GET /api/v1/me` with Try it out. Leave Snippets collapsed. Capture only the 200 response body showing her identity. If a bearer token is visible, stop before capturing. Her password goes to the clipboard, never the screen: `oc get secret cmapi-test-users -n cmapi -o 'jsonpath={.data.ola}' 2>/dev/null \| base64 -d \| pbcopy`. `crc-proof.sh` signs in the client `cmapi-automation` with client credentials, and holds the password grant to `unauthorized_client` | Chrome and `crc-proof.sh` |
| Each test user's token through LDAP federation | Signs in each of the 13 as a browser does (`deploy/oidc-login.py`: the authorization code grant with PKCE through `cmapi-docs`), its password from the Secret on stdin and only to Keycloak's login form, and holds its token against `test-identities.tsv`: exactly those groups and roles, and `employee_id` equal to `uidNumber`. `cmapi.noaccess` gets 403 on `/api/v1/clusters`, where `cmapi.viewer` gets 200. Before it, `LDAP full sync: 200` with `added` 13 in the Job's log | `crc-proof.sh` |
| A login through LDAP federation in a browser | The owner signs in to `/docs` as `cmapi.requester`, executes `GET /api/v1/me` with Try it out, leaves Snippets collapsed, and captures only the 200 response body showing `/cmapi/app-cmapi-rbac-requester` and `employeeId` 10102. If a bearer token is visible, stop before capturing. The password goes to the clipboard, never the screen: `oc get secret cmapi-ldap-test-users -n cmapi -o 'jsonpath={.data.cmapi\.requester}' 2>/dev/null \| base64 -d \| pbcopy` | Chrome |
| The portal on the API, one origin | Open `https://cmapi.apps-crc.testing/`, sign in as `cmapi.requester` (the password as above), screenshot of the requests list. DevTools shows the portal's calls to `/api/v1` on the same origin, with no `Origin` preflight and no CSP violation in the console | Chrome |
| The mockup, captioned as static | `https://cmapi-mockup.apps-crc.testing/portal.html`, screenshot captioned "static mockup, no API behind it" | Chrome |
| The database connections | From the server's side, `pg_stat_ssl`: every `cmapi` connection on TLS. From each container's side: the api and the worker connect with `sslmode=verify-full` (#91). The server cannot see whether a client verified it, so both are read. The migrate containers' proof is `kind-test.sh`'s, on kind | `crc-proof.sh` |
| Prometheus scraping | Thanos Querier's Route, the session's token on stdin: `up` for both targets, and `cmapi_cluster_status` connected. No exec into someone else's pod | `crc-proof.sh` |
| The reader reads Thanos, by its own grants | A SubjectAccessReview for `cmapi-reader` with its own groups and without `system:authenticated`: `get` on Route `thanos-querier` is allowed by RoleBinding `cmapi-reader-thanos-route`, and `get` on `prometheuses/api` `k8s` by RoleBinding `cmapi-reader-metrics-api`, each named in the answer's reason. A scope control asks for the same `k8s` permission in `openshift-user-workload-monitoring` and expects refusal. The reader's existing cluster-wide `get namespaces` already satisfies the separate user-workload `/federate` RBAC check. Impersonation (`--as`) always adds `system:authenticated`, and a cluster may grant monitoring to that group, so `oc auth can-i` could pass without cmapi's grants. The reader may `create` `localsubjectaccessreviews` in `openshift-monitoring` by RoleBinding `cmapi-reader-grant-check` (#724). Then a positive, warning-free `count(kube_resourcequota)` through the reader-discovered Route, with partial responses disabled, a ten-minute reader token on stdin and the same CA source as the CRC import, and `GET /api/v1/clusters` as `cmapi.viewer`: CRC `connected` with no finding that starts `usage: ` | `crc-proof.sh` |
| `oc adm top node` before and after | Steps 2 and 24 | Files |
| Only the worker writes, and only inside its policy | The api may not create or patch namespaces or create rolebindings (`oc auth can-i`). Server dry runs as the worker: a namespace labelled `cmapi.net/managed=false` is refused with the policy's own message, one labelled `true` is admitted, and a label on namespace `default` is refused with the same message. A dry run persists nothing | `crc-proof.sh` |
| A plan reads GitHub and writes nothing | `?dryRun=true` for `abc-proof-plan-dev` answers 200 with its files, through the GitHub adapter (the API process reads through GitHub's API, #286), the token in `cmapi-git-bot` and the Git trust of `CMAPI_GIT_CA_BUNDLE` (#97); afterwards no namespace `abc-proof-plan-dev` | `crc-proof.sh` |
| Kyverno's reports are served to the reader | Discovery as `cmapi-reader`, the Policies tab's premise (#387): the served groups, then `GET /apis/wgpolicyk8s.io/v1alpha2`, which must list `clusterpolicyreports` and `policyreports`, each of which the reader may list in every namespace (`oc auth can-i`); the proof stops otherwise. Without the group the tab reads "Kyverno not installed". Whether `openreports.io` is served (#382) is recorded | `crc-proof.sh` |
| A request delivered | [The full request flow](#the-full-request-flow), in the portal and on the API | Chrome and `oc` |

## The full request flow

Since #157, the owner's decision of 2026-11-15. What changes from Wave 1, all in `deploy/manifests/environments/crc/`:

| File | Setting | Why |
|---|---|---|
| `20-config.yaml` | `clusters.yaml`: CRC `writes: true` | The one cluster takes requests |
| `20-config.yaml` | `instance.git.repository: ephico2real2/cmapi-cluster-configs` | cmapi's own repository. It is not the organisation's `cluster-configs`, which stays as it is |
| `20-config.yaml` | `instance.git`: `url: git@github.com:ephico2real2/cmapi-cluster-configs.git`, `username: cmapi-git-bot`, `hostChecks: true` | The Git layer over SSH with the bot account's key; the token is for the PR; `ci/kubeconform` and `ci/kyverno` come from the repository's Actions, and the worker posts `cmapi/check` alone (#60, docs/19) |
| `20-config.yaml` | `integrations.yaml`: `delivery.mode: apply` | CRC has no Argo CD. The worker server-side applies the PR branch's folder, confirms it with a read, and only then merges the PR (apply before merge, #286). A delete merges first and is held until an operator's `POST /api/v1/admin/prune:confirm` (`core/sync.py`). `apply` is for a cluster with no deliverer, as CRC is today; a cluster with a deliverer (Argo CD from Wave 5, or Flux, ACM or a pipeline) takes `gitops` (#751), where cmapi only merges and reads, and GitHub Actions never apply (`docs/reviews/2026-11-27-issue-751/should-cmapi-apply-directly.md`) |
| `10-env.yaml` | `CMAPI_GIT_URL: https://api.github.com`, `CMAPI_GIT_CA_BUNDLE: /etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem` | GitHub, verified against the image's system trust. `cmapi-trust` and `SSL_CERT_FILE` hold Keycloak's private CA alone, and httpx 0.28.1 honours `SSL_CERT_FILE` for `verify=True`, so without a trust of its own the Git provider could not verify github.com (#97) |
| `deliverer/00-cmapi-deliverer.yaml` | The worker's write, and its containment | Step 7 |
| `35-trusted-ca.yaml` | ConfigMap `cmapi-trusted-ca`, empty, labelled `config.openshift.io/inject-trusted-cabundle: "true"` (#434) | OpenShift fills it with the RHCOS trust bundle merged with `proxy/cluster.spec.trustedCA`; the api and the worker mount it optional and verify a cluster with no caData against the image's system store and it (`CMAPI_TRUSTED_CA_FILE`, docs/18 "Cluster trust"). CRC's own import and kind's carry caData, so neither depends on it. Applied with the environment's other top-level files; `crc-rollback.sh` deletes it by name |

**The path of one request.** A plan reads the namespace's folder on `main` through GitHub's API. On submit, the auto-approval policy `baseline-rnd-namespace` approves a `small` or `medium` namespace in `dev`, and anything else waits for its approvers. Then the worker's jobs, one external effect each (`cmapi/src/cmapi/jobs/delivery.py`):

1. `push_branch`: `git fetch origin main` into the pod's mirror; the folder on `main` must still be the plan's base (else `superseded`); `git worktree add -b cmapi/CRC/<requestId> <workdir>/CRC/<requestId>` from `origin/main`; one commit by `cmapi-git-bot` with the trailers `Cmapi-Request-Id`, `Cmapi-Plan-Hash`, `Cmapi-Approval`, `Cmapi-Requester` and `Cmapi-Instance`; a push of that branch alone.
2. `open_pr`: the PR, as `cmapi-git-bot`.
3. `pr_checks`: kubeconform and the Kyverno bundle on the PR head, the cmapi check, and the merge check (`git merge-tree`, and the folder on `main` against the plan's base).
4. `apply`: `apply_started`, then server-side apply of the branch's folder, confirmed by the full-plan read: the Namespace's labels and annotations, the quota's hard values, the LimitRanges' limits and the absence of what the plan removes (#751). The request is `applied`.
5. `merge`: the merge check again, then GitHub's merge pinned to the applied head. The request is `synced`.
6. `git_cleanup`: the branch deleted with a lease, and the worktree removed.

Nothing is ever pushed to `main`. A merge that fails after the apply leaves the request in `merge_failed`, with its PR, its branch and the namespace's lock kept, and `CmapiMergeFailed` fires; `:retry` merges it.

**Host checks (#60).** `instance.git.hostChecks` is `true`: the repository's GitHub Actions (`examples/cluster-configs/.github/workflows/ci.yml`) run kubeconform and Kyverno on each PR, and `pr_checks` waits for the jobs `ci/kubeconform` and `ci/kyverno` of that workflow's `pull_request` run on the approved PR head (`instance.git.ciWorkflow`, `ci.yml` by default), read through the Actions API, until `delivery.syncTimeout`. A PR that GitHub reports on another head fails the request. A failed job fails the request at once. The worker still runs its own validators, and posts one commit status, `cmapi/check`; it never posts a `ci/*` context, and never reads a commit status as CI, because the bot's token can post one. Each job reports a check run of its own name from the GitHub Actions app (app ID 15368, measured 2026-12-01), which is what branch protection can pin.

**No branch protection (#227).** The repository is private on GitHub's free plan, which refuses branch protection (HTTP 403, "Upgrade to GitHub Pro or make this repository public"). So nothing on GitHub stops a person with write access from pushing to `main` or merging by hand. What holds instead is cmapi's own: the bot pushes only its request branches, each with a lease; the merge check refuses a folder on `main` that is not the plan's base; the merge is pinned to the applied head; and the admission policy keeps the worker out of every namespace not labelled `cmapi.net/managed=true`. A hand edit of a folder on `main` is refused at the next request, not prevented. A hand merge of a cmapi PR into `main` is adopted, also when it races a cmapi job (#836); a merge into another branch, or a PR whose base a person changed, is not (#818). The same holds for the Actions checks of #60: cmapi's worker waits for them, but only branch protection that requires `ci/kubeconform` and `ci/kyverno` from the GitHub Actions app stops a compromised worker from merging without them, and that protection needs the same upgrade (`GET .../branches/main/protection` answered 403 again on 2026-12-01).

**Which test namespaces.** Only cmapi's own, non-reserved namespaces. New names follow `<mnemonic>-…-<env>`: in `deploy/manifests/environments/crc/20-config.yaml`'s `metadata-keys.yaml`, `namespacePrefix` requires a mnemonic of 3–4 lowercase letters, and `namespaceSuffix` requires the cluster's environment, `dev` on CRC. For live scenarios use the owner's chosen `cmap-live-g-dev`, created protected (`cmapi.net/protected=true`). Any later removal uses a delete request, approved, then `prune:confirm`.

The existing `cmapi-live-a` through `cmapi-live-f` predate this rule and keep their names.

## Other realms unaffected

**Nothing else deleted or changed.** In `keycloak` the run writes exactly Secret `cmapi-realm-secrets` and `KeycloakRealmImport cmapi`, one named file with one document. It deletes only `keycloakrealmimport cmapi` and, with the flag in [Rollback](#rollback), that Secret. No `--all`, label selector, `--prune` or `oc delete -f` of a directory; `deploy/tests/crc-scripts-test.sh` and `deploy/tests/doc13-test.py` hold that. `check-import` refuses a file whose one document is not exactly `KeycloakRealmImport cmapi`, realm `cmapi`, namespace `keycloak`, Keycloak CR `keycloak`.

**Proof.** `crc-guard.py snapshot` needs no credential. It takes each of `master`, `corp`, `inkcast-prod`, `inkcast-staging`, `tutorial` and any realm another import names, with its HTTP status and the SHA-256 of its `public_key`; each other import's UID, creation time, generation and Done condition; `keycloak-0`'s and `postgres-0`'s UID, container start and restart count; and the Keycloak CR's generation. `compare` stops on any difference and prints the field.

**What it cannot show.** A public key shows a realm was replaced, not that a client inside it changed. A realm no import names is invisible unless listed. Seeing those needs an admin credential, which stays forbidden.

**Watching.** `crc-guard.py watch` polls every realm and `keycloak-0` every 5 s, one timestamped line to `watch.log`. A non-200, a changed key, a changed `keycloak-0` or anything that stops it looking writes the stop file, prints `BREACH`, and goes on logging, so the outage's length is on record. It beats in `$STOP.alive`, and `gate` refuses when that beat's process is gone or the beat is over 120 s old.

## If Keycloak restarts

It can only be bounded, not ruled out: Keycloak has one instance, and the cause of the one measured restart is unknown (exit 143, then failed probes, 35 h after the last import). The import itself should not cause one: 26.6.7's source says "no need to restart Keycloak as we're only importing new realms", while 26.0.8's did restart, and that RHBK's matches is inferred.

1. **Stop at once.** The stop file is there, and every step's `gate` refuses. `import-wait` withdraws our import only if its container has not started. A running import is left to finish.
2. **Take no action on Keycloak:** no delete, no restart, no CR edit, no scale.
3. **Tell the owner immediately,** with `watch.log` and `oc describe pod keycloak-0 -n keycloak`, read-only.
4. **The baseline is 2 min 42 s**, the one measured restart. **At 300 s still unready, the watch prints `REPORT TO THE OWNER NOW`.** That is 1.85 times the only measurement, so a normal restart does not raise it, and it comes well before the kubelet's own limit: the startup probe's `600 x 1 s` would kill and restart the container, doubling the outage.
5. **The run does not resume by itself.** After the owner has heard: snapshot, and compare with `s0`. A new `keycloak-0` start is expected to differ. The realms must not. If the owner says go on: `touch "$RUN/watch.log.done"`, wait for `watch ended` in `watch.log`, `rm -f "$STOP" "$STOP.alive"`, and go on from step 12, which takes a new baseline and a new watch. The same goes for any other stop.

While Keycloak is down, otherwise valid tokens can still verify with cached signing keys. An unknown `kid` returns 503 `idp-unavailable` when the signing keys cannot be refreshed. An unknown key can still return 401 when the cached key set is usable and no refresh failure is recorded. After a failed fetch, the pod waits 30 s before another attempt. `/readyz` on 8080 checks database connectivity and schema readiness. `/livez` on metrics port 9090 checks the API event-loop heartbeat. New sign-ins require Keycloak.

## The backup

Approved by the owner on 2026-11-06, as the step immediately before the import. `deploy/crc-backup.sh` is read-only on the server, and it holds every realm's secrets and users.

- **Sign-in.** `pg_dump` runs in the pod, over TCP to the pod's own loopback, as `POSTGRESQL_USER` with `POSTGRESQL_PASSWORD`, each read by the pod's own shell, so it is on no argument list on the Mac or in the pod. Measured on `registry.redhat.io/rhel9/postgresql-16` (PostgreSQL 16.15): the image as it ships trusts both its socket and 127.0.0.1, and with those rules tightened to `peer` and `md5` the socket refuses this user while the password on the loopback still works. A wrong password, an empty variable or another image's variable names stop the backup and leave no file. Whether `postgres-0`'s own rules match the image's is the first run's check: if it cannot sign in, the run stops at this step.
- **Load.** It stops with under 128 Mi of room below `postgres-0`'s limit, or under 5 free connections. `pg_dump` takes ACCESS SHARE locks and one snapshot and does not block readers or writers (PostgreSQL's page); `--lock-wait-timeout=30s` fails rather than queueing behind DDL.
- **The stream.** To stdout, over `oc exec` with no TTY, redirected on the Mac. Nothing is written in the pod. Each check that reads the file back over `oc exec -i` drains its stdin after the check: `pg_restore --list` and `-t` stop at what they need, and CRI-O fails the exec when the process leaves stdin unread (`write |1: broken pipe`, the first run's stop at step 13, #268; that it is only past the pipe buffer is inferred).
- **Storage.** `~/.cmapi-keycloak-backup/`, directory 0700, file 0600, a symbolic link refused, excluded from Time Machine, outside Git. Deleting a file on APFS does not wipe its blocks, and a local snapshot may hold it (inferred).
- **The proof, before the import.** `pg_restore --list` alone is not enough: a file 100 bytes short lists with rc 0 (measured). So, on the pod's own `pg_restore`, with any failure stopping the run and removing the file: non-empty and starting `PGDMP`; `--list` shows table data; `-f /dev/null` reads to the end; the rows of `realm` in the archive equal `select count(*) from realm`.
- **Measured short of CRC:** `deploy/tests/crc-backup-test.sh` runs the script on a real PostgreSQL of that image, with the container runtime's exec standing in for `oc exec`, fails an `exec -i` that leaves any stdin unread, and restores its dump into an empty database, rows the same. `oc` 4.22.18 on a kind cluster, against CloudNativePG's pod: `oc exec` passes the remote status, the dump arrives whole with no TTY, `oc exec -i` reaches EOF on stdin, and a file 100 bytes short fails the full read. The script has not run against `postgres-0`, which is the first run's check.

### Restoring

Never automatic, and no script does it. Restoring rolls **every realm** back to that moment: `corp`, `inkcast-*`, users, clients, keys and sessions, losing anything any project did since. **It is the owner's decision alone, and nothing in cmapi's steps ever triggers it.** Rolling back Wave 1 does not need it. If the owner decides:

1. Say which other projects lose what, and tell them.
2. Stop Keycloak, as the owner: `oc patch keycloak keycloak -n keycloak --type=merge -p '{"spec":{"instances":0}}'`, and wait for `keycloak-0` to go. All realms are now down.
3. Move the current database aside within `postgres-0`, keeping it until the outcome is verified, connected to database `postgres`: `ALTER DATABASE <db> RENAME TO <db>_before_restore; CREATE DATABASE <db> OWNER <owner>;`.
4. Restore into the empty database, from the Mac: `oc exec -i postgres-0 -n keycloak -c postgres -- sh -c 'PGPASSWORD="$POSTGRESQL_PASSWORD" exec pg_restore -w -h 127.0.0.1 --single-transaction -U "$POSTGRESQL_USER" -d "$POSTGRESQL_DATABASE"' < <the file>`. Stop on any error, and rename back. An empty database matters: `--clean` over a changed one leaves a table created after the dump in place (measured).
5. Start Keycloak: `{"spec":{"instances":1}}`. Expect at least 2 min 42 s.
6. Compare with `s0.json`, realm by realm. Keep the file until it agrees. Then drop `<db>_before_restore`, and delete the file.

Step 4 is measured on that image. Steps 2 and 3 have not been run anywhere.

## Rollback

```bash
deploy/crc-rollback.sh --yes
```

It first checks LDAP ownership and measurements without writing or deleting anything. If that preflight fails, stop and report the listed DNs to the directory owner; review any extra attributes and their ownership before retrying. Do not strip attributes or delete entries to force rollback. Once the preflight passes, it removes what Wave 1 added, in dependency order. Every delete names one object, and goes only by that object's receipt ("Receipts", below). The LDAP removal repeats its checks because the preflight does not lock the directory.

**In LDAP** it removes exactly what step 9 added, each by its full `dn`: the 10 `app-cmapi-rbac-*` groups and the 13 test users, then Secret `cmapi-ldap-test-users` by its receipt (#1153). It refuses, deleting none, if an entry at one of those names is not what step 9 writes, and it fails if anything else under `ou=People` or `ou=Groups` moved. It restores nothing: the old `cmapi-*` groups stay gone.

**A namespace a request delivered** is a team's, with its workloads, and the rollback names no namespace it did not make. So it stops first, deleting nothing, while any namespace labelled `cmapi.net/managed=true` is there: remove each through a cmapi delete request, approved, then `POST /api/v1/admin/prune:confirm`. It also stops first, deleting nothing, when `oc` is not CRC's (`https://api.crc.testing:6443`), or when one of the objects below is there without its receipt, or with another uid than the receipt's; it then prints the command to delete that one by hand, after checking whose it is.

**Receipts (#895's second review; #1044 for the whole run).** What the run's steps and scripts create, they create with a POST and record: one file per object under `~/.local/state/cmapi/receipts/crc/` (`CMAPI_RECEIPTS`), holding the uid the API server gave it, which no other object ever has ("Every object created over the whole lifetime of a Kubernetes cluster has a distinct UID", [Kubernetes, Object Names and IDs](https://kubernetes.io/docs/concepts/overview/working-with-objects/names/)). An object that is already there is applied and gets no receipt. A POST records the field manager (`cmapi-wave1`) with operation Update, and the API server tells managers apart by operation, so the server-side apply of a later run conflicted with the run's own create wherever the file sets a field without the server's defaults: run 50b stopped at step 7 on the policy's atomic `spec.matchConstraints` (#1099). So `apply-in-order.sh --record` now makes that Update entry the manager's Apply entry (`deploy/kind-import/handover.py`: the entry's operation renamed, or the entry removed where the manager has an Apply entry already; after client-go's `csaupgrade`, without its union of the two entries' fields; `kubectl apply --server-side` runs `csaupgrade` only on the entries that own the `last-applied-configuration` annotation, which a create without `--save-config` does not write) before it applies each document, right after its create and on every later run, and prints `<object>: cmapi-wave1's Update entry handed to its Apply entry` for each it changes. When the object changed between its read and the patch (on CRC, OpenShift's controllers write every new Namespace and ServiceAccount right after its create), the API server answers 409, and the script prints `changed since it was read (409 Conflict); reading it again` and builds the patch again, five times at most. It changes no field's value, it never forces a conflict with another manager, and the receipts are as they were. The first run after #1099 does it once to each object an earlier run created, the issuer's policy included, with no step of its own. The rollback deletes an object only by its receipt, with that uid as a DeleteOptions precondition (a 409 for anything else at that name), never by what a later read of its name or labels suggests: the two imports, the token issuer's objects (its RoleBinding and Role `cmapi-issuer-renew` and ServiceAccount, then ClusterRole `cmapi-issuer` before the binding and the policy `cmapi-issuer-declared-only`), and the reader's (its three RoleBindings and two Roles in `openshift-monitoring`, its renewal Role and binding and ServiceAccount, then ClusterRoleBinding and ClusterRole `cmapi-reader`; the platform's Role `cluster-monitoring-metrics-api` stays). Deleting the two ServiceAccounts ends every token of `cmapi-reader` and `cmapi-issuer`. The receipts are in the home folder, so every checkout of this Mac sees them, and they are kept after a delete: a gone object's uid authorizes nothing, and a new create replaces its receipt whole, so no teardown can take away a newer one; a run made before receipts, or from another machine, has none, and the rollback then deletes none of those objects and says how to delete each by hand. The bot's branches and merges in `ephico2real2/cmapi-cluster-configs` stay: the repository is the record.

**Every delete by receipt (#1044).** Before #1044 the rollback deleted the rest by name alone: the realm's import and sync, the workloads, the deliverer's four objects, the database, and the rest of what the run made in `cmapi`. A name proves nothing about who made the object, so each of them now goes the same way as the imports: only with the receipt of its creation, and with that uid and the version just read as the delete's preconditions. DeleteOptions `preconditions` "must be fulfilled before a deletion is carried out. If not possible, a 409 Conflict status will be returned", and a precondition's `uid` "specifies the target UID" and its `resourceVersion` "the target ResourceVersion" ([Kubernetes API, DeleteOptions](https://kubernetes.io/docs/reference/kubernetes-api/common-definitions/delete-options/) and [Preconditions](https://kubernetes.io/docs/reference/kubernetes-api/definitions/preconditions-v1-meta/), read 2026-12-17). `oc delete` has no flag for them, so `receipts.sh` sends the delete to the object's own API path (`oc delete --raw`), from one table of the kinds the run creates.

| What | Created and recorded by |
|---|---|
| Everything the run applies from files: the environment, the deliverer, the ServiceAccounts, the realm's import and sync, the database's `Cluster`, the workloads | `apply-in-order.sh --record crc`, the line before each `oc apply` in steps 6 to 8, 15 and 19 to 21 |
| Secrets `cmapi-keycloak`, `cmapi-keys`, `cmapi-test-users`, and `cmapi-realm-secrets` in `keycloak` | `deploy/secrets.sh --record crc` (step 11) |
| Secret `cmapi-ldap-test-users`, the test users' passwords | `apply-test-identities.sh` (step 9), through `receipts.sh record` (it is not a bash script, so it cannot source `receipts.sh`). Its `--remove-test-identities` never deletes the Secret; the rollback does, by its receipt, after the users (#1153) |
| Image streams `cmapi` and `cmapi-portal` | `deploy/crc-image.sh` (step 5), which creates the stream itself when it is not there |
| The proof's namespace `cmapi-np-probe` and its control pod `cmapi-np-target` | `deploy/crc-proof.sh` (step 23), whose own cleanup deletes them by the same receipts, and only those this run created: it never deletes a namespace of that name that someone else made, nor another run's |

**The separate Helm path.** `deploy/release-crc.sh` releases the chart with Helm. Its deletes go by receipt too:

1. It creates the namespace and the image streams when they are missing, and records them.
2. It renders the chart with server lookup, so the credentials already on the cluster are kept.
3. It creates each chart object that is missing and records its uid. An object that is already there gets no receipt.
4. It makes its own create's field-manager entry Helm's entry, as `apply-in-order.sh` does (#1099). Without this, Helm 4's server-side apply conflicts with the create when an upgrade adds the object. It does this only for an object whose uid is the one in the receipt. A run that stopped after a receipt and before this step is finished by the next one.
5. It runs Helm, without hooks.
6. It runs the two hook Jobs itself, one after the other, and deletes each by its receipt when it has succeeded.

**When a release fails**, correct the cause and run the script again. Helm then upgrades from the last deployed revision, or from the failed one when nothing was deployed yet.

- **An upgrade that would remove objects** is refused, because Helm deletes by name. Check the objects that the script lists before you change the release.
- **Automatic rollback** (`--atomic`) is used only when a revision is deployed and the set of objects is the same.
- **A hook Job that fails** stops the script, but the new revision stays: the Jobs run after Helm has finished. The Job is kept for `oc logs`, and the next run deletes it by its receipt.
- **A field that someone else changed** on the cluster: when the chart has another value for it, Helm 4 refuses to overwrite it. The script prints the object, the other field manager and the fields. Put the chart's value back, or set the wanted value in the values file, and run the script again. The automatic rollback meets the same conflict, so the release is `failed` until then (measured on kind with Helm v4.3.1). Helm 3 patches client-side and has no such check (read in its source, not run). When the other manager is `helm` itself, the most likely cause is an earlier run that stopped between a create and its receipt. Check that object, delete it by hand if it is that run's, and run the script again.
- **Other errors** of Helm and `oc` are withheld, because they can hold a Secret's value. The script names the command, the object when `oc` was given one, and the reason when it is `AlreadyExists`, `Conflict`, `Forbidden`, `Invalid` or `NotFound`.

Helm keeps its last 10 revision records (Secrets `sh.helm.release.v1.cmapi.vN`, its default) and removes older ones itself. They are Helm's own records of this release, and each holds a copy of the rendered Secrets. On rollback, a `cmapi-git-bot` Secret that the chart made goes by its receipt. The owner's Secret below stays.

The database's claim `cmapi-db-1` and its PV are made by CloudNativePG and the provisioner, so they have no receipt. They count as the run's only through the `Cluster`'s receipt: the claim must name that `Cluster`'s uid as its owner (`metadata.ownerReferences`), and the PV must name that claim's uid (`spec.claimRef.uid`) and be `Released`. The rollback reads the claim before it deletes the `Cluster`, waits for Kubernetes' garbage collector to remove the claim with its owner, then reads the PV and deletes it with its uid as the precondition. A claim that names another owner is left, with its PV, and the rollback prints the command to delete it by hand. No claim, a claim with no volume, or a volume that is gone each leave a note, and the rollback goes on. This chain is proven on stubs only (`deploy/tests/crc-scripts-test.sh`); it has not run on CRC yet.

**What the owner made by hand stays.** Secrets `cmapi-git-bot`, `cmapi-git-bot-ssh` and `cmapi-git` (the name before #286) and ConfigMap `cmapi-git-bot-known-hosts` were created by the owner's own commands, so no receipt exists for them, like `cmapi-ghcr-pull`. The rollback leaves them and ends by printing the command to delete each.

**A deployment made before #1044 has none of these receipts.** Its rollback stops before any delete and lists every object that is there without one, each with the command to delete it by hand after checking whose it is. The same holds for a run made from another machine. `deploy/baseline-crc.sh` follows the rule too: the binding `cmapi-reader-monitoring` of an earlier baseline is no longer deleted by name; when it is there without a receipt the baseline finishes its work, then fails with the command to delete it.

**Stays, because it was there before Wave 1:** namespace `cmapi` and the Secrets the cluster generated in it, `cmapi-ldap-bind` in both namespaces, every other LDAP entry. Only the label the apply added is removed.

**Stays by design:**

| Left behind | Why | Effect |
|---|---|---|
| Realm `cmapi`, with its federation | Deleting a realm is the owner's call | `GET /realms/cmapi` is 200, not 404. Keycloak polls LDAP for it every 15 min with the read-only bind user, until removed, and now finds nobody |
| `master`'s client `cmapi-realm` | Creating any realm adds it; it goes with the realm | One more client in `master`. No key or other realm changes |
| `cmapi-realm-secrets` in `keycloak` | The authority for the realm's secrets. A rerun copies from it and never mints | One Secret |
| The PV's data | The class is Retain. The script deletes the PV object only if it names the uid of the claim that this run's `Cluster` owned, and it is `Released`; the directory stays on the node (inferred), and cmapi does not write to the node | Disk on the node, a 2 Gi claim |
| The owner's `cmapi-git-bot`, `cmapi-git-bot-ssh`, `cmapi-git` and ConfigMap `cmapi-git-bot-known-hosts` | Made by hand, so no receipt (#1044). The rollback prints the command to delete each | The bot's credentials stay in `cmapi` until the owner deletes them |
| The images' blobs | `oc delete imagestream` removes the tags of `cmapi` and `cmapi-portal`; blobs stay until the registry is pruned (inferred) | Registry storage |
| Namespaces `cmapi-imports` and `cmapi-system`, including other clusters' imports and the platform's own objects | Deleting a namespace deletes everything in it. Rollback removes the `cmapi-imports-reader` and `cmapi-imports-renewer` bindings and Roles individually by receipt | Two namespaces. The next run's step 3 accepts them by their receipts, and steps 6 to 21 apply into them |

**Deleting realm `cmapi` too,** only if the owner asks:

```bash
deploy/crc-rollback.sh --yes --delete-realm --owner-approved
```

It signs in as the realm's own `cmapi-realm-admin` service client, with no master credential, and only `cmapi` is ever in the URL. Measured on Keycloak 26.6.4: 204, the other realms' keys unchanged, `master`'s `cmapi-realm` client gone, and 403 on another realm. RHBK is not measured. If that client cannot sign in, the realm stays and no other credential is tried. Neither the client secret nor the token can reach a log: every Secret read sends the client's stderr nowhere (a client at `-v=8` or above logs response bodies there), and both `curl` calls start with `-q`, so a trace set in `~/.curlrc` is not read ("If used as the first parameter on the command line, the curlrc config file is not read or used", [curl's manual](https://curl.se/docs/manpage.html), read 2026-12-17), with their stderr discarded too (#1044). With this flag the rollback also deletes `cmapi-realm-secrets` in `keycloak`, by its receipt.

## If the CA rotates

`30-trust.yaml` is in Git on purpose. Argo CD in Wave 5 renders in CI with no cluster access, and `render.sh`'s checksum restarts the api and the worker when the file changes, which a bundle kept only on the cluster would change behind. It holds Keycloak's CA alone: no Wave 1 pod calls an edge Route, and the next CA comes with the wave that needs it (#97). The CA expires on 2036-10-25.

If it rotates anyway, the pods fail closed: JWKS fetches fail, cached keys keep verifying, an unknown `kid` is 503, and `CmapiIdpUnavailable` fires. Verification is never off. Step 1's `--check` fails. Then:

```bash
deploy/crc-trust.sh --write          # asks for ca.crt alone; the API has no field filter, so tls.key reaches oc's memory in that one call, and it is not printed or written
git add deploy/manifests/environments/crc/30-trust.yaml              # a pull request; then render, and apply the environment, then the components
```

## Kyverno

cmapi's chart installs no Kyverno (docs/11). On CRC it is installed once, beside cmapi, so the policy bundle can run in audit mode (#342) and the Policies tab (#302) has reports to show. CRC is shared, so the install sees only namespaces cmapi manages and never refuses a request.

```sh
helm repo add kyverno https://kyverno.github.io/kyverno/
helm install kyverno kyverno/kyverno --version 3.10.0 -n kyverno --create-namespace \
  -f deploy/kyverno/crc-values.yaml --wait --timeout 8m
```

Chart 3.10.0 is Kyverno v1.20.0, the version of the CLI in cmapi's image. What `deploy/kyverno/crc-values.yaml` changes, and why:

| Value | Why |
|---|---|
| `config.webhooks.namespaceSelector`: `cmapi.net/managed In [true]` | The bundle's policies match every Namespace, ResourceQuota and LimitRange and narrow to managed ones inside Kyverno (`core/policygen.py`, `matchConditions`). The selector keeps other projects' requests from reaching Kyverno at all |
| `features.forceFailurePolicyIgnore` | If Kyverno is down, nothing is refused. cmapi's own checks still refuse (#342) |
| `backgroundController` and `cleanupController` off | The bundle has no generate or mutate-existing rules, and cmapi does not use cleanup policies. Fewer pods on a node at 80% memory |
| `runAsUser` and `runAsGroup` null | OpenShift's `restricted-v2` assigns them from the namespace's range and refuses the chart's 65534 ([platform notes](https://kyverno.io/docs/installation/platform-notes/)) |

**Measured on CRC, 2026-11-17** (OpenShift 4.22.14, Kubernetes v1.35.6):

- Both pods ran under `restricted-v2`: `kyverno-admission-controller` and `kyverno-reports-controller`, with no restarts.
- A no-op `ValidatingPolicy` on namespaces, applied and then deleted, got the webhook `vpol.validate.kyverno.svc-ignore`, with failure policy `Ignore` and the `cmapi.net/managed` selector. So the selector applies to the webhooks Kyverno builds per policy.
- Kyverno's only webhook on `*/*` is `protect-generation-labels`. It matches only objects labelled `generate.kyverno.io/policy-name`, and fails open.
- The webhooks that still fail closed cover only Kyverno's own types: policies, exceptions and global context entries.
- Memory, two minutes after start:
  - the admission controller used 54 Mi, with a 128 Mi request;
  - the reports controller used 86 Mi, with a 64 Mi request and a 128 Mi limit;
  - the node went from 80% to 82%.

Background reports follow each policy's own `matchConditions`, not the webhook selector. The probe had none, so it reported on all 87 namespaces until it was deleted. cmapi's policies narrow to managed namespaces.

The install brings no cmapi policy. The platform admin applies cmapi's bundle after it, as the next section says.

**Removal:** `helm uninstall kyverno -n kyverno`. The chart's pre-delete hook removes the webhooks first.

### cmapi's policy bundle on CRC

docs/02 delivers a cluster's policies through a policies Application. It syncs `policies/env/<its environment>/*.yaml` of `cmapi-cluster-configs`. CRC has no Argo CD (#64), and cmapi's worker delivers namespace folders only. `cmapi-deliverer` and its containment policy (step 7) keep the worker to managed namespaces, and it may not create a ValidatingPolicy: `oc auth can-i create validatingpolicies.policies.kyverno.io --as system:serviceaccount:cmapi:cmapi-worker` answers `no`. So the platform admin applies the bundle by hand, the same YAML files Argo CD would sync (#428).

CRC's dev policies use `[Audit, Warn]`. In the config repository template, `ci/kyverno` warns about an audit violation on a cmapi request PR; on a hand-made PR it fails only in namespace folders changed from the test merge's first parent, warns in unchanged folders, and treats every folder as changed if the diff is unavailable (#516). A policy that cannot compile fails the check on either PR. CRC admission continues to use the actions in the applied bundle. [PR check decision (#429)](reviews/2026-11-20-issue-429/README.md)

**Who and when.** The platform admin, as kubeadmin, from a checkout of `cmapi-cluster-configs` at the merged commit. Apply it after each pull request that changes `policies/env/dev/` merges, and after each Kyverno install. CRC is in `dev`, so its bundle is `policies/env/dev/`. Name the three YAML files: `-f .` would also send `index.json`, the bundle's index of its checks, which is not a Kubernetes object.

**A configuration change needs its bundle pull request before the deploy** (#510). The API renders the bundle it expects for CRC from its own configuration, `metadata-keys.yaml`, `tiers.yaml` and `instance.yaml` `policy` in `deploy/manifests/environments/crc/20-config.yaml`, through `core/policygen.py`. So a change to any of them, or to the renderer, changes the bundle the Policies tab holds CRC to. Before the deploy that brings such a change, render the bundle again from the new configuration, check it, and merge it in a `cmapi-cluster-configs` pull request, with `policies/metadata-keys.yaml` taking the instance's file (that repository's README gives `cmapi-tools policies render` and `policies check`). After step 21, apply it as below. Without it, CRC reads off the bundle from step 21 on: #505 changed `metadata-keys.yaml` with no bundle pull request, and on 2026-11-20 the tab read "1 cluster off the bundle", with 40 expected, 30 live, 10 missing and 6 differing. #499 then changed the renderer with no bundle pull request (#531), so `cmapi/tests/core/test_crc_bundle_pin_531.py` pins the hash of CRC's dev bundle, rendered from `20-config.yaml`, to the one merged in `cmapi-cluster-configs`: a change that moves CRC's bundle fails that test in its own pull request, and its message names these steps. Pin the merged bundle's hash there once its pull request merges (cmapi-cluster-configs #21, the render at cmapi a909074: `a2603db2...`; then #31, the render for #746, which allows the opt-in label `cmapi.net/adopt` with adoption.yaml's value `"true"` only: `e7716f30...` (its first render, `cfd8fa16...`, allowed the key with any value), to merge with cmapi's #746 pull request and to apply after step 21 of the next deploy). Then #24's render, which admits the system annotation `cmapi.net/token-serviceaccounts`: `0bed6863...`, pinned in cmapi #890; its cmapi-cluster-configs pull request is still to open, merge and apply before the deploy that brings #24, or every namespace cmapi delivers from then on reads off the bundle.

Such a pull request is not a cmapi request, so `ci/kyverno` holds it to the policies (#429), in the namespace folders it changes. Before #516 it failed every audit violation in the merged tree, also in folders the pull request does not touch, so a new required key that the existing namespaces lack made it red. Measured on cmapi-cluster-configs #19 (the bundle at cmapi cd01af1, 2026-11-21): `6 namespace folders, 42 errors, 0 warnings`, all on `cmapi-live-a` to `-f`, which predate #505. With #516 (cmapi #517, cmapi-cluster-configs #20) those 42 are warnings, and #19's `ci/kyverno` passed.

Set `MERGED` to the merge commit of the bundle's pull request, then:

```bash
oc whoami --show-server                      # https://api.crc.testing:6443, as kubeadmin
CCFG="$(mktemp -d)/cmapi-cluster-configs"
gh repo clone ephico2real2/cmapi-cluster-configs "$CCFG" -- --quiet
git -C "$CCFG" checkout --detach "$MERGED"
cd "$CCFG/policies/env/dev"
oc get pods -n kyverno                       # note each pod's RESTARTS
oc apply --server-side --field-manager=cmapi-policies --dry-run=server -f cmapi-metadata-dev.yaml -f cmapi-quota-dev.yaml -f cmapi-limits-dev.yaml \
  && oc apply --server-side --field-manager=cmapi-policies -f cmapi-metadata-dev.yaml -f cmapi-quota-dev.yaml -f cmapi-limits-dev.yaml
```

The server dry run goes through the API server's validation and its admission webhooks, Kyverno's policy webhook among them, which fails closed. The apply runs only when the dry run exits 0 (`&&`), so a policy that Kyverno would refuse stops the step before anything is written. Both commands print each ValidatingPolicy of the three files: 40 at cmapi cd01af1, 31 before #505. The field manager `cmapi-policies` is the bundle's own, apart from the run's `cmapi-wave1` and the worker's.

An apply prunes nothing. After a bundle change, the cmapi policies of `dev` that the files no longer hold stay on the cluster: this lists them, and each is deleted by its name (`oc delete validatingpolicy.policies.kyverno.io/<name>`). On the first apply it lists none. Against the bundle at cmapi cd01af1 it lists `cmapi-metadata-dev-label-cmapi-net-rightsizing-pattern`, which became `...-rightsizing-enum`.

```bash
comm -23 <(oc get validatingpolicies.policies.kyverno.io -o name | grep -E '/cmapi-(metadata|quota|limits)-dev-' | sort) \
         <(oc apply --dry-run=client -o name -f cmapi-metadata-dev.yaml -f cmapi-quota-dev.yaml -f cmapi-limits-dev.yaml | sort)
```

**Verify**, in the same folder:

```bash
# each policy with validationActions [Audit, Warn] and ready: prints "<N> policies", N the files' count (40 at cd01af1), and nothing else
oc get validatingpolicies.policies.kyverno.io -o go-template='{{range .items}}{{.metadata.name}} {{.spec.validationActions}} {{.status.conditionStatus.ready}}{{"\n"}}{{end}}' \
  | grep -E '^cmapi-(metadata|quota|limits)-dev-' \
  | awk '{ n++ } !/ \[Audit Warn\] true$/ { print "NOT AUDIT OR NOT READY: " $0 } END { print n + 0 " policies" }'
# each with its file's cmapi.net/policy-digest
diff <(awk '/^  name: /{ n = $2 } /cmapi\.net\/policy-digest:/{ print n, $2 }' cmapi-metadata-dev.yaml cmapi-quota-dev.yaml cmapi-limits-dev.yaml | sort) \
     <(oc get validatingpolicies.policies.kyverno.io -o go-template='{{range .items}}{{.metadata.name}} {{with .metadata.annotations}}{{index . "cmapi.net/policy-digest"}}{{end}}{{"\n"}}{{end}}' | grep -E '^cmapi-(metadata|quota|limits)-dev-' | sort) \
  && echo "digests: the files'"
# no native ValidatingAdmissionPolicy generated from them
oc get validatingadmissionpolicies -o name | grep '/vpol-' || echo "no vpol-* policy"
# the reports, and Kyverno itself
oc get policyreports -A -o custom-columns='NAMESPACE:.metadata.namespace,PASS:.summary.pass,FAIL:.summary.fail,WARN:.summary.warn,ERROR:.summary.error'
oc get clusterpolicyreports -o custom-columns='NAME:.metadata.name,PASS:.summary.pass,FAIL:.summary.fail,WARN:.summary.warn,ERROR:.summary.error'
oc get pods -n kyverno
oc adm top pods -n kyverno
```

- The digests are the render's. `cmapi-tools policies check` holds the files to cmapi's render in the pull request, and the API compares the cluster's digests with its own render. `GET /api/v1/policies/results?clusterId=CRC` (in `/docs`, signed in) must answer, for CRC, `state: ok`, `liveActions: [Audit, Warn]` and `bundle` with `expected`, `live`, `current` and `ready` all equal to the files' count (40 at cd01af1), `missing`, `differing` and `actionsDiffer` empty, and `actionsDifferTotal: 0`.
- The digests' template reads the annotation under `with`: oc's go-template stops at the first ValidatingPolicy with no annotations (`index of untyped nil`), and another team's policy sorted before `cmapi-` would leave no line of cmapi's to compare.
- A `vpol-*` ValidatingAdmissionPolicy would be Kyverno's native copy of a policy. CRC's admission controller runs `--generateValidatingAdmissionPolicy=true` (read on 2026-11-18). The rendered policies do not ask for one (no `autogenConfiguration`, whose default is off), so none appears.
- Kyverno rescans every resource when a ValidatingPolicy is added (its background report controller, `addVP`). The 10 policies that leave `evaluation` unset, so the background scan is on by Kyverno's default report on the managed namespaces' LimitRanges in `policyreports` and on the Namespaces in `clusterpolicyreports`. The other 21 were admission-only then; at cmapi cd01af1 the other 30 are, the 10 scanned ones unchanged. The Kyverno CLI on the bundle and an export of CRC's 6 managed namespaces (2026-11-18, #428) predicted 84 pass and no fail, warn or error from the scan. That was a prediction. Measured on CRC after the cd01af1 bundle (2026-11-21, `GET /api/v1/policies/results`): 84 pass and no fail, warn or error, the bundle 40 expected, live, current and ready, `hashState: current`; the Kyverno pods' RESTARTS did not change (18 and 10).
- Stop and roll back if a Kyverno pod's RESTARTS rises after the apply, or if `kyverno-reports-controller` goes above 192 Mi, three quarters of its 256 Mi limit. On 2026-11-18 (#428) it used 46 Mi before the bundle, 96 Mi at the first background scan and 88 Mi four minutes later, under the chart's 128 Mi limit then; `deploy/kyverno/crc-values.yaml` now sets 128 Mi requested and 256 Mi limit.

**The Policies tab** then shows CRC with mode `audit`, Bundle running `current`, Policies ready `40 / 40` (at cd01af1), the scan's pass count, and the state `ok`. The header reads `0 failing · 0 clusters off the bundle`. `KIND_CMAPI_TEST` is in `rnd` and runs `rnd`'s bundle ("Kyverno and the `rnd` bundle on kind", below, #430).

**Rollback**, from the same checkout:

```bash
cd "$CCFG/policies/env/dev"
oc delete -f cmapi-metadata-dev.yaml -f cmapi-quota-dev.yaml -f cmapi-limits-dev.yaml
```

This deletes the policies by the names in the files (40 at cd01af1), and nothing else. Kyverno drops their results at its next reconcile, and the tab reads CRC off the bundle, with every policy missing.

## Memory

From the manifests, by Kubernetes' rule that a pod's effective request is the larger of the sum of its containers and its largest init container. `test_crc_memory_requests_are_the_planned_576_mi` holds it.

| Pod | Effective request |
|---|---|
| `cmapi-api` | 160 Mi |
| `cmapi-worker` | 128 Mi |
| `cmapi-db-1` | 256 Mi |
| `cmapi-portal` (the front door) | 32 Mi |
| **Steady** | **576 Mi** |

Against 4,018 Mi of headroom (read on 2026-11-06; each step reads it again), with a stop line of 2,048 Mi:

| When | Added | Left | |
|---|---|---|---|
| Import alone, as designed | 768 Mi | 3,250 Mi | The Job ends, and a finished pod no longer counts. 768 Mi is the peak measured for this realm under a 1 Gi limit, about 735 MB, on Keycloak 26.6.4 |
| Import alone, if RHBK refuses `resources` | 1,700 Mi | 2,318 Mi | Passes, so the realm goes first in either case |
| Import plus cmapi, operator default | 2,276 Mi | 1,742 Mi | Under the line. **This order is never run** |
| Steady | 576 Mi | 3,442 Mi | |
| The database plus the realm-sync Job | 352 Mi | 3,666 Mi | Step 20. The Job requests 96 Mi, and it ends before the workloads start |
| Steady plus the realm-sync Job | 672 Mi | 3,346 Mi | What step 19 asks for. It is more than the run uses after the import, because the Job and the workloads do not run together |

## A second cluster: kind

The owner asked on 2026-11-18 for a long-lived kind cluster on this Mac, imported into the CRC instance as docs/02 designs [cluster import](24-cluster-onboarding.md). The [cluster-onboard operation](../cmapi/src/cmapi/ops/templates/cluster-onboard.yaml) waits for import, runs preflight, and runs its smoke test and cleanup (#1047). Adding an unlisted cluster to the registry still requires an operator to open the clusters.yaml PR (`cmapi/src/cmapi/ops/templates/cluster-onboard.yaml:3`). For this cluster, `deploy/kind-import/` installs the baseline and this pull request supplies the registry entry. First made by OB1 run 22 on 2026-11-18.

| Part | What there is |
|---|---|
| The cluster | kind `cmapi-test` (`KIND_EXPERIMENTAL_PROVIDER=podman`, kind v0.33.0), one node, the node image `kind-test.sh` pins, from `deploy/kind-import/kind-cmapi-test.yaml` |
| Its API server | Published on the Mac's LAN address, `https://192.168.86.110:16443`. Its certificate adds `host.crc.testing` and `192.168.86.110` to kind's names, through a kubeadm `ClusterConfiguration` patch of `apiServer.certSANs` |
| The baseline's part on it | `deploy/kind-import/reader.yaml`: namespace `cmapi-system`, ServiceAccount `cmapi-reader` with no long-lived token Secret, and ClusterRole and binding `cmapi-reader`, with the same ClusterRole rules as the CRC reader, including nodes. Both readers have a Role for self-renewal. The SCC, User and Group rules have no effect on plain Kubernetes. No monitoring grant: kind runs no OpenShift monitoring (no `openshift-monitoring`, no `monitoring.coreos.com`), so there is nothing to grant. The CRC instance reads usage, so its import check gives `KIND_CMAPI_TEST`, still `connected`, the one finding `usage: the cluster serves no monitoring.coreos.com/v1, so it has no OpenShift monitoring`, and its usage is unavailable for that reason (#724). The token issuer (#895): `examples/baseline/cmapi-issuer-rbac.yaml` as it is, the same file as CRC's step 7: ServiceAccount `cmapi-issuer`, policy and binding `cmapi-issuer-declared-only`, ClusterRole `cmapi-issuer` bound in no namespace, and Role and RoleBinding `cmapi-issuer-renew` |
| The import, on the hub | Secret `cmapi-imports/cmapi-cluster-kind-cmapi-test`, from `deploy/kind-import/import-secret.py`: labelled `cmapi.net/secret-type: cluster` and `cmapi.net/cluster-id: KIND_CMAPI_TEST`, annotated `cmapi.net/managed-by: cluster-baseline` and `cmapi.net/token-expires-at`. It holds `apiUrl`, a TokenRequest token for `cmapi-system/cmapi-reader` with a requested duration of 7 days by default, `caData` (kind's CA), `tlsServerName: host.crc.testing` (#434) and `insecure: "false"`. The token goes from `kubectl create token` to `oc apply -f -` through pipes and shell memory. With `tlsServerName`, cmapi checks the certificate against `host.crc.testing`, which `certSANs` names, instead of the address; a cmapi before #434 ignores the field and checks the address, which `certSANs` names too, so the Secret works with both. The address stays in `certSANs` until every cmapi that reads this Secret has #434 |
| The issuer's import, on the hub (#895) | Secret `cmapi-imports/cmapi-issuer-kind-cmapi-test`, from `import-secret.py --issuer`: labelled `cmapi.net/secret-type: token-issuer` and `cmapi.net/cluster-id: KIND_CMAPI_TEST`, annotated as the reader's, with one key, `token`, a TokenRequest token of `cmapi-system/cmapi-issuer` for the same duration. cmapi sends it only over the reader import's `apiUrl`, `caData` and `tlsServerName`. `KIND_CMAPI_TEST` is `writes: false`, so its issuance answers 422 `cluster-not-writable` before the import is read; what kind proves is the import and the worker's renewal of it (`cluster_token_renewed` with `identity=system:serviceaccount:cmapi-system:cmapi-issuer`) |
| The registry | `KIND_CMAPI_TEST` in `clusters.yaml`: environment `rnd`, `writes: false` |
| The firewall | pf anchor `com.apple/cmapi-kind`, from `deploy/kind-import/pf-cmapi-kind.conf`: the LAN's traffic to the API port is dropped at `en8` |
| Kyverno and the bundle | Kyverno v1.20.0 (chart 3.10.0, `deploy/kyverno/kind-values.yaml`) and the 31 policies of `rnd`, from `deploy/kind-import/kyverno.sh` (#430, below) |

**Up and down.** `deploy/kind-import/up.sh <cmapi-cluster-configs checkout>` creates the cluster, or reuses it, applies the reader and the token issuer, installs Kyverno and the `rnd` bundle from the checkout (`kyverno.sh`, below), and writes both import Secrets, each with a new token. It requests and checks both tokens before it writes either, so a refused TokenRequest or check leaves the hub as it was; the two writes commit one by one, so when the issuer's is refused after the reader's (a renewal by the worker in between, for one) the reader's new import stays and the issuer's is as the worker left it, and up.sh run again reads both versions anew. `deploy/kind-import/down.sh` deletes, each by name, the issuer's import Secret, the reader's, and then the cluster, so cmapi retires `KIND_CMAPI_TEST` instead of reading it as unreachable. The issuer's goes first: an issuer import whose cluster has no reader import fails the worker's renewal on every scan. What up.sh makes it records (`deploy/kind-import/receipts.sh`, under `~/.local/state/cmapi/receipts/kind-cmapi-test/`): the full ID and the creation time podman gives the node, read right after `kind create`, and the uid of each import Secret it creates. down.sh deletes only by those: each Secret with its uid as a DeleteOptions precondition, then the cluster with kind's own `kind delete cluster --name cmapi-test`, and only when kind's label `io.x-k8s.kind.cluster=cmapi-test`, by which kind finds a cluster's nodes and deletes them with their volumes (podman provider, `ListNodes` and `DeleteNodes`), names exactly one container and it is the recorded one, the same ID and creation time. It reads them all first, so anything there without its receipt (`deploy/kind-test.sh`'s `cmapi-test`, a node made again by hand from the same file, a second node under the label, a Secret someone restored, anything made before receipts) stops it with nothing deleted, and it prints the command to delete that one by hand after checking it. up.sh reuses a `cmapi-test` only when its node is the recorded one. Two windows stay: the node is read right after `kind create`, and kind's delete reads its label again after the check. Receipts are kept after a delete; a new create replaces them. Both stop before they write anything when `oc` is not CRC's, when `kind-cmapi-test.yaml`, its `certSANs` and the pf anchor do not name one address, when the Mac no longer holds that address (a moved DHCP lease), or when the certificate the API server serves does not name it and `host.crc.testing`. up.sh also stops unless kind's CA verifies `/version`, and before it writes anything unless the checkout's `policies/env/rnd/` is clean at a commit. `deploy/tests/kind-import-test.sh` holds each of these on stubs, and that neither token is on an argument list.

**During a #92 load run**, pause the long-lived kind node and start it again afterwards (decision 53). Its CRC import reads unreachable while paused. Decision 54 resized the Podman VM to 4 CPUs and 8 GiB.

**Delete before every CRC deploy.** The owner's rule, 2026-11-18: each CRC deploy runs `deploy/kind-import/down.sh` first, since `crc-guard.py preflight` (step 2) stops on any kind cluster and its message says so, and `kind-test.sh` refuses the taken name. After the run, `up.sh <checkout>` brings the cluster, its Kyverno and bundle, and its two imports back. After the imports are restored, `KIND_CMAPI_TEST` shows as connected when a relist completes its connection checks successfully. The default wait between relists is five minutes.

**How CRC reaches it.** Red Hat's guide names `host.crc.testing` for a service on the host, and it resolves in CRC's pods to `192.168.127.254`. Connections to it time out here, because CRC's `host-network-access` is off (the default), and turning it on takes a CRC stop and start. gvproxy's outbound NAT does reach the Mac's own LAN address, so the API server is published there, verified against kind's CA. `/version` answered 200 over TLS 1.3 from the `cmapi-api` pod, and CRC's own CA was refused. The owner kept the LAN address and added the firewall (2026-11-18). Turning on `host-network-access` would let `apiUrl` move to `https://host.crc.testing:16443` with no new certificate.

**The firewall.** The owner's decision, 2026-11-18: keep the LAN address, and drop other devices' traffic to it. CRC's gvproxy and this Mac reach the address over the loopback, which the rule does not touch (`route -n get 192.168.86.110` answers `interface: lo0`).

This rule belongs to this lab Mac alone: it is not part of cmapi and ships in no chart, manifest or image. cmapi consumes a network path from the hub to each cluster's API server, which the platform team provides, and it never opens, closes or manages a firewall. A real fleet keeps that path private to the hub (a private network, a VPN or an egress rule on the hub), and the import Secret's `apiUrl` names it.

```bash
sudo pfctl -a com.apple/cmapi-kind -f deploy/kind-import/pf-cmapi-kind.conf   # load the anchor
sudo pfctl -E                                     # enable pf; keep the token it prints
sudo pfctl -a com.apple/cmapi-kind -s rules       # verify: the one block rule
sudo pfctl -s info | head -1                      # verify: Status: Enabled
```

Then `/version` from the `cmapi-api` pod must still answer 200. To undo: `sudo pfctl -a com.apple/cmapi-kind -F all`, then `sudo pfctl -X <token>`. pf's state does not survive a reboot of the Mac, so it is loaded again after one. That a device on the LAN is refused has not been tested from one.

**A moved address.** `down.sh --stale` deletes the two Secrets and the cluster even though the address moved. Then put the new address in `kind-cmapi-test.yaml` (`apiServerAddress` and `certSANs`) and in `pf-cmapi-kind.conf`, reload the anchor, and run `up.sh`.

**Why writes are off.** The kind cluster has no GitOps folder and no Argo CD, and this instance delivers by apply on the hub. With `writes: false`, a plan or a request on it gets 422 `cluster-not-writable` before anything is planned (`test_the_kind_cluster_is_rnd_and_never_written`). Reads work.

**Rotation.** The worker renews kind's two imports automatically, including when workload writes are off. Use `deploy/kind-import/up.sh <checkout>` for first-time setup and as a manual fallback on the same alert or failure event as CRC. Use the configured duration, for example `CMAPI_TOKEN_DURATION=1h deploy/kind-import/up.sh <checkout>`. The version check makes a manual refresh safe while the worker runs.

### Kyverno and the `rnd` bundle on kind

The owner's decision, 2026-11-18 (#430): Kyverno goes on the kind cluster, so `rnd`'s bundle, the 31 policies of `cmapi-cluster-configs` `policies/env/rnd/`, runs on a cluster, and the Policies tab shows `KIND_CMAPI_TEST` on it. Before, its row read "Kyverno not installed" (`state: not-installed`, `bundle: null`), and the bundle ran on no cluster.

`deploy/kind-import/kyverno.sh <checkout>` does it, and `up.sh` runs it after the reader, before the import Secret. Run it alone after a pull request that changes `policies/env/rnd/` merges. In order:

1. It stops before it writes anything unless the checkout's `policies/env/rnd/` is clean at a commit and holds the three files, and unless the kubeconfig's context is `kind-cmapi-test` and its server `https://192.168.86.110:16443`. It never reaches CRC: each kubectl call names kind's kubeconfig, each helm call names it and the context and clears helm's `HELM_KUBE*` variables (`HELM_KUBEAPISERVER`, `HELM_KUBECAFILE` and the rest win over both flags), and it runs no `oc`.
2. `helm upgrade --install` of chart 3.10.0 (Kyverno v1.20.0, the CLI pin) with `deploy/kyverno/kind-values.yaml`, `--wait --timeout 8m`. A failed install stops it before any policy.
3. A server dry run of the three files, with field manager `cmapi-policies`. The apply runs only when the dry run exits 0, and a refused dry run stops the script (`|| die`: in a script under `set -e`, a bare `&&` list that fails does not stop it).
4. It waits until each policy of the files is ready, then prints the count and the commit.

The bundle is read from the checkout, not fetched on each run: the operator chooses the commit, the script prints it and refuses a changed working copy. The chart comes from Kyverno's repository.

`kind-values.yaml` makes CRC's choices ("Kyverno", above): the webhooks scoped to `cmapi.net/managed=true`, `forceFailurePolicyIgnore`, the background and cleanup controllers off, and the reports controller at 128 Mi requested and a 256 Mi limit (CRC's measurement under its bundle, #432). It drops OpenShift's `runAsUser` and `runAsGroup` nulls: kind is plain Kubernetes, so the chart's own security context (65534, non-root) stays.

```bash
CCFG="$(mktemp -d)/cmapi-cluster-configs"
gh repo clone ephico2real2/cmapi-cluster-configs "$CCFG" -- --quiet
git -C "$CCFG" checkout --detach "$MERGED"         # the merge commit of the bundle's pull request
deploy/kind-import/up.sh "$CCFG"                   # or, with the cluster up and imported: deploy/kind-import/kyverno.sh "$CCFG"
```

**Verify**, from the repository's root, then the same folder:

```bash
KC=$PWD/.cmapi-test.kubeconfig; cd "$CCFG/policies/env/rnd"
kubectl --kubeconfig="$KC" get pods -n kyverno     # the admission and reports controllers Running
kubectl --kubeconfig="$KC" get validatingpolicies.policies.kyverno.io -o go-template='{{range .items}}{{.metadata.name}} {{.spec.validationActions}} {{.status.conditionStatus.ready}}{{"\n"}}{{end}}' \
  | grep -E '^cmapi-(metadata|quota|limits)-rnd-' \
  | awk '{ n++ } !/ \[Audit Warn\] true$/ { print "NOT AUDIT OR NOT READY: " $0 } END { print n + 0 " policies" }'
diff <(awk '/^  name: /{ n = $2 } /cmapi\.net\/policy-digest:/{ print n, $2 }' cmapi-metadata-rnd.yaml cmapi-quota-rnd.yaml cmapi-limits-rnd.yaml | sort) \
     <(kubectl --kubeconfig="$KC" get validatingpolicies.policies.kyverno.io -o go-template='{{range .items}}{{.metadata.name}} {{with .metadata.annotations}}{{index . "cmapi.net/policy-digest"}}{{end}}{{"\n"}}{{end}}' | grep -E '^cmapi-(metadata|quota|limits)-rnd-' | sort) \
  && echo "digests: the files'"
kubectl --kubeconfig="$KC" get policyreports -A; kubectl --kubeconfig="$KC" get clusterpolicyreports
```

Then `GET /api/v1/policies/results` on CRC's cmapi must answer, for `KIND_CMAPI_TEST`, `state: ok`, `liveActions: [Audit, Warn]`, `bundle` with `expected`, `live`, `current` and `ready` all 31 and nothing missing or differing, and `counts` with numbers, not null. As with CRC, an apply prunes nothing: after a bundle change, list the `cmapi-*-rnd-*` policies the files no longer hold with the `comm` of "cmapi's policy bundle on CRC", and delete each by name.

**Measured, 2026-11-18** (#430; kind `cmapi-test`, Kubernetes v1.35.8, bundle at `cmapi-cluster-configs` f545841):

- `kyverno.sh` took 3 min 55 s, rc 0: Kyverno installed, the dry run and the apply passed, and 31 policies were ready.
- Both pods Running with no restart. The admission controller failed one startup probe while its certificate was made (`tls: internal error`), then passed.
- 31 ValidatingPolicies `[Audit Warn]` and ready, each with its file's digest, and no `vpol-*` ValidatingAdmissionPolicy. Each policy's webhook fails open (`Ignore`) and selects `cmapi.net/managed=true`.
- No policy report: kind has no namespace labelled `cmapi.net/managed=true`, and every policy narrows to managed objects, so 0 reports is the expected answer.
- Memory (`crictl stats` on the node, at the end): the admission controller 102 MB, the reports controller 54 MB. The kind node's container went from 514 MB to 1.08 GB (`podman stats`).
- CRC's cmapi (`GET /api/v1/policies/results` as `cmapi.operator`): `KIND_CMAPI_TEST` went from `not-installed`, `bundle: null`, to `ok`, `liveActions: [Audit, Warn]`, `bundle` 31 expected, live, current and ready, and `counts` all 0. Each `rnd` policy's counts went from null to 0. CRC's own row did not change.
- The load (#157): the Mac's load average went from 7.46 before to 11.41 at its peak during the install. `keycloak-0` did not restart, and the read-only watch of every realm recorded no breach.

**Rollback**, from the same folder:

```bash
kubectl --kubeconfig="$KC" delete -f cmapi-metadata-rnd.yaml -f cmapi-quota-rnd.yaml -f cmapi-limits-rnd.yaml
env -u HELM_KUBEAPISERVER -u HELM_KUBETOKEN -u HELM_KUBECAFILE -u HELM_KUBEINSECURE_SKIP_TLS_VERIFY -u HELM_KUBETLS_SERVER_NAME \
    -u HELM_KUBEASUSER -u HELM_KUBEASGROUPS -u HELM_KUBECONTEXT \
    helm uninstall kyverno -n kyverno --kubeconfig "$KC" --kube-context kind-cmapi-test
```

The first command deletes the 31 policies by the names in the files, and nothing else. The second removes Kyverno; the chart's pre-delete hook removes its webhooks first. It clears every `HELM_KUBE*` variable, as `deploy/kind-import/common.sh` does: Helm lets `HELM_KUBEAPISERVER` and its peers override `--kubeconfig` and `--kube-context`, so an inherited one could aim the uninstall at another cluster (OB3, PR #433). `down.sh` needs neither: it deletes the whole cluster.

## The Git webhook (optional, #783)

The worker polls each open pull request every `delivery.pollInterval`. `POST /api/v1/webhooks/git` makes the poll run at once
when the Git host reports a change: a pull request closed, reopened or pushed to, or a CI workflow run completed. Polling stays
the fallback, so the webhook is optional. It is off on CRC: GitHub delivers from its own servers, and `apps-crc.testing` is
a name of this Mac's CRC that they cannot reach. An instance whose public URL the host reaches turns it on in three steps,
with `CMAPI_PUBLIC_URL` set to instance.yaml `publicUrl` and `CMAPI_CONFIG_REPO` to the `owner/name` of the cluster-configs
repository, and `gh` signed in as an owner of it: "You must be a repository owner or have admin access in the repository to
create webhooks in that repository" (docs.github.com, "Creating webhooks", read 2026-12-01).

```bash
( set -euo pipefail
  # 1. The secret, written once into Secret cmapi-git-webhook (key secret). No value is printed or passed as an argument.
  deploy/secrets.sh --issuer https://keycloak.apps-crc.testing/realms/cmapi --ca-file "$CMAPI_CRC_CA" --git-webhook
  # 2. The API reads the Secret when it starts; started without it, the receiver answers 404 webhook-not-configured.
  oc rollout restart deployment/cmapi-api -n cmapi && oc rollout status deployment/cmapi-api -n cmapi --timeout=300s
  # 3. The same secret on the host: read from the Secret into the request body on stdin, never into an argument or a file.
  oc get secret cmapi-git-webhook -n cmapi -o jsonpath='{.data.secret}' 2>/dev/null | base64 -d \
    | python3 -c 'import json,sys; print(json.dumps({"name": "web", "active": True, "events": ["pull_request", "workflow_run"],
        "config": {"url": sys.argv[1], "content_type": "json", "insecure_ssl": "0", "secret": sys.stdin.read()}}))' \
        "$CMAPI_PUBLIC_URL/api/v1/webhooks/git" \
    | gh api --method POST "repos/$CMAPI_CONFIG_REPO/hooks" --input - >/dev/null
)
```

`content_type` must be `json`: GitHub's default is `form` ("Supported values include json and form. The default is form",
docs.github.com, "REST API endpoints for repository webhooks", read 2026-12-01), and cmapi answers a form body 422
`validation-failed`. The two events are the ones the worker's check reads; GitHub advises "You should only subscribe to the
webhook events that you need".

**Check it.** GitHub sends a `ping` when the hook is created. Its answer, under the hook's Recent Deliveries, is 200 with
`"outcome": "ignored"`. A 403 `webhook-signature-invalid` means the two secrets differ; a 404 `webhook-not-configured` means
the API started without the Secret (step 2). Each delivery is logged as `git_webhook` and counted in
`cmapi_git_webhook_deliveries_total{outcome}`; one that moved a waiting check writes the request event `git_webhook`.

**Rotate it.** Delete the Secret, write it again with step 1, restart the API, and set the new value on the host with
`PATCH repos/$CMAPI_CONFIG_REPO/hooks/<id>/config` in the same way. Deliveries signed with the old value between the two are
refused 403 and are redelivered from the host's Recent Deliveries; polling covers them meanwhile.

## Argo CD Notifications (optional, #26)

The worker reads each merged request's cluster every `delivery.pollInterval`. `POST /api/v1/webhooks/argocd` makes that read run
at once when a cluster's Argo CD reports a sync. Polling stays the fallback, so it is optional; the per-cluster `syncSignal:
notify` that would lengthen the poll is #767 and not built. Argo CD Notifications signs nothing: its webhook service sends the
template's body with configured headers (Argo CD docs, "Webhook", read 2026-12-02: "`headers` - optional, the headers to pass
along with the webhook"). So each cluster has its own bearer token: a key of Secret `cmapi-argocd-webhook` in cmapi's namespace,
named by the cluster ID, and the same value in that cluster's `argocd-notifications-secret`. Only a key that is a cluster ID
authenticates (#891). A token that a key the release before #891 took (such as `ocp-gf1`) shares with a cluster's key is refused
as ambiguous: when renaming a key, give the new one a new token. The API mounts the Secret as a
folder (`CMAPI_ARGOCD_WEBHOOK_TOKENS_DIR`, `deploy/manifests/components/cmapi/20-api.yaml`) and reads it at each notification,
so a rotated token needs no restart; with no Secret the receiver answers 404 `webhook-not-configured`.

```bash
( set -euo pipefail
  CLUSTER=CRC                     # the cluster ID, as GET /api/v1/clusters gives it
  # 1. Run in the CRC example context. Keep both token values out of process arguments.
  umask 077
  token_dir=$(mktemp -d)
  trap 'rm -rf -- "$token_dir"' EXIT
  python3 -c 'import secrets; print(secrets.token_urlsafe(32), end="")' > "$token_dir/token"
  oc create secret generic cmapi-argocd-webhook -n cmapi --from-file="$CLUSTER=$token_dir/token" \
    --dry-run=client -o json | oc apply --server-side --field-manager="cmapi-webhook-$CLUSTER" -f -
  python3 -c 'import json,sys; json.dump({"stringData": {"cmapi-token": sys.stdin.read()}}, sys.stdout)' \
    < "$token_dir/token" > "$token_dir/patch.json"
  oc patch secret argocd-notifications-secret -n openshift-gitops --type merge --patch-file="$token_dir/patch.json"
  # 2. The service, the template and the trigger, in the same Argo CD's argocd-notifications-cm.
  oc apply --server-side --field-manager=cmapi-notifications -n openshift-gitops -f - <<YAML
apiVersion: v1
kind: ConfigMap
metadata: {name: argocd-notifications-cm}
data:
  service.webhook.cmapi: |
    url: $CMAPI_PUBLIC_URL
    headers:
    - {name: Authorization, value: Bearer \$cmapi-token}
    - {name: Content-Type, value: application/json}
  template.cmapi-sync: |
    webhook:
      cmapi:
        method: POST
        path: /api/v1/webhooks/argocd
        body: |
          {"clusterId": "$CLUSTER", "application": "{{.app.metadata.name}}",
           "revision": "{{.app.status.operationState.syncResult.revision}}", "phase": "{{.app.status.operationState.phase}}",
           "finishedAt": "{{.app.status.operationState.finishedAt}}", "syncStatus": "{{.app.status.sync.status}}",
           "healthStatus": "{{.app.status.health.status}}"}
  trigger.on-cmapi-sync: |
    - when: app.status.operationState != nil and app.status.operationState.phase in ['Succeeded', 'Failed', 'Error']
      send: [cmapi-sync]
YAML
  # 3. The subscription, on the root Application that cmapi reads (integrations.yaml delivery.argocd.rootApplication).
  oc annotate application cluster-configs-crc -n openshift-gitops --overwrite \
    notifications.argoproj.io/subscribe.on-cmapi-sync.cmapi=""
)
```

The `cmapi-notifications` field manager owns the three notification entries it applies. The body must name the cluster whose token it sends: a token of one
cluster for another is 401 `webhook-token-invalid`. Argo CD retries a 5xx with the same body ("The webhook service will
automatically retry the request if it fails due to network errors or if the server returns a 5xx status code", the same page),
and cmapi acts on one body once: the answer to a retry is 200 `duplicate`.

**Check it.** Sync the root Application. The API logs `argocd_webhook` with `outcome` `queued` when a merged request was waiting,
or `ignored`; `cmapi_argocd_webhook_deliveries_total{outcome}` counts them. Not proven on CRC: the service test drives it
(`cmapi/tests/service/test_argocd_webhook_26.py`).

## Trying it without CRC

`deploy/kind-test.sh` runs the components on a `cmapi-test` kind cluster on Podman, and the tests in `.github/workflows/ci.yml`, job `manifests`, hold the rest. Never run a kind cluster during a CRC step: `preflight` stops on one, and `deploy/kind-import/down.sh` deletes the long-lived one (above).

## Not proven before the run

These were the gaps before the CRC walk. For subsequent measurements see `build-tracker.md`, including run 50c (#26).

RHBK's Job on `spec.resources`; `restricted-v2`; the import of both images from GHCR with Secret `cmapi-ghcr-pull`, and their pull through the integrated registry (`deploy/tests/crc-scripts-test.sh` runs `crc-image.sh` on a stub `oc` and stub registry answers; CI's first push to GHCR is after #545 merges); the `cmapi-portal` image on a cluster (CI builds it and runs `deploy/tests/front-door-test.py --image` on it); the front door on a cluster: nginx resolving the headless Service `cmapi-api-pods` through the pod's DNS server, the router's `set-forwarded-headers: replace`, and the portal's sign-in through it; OVN-Kubernetes enforcing the policy; the router through it; `ldaps` through Keycloak's truststore on a new realm; user workload monitoring; a real restart's recovery; the backup against `postgres-0` itself; `apply-test-identities.sh` against the real server's rules, memberOf overlay and gate group (`deploy/tests/ldap-identities-test.sh` runs it on the same image, `osixia/openldap:1.5.0`, with rules shaped as the server's and the overlay both ways); what `oc whoami` prints for kubeadmin on this CRC (either form passes). The full request flow (#157): the GitHub adapter against GitHub itself (#61; `test_crc_environment.py` runs CRC's configuration end to end on a fake Git host and a fake cluster); `/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem` in the running image (the image's build stage fetches from github.com with the same base image's system trust, which is inferred evidence); the admission policy on OpenShift, including a server dry run as the worker; a RoleBinding to `cmapi-token-issuer`, which no ClusterRole defines on CRC yet, accepted on the strength of `bind` alone; the repository's Actions reporting `ci/kubeconform` and `ci/kyverno`. `crc-proof.sh` has run only on stubs. The reader's three objects in `openshift-monitoring` (#310): a server dry run on CRC 4.22.14 admitted them and persisted nothing, and SubjectAccessReviews without `system:authenticated` answered `false` for both reads before them (2026-11-26); the reads with them are step 23's. The measurements used community Keycloak 26.6.4, since 26.6.7 is not on quay, so that RHBK behaves the same is inferred.
