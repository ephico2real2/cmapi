#!/usr/bin/env bash
set -euo pipefail
[[ ${BASH_SOURCE[0]} != "$0" ]] || { echo "Source state.sh from a stack script" >&2; exit 2; }
umask 077
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
IMPORT=$ROOT/deploy/kind-import
export KIND_EXPERIMENTAL_PROVIDER=podman
STATE=${LOADTEST_STATE:-${XDG_STATE_HOME:-$HOME/.local/state}/cmapi/loadtest}
export LOADTEST_KUBECONFIG=$STATE/kubeconfig
# shellcheck source=SCRIPTDIR/../kind-import/receipts.sh
source "$IMPORT/receipts.sh"
node=cmapi-load-control-plane
k() { "$HERE/kubectl.sh" "$@"; }
oc_() { k "$@"; }
die() { echo "ERROR: $*" >&2; exit 1; }
guard() { k config current-context >/dev/null; }
lock() {
  mkdir -p "$(dirname "$STATE")"
  mkdir "$STATE.lock" || die "another operation holds $STATE.lock"
  trap 'rmdir "$STATE.lock"' EXIT
}
node_id() { podman inspect --type container --format '{{.Id}}' "$node"; }
owned() {
  guard
  local id uid expected
  id=$(node_id) || die "cannot identify $node"
  [[ $id =~ ^[0-9a-f]{64}$ && $id == "$(cat "$STATE/node.id")" ]] || die "node does not match creation receipt"
  expected=$(cat "$STATE/cluster.uid") || die "missing cluster receipt"
  uid=$(k get ns kube-system -o jsonpath='{.metadata.uid}') || die "cannot verify cluster UID"
  [[ $uid =~ ^[a-zA-Z0-9-]+$ && $uid == "$expected" ]] || die "cluster UID changed"
}
driver() { k -n cmapi exec -i load-driver -- python3 /code/driver.py "$@"; }
