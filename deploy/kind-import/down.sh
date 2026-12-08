#!/usr/bin/env bash
# deploy/kind-import/down.sh [--stale]: removes what up.sh made, each by name and only as up.sh made it: on CRC first the issuer's Secret
# cmapi-imports/cmapi-issuer-kind-cmapi-test (#895) and the reader's cmapi-imports/cmapi-cluster-kind-cmapi-test, so cmapi retires
# KIND_CMAPI_TEST (docs/02, "Discovery") instead of reading it as unreachable, then the kind cluster cmapi-test.
# Run before every CRC deploy: crc-guard.py preflight stops on any kind cluster (#157). Nothing else is deleted: no other cluster,
# no label selector, no --all. It stops when the Mac no longer holds the address of kind-cmapi-test.yaml; --stale deletes them anyway,
# which is the first step of moving to a new address. Exits non-zero on the first failure.
set -euo pipefail
# shellcheck source=SCRIPTDIR/common.sh
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
stale=false
case "${1:-}" in --stale) stale=true;; "") ;; *) echo "usage: $0 [--stale]" >&2; exit 2;; esac

check_config
check_hub
exists=false; cluster_exists && exists=true
if [ "$stale" = false ]; then
  address_held || moved
  [ "$exists" = false ] || check_served
fi

# The cluster first: a cmapi-test that up.sh did not make (deploy/kind-test.sh makes one by the same name) stops the script with
# nothing deleted, after a moved address too.
[ "$exists" = false ] || check_owned_cluster
# Both Secrets are read before either goes, each with the labels and the annotation import-secret.py writes, so one that another
# writer made or changed stops the script with nothing deleted. Each delete carries the uid and version of that read, so a Secret
# replaced since is refused, never deleted by its name alone (write-import.sh). The issuer's goes first: an issuer import whose
# cluster has no reader import fails the worker's renewal on every scan (jobs/token_renew.py).
# shellcheck source=SCRIPTDIR/write-import.sh
source "$HERE/write-import.sh"
issuer_pair=$(import_snapshot "$ISSUER_SECRET" "$HUB_NS" "$CLUSTER_ID" token-issuer) || exit 1
reader_pair=$(import_snapshot "$SECRET" "$HUB_NS" "$CLUSTER_ID" cluster) || exit 1
delete_import() {
  if [ -z "$2" ]; then
    say "no Secret $HUB_NS/$1"
  else
    delete_snapshot "/api/v1/namespaces/$HUB_NS/secrets/$1" "$2" "secret/$1" -n "$HUB_NS" || exit 1
  fi
}
delete_import "$ISSUER_SECRET" "$issuer_pair"
delete_import "$SECRET" "$reader_pair"
if [ "$exists" = true ]; then
  kind delete cluster --name "$NAME" --kubeconfig "$KC"
else
  say "no kind cluster $NAME"
fi
say "done: $NAME and its imports are gone"
