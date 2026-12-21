#!/usr/bin/env bash
# deploy/kind-import/receipts.sh: sourced, or run as "receipts.sh check" (the end of this file). What this tooling created, recorded when it created it: one file per object,
# holding the uid the API server gave it on create (POST). A teardown deletes an object only when it holds that object's receipt and
# the live object still has that uid, and the delete carries the uid and resourceVersion as DeleteOptions preconditions, so the API
# server refuses it (409) for anything else at that name. Nothing is judged from a later read of names or labels: an object made
# or restored by someone else has another uid ("Every object created over the whole lifetime of a Kubernetes cluster has a
# distinct UID", Kubernetes, "Object Names and IDs"). No receipt, no delete: the teardown says what is left and the command to
# delete it by hand after checking it. A receipt is never removed: once its object is gone its uid authorizes nothing, and the
# next create of that name replaces it whole (written aside, then renamed), so a teardown can never take away a newer one.
#
# The receipts live outside the checkout, so every worktree of this Mac shares them: CMAPI_RECEIPTS, by default
# $XDG_STATE_HOME/cmapi/receipts (~/.local/state/cmapi/receipts), one folder per scope (crc: docs/13's run, baseline-crc.sh and
# the CRC import scripts; kind-cmapi-test: deploy/kind-import/up.sh). The caller supplies oc_.
RECEIPTS=${CMAPI_RECEIPTS:-${XDG_STATE_HOME:-$HOME/.local/state}/cmapi/receipts}

lower() { tr '[:upper:]' '[:lower:]' <<<"$1"; }

# receipt <scope> <kind> <namespace or empty> <name>: the receipt's file.
receipt() { printf '%s/%s/%s.%s.%s' "$RECEIPTS" "$1" "$2" "${3:--}" "$4"; }

# known_scope <scope>: a plain name (crc, kind-cmapi-test, kind-cmapi-load, a test's own). A scope is a folder under $RECEIPTS,
# so a value with a slash or a dot, "../x" say, is refused.
known_scope() {
  [[ $1 =~ ^[a-z0-9][a-z0-9-]*$ ]] || { echo "ERROR: the receipt scope is a plain name of a-z, 0-9 and -, not '$1'" >&2; return 1; }
}

# record_created <scope> <kind> <namespace or empty> <name> <uid>: called with the uid of a create's answer.
record_created() {
  known_scope "$1" || return 1
  [[ $5 =~ ^[0-9A-Za-z-]+$ ]] || { echo "ERROR: no uid in the answer to the create of $2 $4" >&2; return 1; }
  publish_receipt "$(receipt "$1" "$2" "$3" "$4")" "$5"
}

# create_recorded <scope> <kind> <namespace or empty> <name> <oc arguments that create exactly that object...>: creates it and
# records the uid of the answer. A create fails when the name is taken, so the receipt is only ever of an object this call made.
create_recorded() {
  local scope=$1 kind=$2 namespace=$3 name=$4 uid
  shift 4
  uid=$(oc_ "$@" -o 'jsonpath={.metadata.uid}') || { echo "ERROR: cannot create $kind $name${namespace:+ in $namespace}" >&2; return 1; }
  record_created "$scope" "$kind" "$namespace" "$name" "$uid"
}

# publish_receipt <file> <content>: the receipt replaced whole, never seen half written (rename(2) is atomic within a folder).
publish_receipt() {
  (umask 077 && mkdir -p "$(dirname "$1")" && printf '%s\n' "$2" >"$1.new.$$" && mv -f "$1.new.$$" "$1") ||
    { echo "ERROR: cannot record $1" >&2; return 1; }
}

