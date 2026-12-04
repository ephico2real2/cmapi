#!/usr/bin/env bash
# deploy/tests/deliverer-policy-test.sh <kubeconfig> [<deliverer file>]: what the worker may bind in apply mode, measured on a kind
# cluster (only) as the worker itself, by impersonation, with the server-side apply it delivers with (dry run: the worker writes nothing).
# The file defaults to deploy/manifests/environments/crc/deliverer/00-cmapi-deliverer.yaml, CRC's containment (#898).
#
# Admitted: a ServiceAccount grant in a managed namespace (cmapi.net/managed=true) of a Role of that namespace, of each ClusterRole
# CRC's access.yaml allowlists (view, edit, admin) and of each allowlisted SCC's ClusterRole (nonroot-v2, anyuid), subjects with or
# without their namespace, and the token issuer's two bindings. Refused: cluster-admin, an SCC that is not allowlisted, a subject
# that is a user, a group or another namespace's ServiceAccount, the issuer's ClusterRole to anyone but the issuer, an update
# that adds a user to a grant that stands, any binding in a namespace that is not managed, and a ClusterRoleBinding. cluster-admin
# and the SCC must be refused by RBAC itself: the API server checks bind before it calls validating admission, so a refusal by the
# policy there means the ClusterRole lets the worker bind them. A server-side apply is a PATCH, which RoleBinding storage serves
# with Update (kubernetes release-1.31, pkg/registry/rbac/rolebinding/policybased/storage.go: BindingAuthorized, then
# ConfirmNoEscalation, wrapped into the updated object by rest.WrapUpdatedObjectInfo), and the generic registry's Store.Update
# builds that object before it calls createValidation or updateValidation, where validating admission runs
# (staging/src/k8s.io/apiserver/pkg/registry/generic/registry/store.go).
# Then, with the worker given bind on every ClusterRole, the policy alone still refuses cluster-admin and the
# SCC: RBAC and the admission policy each contain it. Kind has no OpenShift, so the test makes the SCC ClusterRoles as
# OpenShift 4.18 ships them (openshift/cluster-kube-apiserver-operator, bindata/bootkube/scc-manifests). Leaves the cluster as it
# found it. Prints one line per case; exits 1 if any case is not as it must be.
set -uo pipefail
KC=${1:?kubeconfig of a kind cluster}
HERE=$(cd "$(dirname "$0")" && pwd)
FILE=${2:-$HERE/../manifests/environments/crc/deliverer/00-cmapi-deliverer.yaml}
WORKER=system:serviceaccount:cmapi:cmapi-worker
POLICY="ValidatingAdmissionPolicy 'cmapi-deliverer-managed-only'"
k() { kubectl --kubeconfig="$KC" "$@"; }
case "$(k config current-context)" in kind-*) ;; *) echo "ERROR: $KC does not point at a kind cluster; this test only runs on a throwaway one" >&2; exit 2;; esac
T=$(mktemp -d); fails=0
had=$(k get validatingadmissionpolicy cmapi-deliverer-managed-only --ignore-not-found -o name)
[ -z "$had" ] || { echo "ERROR: the cluster already has cmapi-deliverer-managed-only; this test applies and removes its own" >&2; exit 2; }
cleanup() {
  k delete ns dlv-managed dlv-unmanaged --ignore-not-found --wait=false >/dev/null 2>&1
  k delete clusterrolebinding dlv-proof-bind-all --ignore-not-found >/dev/null 2>&1
  k delete clusterrole dlv-proof-bind-all system:openshift:scc:anyuid system:openshift:scc:nonroot-v2 system:openshift:scc:privileged \
    --ignore-not-found >/dev/null 2>&1
  k delete -f "$FILE" --ignore-not-found >/dev/null 2>&1
  rm -rf "$T"
}
trap cleanup EXIT

# A run before this one deletes its namespaces without waiting: they may still be terminating.
for ns in dlv-managed dlv-unmanaged; do
  [ -z "$(k get ns "$ns" --ignore-not-found -o name)" ] || k wait --for=delete "namespace/$ns" --timeout=180s >/dev/null || exit 1
