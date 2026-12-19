#!/usr/bin/env bash
# deploy/kind-import/apply-in-order.sh [--record <scope>] <manifest> <field manager> <client...>: applies <manifest> one document at
# a time, in the file's order, server-side with <field manager>, and stops at the first one refused. kubectl apply of a whole file
# goes on after a refused object and reports the errors at the end ("errs = append(errs, err)", ApplyOptions.Run, kubectl
# release-1.35), so a refused admission policy would leave the grant listed after it in place all the same. The token issuer's
# baseline (examples/baseline/cmapi-issuer-rbac.yaml) lists its policy and the policy's binding before the ClusterRole they narrow.
# With --record, an object that is not there yet is created first and its uid recorded under <scope> (receipts.sh), which is
# what a teardown deletes it by; one that is there gets no receipt. (One deleted by someone else after that read stops the run at
# the handover's read, or, deleted after that one, is created by the apply without a receipt, so no teardown deletes it: it is left
# for a hand to retire.) The create is a POST, which fails when the name is taken meanwhile, so a receipt is only ever of an object
# this script made; there is no create-only server-side apply (the uid of an apply body is a precondition that the object exists,
# apiserver handlers/patch.go, release-1.35).
# A POST records <field manager> with operation Update, and the API server tells managers apart by operation too, so the apply
# after it conflicted with this script's own create on a field the file sets without the server's defaults (#1099: the atomic
# spec.matchConstraints of the issuer's policy). So with --record every document then has <field manager>'s Update entry made
# its Apply entry (handover.py: the entry renamed, after client-go's csaupgrade without its union of fields), and is applied
# server-side: one manager, Apply, on every object, whether this run, an older one, or the script before #1099 made it. kubectl
# apply --server-side runs csaupgrade itself only on the Update entries that own the last-applied-configuration annotation, which
# a POST without --save-config does not write, and only after its own apply, which is the request that conflicts (apply.go,
# migrateToSSAIfNecessary, release-1.35).
# <client> is oc or kubectl with its options.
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
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=SCRIPTDIR/receipts.sh
source "$here/receipts.sh"
[ -z "$scope" ] || known_scope "$scope" || exit 2
document=
applied=0

# hand_over: the document's object, read with its managedFields, then handover.py's patch, until handover.py finds no Update entry
# of <field manager>: so the read after a patch is the proof that the API server took it (it keeps the live managedFields, silently,
# when it cannot decode the ones sent: decodeLiveOrNew, apimachinery release-1.35). The patch carries the version read, so a write
# in between fails it with 409 Conflict, and it is read and built again, five times at most, as kubectl retries its own
# (maxPatchRetry, kubectl apply.go, release-1.35). Such writes come right after a create: a policy's status controller, and on
# OpenShift the controllers that write every new Namespace and ServiceAccount (on CRC their entries are stamped in the second of
# the create). Any other refusal stops it. get -f - answers a List (a stream is never taken for one item), hence items[0]; a key
# it lacks prints nothing, which handover.py refuses.
hand_over() {
  local patch out patches=0
  while patch=$(printf '%s' "$document" | "${client[@]}" get -f - --show-managed-fields -o 'jsonpath={.items[0].metadata}' |
    python3 "$here/handover.py" "$manager"); do
    [ -n "$patch" ] || return 0
    [ "$patches" -lt 5 ] || { echo "ERROR: $manifest: document $applied still has $manager's Update entry after $patches patches" >&2; return 1; }
    patches=$((patches + 1))
    if out=$(printf '%s' "$document" | "${client[@]}" patch -f - --type=json -p "$patch" -o name 2>&1); then
      echo "$out: $manager's Update entry handed to its Apply entry"
    elif [[ $out == *"(Conflict)"* ]]; then
      echo "$manifest: document $applied changed since it was read (409 Conflict); reading it again" >&2
    else
      printf '%s\n' "$out" >&2
      return 1
    fi
  done
  return 1
}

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
  fi
  if [ -n "$scope" ]; then
    hand_over || { echo "ERROR: $manifest: document $applied: $manager's Update entry was not handed to its Apply entry; none after it was applied" >&2; exit 1; }
  fi
  printf '%s' "$document" | "${client[@]}" apply --server-side --field-manager="$manager" -f - ||
    { echo "ERROR: $manifest: document $applied was refused; none after it was applied" >&2; exit 1; }
  document=
}

while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in
    ---|"--- "*) apply_document ;;
    *) document+=$line$'\n' ;;
  esac
done <"$manifest"
apply_document
