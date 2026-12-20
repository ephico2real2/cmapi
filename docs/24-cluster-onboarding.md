# Onboard one managed cluster

**In short.** cmapi reads managed-cluster state as ServiceAccount `cmapi-system/cmapi-reader`, which must exist on each managed cluster before it is onboarded. Its ClusterRole grants the reads in section 2. A separate Role in `cmapi-system` allows it to request a new token for itself. The OpenShift monitoring profile adds the namespaced grants listed below. The shipped reader has no Secret access or permission to modify workloads, namespaces or RBAC. A reconciler or a separate deliverer applies approved changes, and a separate issuer requests workload tokens. Section 4 shows how to onboard one cluster.

## 1. Connect the cluster and set its policy

The **connection** is a Secret in `cmapi-imports` on the hub. It tells cmapi where to read live cluster state and how to authenticate. The **policy** is an entry in the instance's `clusters.yaml` with the same cluster ID. It selects the environment and controls writes. An import alone is read-only. A write returns 422 `cluster-not-writable`. Policy alone gives `not-imported`. See `cmapi/src/cmapi/core/registry.py:4-24`, `cmapi/src/cmapi/core/registry.py:991-997` and `cmapi/src/cmapi/routers/me.py:47-55`.

## 2. Give cmapi a reader on the managed cluster

Use the CRC reader for OpenShift and the kind reader for plain Kubernetes. Bind ClusterRole `cmapi-reader` to ServiceAccount `cmapi-system/cmapi-reader`. Add the grants for the features you enable. The reader has no access to Secrets and cannot change workloads, namespaces or RBAC.

### Required reader rules

The table shows the ClusterRole verbs in the deployed files and the verbs each consumer needs. Both manifests have the same ClusterRole rules. Plain Kubernetes can omit the SCC, User and Group rules. The kind file still includes them. The access cache checks which APIs the cluster serves before it starts those watches. The kind file omits the OpenShift monitoring grants. See `deploy/manifests/environments/crc/reader/00-cmapi-reader.yaml:32-75`, `deploy/kind-import/reader.yaml:24-68` and `core/clients/access.py:187-209`.

| API group and resources | Deployed verbs | Calls and effect if absent |
|---|---|---|
| Core namespaces, resourcequotas, limitranges | get, list, watch | Import requires list on namespaces. The cache lists and watches all three kinds. Delivery verification gets each planned object by name. Without these reads the import, live state or verification fails. `core/registry.py:764-773`, `core/clients/kube.py:618`, `core/clients/kube.py:655-661`, `core/clients/kube.py:746`, `jobs/watch_sync.py:122-139` |
| Core nodes | get, list, watch | NodeCache needs list and watch for current allocatable capacity and readiness. Capacity snapshots list nodes. Neither needs named get. `core/clients/nodes.py:114`, `capacity/snapshots.py:132` |
| Core pods, persistentvolumeclaims | list | The delete plan lists Pods and PVCs in the namespace to count them. If a Git folder contains a Pod or PVC, drift and rebuild verification can also get that object by name. Both shipped readers grant only list, so that check can report the object as unreadable. cmapi’s renderer does not require a broader grant. `core/pipeline.py:337-344`, `ops/__init__.py:204-209`, `core/plan_read.py:278-290`, `jobs/watch_sync.py:133-139`, `core/clients/kube.py:461-464` |
| Core serviceaccounts | list | Adoption cannot count accounts. Account views and delivery checks cannot find the account in its namespace. `core/pipeline.py:912-922`, `plugins/serviceaccounts/router.py:82-88`, `jobs/watch_sync.py:122-139` |
| rbac.authorization.k8s.io rolebindings | list | Adoption and delivery need the namespace list. The access-cache rule below also grants list. Either rule supplies it. `core/pipeline.py:912-922`, `jobs/watch_sync.py:122-139` |
| rbac.authorization.k8s.io roles, clusterroles | get | Grant planning cannot read the referenced role by name. `core/access_plan.py:239` |
| rbac.authorization.k8s.io roles, rolebindings, clusterroles, clusterrolebindings | list, watch | The access cache needs an initial list and a watch for current grants. `core/clients/access.py:36-42`, `core/clients/access.py:207-209`, `core/clients/kube.py:655-661`, `core/clients/kube.py:746` |
| security.openshift.io securitycontextconstraints (OpenShift only) | list, watch | SCC and access views lose current SCC data. `core/clients/access.py:36-42`, `core/clients/access.py:207-209` |
| user.openshift.io users, groups (OpenShift only) | list, watch | Identity and access views lose current Users and Groups. Import gets users/~ as the authenticated caller. On plain Kubernetes it creates a SelfSubjectReview. Both identity checks use platform permissions. `core/clients/access.py:36-42`, `core/clients/access.py:207-209`, `core/clients/kube.py:374-384` |
| wgpolicyk8s.io policyreports, clusterpolicyreports | get, list, watch | The Policies cache needs list and watch for live reports. It does not issue named gets. `core/clients/policyreports.py:37-38`, `core/clients/policyreports.py:189-201` |
| policies.kyverno.io validatingpolicies | get, list, watch | The same cache needs list and watch for bundle readiness. It does not issue named gets. `core/clients/policyreports.py:189-201` |

