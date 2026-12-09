# #64 / #65 research: the sources each decision rests on

Read on 2026-12-09 unless stated. Argo CD documentation and source are read from the release tag's commit
(`argoproj/argo-cd@70204ad7508c42758f196a6fdbf81e6e798ad51a`, `refs/tags/v3.5.9`), so the text is the released version's,
not the moving `stable` site. Each file was fetched from raw.githubusercontent.com at that commit; the quotes below are from those copies.

## 1. Which Argo CD: 3.5.9, not the design's 3.5.6

- Releases (GitHub API `repos/argoproj/argo-cd/releases`): v3.5.6 2026-10-20; v3.5.7 11-02; v3.5.8 11-18; **v3.5.9 11-24**;
  v3.5.10 12-01; v3.6.4 12-02.
- Advisories (GitHub API `repos/argoproj/argo-cd/security-advisories`) affecting 3.5.6 and fixed in a later 3.5 patch:
  - GHSA-hr74-g9pw-j38m (high), "ApplicationSet cluster generator exposes cluster credentials through the last-applied-configuration
    annotation": vulnerable `>= 3.5.0, < 3.5.7`.
  - 3.5.9's release notes: "HIGH: Repository create with upsert overwrites existing repositories without the update permission
    (GHSA-mfgm-4p7x-3ccr)", "HIGH: A single unauthenticated request crashes the API server (GHSA-w7rw-fg89-2cjf)", "HIGH: Helm chart
    home link allows stored XSS ... (GHSA-rxm8-qc6h-3c8h)", "HIGH: ApplicationSet delete API ignores the allowed ApplicationSet
    namespaces (GHSA-rvmf-gjc9-wjgq)", "MODERATE: ... Bitbucket Cloud webhook ... (GHSA-q4f6-wc8m-r246)", "MODERATE: Helm release name is
    evaluated as a template, disclosing repo-server environment variables (GHSA-v2hj-322q-6cg4)", "MODERATE: Generated Dex configuration
    ... world-readable (GHSA-8cfq-7w4v-ggm3)". All `>= 3.5.0, < 3.5.9`.
  - 3.5.8's notes: "fix(deps): upgrade dlclark/regexp2 from v1.12.0 to v2.13.0 (CVE-2026-77299)".
  - Core has no API server, UI or Dex, so several do not reach this install; the repo-server's (GHSA-v2hj) and the ApplicationSet
    controller's (GHSA-hr74) do.
