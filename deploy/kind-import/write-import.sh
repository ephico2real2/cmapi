#!/usr/bin/env bash
# Shared by the import writers (deploy/crc-reader-import.sh, deploy/crc-issuer-import.sh, deploy/kind-import/up.sh). The caller
# supplies oc_ for the hub. An import is written over only when it carries the import contract, and created with a receipt
# (receipts.sh), which is what down.sh and crc-rollback.sh delete it by.
# shellcheck source=SCRIPTDIR/receipts.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/receipts.sh"

# import_version <name> <namespace> <cluster id> <secret type>: the resourceVersion of the import Secret, read before the
# TokenRequest; nothing when there is none. It fails, before any token exists, when a Secret of that name does not carry what
# import-secret.py writes: the cluster id, the type, app.kubernetes.io/part-of cmapi and cmapi.net/managed-by cluster-baseline,
# the mark by which the worker renews an import too (jobs/token_renew.py). One GET, its stderr nowhere: at -v=8 and above
# client-go logs the response body (k8s.io/client-go rest/request.go, logBody), and a Secret's body holds its token.
import_version() {
  local found
  found=$(oc_ get secret "$1" -n "$2" --ignore-not-found -o 'jsonpath={.metadata.resourceVersion}|{.metadata.labels.cmapi\.net/cluster-id}|{.metadata.labels.cmapi\.net/secret-type}|{.metadata.labels.app\.kubernetes\.io/part-of}|{.metadata.annotations.cmapi\.net/managed-by}' 2>/dev/null) ||
    { echo "ERROR: cannot read Secret $2/$1" >&2; return 1; }
  [ -n "$found" ] || return 0
  # Compared whole: an annotation's value may hold "|", so no field is split out of it.
  if [ "${found#*|}" != "$3|$4|cmapi|cluster-baseline" ]; then
    echo "ERROR: Secret $2/$1 is there, but not as import-secret.py writes it: left as it is" >&2
    return 1
  fi
  printf '%s' "${found%%|*}"
}

# write_import <field manager> <version> <receipt scope> <namespace> <name>: writes the import document on stdin. With the
# version of import_version, the document carries it too, so a write over an import renewed or replaced since fails (409). With
# none, it creates the Secret, which fails when the name is taken, and records the uid of what it created.
write_import() {
  local manager=$1 version=$2 uid
  if [[ -n $version ]]; then
    # The document carries the pre-issuance resourceVersion. Force transfers field ownership.
    oc_ apply --server-side --field-manager="$manager" --force-conflicts -f -
  else
    uid=$(oc_ create --field-manager="$manager" -f - -o 'jsonpath={.metadata.uid}' 2>/dev/null) || return 1
    record_created "$3" Secret "$4" "$5" "$uid"
  fi
}