# kind_row <kind>: "<API path> <plural> <name for oc get>" of a kind this tooling records; fails for any other. The name for oc get
# is the kind in lower case, and carries the API group for a kind that is not Kubernetes' own: a bare "cluster" or "route" could be
# another API's. The versions are the ones deploy/manifests writes.
kind_row() {
  local k
  k=$(lower "$1")
  case "$1" in
    Namespace|PersistentVolume|Secret|ServiceAccount|ConfigMap|Service|Pod) echo "/api/v1 ${k}s $k";;
    Role|RoleBinding|ClusterRole|ClusterRoleBinding) echo "/apis/rbac.authorization.k8s.io/v1 ${k}s $k";;
    ValidatingAdmissionPolicy) echo "/apis/admissionregistration.k8s.io/v1 validatingadmissionpolicies $k";;
    ValidatingAdmissionPolicyBinding) echo "/apis/admissionregistration.k8s.io/v1 ${k}s $k";;
    Deployment) echo "/apis/apps/v1 ${k}s $k";;
    Job) echo "/apis/batch/v1 ${k}s $k";;
    NetworkPolicy) echo "/apis/networking.k8s.io/v1 networkpolicies $k";;
    Route) echo "/apis/route.openshift.io/v1 ${k}s $k.route.openshift.io";;
    ImageStream) echo "/apis/image.openshift.io/v1 ${k}s $k.image.openshift.io";;
    ServiceMonitor|PrometheusRule) echo "/apis/monitoring.coreos.com/v1 ${k}s $k.monitoring.coreos.com";;
    PersesDashboard|PersesDatasource) echo "/apis/perses.dev/v1alpha2 ${k}s $k.perses.dev";;
    Cluster) echo "/apis/postgresql.cnpg.io/v1 ${k}s $k.postgresql.cnpg.io";;
    KeycloakRealmImport) echo "/apis/k8s.keycloak.org/v2beta1 ${k}s $k.k8s.keycloak.org";;
    *) echo "ERROR: $1 is not a kind this tooling records" >&2; return 1;;
  esac
}

# api_path <kind> <namespace or empty> <name>: the path a delete with preconditions goes to.
api_path() {
  local api plural _
  read -r api plural _ <<<"$(kind_row "$1")"
  [ -n "$api" ] || return 1
  printf '%s%s/%s/%s' "$api" "${2:+/namespaces/$2}" "$plural" "$3"
}

# get_name <kind>: the name oc get, oc wait and oc delete take for the kind.
get_name() {
  local _ name
  read -r _ _ name <<<"$(kind_row "$1")"
  [ -n "$name" ] || return 1
  printf '%s' "$name"
}

# recorded_version <scope> <kind> <namespace or empty> <name>: the live <uid>|<resourceVersion> when the object is there with the
# uid of its receipt; nothing when it is not there. Fails, printing what to check and the command to delete it by hand, when it is there
# without a matching receipt. The GET's stderr goes nowhere: at -v=8 and above, client-go logs response bodies, a Secret's token too.
recorded_version() {
  local file live kind
  file=$(receipt "$@")
  kind=$(get_name "$2") || return 1
  live=$(oc_ get "$kind" "$4" ${3:+-n "$3"} --ignore-not-found -o 'jsonpath={.metadata.uid}|{.metadata.resourceVersion}' 2>/dev/null) ||
    { echo "ERROR: cannot read $kind $4${3:+ in $3}" >&2; return 1; }
  [ -n "$live" ] || return 0
  if [ -f "$file" ] && [ "${live%%|*}" = "$(cat "$file")" ] && [[ $live =~ ^[0-9A-Za-z-]+[|][0-9A-Za-z.-]+$ ]]; then
    printf '%s' "$live"
    return 0
  fi
  echo "ERROR: $kind $4${3:+ in $3} is there, but this tooling holds no receipt of creating it ($file): left as it is." >&2
  [ "$2" != Namespace ] || echo "       A namespace's delete takes everything in it: check what it holds first." >&2
  echo "       If it is this tooling's, check it and delete it yourself: oc delete $kind $4${3:+ -n $3}" >&2
  return 1
}

