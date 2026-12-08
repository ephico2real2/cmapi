#!/usr/bin/env bash
# deploy/kind-import/up.sh <cmapi-cluster-configs checkout>: the kind cluster cmapi-test, imported into cmapi on CRC as KIND_CMAPI_TEST
# (docs/13, "A second cluster: kind"). The baseline's work by hand (docs/02, "Cluster connections and auto-import"), in order:
#   1. stop unless kind-cmapi-test.yaml, the pf anchor and this Mac's LAN address agree, oc is CRC's, and the checkout holds a
#      clean policies/env/rnd
#   2. create cmapi-test from kind-cmapi-test.yaml, or reuse it when it is there
#   3. stop unless its served certificate names the address and host.crc.testing, and kind's CA verifies it
#   4. apply the reader (reader.yaml) and the token issuer (examples/baseline/cmapi-issuer-rbac.yaml, #895) on kind
#   5. Kyverno and the rnd bundle from the checkout on kind (kyverno.sh, #430)
#   6. pipe a bounded TokenRequest token of each into its Secret on CRC: the reader's cmapi-imports/cmapi-cluster-kind-cmapi-test,
#      then the issuer's cmapi-imports/cmapi-issuer-kind-cmapi-test (docs/02, "The token issuer"); both are made before either is written
# Run it again to rotate: each run writes new tokens. A token goes from kubectl to oc through pipes alone: never an argument, a
# file or a line of output. The import is read only until clusters.yaml has the KIND_CMAPI_TEST entry. Exits non-zero on the first failure.
set -euo pipefail
# shellcheck source=SCRIPTDIR/common.sh
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
{ [ $# = 1 ] && [[ $1 != -* ]]; } || { echo "usage: $0 <cmapi-cluster-configs checkout>" >&2; exit 2; }

# shellcheck source=SCRIPTDIR/write-import.sh
source "$HERE/write-import.sh"
duration=$(python3 "$HERE/import-secret.py" --request-duration)
check_config
address_held || moved
check_hub
check_bundle "$1"
if cluster_exists; then
  # The name alone is not up.sh's: deploy/kind-test.sh makes a cluster by the same name. Its node must be the one recorded.
  node=$(recorded_node) || exit 1
  [ -n "$node" ] || die "kind lists cluster $NAME, but podman has no node $NODE"
  say "kind cluster $NAME exists: reused, and its token rewritten"
  kind export kubeconfig --name "$NAME" --kubeconfig "$KC" >/dev/null 2>&1 || die "kind export kubeconfig --name $NAME failed"
else
  say "creating kind cluster $NAME from $CONFIG"
  kind create cluster --config "$CONFIG" --kubeconfig "$KC" --wait 180s
  record_node
fi
check_kind_target
check_served

T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
kc config view --raw --minify -o 'jsonpath={.clusters[0].cluster.certificate-authority-data}' |
  python3 -c 'import base64,sys; sys.stdout.write(base64.b64decode(sys.stdin.read()).decode())' >"$T/ca.pem"
grep -q 'BEGIN CERTIFICATE' "$T/ca.pem" || die "no CA in $KC"
curl -fsS -m 10 --cacert "$T/ca.pem" "https://$ADDRESS:$PORT/version" >/dev/null || die "kind's CA does not verify https://$ADDRESS:$PORT"
say "https://$ADDRESS:$PORT verifies against kind's CA"

kc apply --server-side --field-manager="$FIELD_MANAGER" -f "$HERE/reader.yaml" >/dev/null
say "reader applied on $NAME: cmapi-system/cmapi-reader and ClusterRole cmapi-reader"
# The file every cluster gets, as it is: the ClusterRole cmapi-issuer is bound in no namespace here, only by the RoleBinding cmapi
# renders into each namespace it manages, and the policy cmapi-issuer-declared-only holds the issuer to the ServiceAccounts Git declares.
# One document at a time: a refused policy or binding stops it before the ClusterRole (apply-in-order.sh).
"$HERE/apply-in-order.sh" "$ISSUER_RBAC" "$FIELD_MANAGER" kubectl --kubeconfig="$KC" >/dev/null
say "token issuer applied on $NAME: cmapi-system/cmapi-issuer, ClusterRole cmapi-issuer and policy cmapi-issuer-declared-only"
"$HERE/kyverno.sh" "$1"

# Finish both TokenRequests and both renders before either write, so a refused TokenRequest or check leaves the hub as it was. The
# two writes commit one by one: the issuer's refused after the reader's leaves the reader's new import, and a rerun reads both versions
# anew. Keep credentials out of xtrace, argv and exported variables. Each version is read before its TokenRequest: a renewal by the
# worker in between changes it, and the write then fails and leaves the worker's.
set +ax
unset import_document issuer_document
# A Secret of either name that is not an import stops it here, before any token exists (write-import.sh).
version=$(import_version "$SECRET" "$HUB_NS" "$CLUSTER_ID" cluster) || exit 1
issuer_version=$(import_version "$ISSUER_SECRET" "$HUB_NS" "$CLUSTER_ID" token-issuer) || exit 1
import_document=$(kc create token cmapi-reader -n cmapi-system --duration="$duration" 2>/dev/null |
  python3 "$HERE/import-secret.py" "$CLUSTER_ID" "https://$ADDRESS:$PORT" "$T/ca.pem" host.crc.testing --resource-version "$version") ||
  die "reader TokenRequest or import validation failed"
# A token alone: cmapi sends it only over the connection of the reader's import.
issuer_document=$(kc create token cmapi-issuer -n cmapi-system --duration="$duration" 2>/dev/null |
  python3 "$HERE/import-secret.py" --issuer "$CLUSTER_ID" --resource-version "$issuer_version") ||
  die "issuer TokenRequest or import validation failed"
builtin printf '%s\n' "$import_document" |
  write_import "$FIELD_MANAGER" "$version" kind-cmapi-test "$HUB_NS" "$SECRET" >/dev/null 2>&1 ||
  die "kind import apply failed"
say "Secret $HUB_NS/$SECRET is current on CRC; cmapi picks it up at its next relist (up to 5 min)"
builtin printf '%s\n' "$issuer_document" |
  write_import "$FIELD_MANAGER" "$issuer_version" kind-cmapi-test "$HUB_NS" "$ISSUER_SECRET" >/dev/null 2>&1 ||
  die "kind issuer import apply failed"
say "Secret $HUB_NS/$ISSUER_SECRET is current on CRC; cmapi reads it when it issues a token"
