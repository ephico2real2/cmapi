#!/usr/bin/env bash
# Shared by the import writers (deploy/crc-reader-import.sh, deploy/crc-issuer-import.sh, deploy/kind-import/up.sh), down.sh and
# deploy/crc-rollback.sh. The caller supplies oc_ for the hub. Each reads an object and its ownership in one GET, and writes or deletes
# it only as that read: an object another writer made, or one replaced since the read, is left as it is.

# owned_snapshot <ownership> <fields> <oc get arguments...>: prints <uid>|<resourceVersion> of the object when <fields>, a jsonpath
# read in the same GET, prints exactly <ownership>; nothing when the object is absent. Fails, saying why, when it is there but not
# as this baseline writes it, or cannot be read. The GET's stderr goes nowhere: at -v=8 and above, client-go logs the response body
# (k8s.io/client-go rest/request.go, logBody), and a Secret's body holds its token.
owned_snapshot() {
  local ownership=$1 fields=$2 snapshot uid version
  shift 2
  snapshot=$(oc_ get "$@" --ignore-not-found -o "jsonpath={.metadata.uid}|{.metadata.resourceVersion}|$fields" 2>/dev/null) ||
    { echo "ERROR: cannot read $*" >&2; return 1; }
  [ -n "$snapshot" ] || return 0
  uid=${snapshot%%|*}
  snapshot=${snapshot#*|}
  version=${snapshot%%|*}
  # The rest compared whole: an annotation's value may hold "|", so no field is split out of it.
  if [ "${snapshot#*|}" != "$ownership" ] || ! [[ $uid =~ ^[0-9A-Za-z-]+$ && $version =~ ^[0-9A-Za-z.-]+$ ]]; then
    echo "ERROR: $* is there, but not as this baseline writes it: left as it is" >&2
    return 1
  fi
  printf '%s|%s' "$uid" "$version"
}

# import_snapshot <name> <namespace> <cluster id> <secret type>: owned_snapshot of an import Secret as import-secret.py writes it,
# labelled with the cluster id, the type and app.kubernetes.io/part-of cmapi, and annotated cmapi.net/managed-by cluster-baseline,
# the mark by which the worker renews only what a baseline wrote (jobs/token_renew.py).
import_snapshot() {
  owned_snapshot "$3|$4|cmapi|cluster-baseline" \
    '{.metadata.labels.cmapi\.net/cluster-id}|{.metadata.labels.cmapi\.net/secret-type}|{.metadata.labels.app\.kubernetes\.io/part-of}|{.metadata.annotations.cmapi\.net/managed-by}' \
    secret "$1" -n "$2"
}

# write_import <field manager> <version>: writes the import document on stdin. <version> is the resourceVersion of import_snapshot,
# read before the TokenRequest; the document carries it too, so a write over an import renewed or replaced since fails (409).
write_import() {
  local manager=$1 version=$2
  if [[ -n $version ]]; then
    # The document carries the pre-issuance resourceVersion. Force transfers field ownership.
    oc_ apply --server-side --field-manager="$manager" --force-conflicts -f -
  else
    # POST only succeeds if the name is still unused.
    oc_ create --field-manager="$manager" -f -
  fi
}

# delete_snapshot <API path> <uid|resourceVersion> <oc wait target...>: deletes the object at <API path> only while it is the one
# owned_snapshot read. DeleteOptions preconditions "must be fulfilled before a deletion is carried out. If not possible, a 409
# Conflict status will be returned" (Kubernetes API reference, DeleteOptions); oc delete by name carries none ("the delete command
# does NOT do resource version checks", kubectl delete). The answer is the deleted object, a Secret's token included, so none of it
# is printed. Then it waits until the object is gone, as oc delete does.
delete_snapshot() {
  local path=$1 pair=$2
  shift 2
  printf '{"apiVersion":"meta.k8s.io/v1","kind":"DeleteOptions","preconditions":{"uid":"%s","resourceVersion":"%s"}}\n' \
    "${pair%%|*}" "${pair#*|}" | oc_ delete --raw "$path" -f - >/dev/null 2>&1 ||
    { echo "ERROR: $path changed since it was read, or its delete failed: left as it is" >&2; return 1; }
  oc_ wait --for=delete "$@" --timeout=300s >/dev/null 2>&1 || { echo "ERROR: $path is still there after 300 s" >&2; return 1; }
}
