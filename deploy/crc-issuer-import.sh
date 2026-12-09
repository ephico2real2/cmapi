#!/usr/bin/env bash
# deploy/crc-issuer-import.sh [cluster id, default CRC] [imports namespace, default cmapi-imports]: writes the token issuer's import for
# CRC (#895), the second Secret of docs/02 "The token issuer": cmapi-imports/cmapi-issuer-crc, labelled cmapi.net/secret-type:
# token-issuer, holding a bounded TokenRequest token of cmapi-system/cmapi-issuer and nothing else. Without it every
# POST .../serviceaccounts/{sa}/tokens answers 422 token-issuer-not-imported. The issuer's calls use the connection of the reader's
# import (deploy/crc-reader-import.sh), so this carries none. Run after the issuer's baseline (examples/baseline/cmapi-issuer-rbac.yaml);
# run it again to rotate by hand. The worker renews it after that, as it renews the reader's (docs/20).
# The token goes from oc to oc through pipes alone: never an argument, a file or a line of output. Exits non-zero on the first failure.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
{ [ $# -le 2 ] && [[ ${1:-} != -* ]] && [[ ${2:-} != -* ]]; } || { echo "usage: $0 [cluster id] [imports namespace]" >&2; exit 2; }
cluster_id=${1:-CRC}
namespace=${2:-cmapi-imports}
OC=${CMAPI_OC:-oc}
# shellcheck disable=SC2086  # CMAPI_OC may carry --kubeconfig
oc_() { $OC "$@"; }

# shellcheck source=SCRIPTDIR/kind-import/write-import.sh
source "$HERE/kind-import/write-import.sh"
duration=$(python3 "$HERE/kind-import/import-secret.py" --request-duration)

# Finish the TokenRequest and the renderer's checks (the token's subject and lifetime) before the API write. Keep the rendered
# Secret in shell memory, including under bash -x or set -a.
set +ax
unset import_document
request_token() {
  oc_ create token cmapi-issuer -n cmapi-system --duration="$duration" 2>/dev/null || {
    echo "ERROR: issuer TokenRequest failed: is examples/baseline/cmapi-issuer-rbac.yaml applied?" >&2
    return 1
  }
}
name=$(printf 'cmapi-issuer-%s' "$cluster_id" | tr 'A-Z_' 'a-z-')
# Read before the TokenRequest: a renewal by the worker in between changes the version, and this write then fails and leaves it.
# A Secret of that name that is not an import stops it here, before any token exists. A first write records its uid (receipts.sh).
version=$(import_version "$name" "$namespace" "$cluster_id" token-issuer)
import_document=$(request_token | python3 "$HERE/kind-import/import-secret.py" --issuer "$cluster_id" --namespace "$namespace" --resource-version "$version")

if ! builtin printf '%s\n' "$import_document" |
  write_import crc-issuer-import.sh "$version" crc "$namespace" "$name" >/dev/null 2>&1; then
  echo "ERROR: CRC issuer import apply failed" >&2
  exit 1
fi
echo "token-issuer import Secret for $cluster_id in $namespace is current"
