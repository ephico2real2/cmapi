#!/usr/bin/env bash
# The baseline CRC needs before a request can be delivered: the reader and the token issuer, then their two import Secrets, which give
# cmapi a bounded reader token and a bounded issuer token (#895; docs/02 "The token issuer").
#
#   deploy/baseline-crc.sh [cluster id, default CRC] [imports namespace, default cmapi-imports]
set -euo pipefail
cd "$(dirname "$0")/.."
CLUSTER_ID="${1:-CRC}"
IMPORTS="${2:-cmapi-imports}"
# Each document created here is recorded for crc-rollback.sh (deploy/kind-import/receipts.sh), the reader's as the issuer's.
deploy/kind-import/apply-in-order.sh --record crc examples/baseline/cmapi-reader-rbac.yaml kubectl oc
# One document at a time, so a refused policy or binding stops it before the ClusterRole they narrow, each created object recorded
# for crc-rollback.sh (deploy/kind-import/receipts.sh). kubectl is oc's own field manager for a server-side apply.
deploy/kind-import/apply-in-order.sh --record crc examples/baseline/cmapi-issuer-rbac.yaml kubectl oc
CMAPI_OC=oc deploy/crc-reader-import.sh "$CLUSTER_ID" "$IMPORTS"
# After the reader's: the issuer's import carries no connection, and cmapi issues over the reader import's.
CMAPI_OC=oc deploy/crc-issuer-import.sh "$CLUSTER_ID" "$IMPORTS"
# Plain apply keeps objects omitted from a later baseline, so the binding of an earlier baseline may still be there. It goes only
# by its receipt (#1044). Made before receipts, it has none: this then fails, after the work above, with the command to delete it
# by hand once checked.
oc_() { oc "$@"; }
# shellcheck source=SCRIPTDIR/kind-import/receipts.sh
source deploy/kind-import/receipts.sh
delete_all_recorded crc ClusterRoleBinding//cmapi-reader-monitoring
echo "baseline done: reader, token issuer, and both import Secrets for ${CLUSTER_ID} in ${IMPORTS}"
