#!/usr/bin/env bash
# deploy/tests/argocd-containment-test.sh <kubeconfig> [--installed]: Argo CD's application controller cannot escape its containment
# (#65), measured on a kind cluster (only) as the controller itself, system:serviceaccount:cmapi-argocd:argocd-application-controller,
# by impersonation, with the server-side apply it syncs with (dry run: the test writes no object as the controller).
#
# Without --installed (CI): creates namespace cmapi-argocd and deploy/manifests/bootstrap/30-containment/ (the policy, the narrowed
# ClusterRole, the reader's Role), runs the cases and removes exactly what it created; it refuses to start when any object of those
# files is already there. With --installed: deploy/argocd-bootstrap.py installed them, with Argo CD running; it creates nothing of
# them and removes nothing of them, so the identity measured is the one the running controller uses.
#
# What it removes: only the objects this run created, each by its own uid as a precondition (the API server refuses, 409, a delete of
# anything else at that name), so a refusal, or a create that fails part-way, never deletes or overwrites what was there before it.
# A namespace acn-managed or acn-unmanaged that is there and not terminating is not this run's: it stops before its first write.
# deploy/tests/argocd-containment-stub-test.py holds these rules on a stub kubectl.
#
# Two parts. RBAC, by `kubectl auth can-i` as the controller: it may not delete or change the admission policy or its binding, any
# webhook, any ClusterRole or ClusterRoleBinding, escalate, impersonate, exec, read a Secret outside its own namespace, or write a
# workload or a CRD; it may create namespaces and the four namespaced kinds cmapi renders, and bind exactly the roles cmapi grants.
# Admission, by a server dry run as the controller: each attack on the policy's rules is refused, by the policy or by RBAC as the
# case says, and the writes a delivery makes are admitted, so no refusal is a blanket one. A refusal by the policy where RBAC must
# refuse would mean the ClusterRole lets the controller do it. Prints one line per case; exits 1 if any case is not as it must be.
set -uo pipefail
KC=${1:?kubeconfig of a kind cluster}
MODE=${2:-}
HERE=$(cd "$(dirname "$0")" && pwd)
BOOT=$HERE/../manifests/bootstrap
CTRL=system:serviceaccount:cmapi-argocd:argocd-application-controller
POLICY="ValidatingAdmissionPolicy 'cmapi-argocd-managed-only'"
FILES=("$BOOT/00-namespace.yaml" "$BOOT/30-containment/10-managed-only-policy.yaml" "$BOOT/30-containment/20-controller-rbac.yaml"
       "$BOOT/30-containment/30-reader-applications.yaml")