- 3.5.10's notes list bug fixes and FIPS changes, no security fix; it is 8 days old.
- **Decision: v3.5.9.** The newest 3.5 patch at least two weeks old (the design's "two-week rule", deployment-design.md line 23),
  and it carries every 3.5 advisory fix published to date. A newer patch than the design's is required: 3.5.6 is inside the
  vulnerable range of GHSA-hr74-g9pw-j38m and of the seven 3.5.9 advisories.
- Integrity: `core-install.yaml` at the tag's commit, SHA-256 `6eb366a0a0719a82ea084e382ce09ac67be53da3c3190c2ede8f82e4102e87d6`
  (the same bytes from the tag name and from the commit). Image `quay.io/argoproj/argocd:v3.5.9` index digest
  `sha256:3b7416d6a448f3cb9c445fb72f90b4f76be204f4541cd146115e53c8534a8d5a`; `cosign verify --certificate-identity-regexp
  'https://github.com/argoproj/argo-cd/.github/workflows/image-reuse.yaml@refs/tags/v' --certificate-oidc-issuer
  https://token.actions.githubusercontent.com` passed, claims `{"repo":"argoproj/argo-cd","sha":"70204ad7...","workflow":"Publish ArgoCD
  Release"}` (`cosign-argocd-v3.5.9.json`). Redis is upstream's pin, `public.ecr.aws/docker/library/redis:8.2.3-alpine`, index digest
  `sha256:08ad0b1d280850169a790dba1393ff7a90aef951fc19632cf4d3ce4f78e679ba`.
- What "verified" covers (reviewer 2 of #1079, after Codex's review): one keyless `cosign verify` of the Argo CD index digest, run
  once by the implementer and recorded here. The identity regexp matches the release workflow at any `v*` tag, not only `v3.5.9`; the
  saved JSON holds the claims (the digest, the tag's full commit, the repository and the workflow), not a bundle that replays the
  verification. Neither the installer nor CI runs cosign; both pin the digest. Redis is pinned by digest and was not
  signature-verified.

## 2. Argo CD Core

`docs/operator-manual/core.md`: "Argo CD Core is a different installation that runs Argo CD in headless mode." Not available: "Argo
CD RBAC model", "Argo CD API", "Argo CD Notification Controller", "OIDC based authentication". "Note that Argo CD Core will rely only
on Kubernetes RBAC". Install: `kubectl apply -n argocd --server-side --force-conflicts -f .../core-install.yaml` (the server-side apply
the design measured as needed for the ApplicationSet CRD).

## 3. Deletes need a confirmation: what holds them, read in the source

- `docs/user-guide/sync-options.md`, "Resource Deletion With Confirmation": "Resources such as Namespaces are critical and should not
  be deleted without confirmation. You can set the `Delete=confirm` sync option to require manual confirmation before deletion." "To
  confirm the deletion you can use Argo CD UI, CLI or manually apply the `argocd.argoproj.io/deletion-approved: <ISO formatted
  timestamp>` annotation to the application." "It is also possible to set this option as a default option on the application level"
  (`spec.syncPolicy.syncOptions: [Delete=confirm]`). "Note that setting a Delete sync option on the resource will always override a
  Delete sync policy defined in the Application."
- `controller/state.go`, `isObjRequiresDeletionConfirmation`: the resource's own `Delete` option, else the Application's; `confirm`
  means confirmation. **Then the same for `Prune`**: a resource with `Prune=confirm` also returns true.
- `controller/appcontroller.go`, `finalizeApplicationDeletion`: for each live object to delete, `if res.RequiresDeletionConfirmation
  && !deletionApproved { logCtx.Infof("Resource %v requires manual confirmation to delete", k); return nil }`, where
  `deletionApproved := app.IsDeletionConfirmed(app.DeletionTimestamp.Time)`: an approval must be later than the deletion.
- `gitops-engine/pkg/sync/sync_context.go`: a prune within a sync waits only for `objRequiresPruneConfirmation` (the `Prune` option);
  `Delete=confirm` does not hold a prune.
- **Decision:** `Delete=confirm` in the ApplicationSet's template (`syncPolicy.syncOptions`), not in the renderer. It holds the
  Application's deletion for every object of the folder, it lives in the bootstrap set rather than the configuration repository,
  so no commit can remove it, and it does not hold the prune of a ServiceAccount or RoleBinding a change revokes, which the design
  measured and kept. The renderer's `Prune=confirm` on the Namespace (unchanged) holds the case of `namespace.yaml` removed alone.
- **Retraction of the design's reason, not its outcome:** the design (D1) took `Delete=confirm` on the Namespace as required
  because "with `Delete=confirm` alone the Namespace is pruned at once" and implied that `Prune=confirm` alone would not hold an
  Application's deletion. `isObjRequiresDeletionConfirmation` shows that in 3.5.9 `Prune=confirm` on a resource *also* holds the
  Application's deletion. Both are set here; the renderer change (`render/manifests.py` `SYNC_OPTIONS`) the design listed is not
  needed for the guarantee and is not made in this step, which keeps every existing plan hash.

## 4. The ApplicationSet

- `docs/operator-manual/applicationset/Generators-Git.md`: the directory generator; `{{.path.path}}`, `{{.path.basename}}` ("the
  right-most path name is extracted"); `goTemplate: true`, `goTemplateOptions: ["missingkey=error"]`.
- `Application-Deletion.md`: every generated Application carries "A `.metadata.ownerReferences` reference back to the *parent*
  `ApplicationSet`" and "An Argo CD `resources-finalizer.argocd.argoproj.io` finalizer ... if `.syncPolicy.preserveResourcesOnDeletion`
  is set to false". "It *is* still possible to delete an `ApplicationSet` resource, while preventing `Application`s (and their deployed
  resources) from also being deleted, using a non-cascading delete: `kubectl delete ApplicationSet (NAME) --cascade=orphan`". Warning:
  "Even if using a non-cascaded delete, the `resources-finalizer.argocd.argoproj.io` is still specified on the `Application`." The
  rollback therefore deletes each ApplicationSet with propagation Orphan and each Application with its finalizers removed first.
- `Controlling-Resource-Modification.md`, "How to prevent Application controller from deleting Applications when deleting
  ApplicationSet": "By default, `create-only` and `create-update` policy isn't effective against preventing deletion of Applications
  when deleting ApplicationSet. You must set the finalizer to ApplicationSet to prevent deletion in such case, and use background
  cascading deletion."
- `applicationset/controllers/applicationset_controller.go`, `Reconcile`, on a deletion: `deleteAllowed :=
  utils.DefaultPolicy(...).AllowDelete(); if !deleteAllowed { r.removeOwnerReferencesOnDeleteAppSet(...) }`, then
  `controllerutil.RemoveFinalizer(&applicationSetInfo, argov1alpha1.ResourcesFinalizerName)`. **So the finalizer keeps Applications
  only under a policy that disallows deletes (`create-only`, `create-update`); under the default `sync` policy the controller removes
  it and garbage collection deletes every child.** The design's third addition ("the ApplicationSet carries
  `resources-finalizer.argocd.argoproj.io` for background-cascade protection", D1) rested on the first sentence without the policy
  condition. Measured on kind in this step (`kind-logs/05-proof-kind.log`, accident 2): with the finalizer, the deleted
  ApplicationSet was gone at once and its Application deleting 30 s later; `Delete=confirm` held the namespace. I retract the
  design's addition 3 on this point (#1067); the shipped ApplicationSet carries no finalizer.

## 5. The controller's reach

- `docs/operator-manual/security.md`, "Cluster RBAC": "By default, Argo CD uses a clusteradmin level role" ... "Although Argo CD
  requires cluster-wide **_read_** privileges to resources in the managed cluster to function properly, it does not necessarily need
  full **_write_** privileges to the cluster. The ClusterRole used by argocd-server and argocd-application-controller can be modified
  such that write privileges are limited to only the namespaces and resources that you wish Argo CD to manage."
- `declarative-setup.md`, "Auto respect RBAC for controller": "`strict` : This setting checks whether the list call made by controller
  is forbidden/unauthorized and if it is, it will cross-check the permission by making a `SelfSubjectAccessReview` call"; "When set to
  use `strict` mode controller must have RBAC permission to `create` a `SelfSubjectAccessReview` resource".
- `declarative-setup.md`, "Resource Exclusion/Inclusion": "Restrict Argo CD's access to certain kinds of resources"; "The
  `resource.inclusions` setting allows customizing the list of included group/kinds"; "The final list of resources includes group/kinds
  specified in `resource.inclusions` minus group/kinds specified in `resource.exclusions`". `util/settings/resources_filter.go`:
  "if inclusion rules defined for cluster, default is not allow"; `filtered_resource.go`: an empty `clusters` list matches every
  cluster. **Decision:** inclusions name only the five kinds cmapi renders, so on CRC the controller lists 5 kinds, not 277, and
  `strict` stays as the guard the design chose.
- Upstream's `ClusterRole argocd-application-controller` in core-install.yaml: `apiGroups: ['*'] resources: ['*'] verbs: ['*']` and
  `nonResourceURLs: ['*']`; its ClusterRoleBinding names `namespace: argocd`. Both left out, replaced by `30-containment/`.
- Kubernetes RBAC (kubernetes/website `content/en/docs/reference/access-authn-authz/rbac.md`, main, read 2026-12-09): "You can only
  create/update a role binding if you already have all the permissions contained in the referenced role (at the same scope as the
  role binding) *or* if you have been authorized to perform the `bind` verb on the referenced role." "For `resourceNames`, an empty
  set means that everything is allowed." "You cannot restrict **deletecollection** or top-level **create** requests by resource name."
  Hence the admission policy: RBAC alone cannot keep a `create namespaces` grant to the managed names.
- ValidatingAdmissionPolicy (the same repository, `validating-admission-policy.md`): "All match conditions must evaluate to true for
  the resource to be evaluated"; with `failurePolicy: Fail`, an error rejects the request.

## 6. AppProject

`docs/user-guide/projects.md`: "a destination is considered valid if the following conditions hold: 1. _Any_ allow destination rule
... permits the destination 2. AND *no* deny destination (i.e. a rule which is prefixed with `!`) rejects the destination".
`docs/operator-manual/project.yaml`: "Deny all cluster-scoped resources from being created, except for Namespace"
(`clusterResourceWhitelist`), "Name is optional. If specified, only resources with a matching name will be denied"
(`clusterResourceBlacklist`), "Deny all namespaced-scoped resources from being created, except for Deployment and StatefulSet"
(`namespaceResourceWhitelist`). 3.5.8's notes: "fix: AppProject destination deny (!name / !server) vetoes when it positively matches".

## 7. The repository credential

`declarative-setup.md`, "Repositories": "Repository details are stored in secrets. To configure a repo, create a secret which contains
repository details." "Each repository must have a `url` field and, depending on whether you connect using HTTPS, SSH, ... `sshPrivateKey`
(for SSH)". Label `argocd.argoproj.io/secret-type: repository`. "SSH known host public keys": "In order for Argo CD to connect via SSH
the public key(s) for each repository server must be pre-configured in Argo CD (unlike TLS configuration), otherwise the connections to
the repository will fail." The configuration repository the worker writes, `ephico2real2/cmapi-cluster-configs`, is **private**
(`gh repo view`: `"isPrivate":true`), so the design's "Argo CD reads the public repository anonymously" (D5) does not hold for it and a
read credential is needed: a read-only deploy key.

## 8. Measuring without a Metrics API

kind has no metrics-server. The installer reads the kubelet's `/metrics/resource` through the API server's node proxy, which is what
metrics-server itself reads (kubernetes-sigs/metrics-server README: "Metrics Server collects resource metrics from Kubelets").

## 9. How long a merge takes to reach the cluster

`applicationset/Generators-Git.md`, "Git Polling Interval": "the ApplicationSet controller polls Git repositories, by default, every 3
minutes to detect changes"; "The Git generator uses the ArgoCD Repo Server to retrieve file and directory lists from Git. Therefore, the
Git generator is affected by the Repo Server's Revision Cache Expiration setting". Measured on kind: a new folder's Application 184 s
after its merge; a removed folder's Application in deletion 349 s after its merge (one requeue plus the revision cache). Polling, as
the design chose (no webhook); `argocd.argoproj.io/application-set-refresh` would force a refresh, and is not used.

## 10. Argo CD applies server-side with force

`user-guide/sync-options.md`: "If the `ServerSideApply=true` sync option is set, Argo CD will use the `kubectl apply --server-side
--force-conflicts` command". The containment test's dry runs as the controller use the same flags.

## 11. OpenShift's arbitrary UID

openshift-docs `enterprise-4.18`, `modules/images-create-guide-openshift.adoc`, "Support arbitrary user ids": "By default,
{product-title} runs containers using an arbitrarily assigned user ID." "directories and files that are written to by processes in the
image must be owned by the root group". On kind the installer gives each Argo CD pod UID 54321 in group 0; Podman's kind cannot map
1000660000 ("cannot setuid to unmapped uid 1000660000 in user namespace", measured).
