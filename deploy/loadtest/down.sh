#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=SCRIPTDIR/state.sh
source "$(dirname "$0")/state.sh"
lock
[[ -d $STATE ]] || exit 0
[[ ! -f $STATE/retired-node.id ]] || exit 0
if [[ -f $STATE/creation.nonce ]]; then
  # Bootstrap may have stopped before either the API or kubeconfig existed.
  nonce=$(cat "$STATE/creation.nonce")
  [[ $nonce =~ ^[a-f0-9]{24}$ ]] || die "invalid creation receipt"
  id=$(podman ps -a --no-trunc --filter "name=^${node}$" --format '{{.ID}}')
  [[ -n $id ]] || { echo "No load-test node remains."; exit 0; }
  [[ $id =~ ^[a-f0-9]{64}$ ]] || die "cannot identify one node"
  mounts=$(podman inspect --type container --format '{{range .Mounts}}{{println .Destination}}{{end}}' "$id")
  grep -Fxq "/run/cmapi-load-owner-$nonce" <<<"$mounts" || die "node lacks the creation marker"
  [[ ! -e $STATE/node.id || $(cat "$STATE/node.id") == "$id" ]] || die "node ID changed"
else
  owned
  id=$(cat "$STATE/node.id")
fi
# Address the verified immutable container even if the name is reused.
podman rm --force --volumes "$id" >/dev/null
if [[ -f $STATE/creation.nonce ]]; then
  publish_receipt "$STATE/retired-node.id" "$id"
else
  mv "$STATE/node.id" "$STATE/retired-node.id"
  rm "$LOADTEST_KUBECONFIG"
fi
echo "Deleted the receipted cmapi-load node. Run evidence remains in $STATE."
