#!/usr/bin/env bash
# deploy/kind-import/down.sh [--stale]: removes what up.sh made, each by name: on CRC first the issuer's Secret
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

# Both Secrets are checked before either goes, so one labelled for another cluster stops the script with nothing deleted. The issuer's
# goes first: an issuer import whose cluster has no reader import fails the worker's renewal on every scan (jobs/token_renew.py).
ours=()
for secret in "$ISSUER_SECRET" "$SECRET"; do
  found=$(oc_ get secret "$secret" -n "$HUB_NS" --ignore-not-found -o name) || die "cannot read Secret $HUB_NS/$secret on CRC"
  if [ -z "$found" ]; then
    say "no Secret $HUB_NS/$secret"
    continue
  fi
  id=$(oc_ get secret "$secret" -n "$HUB_NS" -o 'jsonpath={.metadata.labels.cmapi\.net/cluster-id}')
  [ "$id" = "$CLUSTER_ID" ] || die "Secret $HUB_NS/$secret is labelled cluster-id '$id', not $CLUSTER_ID: not up.sh's, left as it is"
  ours+=("$secret")
done
# The guarded expansion: bash before 4.4 calls an empty array unbound under set -u.
for secret in ${ours[@]+"${ours[@]}"}; do
  oc_ delete secret "$secret" -n "$HUB_NS"
done
if [ "$exists" = true ]; then
  kind delete cluster --name "$NAME" --kubeconfig "$KC"
else
  say "no kind cluster $NAME"
fi
say "done: $NAME and its imports are gone"