done
k apply -f "$FILE" >/dev/null || exit 1
k apply -f - >/dev/null <<'YAML' || exit 1
apiVersion: v1
kind: Namespace
metadata: {name: dlv-managed, labels: {cmapi.net/managed: "true"}}
---
apiVersion: v1
kind: Namespace
metadata: {name: dlv-unmanaged}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: team-reader, namespace: dlv-managed}
rules: [{apiGroups: [""], resources: [configmaps], verbs: [get]}]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: team-reader, namespace: dlv-unmanaged}
rules: [{apiGroups: [""], resources: [configmaps], verbs: [get]}]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: {name: "system:openshift:scc:anyuid"}
rules: [{apiGroups: [security.openshift.io], resources: [securitycontextconstraints], resourceNames: [anyuid], verbs: [use]}]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: {name: "system:openshift:scc:nonroot-v2"}
rules: [{apiGroups: [security.openshift.io], resources: [securitycontextconstraints], resourceNames: [nonroot-v2], verbs: [use]}]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: {name: "system:openshift:scc:privileged"}
rules: [{apiGroups: [security.openshift.io], resources: [securitycontextconstraints], resourceNames: [privileged], verbs: [use]}]
YAML

# binding <kind> <name> <namespace> <role kind> <role name> <subjects as JSON>
binding() {
  local meta="{\"name\":\"$2\"${3:+,\"namespace\":\"$3\"}}"
  printf '{"apiVersion":"rbac.authorization.k8s.io/v1","kind":"%s","metadata":%s,"roleRef":{"apiGroup":"rbac.authorization.k8s.io","kind":"%s","name":"%s"},"subjects":%s}' \
    "$1" "$meta" "$4" "$5" "$6"
}
sa() { printf '{"kind":"ServiceAccount","name":"%s"%s}' "$1" "${2:+,\"namespace\":\"$2\"}"; }
user='{"apiGroup":"rbac.authorization.k8s.io","kind":"User","name":"alice"}'
group='{"apiGroup":"rbac.authorization.k8s.io","kind":"Group","name":"payments-admins"}'
# deliver <object as JSON>: the worker's own write (jobs/delivery.py: server-side apply, field manager cmapi-deliverer), dry run.
deliver() {
  printf '%s' "$1" | k apply --server-side --field-manager=cmapi-deliverer --dry-run=server --as="$WORKER" -f - >/dev/null 2>"$T/err"
}
admitted() { # <case> <object>
  if deliver "$2"; then echo "  ok   admitted: $1"; else echo "  FAIL refused: $1: $(head -c 400 "$T/err")"; fails=$((fails+1)); fi
}
refused() { # <case> <policy|rbac> <object>
  if deliver "$3"; then echo "  FAIL admitted: $1"; fails=$((fails+1)); return; fi
  local by=rbac; grep -qF "$POLICY" "$T/err" && by=policy
  grep -qE "$POLICY|forbidden" "$T/err" || by="something else: $(head -c 300 "$T/err")"
  case "$2:$by" in policy:policy|rbac:rbac) echo "  ok   refused by $by: $1";;
    *) echo "  FAIL refused by $by, not by $2: $1"; fails=$((fails+1));; esac
}

# The policy and RBAC take effect once their informers sync: wait for the policy to refuse an unmanaged namespace's binding, of
# the one ClusterRole every version of the file lets the worker bind (so a file without #898 is measured too).
for _ in $(seq 1 45); do
  deliver "$(binding RoleBinding probe dlv-unmanaged ClusterRole cmapi-token-issuer "[$(sa cmapi-reader cmapi-system)]")"
  grep -qF "$POLICY" "$T/err" && break
  sleep 2
done
grep -qF "$POLICY" "$T/err" || { echo "ERROR: the policy never refused a binding in an unmanaged namespace: $(head -c 300 "$T/err")" >&2; exit 1; }

echo "the worker, with the deliverer's own RBAC ($FILE):"
for role in view edit admin system:openshift:scc:nonroot-v2 system:openshift:scc:anyuid; do
  admitted "ClusterRole $role to a ServiceAccount of the namespace" \
    "$(binding RoleBinding "app-$role" dlv-managed ClusterRole "$role" "[$(sa app dlv-managed)]")"
done
admitted "a Role of the namespace" "$(binding RoleBinding app-role-team-reader dlv-managed Role team-reader "[$(sa app dlv-managed)]")"
admitted "a subject with no namespace, which is the binding's" "$(binding RoleBinding app-view-2 dlv-managed ClusterRole view "[$(sa app)]")"
admitted "two ServiceAccounts of the namespace" "$(binding RoleBinding two-edit dlv-managed ClusterRole edit "[$(sa app dlv-managed),$(sa ci dlv-managed)]")"
admitted "the token issuer's binding" \
  "$(binding RoleBinding cmapi-token-issuer dlv-managed ClusterRole cmapi-token-issuer "[$(sa cmapi-reader cmapi-system)]")"
