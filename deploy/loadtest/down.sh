#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=SCRIPTDIR/state.sh
source "$(dirname "$0")/state.sh"
lock
[[ -d $STATE ]] || exit 0
[[ ! -f $STATE/retired-node.id ]] || exit 0
owned
kc_sum=$(shasum -a 256 <"$LOADTEST_KUBECONFIG")
[[ ${kc_sum%% *} == "$(cat "$STATE/kubeconfig.sha256")" ]] || die "kubeconfig changed since creation"
# kind deletes by name. Remove the one Podman node by its immutable container
# ID instead: even a replacement created after the check survives this delete.
id=$(cat "$STATE/node.id")
guard
podman rm --force --volumes "$id" >/dev/null
mv "$STATE/node.id" "$STATE/retired-node.id"
rm "$LOADTEST_KUBECONFIG"
echo "Deleted the receipted cmapi-load node. Run evidence remains in $STATE."