# delete_recorded <scope> <kind> <namespace or empty> <name> <uid|resourceVersion from recorded_version>: deletes the object with
# that uid and version, the ones recorded_version checked against the receipt, as DeleteOptions preconditions, and waits until it is
# gone. Nothing when the object was not there. The delete's answer is the deleted object, a Secret's token included, so none of it
# is printed. propagationPolicy Background is what oc delete sends: without it a batch/v1 Job's delete leaves its pods behind
# ("DefaultGarbageCollectionPolicy returns OrphanDependents for batch/v1 for backwards compatibility", kubernetes
# pkg/registry/batch/job/strategy.go, read 2026-12-18).
delete_recorded() {
  local path kind
  [ -n "$5" ] || return 0
  path=$(api_path "$2" "$3" "$4") || return 1
  kind=$(get_name "$2") || return 1
  echo "delete $kind $4${3:+ -n $3}"
  printf '{"apiVersion":"meta.k8s.io/v1","kind":"DeleteOptions","propagationPolicy":"Background","preconditions":{"uid":"%s","resourceVersion":"%s"}}\n' \
    "${5%%|*}" "${5#*|}" | oc_ delete --raw "$path" -f - >/dev/null 2>&1 ||
    { echo "ERROR: $kind $4${3:+ in $3} changed since it was read, or its delete failed: left as it is" >&2; return 1; }
  oc_ wait --for=delete "$kind/$4" ${3:+-n "$3"} --timeout=300s >/dev/null 2>&1 ||
    { echo "ERROR: $kind $4${3:+ in $3} is still there after 300 s" >&2; return 1; }
}

# check_all_recorded <scope> <kind>/<namespace or empty>/<name>...: fails, naming each, when any of them is there without its receipt.
check_all_recorded() {
  local scope=$1 target kind namespace name failed=0
  shift
  for target in "$@"; do
    IFS=/ read -r kind namespace name <<<"$target"
    recorded_version "$scope" "$kind" "$namespace" "$name" >/dev/null || failed=1
  done
  [ "$failed" = 0 ]
}

# delete_all_recorded <scope> <kind>/<namespace or empty>/<name>...: every object in the order given, each only as its receipt
# names it. All are read first, so one there without its receipt stops the teardown before any of them is deleted; each delete
# carries the uid and version of that read.
delete_all_recorded() {
  local scope=$1 target kind namespace name version versions=() failed=0 i=0
  shift
  for target in "$@"; do
    IFS=/ read -r kind namespace name <<<"$target"
    version=$(recorded_version "$scope" "$kind" "$namespace" "$name") || failed=1
    versions+=("$version")
  done
  [ "$failed" = 0 ] || return 1
  for target in "$@"; do
    IFS=/ read -r kind namespace name <<<"$target"
    delete_recorded "$scope" "$kind" "$namespace" "$name" "${versions[i]}" || return 1
    i=$((i + 1))
  done
}

# Run, not sourced, for docs/13 and for scripts that are not bash:
#   receipts.sh check <scope> <kind>/<namespace or empty>/<name>...    step 3: fails on any there without its receipt
#   receipts.sh delete <scope> <kind>/<namespace or empty>/<name>...   steps 18 and 20: delete_all_recorded
#   receipts.sh record <scope> <kind> <namespace or empty> <name> <uid>   apply-test-identities.sh, after its create
#   receipts.sh uid <scope> <kind> <namespace or empty> <name>   release-chart.py: the uid of the receipt, or nothing without one
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  set -euo pipefail
  # shellcheck disable=SC2086  # CMAPI_OC may carry --kubeconfig
  oc_() { ${CMAPI_OC:-oc} "$@"; }
  usage() { echo "usage: $0 check|delete <scope> <kind>/<namespace>/<name>..., $0 record <scope> <kind> <namespace> <name> <uid>, or $0 uid <scope> <kind> <namespace> <name>" >&2; exit 2; }
  mode=${1:-}
  shift || true
  case "$mode" in
    check) [ $# -ge 2 ] || usage; check_all_recorded "$@";;
    delete) [ $# -ge 2 ] || usage; delete_all_recorded "$@";;
    record) [ $# -eq 5 ] || usage; record_created "$@";;
    uid) [ $# -eq 4 ] || usage; known_scope "$1"; file=$(receipt "$@"); [ ! -f "$file" ] || cat "$file";;
    *) usage;;
  esac
fi