admitted "the issuer's binding, to the issuer alone (#24)" \
  "$(binding RoleBinding cmapi-issuer dlv-managed ClusterRole cmapi-issuer "[$(sa cmapi-issuer cmapi-system)]")"
# The worker holds bind on cmapi-issuer, so only the policy keeps that role from a team's ServiceAccount.
refused "the issuer's ClusterRole to a ServiceAccount of the namespace" policy \
  "$(binding RoleBinding app-issuer dlv-managed ClusterRole cmapi-issuer "[$(sa app dlv-managed)]")"
refused "cluster-admin" rbac "$(binding RoleBinding app-cluster-admin dlv-managed ClusterRole cluster-admin "[$(sa app dlv-managed)]")"
refused "an SCC that is not allowlisted (privileged)" rbac \
  "$(binding RoleBinding app-scc-privileged dlv-managed ClusterRole system:openshift:scc:privileged "[$(sa app dlv-managed)]")"
refused "a ServiceAccount of another namespace" policy "$(binding RoleBinding other-edit dlv-managed ClusterRole edit "[$(sa app default)]")"
refused "a user" policy "$(binding RoleBinding alice-edit dlv-managed ClusterRole edit "[$user]")"
refused "a Role of the namespace to a user" policy "$(binding RoleBinding alice-role dlv-managed Role team-reader "[$user]")"
refused "a group" policy "$(binding RoleBinding group-view dlv-managed ClusterRole view "[$group]")"
refused "a ServiceAccount of the namespace and a user" policy "$(binding RoleBinding mixed-edit dlv-managed ClusterRole edit "[$(sa app dlv-managed),$user]")"
refused "no subject" policy "$(binding RoleBinding empty-edit dlv-managed ClusterRole edit "[]")"
refused "an allowlisted ClusterRole in a namespace that is not managed" policy \
  "$(binding RoleBinding app-edit dlv-unmanaged ClusterRole edit "[$(sa app dlv-unmanaged)]")"
refused "a Role in a namespace that is not managed" policy \
  "$(binding RoleBinding app-role dlv-unmanaged Role team-reader "[$(sa app dlv-unmanaged)]")"
# An update is held to the rule of a create: a grant that stands (written here by the cluster's admin, under the worker's field
# manager, so the worker's apply owns its subjects), then the worker's apply that adds a user to it.
held=$(binding RoleBinding held-edit dlv-managed ClusterRole edit "[$(sa app dlv-managed)]")
printf '%s' "$held" | k apply --server-side --field-manager=cmapi-deliverer -f - >/dev/null || exit 1
refused "an update that adds a user to a grant that stands" policy \
  "$(binding RoleBinding held-edit dlv-managed ClusterRole edit "[$(sa app dlv-managed),$user]")"
refused "a ClusterRoleBinding" rbac "$(binding ClusterRoleBinding app-view "" ClusterRole view "[$(sa app dlv-managed)]")"

echo "the worker given bind on every ClusterRole: the policy alone"
k apply -f - >/dev/null <<YAML || exit 1
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: {name: dlv-proof-bind-all}
rules: [{apiGroups: [rbac.authorization.k8s.io], resources: [clusterroles], verbs: [bind]}]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: {name: dlv-proof-bind-all}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: dlv-proof-bind-all}
subjects: [{kind: ServiceAccount, name: cmapi-worker, namespace: cmapi}]
YAML
for _ in $(seq 1 30); do   # until the new grant is in force: then cluster-admin reaches the policy instead of the escalation check
  deliver "$(binding RoleBinding app-cluster-admin dlv-managed ClusterRole cluster-admin "[$(sa app dlv-managed)]")"
  grep -qF "$POLICY" "$T/err" && break
  sleep 2
done
refused "cluster-admin" policy "$(binding RoleBinding app-cluster-admin dlv-managed ClusterRole cluster-admin "[$(sa app dlv-managed)]")"
refused "an SCC that is not allowlisted (privileged)" policy \
  "$(binding RoleBinding app-scc-privileged dlv-managed ClusterRole system:openshift:scc:privileged "[$(sa app dlv-managed)]")"
refused "a ClusterRole that is not allowlisted (system:aggregate-to-edit)" policy \
  "$(binding RoleBinding app-agg dlv-managed ClusterRole system:aggregate-to-edit "[$(sa app dlv-managed)]")"

if [ "$fails" -ne 0 ]; then echo "deliverer policy: $fails case(s) wrong"; exit 1; fi
echo "deliverer policy: every case as it must be"