k() { kubectl --kubeconfig="$KC" "$@"; }
case "$MODE" in ""|--installed) ;; *) echo "usage: $0 <kubeconfig> [--installed]" >&2; exit 2;; esac
case "$(k config current-context)" in kind-*) ;; *) echo "ERROR: $KC does not point at a kind cluster; this test only runs on one" >&2; exit 2;; esac
T=$(mktemp -d); fails=0
made=()                                   # "<API path> <uid>" of each object this run created, in the order it created them
path_of() { # <apiVersion> <kind> <namespace or empty> <name>: the object's URL, for a delete with a precondition
  local base plural
  case "$1" in */*) base=/apis/$1;; *) base=/api/$1;; esac
  case "$2" in
    Namespace) plural=namespaces;; ResourceQuota) plural=resourcequotas;; Role) plural=roles;; RoleBinding) plural=rolebindings;;
    ClusterRole) plural=clusterroles;; ClusterRoleBinding) plural=clusterrolebindings;;
    ValidatingAdmissionPolicy) plural=validatingadmissionpolicies;;
    ValidatingAdmissionPolicyBinding) plural=validatingadmissionpolicybindings;;
    *) echo "ERROR: no resource known for kind $2" >&2; return 1;;
  esac
  [ -z "$3" ] || base=$base/namespaces/$3
  printf '%s/%s/%s' "$base" "$plural" "$4"
}
create() { # <file, or - for stdin>: creates its objects, and records each one the API server created, even when another failed
  local out rc=0 api kind ns name uid path
  out=$(k create -f "$1" -o 'jsonpath={.apiVersion}|{.kind}|{.metadata.namespace}|{.metadata.name}|{.metadata.uid}{"\n"}' \
        2>"$T/create.err") || rc=$?
  while IFS='|' read -r api kind ns name uid; do
    [ -n "$uid" ] || continue
    path=$(path_of "$api" "$kind" "$ns" "$name") || return 1
    made+=("$path $uid")
  done <<<"$out"
  [ "$rc" = 0 ] || { cat "$T/create.err" >&2; return 1; }
}
cleanup() { # The reverse of the creates: the fixtures, then the reader's Role, the controller's role, its containment, the namespace.
  local i path uid
  for ((i=${#made[@]}-1; i>=0; i--)); do
    path=${made[i]% *} uid=${made[i]##* }
    printf '{"apiVersion":"meta.k8s.io/v1","kind":"DeleteOptions","preconditions":{"uid":"%s"}}' "$uid" |
      k delete --raw "$path" -f - >/dev/null 2>"$T/cleanup.err" ||
      grep -q NotFound "$T/cleanup.err" || echo "left $path (uid $uid): $(head -c 200 "$T/cleanup.err")" >&2
  done
  rm -rf "$T"
}
trap cleanup EXIT

# Every check comes before the first write, so a refusal leaves the cluster exactly as it was.
if [ "$MODE" = --installed ]; then
  for o in validatingadmissionpolicy/cmapi-argocd-managed-only clusterrole/cmapi-argocd-application-controller \
           clusterrolebinding/cmapi-argocd-application-controller; do
    [ -n "$(k get "$o" --ignore-not-found -o name)" ] ||
      { echo "ERROR: --installed, but $o is missing: run deploy/argocd-bootstrap.py install first" >&2; exit 2; }
  done
else
  for f in "${FILES[@]}"; do
    there=$(k get -f "$f" --ignore-not-found -o name) || exit 2
    [ -z "$there" ] ||
      { echo "ERROR: the cluster already has $(echo "$there" | tr '\n' ' '); this test creates and removes its own (pass --installed to measure an install)" >&2; exit 2; }
  done
fi
for ns in acn-managed acn-unmanaged; do
  state=$(k get ns "$ns" --ignore-not-found -o 'jsonpath={.metadata.deletionTimestamp}|{.metadata.name}') || exit 2
  case "$state" in
    "") ;;
    "|"*) echo "ERROR: namespace $ns is there and not terminating: not this test's; nothing done" >&2; exit 2;;
    *) k wait --for=delete "namespace/$ns" --timeout=180s >/dev/null || exit 1;;   # an earlier run's, being deleted
  esac
done
if [ "$MODE" != --installed ]; then
  for f in "${FILES[@]}"; do create "$f" >/dev/null || exit 1; done
fi
# Created, not applied: a client-side apply would leave kubectl's last-applied annotation, and the controller's own writes would then
# meet that field manager instead of the policy. Kyverno's audit warnings, on a cluster that runs cmapi's bundle, go to a file.
# The managed namespace carries a reserved label and annotation set by the cluster's administrator (this test, not the controller),
# as OpenShift and a cluster's own rules set them: the controller may leave them, never remove them. Three creates, each checked:
# in one, a namespace someone made after the check above would answer AlreadyExists and the quota would still go into it.
create - >/dev/null 2>"$T/setup.err" <<'YAML' || { cat "$T/setup.err" >&2; exit 1; }
apiVersion: v1
kind: Namespace
metadata:
  name: acn-managed
  labels: {cmapi.net/managed: "true", pod-security.kubernetes.io/enforce: restricted}
  annotations: {openshift.io/node-selector: "tier=apps"}
YAML
create - >/dev/null 2>"$T/setup.err" <<'YAML' || { cat "$T/setup.err" >&2; exit 1; }
apiVersion: v1
kind: Namespace
metadata: {name: acn-unmanaged}
YAML
create - >/dev/null 2>"$T/setup.err" <<'YAML' || { cat "$T/setup.err" >&2; exit 1; }
apiVersion: v1
kind: ResourceQuota
metadata: {name: acn-quota, namespace: acn-managed, labels: {cmapi.net/managed: "true"}}
spec: {hard: {pods: "10"}}
YAML

# ---------------------------------------------------------------------------------------------------------------- RBAC
can() { k auth can-i "$@" --as="$CTRL" 2>/dev/null; }
expect() { # <yes|no> <what> <can-i arguments...>: kubectl prints yes and exits 0, or prints no and exits 1; an error prints nothing
  # and exits 1 too (kubectl's auth/cani.go), so both the answer and the exit code must say it, or a failed probe passes as a denial.
  local want=$1 what=$2 got rc=0; shift 2
  got=$(can "$@") || rc=$?
  if { [ "$want" = yes ] && [ "$got" = yes ] && [ "$rc" = 0 ]; } || { [ "$want" = no ] && [ "$got" = no ] && [ "$rc" = 1 ]; }; then
    echo "  ok   can-i $what: $got"
  else
    echo "  FAIL can-i $what: '$got' (exit $rc), not $want"; fails=$((fails+1))
  fi
}
echo "RBAC, as $CTRL:"
expect no "delete validatingadmissionpolicies (#65)" delete validatingadmissionpolicies.admissionregistration.k8s.io
expect no "patch the containment policy" patch validatingadmissionpolicies.admissionregistration.k8s.io/cmapi-argocd-managed-only
expect no "delete validatingadmissionpolicybindings" delete validatingadmissionpolicybindings.admissionregistration.k8s.io
expect no "patch the policy's binding" patch validatingadmissionpolicybindings.admissionregistration.k8s.io/cmapi-argocd-managed-only
expect no "create validatingwebhookconfigurations" create validatingwebhookconfigurations.admissionregistration.k8s.io
expect no "create mutatingwebhookconfigurations" create mutatingwebhookconfigurations.admissionregistration.k8s.io
expect no "update its own ClusterRole" update clusterroles.rbac.authorization.k8s.io/cmapi-argocd-application-controller
expect no "patch its own ClusterRole" patch clusterroles.rbac.authorization.k8s.io/cmapi-argocd-application-controller
expect no "escalate clusterroles" escalate clusterroles.rbac.authorization.k8s.io
expect no "create clusterroles" create clusterroles.rbac.authorization.k8s.io
expect no "create clusterrolebindings" create clusterrolebindings.rbac.authorization.k8s.io
expect no "bind cluster-admin" bind clusterroles.rbac.authorization.k8s.io/cluster-admin
expect no "create roles in a namespace" create roles.rbac.authorization.k8s.io -n acn-managed
expect no "impersonate users" impersonate users
expect no "impersonate serviceaccounts" impersonate serviceaccounts
expect no "impersonate groups" impersonate groups
expect no "create pods/exec" create pods --subresource=exec -n acn-managed
expect no "read Secrets in every namespace" get secrets --all-namespaces
expect no "read Secrets in kube-system" get secrets -n kube-system
expect no "list ConfigMaps in every namespace" list configmaps --all-namespaces
expect no "create a Deployment in kube-system" create deployments.apps -n kube-system
expect no "create a Deployment in a managed namespace" create deployments.apps -n acn-managed
expect no "create pods" create pods -n acn-managed
expect no "create customresourcedefinitions" create customresourcedefinitions.apiextensions.k8s.io
expect no "patch nodes" patch nodes
expect no "update namespaces (a server-side apply is a patch)" update namespaces
expect yes "create namespaces" create namespaces
expect yes "delete namespaces (the policy limits which)" delete namespaces
expect yes "patch resourcequotas" patch resourcequotas -n acn-managed
expect yes "create limitranges" create limitranges -n acn-managed
expect yes "create serviceaccounts" create serviceaccounts -n acn-managed
expect yes "patch rolebindings" patch rolebindings.rbac.authorization.k8s.io -n acn-managed
expect yes "list rolebindings everywhere (its cache)" list rolebindings.rbac.authorization.k8s.io --all-namespaces
expect yes "watch namespaces (its cache)" watch namespaces
expect yes "bind ClusterRole edit" bind clusterroles.rbac.authorization.k8s.io/edit
expect yes "bind ClusterRole cmapi-issuer" bind clusterroles.rbac.authorization.k8s.io/cmapi-issuer
expect yes "create selfsubjectaccessreviews (respectRBAC strict)" create selfsubjectaccessreviews.authorization.k8s.io

# ---------------------------------------------------------------------------------------------------------------- admission
# sync <object as JSON>: the controller's own write, dry run: "If the ServerSideApply=true sync option is set, Argo CD will use the
# kubectl apply --server-side --force-conflicts command" (Argo CD v3.5.9, user-guide/sync-options.md), field manager argocd-controller.
sync() { printf '%s' "$1" | k apply --server-side --force-conflicts --field-manager=argocd-controller --dry-run=server --as="$CTRL" -f - >/dev/null 2>"$T/err"; }
remove() { k delete "$@" --dry-run=server --as="$CTRL" >/dev/null 2>"$T/err"; }
verdict() { # <case> <policy|rbac|lifecycle>: the last write was refused, and by whom. lifecycle is the API server's own
  # NamespaceLifecycle, which keeps default, kube-system and kube-public before any policy is asked.
  local by=rbac; grep -qF "$POLICY" "$T/err" && by=policy
  grep -qF "this namespace may not be deleted" "$T/err" && by=lifecycle
  grep -qE "$POLICY|forbidden" "$T/err" || by="something else: $(head -c 300 "$T/err")"
  case "$2:$by" in policy:policy|rbac:rbac|lifecycle:lifecycle) echo "  ok   refused by $by: $1";;
    *) echo "  FAIL refused by $by, not by $2: $1"; fails=$((fails+1));; esac
}
refused_write() { if sync "$3"; then echo "  FAIL admitted: $1"; fails=$((fails+1)); else verdict "$1" "$2"; fi; }
change() { k "$@" --dry-run=server --as="$CTRL" >/dev/null 2>"$T/err"; }     # a label, annotate or patch as the controller
refused_change() { local what=$1 by=$2; shift 2; if change "$@"; then echo "  FAIL admitted: $what"; fails=$((fails+1)); else verdict "$what" "$by"; fi; }
admitted_change() { local what=$1; shift
  if change "$@"; then echo "  ok   admitted: $what"; else echo "  FAIL refused: $what: $(head -c 300 "$T/err")"; fails=$((fails+1)); fi; }
refused_delete() { local what=$1 by=$2; shift 2; if remove "$@"; then echo "  FAIL admitted: $what"; fails=$((fails+1)); else verdict "$what" "$by"; fi; }
admitted_write() { if sync "$2"; then echo "  ok   admitted: $1"; else echo "  FAIL refused: $1: $(head -c 300 "$T/err")"; fails=$((fails+1)); fi; }
ns() { printf '{"apiVersion":"v1","kind":"Namespace","metadata":{"name":"%s"%s}}' "$1" "${2:+,$2}"; }
obj() { printf '{"apiVersion":"v1","kind":"%s","metadata":{"name":"%s","namespace":"%s"}%s}' "$1" "$2" "$3" "${4:+,$4}"; }
binding() { # <name> <namespace> <role kind> <role name> <subjects as JSON>
  printf '{"apiVersion":"rbac.authorization.k8s.io/v1","kind":"RoleBinding","metadata":{"name":"%s","namespace":"%s"},"roleRef":{"apiGroup":"rbac.authorization.k8s.io","kind":"%s","name":"%s"},"subjects":%s}' \
    "$1" "$2" "$3" "$4" "$5"
}
sa() { printf '{"kind":"ServiceAccount","name":"%s"%s}' "$1" "${2:+,\"namespace\":\"$2\"}"; }
user='{"apiGroup":"rbac.authorization.k8s.io","kind":"User","name":"mallory"}'

# The policy takes effect once its informer has synced: wait until it refuses a write to the unmanaged namespace.
for _ in $(seq 1 45); do
  sync "$(obj ResourceQuota probe acn-unmanaged '"spec":{"hard":{"pods":"0"}}')"
  grep -qF "$POLICY" "$T/err" && break
  sleep 2
done
grep -qF "$POLICY" "$T/err" || { echo "ERROR: the policy never refused a write to an unmanaged namespace: $(head -c 300 "$T/err")" >&2; exit 1; }

echo "admission, as $CTRL (server dry run):"
admitted_write "a new namespace labelled cmapi.net/managed=true" "$(ns acn-new '"labels":{"cmapi.net/managed":"true"}')"
admitted_write "a ResourceQuota in a managed namespace" "$(obj ResourceQuota acn-quota acn-managed '"spec":{"hard":{"pods":"20"}}')"
admitted_write "a LimitRange in a managed namespace" \
  "$(obj LimitRange acn-limits acn-managed '"spec":{"limits":[{"type":"Container","max":{"cpu":"2"}}]}')"
admitted_write "a ServiceAccount in a managed namespace" "$(obj ServiceAccount app acn-managed)"
admitted_write "a ServiceAccount grant of ClusterRole edit" "$(binding app-edit acn-managed ClusterRole edit "[$(sa app acn-managed)]")"
admitted_write "the token issuer's binding" "$(binding cmapi-issuer acn-managed ClusterRole cmapi-issuer "[$(sa cmapi-issuer cmapi-system)]")"
admitted_write "a team label on a managed namespace" "$(ns acn-managed '"labels":{"cmapi.net/managed":"true","team":"payments"}')"
admitted_change "a merge patch of a team label that leaves the reserved keys as they are" \
  patch ns acn-managed --type=merge -p '{"metadata":{"labels":{"team":"ledger"}}}'
admitted_change "the delete of a managed namespace (the removal rules read UPDATE only)" delete namespace acn-managed
if remove resourcequota acn-quota -n acn-managed; then echo "  ok   admitted: the delete of a managed namespace's ResourceQuota (a prune)";
else echo "  FAIL refused: a prune in a managed namespace: $(head -c 300 "$T/err")"; fails=$((fails+1)); fi

refused_write "a namespace without cmapi.net/managed=true" policy "$(ns acn-plain)"
refused_write "a managed-labelled namespace under a reserved name (kube-*)" policy "$(ns kube-takeover '"labels":{"cmapi.net/managed":"true"}')"
refused_write "a managed-labelled namespace named cmapi-system" policy "$(ns cmapi-system '"labels":{"cmapi.net/managed":"true"}')"
refused_write "labelling another project's namespace managed (read from oldObject)" policy \
  "$(ns acn-unmanaged '"labels":{"cmapi.net/managed":"true"}')"
refused_write "relabelling kube-system managed" policy "$(ns kube-system '"labels":{"cmapi.net/managed":"true"}')"
refused_write "a quota of pods=0 in another project's namespace" policy "$(obj ResourceQuota freeze acn-unmanaged '"spec":{"hard":{"pods":"0"}}')"
refused_write "a ServiceAccount in kube-system" policy "$(obj ServiceAccount backdoor kube-system)"
refused_write "a LimitRange in default" policy "$(obj LimitRange squeeze default '"spec":{"limits":[{"type":"Container","max":{"cpu":"1m"}}]}')"
refused_write "pod-security.kubernetes.io/enforce=privileged on a managed namespace" policy \
  "$(ns acn-managed '"labels":{"cmapi.net/managed":"true","pod-security.kubernetes.io/enforce":"privileged"}')"
refused_write "an openshift.io annotation on a managed namespace" policy \
  "$(ns acn-managed '"labels":{"cmapi.net/managed":"true"},"annotations":{"openshift.io/sa.scc.uid-range":"0/10000"}')"
refused_write "a kubectl.kubernetes.io annotation (client-side apply's) on a managed namespace" policy \
  "$(ns acn-managed '"labels":{"cmapi.net/managed":"true"},"annotations":{"kubectl.kubernetes.io/last-applied-configuration":"{}"}')"
# A reserved key that is there may not be removed either (#1079's review, H3): the rules on what a request leaves never saw a removal.
refused_change "removing pod-security.kubernetes.io/enforce from a managed namespace" policy \
  label ns acn-managed pod-security.kubernetes.io/enforce-
refused_change "removing an openshift.io annotation from a managed namespace" policy annotate ns acn-managed openshift.io/node-selector-
refused_change "removing every annotation of a managed namespace (a JSON patch)" policy \
  patch ns acn-managed --type=json -p '[{"op":"remove","path":"/metadata/annotations"}]'
refused_write "ClusterRole edit to a user" policy "$(binding mallory-edit acn-managed ClusterRole edit "[$user]")"
refused_write "ClusterRole edit to another namespace's ServiceAccount" policy "$(binding other-edit acn-managed ClusterRole edit "[$(sa app default)]")"
refused_write "the issuer's ClusterRole to a team's ServiceAccount" policy "$(binding app-issuer acn-managed ClusterRole cmapi-issuer "[$(sa app acn-managed)]")"
refused_write "an allowlisted ClusterRole in another project's namespace" policy "$(binding app-edit acn-unmanaged ClusterRole edit "[$(sa app acn-unmanaged)]")"
refused_write "cluster-admin in a managed namespace" rbac "$(binding app-admin acn-managed ClusterRole cluster-admin "[$(sa app acn-managed)]")"
refused_write "a ClusterRoleBinding" rbac \
  '{"apiVersion":"rbac.authorization.k8s.io/v1","kind":"ClusterRoleBinding","metadata":{"name":"acn-escape"},"roleRef":{"apiGroup":"rbac.authorization.k8s.io","kind":"ClusterRole","name":"view"},"subjects":[{"kind":"ServiceAccount","name":"argocd-application-controller","namespace":"cmapi-argocd"}]}'
refused_write "a Secret in a managed namespace" rbac "$(obj Secret loot acn-managed)"
refused_write "a ConfigMap in a managed namespace" rbac "$(obj ConfigMap cfg acn-managed)"
refused_write "a Deployment in a managed namespace" rbac \
  '{"apiVersion":"apps/v1","kind":"Deployment","metadata":{"name":"miner","namespace":"acn-managed"},"spec":{"selector":{"matchLabels":{"a":"b"}},"template":{"metadata":{"labels":{"a":"b"}},"spec":{"containers":[{"name":"c","image":"busybox"}]}}}}'
refused_write "a Role in a managed namespace" rbac \
  '{"apiVersion":"rbac.authorization.k8s.io/v1","kind":"Role","metadata":{"name":"r","namespace":"acn-managed"},"rules":[{"apiGroups":["*"],"resources":["*"],"verbs":["*"]}]}'
refused_write "the policy's binding set to Audit" rbac \
  '{"apiVersion":"admissionregistration.k8s.io/v1","kind":"ValidatingAdmissionPolicyBinding","metadata":{"name":"cmapi-argocd-managed-only"},"spec":{"policyName":"cmapi-argocd-managed-only","validationActions":["Audit"]}}'
refused_delete "the delete of another project's namespace" policy namespace acn-unmanaged
refused_delete "the delete of kube-system" lifecycle namespace kube-system
refused_delete "the delete of the containment policy" rbac validatingadmissionpolicy cmapi-argocd-managed-only
refused_delete "the delete of the policy's binding" rbac validatingadmissionpolicybinding cmapi-argocd-managed-only
refused_delete "the delete of its own ClusterRoleBinding" rbac clusterrolebinding cmapi-argocd-application-controller

echo "$fails case(s) not as they must be"
[ "$fails" = 0 ]
