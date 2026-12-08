#!/usr/bin/env bash
# deploy/kind-import/apply-in-order.sh <manifest> <command...>: applies <manifest> one document at a time, in the file's order, each
# piped to "<command> -f -", and stops at the first one refused. kubectl apply of a whole file goes on after a refused object and
# reports the errors at the end ("errs = append(errs, err)", ApplyOptions.Run, kubectl release-1.35), so a refused admission policy
# would leave the grant listed after it in place all the same. The token issuer's baseline (examples/baseline/cmapi-issuer-rbac.yaml)
# lists its policy and the policy's binding before the ClusterRole they narrow, so the ClusterRole is applied only after both were.
# A document is the lines between two "---" lines; one of comments and blank lines alone is skipped. Used by deploy/baseline-crc.sh,
# docs/13 step 7 and up.sh. Exits non-zero on the first failure.
set -euo pipefail
{ [ $# -ge 2 ] && [ -f "$1" ]; } || { echo "usage: $0 <manifest> <command...>" >&2; exit 2; }
manifest=$1
shift
command=("$@")
document=
applied=0

apply_document() {
  if grep -qvE '^[[:space:]]*(#.*)?$' <<<"$document"; then
    printf '%s' "$document" | "${command[@]}" -f - ||
      { echo "ERROR: $manifest: document $((applied + 1)) was refused; none after it was applied" >&2; exit 1; }
    applied=$((applied + 1))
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
