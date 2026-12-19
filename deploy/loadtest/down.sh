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
# kind makes the node's /var with "podman volume create", and "podman rm --volumes" removes anonymous volumes only, so the
# volume needs its own removal (#1148). Its name is read from this node's own mounts before the node goes.
volume=$(podman inspect --type container --format \
  '{{range .Mounts}}{{if and (eq .Type "volume") (eq .Destination "/var")}}{{println .Name}}{{end}}{{end}}' "$id")
# podman volume rm also takes part of a name, so only a whole generated name will do.
[[ $volume =~ ^[a-f0-9]{64}$ ]] || die "cannot identify the node's /var volume; nothing deleted"
publish_receipt "$STATE/node-volume.name" "$volume"
# Address the verified immutable container even if the name is reused.
podman rm --force --volumes "$id" >/dev/null
if [[ -f $STATE/creation.nonce ]]; then
  publish_receipt "$STATE/retired-node.id" "$id"
else
  mv "$STATE/node.id" "$STATE/retired-node.id"
  rm "$LOADTEST_KUBECONFIG"
fi
# No --force: podman then refuses a volume that another container uses.
podman volume rm "$volume" >/dev/null ||
  die "the node is deleted but its volume is not. Check what uses it, then run: podman volume rm $volume"
echo "Deleted the receipted cmapi-load node and its volume. Run evidence remains in $STATE."