### Grants for enabled features

| Feature and identity | Scope and required verbs | Effect if absent |
|---|---|---|
| Argo CD delivery, reader | In the configured Argo CD namespace, grant get on the named argoproj.io Application. The worker uses the reader import's target connection and bearer token. Preflight and the root sync view use the same identity. Only the sync view for a per-namespace Application template also needs list in that namespace. | Root polling cannot confirm delivery and applicable preflight fails. The shipped bootstrap adds the Role and binding in cmapi-argocd. It grants get, list and watch. The callers use no watch. Install the equivalent grant for a site-managed Argo CD. `jobs/watch_sync.py:307-314`, `core/sync.py:490`, `cmapi/src/cmapi/ops/__init__.py:395-405`, `plugins/sync/__init__.py:89-106`, `plugins/sync/__init__.py:147-160`, `deploy/argocd-bootstrap.py:178-180`, `deploy/manifests/bootstrap/30-containment/30-reader-applications.yaml:7-25` |
| GitOps delivery with a status signal, reader | For an Argo CD signal, use the Application grant above. For a Flux signal, grant get on the named kustomize.toolkit.fluxcd.io Kustomization in the configured Flux namespace. Neither reader baseline includes the Flux grant. | The optional status note reports a refusal. Object verification still runs. `core/sync.py:563-582`, `jobs/watch_sync.py:321-325` |
| Thanos Route discovery, reader (OpenShift) | In openshift-monitoring, cmapi-reader-thanos-route grants get on route.openshift.io routes named thanos-querier. Omit when policy supplies thanosUrl. | Usage cannot find the Querier. `capacity/thanos.py:38-54`, `core/registry.py:785-795` |
| Thanos query, reader (OpenShift) | In openshift-monitoring, cmapi-reader-metrics-api binds platform Role cluster-monitoring-metrics-api. It grants get, create and update on monitoring.coreos.com prometheuses/api named k8s. The query needs get. | The proxy refuses the query. `capacity/thanos.py:66-91`, `deploy/manifests/environments/crc/reader/00-cmapi-reader.yaml:117-130` |
| Thanos grant check, reader (OpenShift) | In openshift-monitoring, cmapi-reader-grant-check grants create on authorization.k8s.io localsubjectaccessreviews. | Import cannot verify the reader's own grants. The cluster stays connected with usage unavailable. `core/registry.py:785-804` |
| Reader self-renewal | In cmapi-system, cmapi-reader-renew grants create on core serviceaccounts/token named cmapi-reader. Both baselines include it. | The worker cannot renew the reader token. `jobs/token_renew.py:40-82` |
| Workload tokens, separate cmapi-issuer | Grant create on core serviceaccounts/token through the RoleBinding in each managed namespace (#1103). Install the issuer admission policy and its binding first. The issuer's renewal Role grants create only for its own token in cmapi-system. | Issuance or issuer renewal fails without its respective binding. See the issuer import in section 4. `examples/baseline/cmapi-issuer-rbac.yaml:38-93`, `core/render/manifests.py:198-219`, `plugins/sa_tokens/router.py:239-257` |
| Apply delivery, separate deliverer | Grant get on namespaces, create, patch and delete on the five kinds in the mode table, and bind on allowed roles. Mount the target credential on the worker. Section 4 gives the hub-only fallback. | The worker cannot apply or prune the approved changes. `jobs/watch_sync.py:29-50`, `jobs/watch_sync.py:60-82`, `deploy/manifests/environments/crc/deliverer/00-cmapi-deliverer.yaml:131-160` |

### Grants to leave out

The example baseline, `examples/baseline/cmapi-reader-rbac.yaml`, grants the same ClusterRole rules as both deployed readers (#1140). A test holds them equal (`cmapi/tests/core/test_reader_example_1140.py`). See `examples/baseline/cmapi-reader-rbac.yaml:20-62`. Do not add these grants, which no current code uses:

- config.openshift.io oauths, user.openshift.io identities or quota.openshift.io clusterresourcequotas.
- redhatcop.redhat.io groupsyncs, namespaceconfigs or groupconfigs.
- kyverno.io clusterpolicies or policies. Do not add policies.kyverno.io mutatingpolicies, generatingpolicies, deletingpolicies or imagevalidatingpolicies either.
- A cluster-wide Application grant, watch on ServiceAccounts, or a general named get on ServiceAccounts, RoleBindings, ClusterRoleBindings, SCCs, Users or Groups. The Argo CD grant is the namespaced Role above. The OpenShift self-read of users/~ needs no general User grant.

## 3. Prepare both ends

- For OpenShift, use 4.18 or later. For usage, provide OpenShift monitoring, a reachable Thanos Querier and the three grants above. Select `usage.source: thanos` in `capacity.yaml`. On plain Kubernetes omit the monitoring Roles and bindings. There is no OpenShift Route. The identity check falls back to a SelfSubjectReview. See `deploy/manifests/environments/crc/reader/00-cmapi-reader.yaml:93-105`, `capacity/thanos.py:38-54`, `core/clients/kube.py:374-384` and `core/registry.py:776-795`.
- For Policies, install Kyverno and the environment's policy bundle on the managed cluster. Enable Kyverno for that environment on the instance. See `docs/13-crc-deployment.md:957-967` and `core/registry.py:19-24`.
- Provide a network path from the hub pods to the managed API. Provide the CA that verifies that endpoint, or install its CA in the hub trust bundle. See `docs/13-crc-deployment.md:942` and `core/registry.py:616-668`.
- On the hub, provide namespace `cmapi-imports` and its RBAC. Accounts `cmapi/cmapi-api` and `cmapi/cmapi-worker` get, list and watch Secrets there. Only the worker also patches existing Secrets. On the hub, the baseline operator needs `get` on each intended import Secret name and `create` on Secrets in `cmapi-imports` for the first import. Replacing an existing import also requires `patch` on that Secret. On the target, the operator needs `create` on `serviceaccounts/token` for the account being imported. See `deploy/manifests/components/cmapi/10-imports-reader.yaml:1-42` and `deploy/kind-import/write-import.sh:26-38`.

## 4. Add OCP_EXAMPLE

### Apply the baseline

Run from the cmapi checkout in Bash. Substitute your kubeconfig contexts and the HTTPS address reachable from the hub. Supply a PEM CA file for that address. Use the baseline operator's credentials. The command below applies the shipped profile with self-renewal and, on OpenShift, Thanos usage. For a smaller profile, copy the manifest and omit unused rules, Roles and their RoleBindings as listed in section 2. The initial writer needs create on the target account's serviceaccounts/token. See `deploy/crc-reader-import.sh:13-33` and `deploy/kind-import/up.sh:47-68`.

```bash
set -euo pipefail
set +ax
ID=OCP_EXAMPLE
managed=(kubectl --context managed-example)
hub=(kubectl --context hub-example)
API_URL=https://api.example.invalid:6443
CA=/path/to/managed-api-ca.pem
reader=deploy/manifests/environments/crc/reader/00-cmapi-reader.yaml
# On plain Kubernetes use: reader=deploy/kind-import/reader.yaml
"${managed[@]}" apply --server-side -f "$reader"
```

With `delivery: argocd`, grant the reader `get` on the configured Application in the configured Argo CD namespace. For the shipped bootstrap in `cmapi-argocd`, use the command below. Its Role grants `get`, `list` and `watch` on all Applications in that namespace.

```bash
"${managed[@]}" apply --server-side -f deploy/manifests/bootstrap/30-containment/30-reader-applications.yaml
```

For a site-managed installation, set `metadata.namespace` on both the Role and RoleBinding to `delivery.argocd.namespace`. Keep the RoleBinding subject `cmapi-system/cmapi-reader`. For one root Application, set the Role rule to `verbs: [get]` and `resourceNames: [<root-application-name>]`. For a per-namespace Application template, allow `get` on the generated names and allow the sync view to `list` Applications in the Argo CD namespace. Apply the edited manifest.

### Request the first token and write the hub Secret

Match the first request to the instance or cluster token policy. This example requests seven days and starts renewal with 20% remaining. The writer checks the granted lifetime and derives the annotation from the token's actual expiry. It reads the existing Secret version before requesting a token. A create cannot replace another import. A concurrent update fails the version check. Rerun the function after a conflict. See `deploy/kind-import/import-secret.py:24-45`, `deploy/kind-import/import-secret.py:64-96` and `deploy/kind-import/write-import.sh:8-38`.

```bash
export CMAPI_TOKEN_DURATION=7d CMAPI_TOKEN_RENEW_BEFORE_PERCENTAGE=20
unset CMAPI_TOKEN_RENEW_BEFORE
writer=deploy/kind-import/import-secret.py
duration=$(python3 "$writer" --request-duration)
oc_() { "${hub[@]}" "$@"; }
source deploy/kind-import/write-import.sh
import_account() (
  set -eo pipefail
  account=$1 type=$2 name=$3
  shift 3
  unset document
  version=$(import_version "$name" cmapi-imports "$ID" "$type") || exit 1
  document=$(
    "${managed[@]}" -n cmapi-system create token "$account" --duration="$duration" 2>/dev/null |
      python3 "$writer" "$@" --resource-version "$version"
  ) || { echo "Token request or import validation failed for $account" >&2; exit 1; }
  builtin printf '%s\n' "$document" |
    write_import cluster-baseline "$version" "$ID" cmapi-imports "$name" >/dev/null 2>&1 ||
    { echo "Could not write or record import $name" >&2; exit 1; }
)
import_account cmapi-reader cluster cmapi-cluster-ocp-example "$ID" "$API_URL" "$CA"
```

| Reader import field | Value or rule |
|---|---|
| apiVersion, kind, type | v1, Secret, Opaque |
| metadata.namespace, name | cmapi-imports, cmapi-cluster-ocp-example |
| labels | cmapi.net/secret-type = cluster, cmapi.net/cluster-id = OCP_EXAMPLE, app.kubernetes.io/part-of = cmapi |
| annotations | cmapi.net/managed-by = cluster-baseline, cmapi.net/token-expires-at = actual UTC expiry |
| metadata.resourceVersion | Existing version for replacement. Omit on creation. |
| apiUrl, token | Managed HTTPS API URL without userinfo and the reader bearer token without whitespace. |
| caData | PEM CA bundle. Omit for the system store plus CMAPI_TRUSTED_CA_FILE. |
| tlsServerName | Optional DNS name or IP on the certificate. Pass it after the CA file to verify that name when dialing another address. |
| insecure | Text, default "false". "true" requires no caData and explicit instance.clusterTLS.environments.&lt;environment&gt;.insecureSkipTLSVerify permission. An import without a policy has no eligible environment. |

The helper base64-encodes each data field. For a hand-written `stringData` example, see `examples/hub/cmapi-imports-secret.yaml:3-21`. Add `app.kubernetes.io/part-of: cmapi` to its labels so `import_version` will accept it for replacement. Supply the actual token, CA and token expiry for this import. The writer includes `tlsServerName` when the optional server-name argument is supplied. See `deploy/kind-import/import-secret.py:75-96` and `core/registry.py:619-668`.

### Set the cluster policy

Edit the instance configuration source. For a ConfigMap deployment, edit the clusters.yaml key of cmapi-config. See `deploy/manifests/environments/crc/20-config.yaml:11-12` and `deploy/manifests/environments/crc/20-config.yaml:38-40`.

```bash
"${hub[@]}" -n cmapi edit configmap cmapi-config
```

Edit the existing `clusters` value inside `data["clusters.yaml"]` and preserve its current entries. The shipped CRC ConfigMap uses a mapping. Add `"OCP_EXAMPLE":{"environment":"dev","writes":false,"delivery":"argocd"}` as another member of that mapping. If your instance uses a list, append the list item shown below under its existing `clusters` key. Use an environment served by the instance and keep writes off until delivery is ready.

```yaml
- clusterId: OCP_EXAMPLE
  environment: dev
  writes: false
  delivery: argocd
```

| Policy field | Built behavior |
|---|---|
| clusterId | Required in list form. Use 2–63 uppercase letters, digits or underscores. Start with a letter and end with a letter or digit. |
| environment | Required. Selects a served environment. |
| writes | Boolean, default true for a policy entry. |
| gitopsPath | Only clusters/OCP_EXAMPLE for this ID. This is the default. |
| delivery | gitops, argocd or apply. Inherits integrations.yaml delivery.mode. |
| syncSignal | poll only. This is the default. |
| clusterTokens | Inherits `instance.clusterTokens`. Override `duration`, one of `renewBefore` and `renewBeforePercentage`, or both the duration and one renewal setting. Omitted settings inherit the instance values. |
| thanosUrl | Optional trusted HTTPS Querier URL without userinfo. Overrides Route lookup. |
| labels | String keys and values for cluster selectors. Defaults to an empty mapping. |
| placement | enabled (default true), maxNamespaces (positive integer), weight (0–2, default 1), overcommit.cpu and overcommit.memory (positive factors). |
| simulatedCapacity | Optional positive cpu and memory quantities. Supplies the size for the capacity check. |
| metadata | Empty or omitted. Non-empty metadata is unbuilt and stops startup. |

Field validation and defaults: `core/registry.py:221-304`, `core/registry.py:339-423`, `docs/18-configuration.md:1175-1189`.

### Set up delivery

Connect the instance's Git bot to the config repository. Give it branch push and PR access. Configure the worker's transport and the API token as described in [Set up connections to Git](19-setup-connections-to-git.md). cmapi writes each approved namespace plan under the cluster ID. See `docs/19-setup-connections-to-git.md:7-19` and `core/render/manifests.py:76-80`.

```bash
CONFIG_REPO=/path/to/config-repository
mkdir -p "$CONFIG_REPO/clusters/$ID/namespaces"
touch "$CONFIG_REPO/clusters/$ID/namespaces/.keep"
```

Publish that folder through the config repository's review process. For a cluster-local Argo CD, adapt the shipped root Application. Set its repoURL, name, namespace and AppProject to the site's values. Set `spec.source.path` to `clusters/OCP_EXAMPLE/namespaces`, `spec.source.targetRevision` to the instance’s `CMAPI_GIT_DEFAULT_BRANCH` (default `main`), and `spec.source.directory.recurse` to `true`. Match the instance's configured root Application name. Apply the reviewed manifest on the target. See `examples/local/app.py:66`, `examples/cluster-configs/clusters/OCP_GF15/argocd/root-application.yaml:1-28` and `jobs/watch_sync.py:311-314`.

```bash
root="$CONFIG_REPO/clusters/$ID/argocd/root-application.yaml"
mkdir -p "$(dirname "$root")"
cp examples/cluster-configs/clusters/OCP_GF15/argocd/root-application.yaml "$root"
"${EDITOR:-vi}" "$root"
"${managed[@]}" apply -f "$root"
```

| Mode | Who writes to the target and when |
|---|---|
| argocd | The target’s Argo CD application controller reconciles the configured Git default branch. cmapi reads the Application and verifies the plan. The shipped controller account is cmapi-argocd/argocd-application-controller. Its contained role gets, lists, watches, creates, patches and deletes namespaces, quotas, limits, accounts and RoleBindings. It can bind named ClusterRoles and namespace Roles and create selfsubjectaccessreviews. Configure its AppProject, repository access and admission containment. `deploy/manifests/bootstrap/30-containment/20-controller-rbac.yaml:1-55`, `jobs/watch_sync.py:311-322` |
| gitops | Supply a reconciler with target credentials for those manifests. cmapi polls and verifies what it delivered. Git credentials alone cannot apply objects. `jobs/watch_sync.py:1-5`, `jobs/watch_sync.py:295-311` |
| apply | For a normal create or change, the worker applies the approved PR head and verifies the live objects before merging. Namespace deletion follows the post-merge prune path. The worker uses a target writer credential mounted at /etc/cmapi/deliverer/OCP_EXAMPLE with apiUrl, token and optional ca.crt. Only for the verified hub itself can it use cmapi/cmapi-worker after comparing kube-system UIDs. Give the target writer get on namespaces, create/patch/delete on the five delivered kinds, and bind on the issuer and allowed roles. Scope admission containment to that writer. `jobs/watch_sync.py:29-50`, `jobs/watch_sync.py:61-82`, `deploy/manifests/environments/crc/deliverer/00-cmapi-deliverer.yaml:128-160` |

For workload tokens, install the **separate issuer** on the target. Apply the admission policy and binding before its ClusterRole. Create its token-only import beside the reader's. See `examples/baseline/cmapi-issuer-rbac.yaml:5-21`, `examples/baseline/cmapi-issuer-rbac.yaml:60-93` and `deploy/kind-import/import-secret.py:75-77`.

```bash
deploy/kind-import/apply-in-order.sh examples/baseline/cmapi-issuer-rbac.yaml cluster-baseline "${managed[@]}"
import_account cmapi-issuer token-issuer cmapi-issuer-ocp-example --issuer "$ID"
```

The helper takes account, Secret label type and Secret name first. It passes the remaining arguments to the Python writer. For the issuer, pass --issuer and the cluster ID alone. The writer sets type Opaque and label cmapi.net/secret-type=token-issuer. It names the Secret cmapi-issuer- followed by the lowercase ID with underscores changed to hyphens. The hub registry selects by type label and cluster ID. The name is the writer's convention. See `deploy/kind-import/import-secret.py:47-61`, `deploy/kind-import/import-secret.py:75-96`, `deploy/kind-import/write-import.sh:8-38` and `core/registry.py:497-503`.

Enable sa-tokens for the environment. Grant the caller `serviceaccounts:token` there. Each namespace folder change writes `token-issuer-rolebinding.yaml` (#1103). Once delivered, it binds ClusterRole cmapi-issuer to cmapi-system/cmapi-issuer **in that namespace only**. The issuer creates serviceaccounts/token through the reader import's verified connection. The account must be declared in Git and listed in the live managed namespace's cmapi.net/token-serviceaccounts annotation. Admission permits only unbound workload tokens up to one day. Never bind the issuer cluster-wide. See `plugins/sa_tokens/router.py:42`, `plugins/sa_tokens/router.py:167-190`, `plugins/sa_tokens/router.py:239-257`, `core/render/manifests.py:198-219` and `examples/baseline/cmapi-issuer-rbac.yaml:38-76`.

### Load the policy and verify

Set writes to true when the delivery path is ready and writes are wanted. Deploy the edited instance configuration. Restart both processes for a clusters.yaml change. For an import-only change, wait for discovery at startup or the next relist (default 300 seconds). A probe rechecks the held import. See `docs/18-configuration.md:36`, `core/registry.py:587-595` and `core/registry.py:935-952`.

```bash
"${hub[@]}" -n cmapi rollout restart deployment/cmapi-api deployment/cmapi-worker
"${hub[@]}" -n cmapi rollout status deployment/cmapi-api
"${hub[@]}" -n cmapi rollout status deployment/cmapi-worker
```

Use a cmapi login with clusters:read. Set CMAPI_URL to the instance origin. Use the login's access token for this call. See `cmapi/src/cmapi/routers/me.py:47-66`.

```bash
builtin printf 'Authorization: Bearer %s\n' "$CMAPI_ACCESS_TOKEN" |
  curl -fsS --header @- "$CMAPI_URL/api/v1/clusters/$ID" |
  jq '{clusterId,status,writes,delivery,serverVersion,tokenExpiresAt,findingDetails}'
```

Expect **connected** and no findings for a fully configured OpenShift import. Check writes and delivery separately. Import checks discovery, Secret fields, TLS policy, GET /version, reader identity and namespace list. Missing usage grants leave the cluster connected. Inspect both api and worker targets in monitoring. Each should return 1 for the query below. See `core/registry.py:736-804`, `core/registry.py:187-195` and `deploy/crc-proof.sh:334`.

```promql
cmapi_cluster_status{cluster_id="OCP_EXAMPLE",status="connected"}
```

CmapiClusterUnreachable fires after ten minutes unreachable. CmapiClusterTokenExpiring fires at 10% or less of the issued lifetime remaining. Check cmapi_cluster_token_expiry_seconds, cmapi_cluster_token_lifetime_seconds and cmapi_cluster_token_renewals_total by outcome. See `deploy/helm/cmapi/templates/monitoring.yaml:106-112`, `deploy/helm/cmapi/templates/monitoring.yaml:124-128` and `core/observability.py:96`.

## 5. Token lifetime and renewal

The worker scans every 60 seconds, including read-only clusters. Each account renews itself on the managed cluster. The worker validates subject, lifetime and expiry, then patches the existing hub Secret at the version it read. A shorter grant changes the renewal time. If renewal fails or the token expires, repeat the import function with baseline credentials. See `jobs/token_renew.py:40-82`, `jobs/token_renew.py:83-167` and [Cluster import-token renewal](20-cluster-token-renewal.md).

## 6. Offboard or repair an import

Turn off writes and retire the delivery path according to its prune policy before removing credentials. Do not delete the Git folder as a shortcut: an automated root Application prunes removed objects. Remove the policy entry and restart the instance. Remove the issuer import first, then the reader import. Delete only the baseline objects owned for this integration. Preserve shared namespaces and the platform monitoring Role. On relist cmapi stops the removed cluster's caches. See `examples/cluster-configs/clusters/OCP_GF15/argocd/root-application.yaml:3-7`, `docs/13-crc-deployment.md:932`, `docs/13-crc-deployment.md:766` and `core/registry.py:902-905`.

| Status or finding | Cause and action |
|---|---|
| not-imported / no import Secret | Check the namespace and both discovery labels. Create the missing import. A failed hub list retains the previous set. |
| invalid-secret / label … is no cluster ID, duplicate cluster ID in … | Correct the ID format. Keep one reader import per ID. Use the list endpoint to find an invalid ID. |
| missing field …, field … is not base64 of UTF-8 text, token has whitespace or a character an HTTP header cannot carry | Rebuild from a fresh token with the writer. Supply apiUrl and token. |
| apiUrl is not a URL, userinfo in apiUrl, apiUrl is not https | Set a complete HTTPS API address without embedded credentials. |
| invalid caData, insecure with caData, insecure is "true" or "false", insecure is not allowed for environment … | Choose one permitted TLS mode. Use the endpoint's valid PEM CA for verified TLS. |
| `tlsServerName is not a DNS name or an IP address`, or `cert-verify-failed` / `…; trust store: …` | Check the server name, certificate validity, CA chain and named trust store. |
| `unreachable` / `<cluster-id>: <exception-type>: <detail>`, `<status> on /version: <detail>`, or `the check failed: <exception-type>: <detail>` | Inspect the reported transport exception or API response. Check DNS, routing and API reachability from the hub. |
| `auth_failed` / `401 on /version: …`, `403 on /version: …`, or `identity check: …` | Check `/version` access and the identity API. Replace an expired or rejected reader token. |
| wrong-identity / token is …, expected … | Request the token on the target for system:serviceaccount:cmapi-system:cmapi-reader. |
| forbidden / missing grant: list namespaces | Restore the reader ClusterRole and binding. For another list error, inspect the API error in the finding. |
| bad-response | The endpoint returned an unreadable response. Check that the URL serves Kubernetes API JSON. |
| connected / usage: missing grant in openshift-monitoring: … | Restore the named Route or metrics binding. A grant to system:authenticated cannot satisfy this check. |
| connected / usage: the reader's grants could not be checked: … | Restore create on localsubjectaccessreviews for a review refusal. For a discovery or evaluation error, repair API discovery or the authorizer. |
| connected / usage: the cluster serves no monitoring.coreos.com/v1, so it has no OpenShift monitoring | No grant fixes this. Leave usage unavailable on plain Kubernetes. |

Messages and fixes: `core/registry.py:81-88`, `core/registry.py:154-185`, `core/registry.py:619-660`, `core/registry.py:736-804`, `core/registry.py:885-933`.

## 7. What still requires a manual change

“Today step 3 is manual.” The cluster-onboard operation can wait for import and run preflight. It cannot open the clusters.yaml PR. For Thanos, preflight checks platform Prometheus retention (at least 15 days, or unlimited). For an applicable root Application, it checks Synced. A registered cluster skips propose-registry and wait-request. The optional smoke test runs in apply mode. Custom Git paths, per-cluster notify and non-empty metadata are also unbuilt. See `docs/02-technical-design-v2.md:848`, `cmapi/src/cmapi/ops/templates/cluster-onboard.yaml:1-8` and `core/registry.py:281-303`.

External references already checked by the project: [Kubernetes RBAC, binding restrictions, read 2026-12-02](reviews/2026-12-02-deliverer/README.md#the-sources-read-2026-12-02), [Kubernetes TokenRequest, read 2026-11-20](20-cluster-token-renewal.md#sources-read-on-2026-11-20), and [OpenShift monitoring Role and Querier proxy, read 2026-11-26](21-usage-from-thanos.md#sources-read-on-2026-11-26).
