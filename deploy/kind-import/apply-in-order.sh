#!/usr/bin/env bash
# deploy/kind-import/apply-in-order.sh [--record <scope>] <manifest> <field manager> <client...>: applies <manifest> one document at
# a time, in the file's order, server-side with <field manager>, and stops at the first one refused. kubectl apply of a whole file
# goes on after a refused object and reports the errors at the end ("errs = append(errs, err)", ApplyOptions.Run, kubectl
# release-1.35), so a refused admission policy would leave the grant listed after it in place all the same. The token issuer's
# baseline (examples/baseline/cmapi-issuer-rbac.yaml) lists its policy and the policy's binding before the ClusterRole they narrow.
# With --record, an object that is not there yet is created instead and its uid recorded under <scope> (receipts.sh), which is
# what a teardown deletes it by; one that is there is applied and gets no receipt. (One deleted by someone else between that read and
# the apply is created by the apply without a receipt, so no teardown deletes it: it is left for a hand to retire.) <client> is oc or kubectl with its options.
# A document is the lines between two "---" lines; one of comments and blank lines alone is skipped. Used by deploy/baseline-crc.sh,
# docs/13 steps 6 and 7, and up.sh. Exits non-zero on the first failure.
set -euo pipefail
scope=
if [ "${1:-}" = --record ]; then scope=${2:-}; shift 2 || true; fi
{ [ $# -ge 3 ] && [ -f "$1" ] && [[ $scope != -* ]]; } ||
  { echo "usage: $0 [--record <scope>] <manifest> <field manager> <client...>" >&2; exit 2; }
manifest=$1
manager=$2
shift 2
client=("$@")
# shellcheck source=SCRIPTDIR/receipts.sh
source "$(cd "$(dirname "$0")" && pwd)/receipts.sh"
document=
applied=0

apply_document() {
  local created kind namespace name uid found=
  grep -qvE '^[[:space:]]*(#.*)?$' <<<"$document" || { document=; return 0; }
  applied=$((applied + 1))
  # A read that fails is no proof of absence: it stops here, rather than fall through to a create.
  if [ -n "$scope" ]; then
    found=$(printf '%s' "$document" | "${client[@]}" get -f - --ignore-not-found -o name) ||
      { echo "ERROR: $manifest: cannot read whether document $applied's object is there; none after it was applied" >&2; exit 1; }
  fi
  if [ -n "$scope" ] && [ -z "$found" ]; then
    # Absent: POST, which fails when the name is taken meanwhile, and the uid of the answer is the receipt.
    created=$(printf '%s' "$document" | "${client[@]}" create --field-manager="$manager" -f - \
      -o 'jsonpath={.kind}|{.metadata.namespace}|{.metadata.name}|{.metadata.uid}') ||
      { echo "ERROR: $manifest: document $applied was refused; none after it was applied" >&2; exit 1; }
    IFS='|' read -r kind namespace name uid <<<"$created"
    record_created "$scope" "$kind" "$namespace" "$name" "$uid" || exit 1
  else
    printf '%s' "$document" | "${client[@]}" apply --server-side --field-manager="$manager" -f - ||
      { echo "ERROR: $manifest: document $applied was refused; none after it was applied" >&2; exit 1; }
  fi
  document=
}

while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in
    ---|"--- "*) apply_document ;;
    *) document+=$line$'\n' ;;
  esac
done <"$manifest"
apply_document
