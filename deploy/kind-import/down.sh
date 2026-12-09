#!/usr/bin/env bash
# deploy/kind-import/down.sh [--stale]: removes what up.sh made, each only as up.sh recorded it when it made it: on CRC first the issuer's Secret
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

# Each thing goes only as up.sh recorded it when it made it (receipts.sh): the cluster when its one node is the container podman
# gave it (common.sh, recorded_node), by kind's own delete; each Secret by its uid, deleted with that uid as a DeleteOptions
# precondition. All are read before any goes, so one that is there
# without its receipt (deploy/kind-test.sh's cmapi-test, a Secret someone else made or restored, an import made before receipts)
# stops the script with nothing deleted, and says the command to delete it by hand after checking it. The issuer's Secret goes
# first: an issuer import whose cluster has no reader import fails the worker's renewal on every scan (jobs/token_renew.py).
imports=(Secret/"$HUB_NS"/"$ISSUER_SECRET" Secret/"$HUB_NS"/"$SECRET")
node=$(recorded_node) || exit 1
delete_all_recorded kind-cmapi-test "${imports[@]}" || exit 1
if [ -n "$node" ]; then
  kind delete cluster --name "$NAME" --kubeconfig "$KC"
  say "kind cluster $NAME deleted, its one node the one recorded when up.sh made it"
else
  say "no kind cluster $NAME"
fi
say "done: $NAME and its imports are gone"
