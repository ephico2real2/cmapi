# Argo CD delivery: install, prove, take away

This guide installs cmapi's own Argo CD on a cluster, proves one namespace through it, and removes it again (#64, #65, story #28).
The design is [`docs/reviews/2026-11-05-deployment-design.md`](reviews/2026-11-05-deployment-design.md): Argo CD Core in namespace
`cmapi-argocd`, an ApplicationSet that makes one Application per namespace folder, deletes held until an operator confirms them, and
an admission policy that keeps Argo CD's controller to the namespaces cmapi manages. The sources each decision rests on, quoted, are
in [`reviews/2026-12-09-issue-64-argocd-kind/research.md`](reviews/2026-12-09-issue-64-argocd-kind/research.md).

Run on kind (`cmapi-test`, Podman) on 2026-12-09. **Not run on CRC yet**: CRC still delivers with `apply` (docs/13, "The full request
flow"), and the steps below for CRC are Wave 5's.

## What it installs

| Object | Scope | From |
|---|---|---|
| Namespace `cmapi-argocd` | cluster | `deploy/manifests/bootstrap/00-namespace.yaml` |
| CRDs `applications.argoproj.io`, `applicationsets.argoproj.io`, `appprojects.argoproj.io` | cluster | upstream `core-install.yaml` at v3.5.9's commit, checked by SHA-256 |
| ValidatingAdmissionPolicy and binding `cmapi-argocd-managed-only` | cluster | `bootstrap/30-containment/10-managed-only-policy.yaml` |
| ClusterRole and ClusterRoleBinding `cmapi-argocd-application-controller` | cluster | `bootstrap/30-containment/20-controller-rbac.yaml` |
| Role and RoleBinding `cmapi-reader-applications` | `cmapi-argocd` | `bootstrap/30-containment/30-reader-applications.yaml` |
| Argo CD Core: 4 ServiceAccounts, 3 Roles and their bindings, 6 ConfigMaps, Secret `argocd-secret`, 4 Services, 3 Deployments, the controller's StatefulSet, 4 NetworkPolicies | `cmapi-argocd` | `bootstrap/20-argocd/argocd-core.yaml` |
| AppProject `cmapi-namespaces`, ApplicationSet `cluster-configs-crc` | `cmapi-argocd` | `bootstrap/crc/`, with `--environment crc` only |
| Secret `cmapi-cluster-configs-repo` (the deploy key) | `cmapi-argocd` | `argocd-bootstrap.py repo-credential` |

At run time Argo CD adds, in `cmapi-argocd`: Secret `argocd-redis` (Redis's password, made by its init container) and one
Application per namespace folder. Through those Applications it creates and deletes the managed namespaces themselves.

Requests: memory 256 Mi (controller 128, repo-server 64, ApplicationSet controller 48, Redis 16) and CPU 110m (50, 10, 25, 25); memory limits 960 Mi.
CRC's stop line is 2 GiB of request headroom (`crc-guard.py headroom`), which the installer checks before its first write on CRC,
for the requests of every workload of the install, the ones there already included: an update starts a Deployment's new pod before
its old one stops ("Max Surge ... The absolute number is calculated from the percentage by rounding up. The default value is 25%",
kubernetes.io, Deployments), so for that while the node holds both. The CRC proof checks the same line before its first write.

## Install

Every script refuses a cluster it was not pointed at: `--target crc` stops unless `oc`'s current context talks to
`https://api.crc.testing:6443`, and then names that context and that server in every later call, so a context switched in another
shell during the run changes nothing; `--target kind` stops unless every node of the context is kind's. `--environment crc` is
refused with `--target kind`. Run them with the cmapi venv's python (they need PyYAML), from the
repository's root.

```bash
# kind, Podman: Core's NetworkPolicies stop the pods' DNS replies there (below), so they are left out
deploy/argocd-bootstrap.py --target kind --kubeconfig <kind kubeconfig> install --without-netpol
# CRC (Wave 5): with CRC's AppProject and ApplicationSet; the NetworkPolicies stay
deploy/argocd-bootstrap.py --target crc install --environment crc
```

Each object is created with a receipt (`~/.local/state/cmapi/receipts/argocd-<target>/`), the uid the API server gave it. Run it
again to update: an object whose receipt is current is applied server-side with that uid, so an object made at that name since is
refused by the API server ("metadata.uid: ... field is immutable"), not taken over; an object that is there without a receipt stops
the run before its first write, so the install never takes over another Argo CD's CRDs or anyone else's object. Measured on kind:
an install over this one updated its 35 objects, each by its uid (`reviews/2026-12-09-issue-64-argocd-kind/review-r2/08-M3-reinstall-kind.log`).

The order holds the controller in: the admission policy is created before the controller's ClusterRole, and both before Argo CD runs.

On kind each Argo CD pod runs as UID 54321 in group 0, as OpenShift runs a pod with an arbitrary UID; the files ship with no UID, and
CRC's `restricted-v2` assigns one.

## The repository credential

The configuration repository `ephico2real2/cmapi-cluster-configs` is private, so Argo CD needs a read-only key. One deploy key per
cluster, made by the repository's owner, never the bot's key (which can write):

1. Make the key, with no passphrase (Argo CD cannot type one):
   `ssh-keygen -t ed25519 -N '' -C 'argocd-crc' -f ~/cmapi-argocd-key/id_ed25519` (in a folder made with `mkdir -m 700`).
2. On GitHub, the repository's **Settings → Deploy keys → Add deploy key**: the `.pub` file, **Allow write access** left off.
3. Load it: `deploy/argocd-bootstrap.py --target crc repo-credential --key-file ~/cmapi-argocd-key/id_ed25519`. It refuses a key with a
   passphrase or of another type, a URL other than the ApplicationSet's, an `argocd-ssh-known-hosts-cm` that is not the reviewed
   file's word for word (one more key, a wildcard or a hashed host line there would decide which server Argo CD trusts as GitHub),
   and a reviewed file that lacks a key GitHub publishes (`api.github.com/meta`: a rotation, to review into the file first). The key
   goes to the API server in the request body; it is never an argument or a line of output, and a failed write shows the API
   server's reason (`Invalid`, `Conflict`, ...) but not kubectl's message, which can quote the request. Run again, it replaces the
   key of the Secret it made, by that Secret's uid. Measured on kind with a throwaway key: created, replaced, and refused once the
   live file held one more `github.com` line (`reviews/2026-12-09-issue-64-argocd-kind/review-r2/07-M1-credential-kind.log`).
4. Delete the local copy.

## The instance's configuration

In `deploy/manifests/environments/crc/20-config.yaml`, `integrations.yaml` (or CRC's own `delivery` in `clusters.yaml`):

```yaml
delivery:
  mode: argocd
  argocd: {"controllerServiceAccount":"system:serviceaccount:cmapi-argocd:argocd-application-controller","namespace":"cmapi-argocd","rootApplication":"cluster-configs-{clusterId}-{namespace}"}
```

`rootApplication` names one Application per namespace, as the ApplicationSet makes them (`core/sync.py`, `application_name`). This
change is Wave 5's, with the CRC run; apply mode is removed by #84 only after it.

## The proof

```bash
PYTHONPATH=cmapi/src deploy/argocd-proof.py --target kind --kubeconfig <kind kubeconfig> run
PYTHONPATH=cmapi/src deploy/argocd-proof.py --target crc run --ca <bundle from deploy/crc-trust.sh --mac-ca>
```

**On CRC** the proof creates and deletes one namespace, `abc-argoproof-dev` (`CRC_PROOF_NAMESPACE` in the script; it refuses any
other name), with its folder `clusters/CRC/namespaces/abc-argoproof-dev/` in the configuration repository: that one name is what a
CRC run adds outside the objects of the install, and the owner is shown it before the run. It checks the stop line first, sends
its tokens and the test users' passwords only to CRC's own front door and issuer, and never follows a redirect. It uses cmapi's API
alone:
`cmapi.requester` creates `abc-argoproof-dev`; the approval rules decide; the worker
opens, checks and merges the pull request; Argo CD syncs; the request ends `synced` with the worker's `argocd` reads among its events.
Then the delete, approved by `cmapi.approver-platform`, merged; the Application waits on `Delete=confirm` with the namespace still
there and the request `awaiting_prune`; the proof's `approve-delete` confirms it; the namespace goes and the request ends `synced` on
the worker's read of absence. It records `oc adm top node` before and after.

**On kind** cmapi has no Git host, so the proof plays the request path and nothing else: cmapi's renderer makes the folder from CRC's
configuration, and a commit to a repository served by `git daemon` inside the cluster, to Argo CD only, stands for the merged pull
request. The AppProject and ApplicationSet are CRC's files with only the repository and the cluster id swapped. Argo CD and the
worker's read are the real ones: `ArgoCdSignal`, `not_synced` and `confirmed_by_read` from `core/sync.py`, with the reader's identity.
It then measures the two accidents the design left open: `namespace.yaml` removed alone, and the ApplicationSet deleted.

## Confirming a delete

```bash
deploy/argocd-proof.py --target crc approve-delete <namespace> --request <the delete request's id> --ca <bundle>
```

It refuses unless the cluster's ApplicationSet is there, this namespace's Application is deleting, and on CRC the request is a cmapi
delete of this namespace on CRC (its `clusterId`) that is `awaiting_prune`. It names every other Application that is deleting and
does not refuse for them: two deliberate deletes at once are each approved on their own request (the coordinator's ruling 1 in the
deployment design). Then it sets `argocd.argoproj.io/deletion-approved` to the current UTC time, by the uid of the Application it
inspected (a merge patch that carries `metadata.uid` fails on any other object of that name), and the time must not be earlier than
the Application's deletion: an approval given in advance is ignored. A person running `oc annotate` by hand
skips these checks; the admission policy cannot look up a request.

## If a commit removes `namespace.yaml` alone

The Namespace's own `Prune=confirm` (cmapi's renderer) holds it: the Application's sync waits, "waiting for pruning confirmation of
/Namespace/<namespace>", and the namespace stays Active. Restore the file in Git. The waiting operation was planned at the earlier
commit, so the restore does not end it: once the Application compares the restored commit, terminate the operation, and never approve
it, because `deletion-approved` also confirms that prune and would delete the namespace:

```bash
oc patch applications.argoproj.io <application> -n cmapi-argocd --type=merge -p '{"status":{"operationState":{"phase":"Terminating"}}}'
```

Measured on kind: 5 minutes after the restore the Application compared the restored commit as Synced while its operation still waited
at the earlier one; the patch ended it in a second ("Failed: Operation terminated"), the Application Synced and the namespace Active.
`approve-delete` refuses an Application that is not deleting, so it cannot confirm such a prune.

## If the ApplicationSet is deleted, or every folder goes at once

Each Application goes into deletion, and `Delete=confirm` holds every namespace. Nobody may approve meanwhile: `approve-delete`
refuses while the ApplicationSet is absent, and on CRC for any namespace without its own cmapi delete request awaiting the prune
(a removed folder has none); it names every Application that is deleting. Recovery: re-apply the ApplicationSet (or restore the
folders), then remove each held Application's finalizer
(`oc patch applications.argoproj.io <name> -n cmapi-argocd --type=json -p '[{"op":"replace","path":"/metadata/finalizers","value":[]}]'`);
the ApplicationSet makes it again, and it finds its namespace as Git has it.

## Take it away

```bash
deploy/argocd-bootstrap.py --target crc rollback --yes
```

It deletes this install's objects, each only while its live uid is its receipt's, with that uid and the live resourceVersion as
preconditions, in reverse order: the policy goes after the controller's role. **It never deletes the namespace `cmapi-argocd` or
the three CRDs.** Deleting a namespace deletes everything in it, and deleting a CRD deletes every object of it in every namespace;
the receipts name the install's own objects, never what was put beside them, and no check made before such a delete can hold until
it lands (an ApplicationSet can make an Application in between). `deploy/crc-rollback.sh` keeps cmapi's namespaces for the same
reason (#1038). Each kept one is named with the command that checks it and the command that deletes it, exactly as the run reaches
the cluster (on CRC with the pinned `--context` and `--server`), for a person to run after checking, for example:

```text
argocd-bootstrap: kept, never deleted by a rollback; a person checks each and deletes it:
  Namespace/cmapi-argocd: check oc --context <ctx> --server https://api.crc.testing:6443 get all,configmaps,secrets,serviceaccounts,rolebindings -n cmapi-argocd; then oc --context <ctx> --server https://api.crc.testing:6443 delete namespace cmapi-argocd
  CustomResourceDefinition.apiextensions.k8s.io/applications.argoproj.io: check oc ... get applications.argoproj.io --all-namespaces; then oc ... delete customresourcedefinition applications.argoproj.io
```

Before its first write it stops, doing nothing, on an object of the install's files whose live uid is not its receipt's, and on an
ApplicationSet, an AppProject or an Argo CD credential (a Secret labelled `argocd.argoproj.io/secret-type`) in the namespace that is
not this install's: someone else uses this Argo CD. It stops while any Application exists: deleting one deletes its namespace once
approved. Delete each namespace through a cmapi delete request first, or pass `--orphan-applications`. That checks, before its first
write, that every ApplicationSet is this install's and every Application is owned by one of them (its controller owner reference),
and stops on any other; it receipts each Application's uid, so a run stopped part-way can be run again; then it deletes each
ApplicationSet with its Applications orphaned, and each Application with Argo CD's own finalizers removed (another controller's
stay) and its delete conditional on the uid and resourceVersion that removal left, so a finalizer put back in between makes the
delete fail and the Application stay; an Application already being deleted gets no delete. Every namespace and object they delivered
stays where it is. It exits 0 when every object of the install but the kept ones is gone, and 1, naming each, when anything else is
left, an Argo CD object anywhere included.

Proven on stubs (`deploy/tests/argocd-bootstrap-test.py`: an Application made during the rollback, a ConfigMap someone put in the
namespace, an object made between a CRD's empty list and its delete; a finalizer put back after the orphan path removed it). Not yet
run on kind with this rule: the kind runs of the rollback (`09-rollback.log`, `review-r2/09-H1-orphan-rollback-kind.log`) record the
earlier behaviour, which deleted the namespace and the CRDs.

## Measured on kind

On `cmapi-test` (kind v0.33.0, node v1.35.8, one node of 4 CPUs and 4,905 Mi in Podman's machine), 2026-12-09. The logs are in
[`reviews/2026-12-09-issue-64-argocd-kind/kind-logs/`](reviews/2026-12-09-issue-64-argocd-kind/kind-logs/).

**The proof** (`05-proof-kind.log`), every stage passed:

| Stage | Measured |
|---|---|
| Create: merge to the Application | 184 s (the ApplicationSet's 3-minute Git poll) |
| Create: the Application Synced at the merge, and the worker's read confirming it | 12 s more: "1 Namespace, 1 ResourceQuota and 2 LimitRanges match the plan, as do 1 RoleBinding", every resource `Synced`, under the narrowed role with the policy in force |
| Delete: merge to the Application deleting | 349 s (the poll and the repo-server's revision cache) |
| Delete: held | the namespace Active for 60 s with no approval; the controller logged "Resource { LimitRange ... } requires manual confirmation to delete" |
| Delete: approved to gone | 11 s; the reader's read then found no namespace (the prune job's rule) |
| `namespace.yaml` removed alone | held: "waiting for pruning confirmation of /Namespace/abc-argoprune-rnd", the namespace Active; after the restore, see "If a commit removes `namespace.yaml` alone" |
| The ApplicationSet deleted (with the design's finalizer) | gone at once, its Application deleting 30 s later, the namespace Active; re-applied and the Application's finalizer removed, it was `Synced` again 11 s later with its namespace (#1067) |
| A folder holding a Deployment and a ResourceQuota for `kube-system` (`07-proof-kind-attack-scale.log`) | neither created: "Resource apps/Deployment miner is excluded in the settings" (`resource.inclusions`), and "namespace kube-system is not permitted in project 'cmapi-namespaces'", which fails the whole sync, so nothing of the folder was applied |

**The repository credential** (`08-credential-check.log`, with a throwaway key on no account): a key with a passphrase and an RSA key
refused; GitHub's three published keys found in `argocd-ssh-known-hosts-cm`; with the Secret loaded, Argo CD's answer for the private
repository was "ssh: handshake failed: ssh: unable to authenticate, attempted methods [none publickey]": the host was verified and the
key was offered, and only GitHub's refusal of an unknown key stopped it.
**Containment** (`03-containment-installed.log`, as the running controller's identity): 37 of 37 RBAC cases and 35 of 35 admission
cases as they must be: it may not delete or change its policy or binding, any webhook, ClusterRole or ClusterRoleBinding, escalate,
impersonate, exec, read a Secret elsewhere, or write a workload, a Role, a ConfigMap or a Secret; the policy refuses an unlabelled
namespace, a reserved name, another project's namespace (also by labelling it first), `pod-security.kubernetes.io/enforce` and other
reserved keys added or changed, and every RoleBinding whose subject or role is outside the shapes cmapi renders (a ServiceAccount of
the binding's own namespace, a Role of it or an allowlisted ClusterRole, the token issuer's). That policy did not compare a reserved
key the request removed: the review of #1079 added the rule in its three copies (this one, the chart's and CRC's deliverer), and three
removal cases. Measured on kind with the test as CI runs it: against the earlier policy the three removals were admitted
(`reviews/2026-12-09-issue-64-argocd-kind/review-r2/02-H3-containment-before.log`); with the rule, 37 of 37 RBAC and 39 of 39 admission cases (40 after the final pass added the managed namespace's DELETE as
an admitted case: `review-r2/24-containment-after.log`, 0 failures; against a mutant policy whose removal rule reads a DELETE that
case fails, `24-containment-delete-mutant.log`), a merge patch that leaves the
reserved keys admitted (`02-H3-containment-after.log`, the same folder). The same test as CI runs it (it creates and removes the files itself) passed after the rollback (`10-containment-selfcontained.log`); against upstream's `*`-on-`*` role in place of the narrowed one, 36 cases failed, among them "can-i delete validatingadmissionpolicies: yes" and "admitted: the delete of the containment policy" (`11-containment-upstream-role.log`).

**Cost.** Before the install the node's requests were CPU 1,150m and memory 546 Mi, its working set 1,245 Mi
(`01-install.log`). The install added 256 Mi and 80m of requests (802 Mi after; the CPU requests have since been set from the
measurements below, 110m in all). Working sets, from the kubelet's `/metrics/resource` (kind has no Metrics API, so not `kubectl top`;
it is what metrics-server reads), each CPU figure a rate over 15 s:

| When | Controller | ApplicationSet controller | Repo-server | Redis | Together |
|---|---|---|---|---|---|
| Idle, just installed | 21.6 Mi, 4m | 22.3 Mi, 2m | 20.6 Mi, 2m | 4.4 Mi, 20m | 69 Mi |
| After the proof (5 namespaces made and deleted) | 59.1 Mi, 19m | 21.8 Mi, 9m | 25.5 Mi, 5m | 4.5 Mi, 9m | 111 Mi |
| 30 Applications, all Synced | 89.8 Mi, 27m | 39.1 Mi, 50m | 29.2 Mi, 0m | 4.8 Mi, 12m | 163 Mi |

Each is under its memory request (128, 48, 64, 16 Mi) and well under its limit. The node's own working set moved from 1,245 Mi to
2,444 Mi over the whole run, which counts the images pulled into the page cache, Kyverno's work on each new namespace and the
proof's own objects, not Argo CD alone; the Podman machine's available memory went from 2,837 to 2,333 MiB with Argo CD idle.
**30 namespaces at once** (`07-proof-kind-attack-scale.log`, `07b-scale-finish.log`; the design's unmeasured condition for the
layout, D1): one merge of 30 folders gave 30 Applications, all `Synced` and `Healthy` 369 s after the merge, at the working sets above
(163 Mi together). One merge removing all 30 put every Application into deletion with all 30 namespaces still Active; approved
together (the proof's own namespaces, deleted on purpose), all 30 were gone 104 s later. On this node, already loaded, the burst
saturated the CPU (4,729m over 15 s on 4 CPUs): the repo-server's liveness probe timed out and the kubelet restarted it once, and
the controller's readiness probe timed out once; every Application recovered without help. The proof's run stopped there on one
`kubectl` answer of that moment ("the server doesn't have a resource type \"applications\"" while the CRD was served); the scripts now
ask again on such an answer and never read it as an absence, and the deletion was finished by `07b-scale-finish.log`.

## Podman's kind and Core's NetworkPolicies

With Core's four NetworkPolicies applied, the ApplicationSet controller could not resolve the repo-server: "dns: A record lookup error:
lookup argocd-repo-server on 10.96.0.10:53: dial udp 10.96.0.10:53: i/o timeout" (2026-12-09, `cmapi-test`). The policies are
ingress-only, so a correct enforcer lets the reply back in; this is the deployment design's measured failure of Podman's kind (D8),
again. `--without-netpol` leaves them out on Podman's kind only; CI's Docker-backed kind and CRC keep them, and CRC's OVN-Kubernetes is
where they are proven.
