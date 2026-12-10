#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok and bad here never fail, so A && ok || bad is if-then-else
# deploy/tests/apply-in-order-test.sh <kubeconfig> [<kind-import dir>]: deploy/kind-import/apply-in-order.sh --record against a real
# API server, on a kind cluster only (#1099). The token issuer's baseline, examples/baseline/cmapi-issuer-rbac.yaml, after a
# Namespace cmapi-system, with the field manager cmapi-wave1, as docs/13 step 7 runs it:
#   1. run twice on a cluster without them: both exit 0, and every object keeps its uid and generation (the policy's is 1), holds
#      one entry of cmapi-wave1, Apply, and none of operation Update. Before #1099 the second run stopped on the policy: "Apply failed
#      with 1 conflict: conflict with "cmapi-wave1" using admissionregistration.k8s.io/v1: .spec.matchConstraints" (CRC run 50b).
#      In the first run another manager writes the Namespace between the handover's read and its patch, as OpenShift's controllers
#      write every new Namespace and ServiceAccount: the API server answers that patch 409, and it is read and sent again.
#   2. CRC as run 50a left it: each object created by a POST with cmapi-wave1 (the script before #1099), the ServiceAccount and the
#      Namespace applied by it afterwards too. A server-side dry run of the file conflicts there, as run 50b did; the script then
#      exits 0, with every uid kept, no Update entry of cmapi-wave1 left, and no new receipt. The handover takes no field's value
#      away: an annotation written under cmapi-wave1's name by a request that is not an apply (kubectl annotate) is still there.
#   3. a later edit of the file then applies: a rule changed and a label dropped from the ClusterRole, both as the file says.
#   4. and the script still never forces: a field another manager has taken stops it, and that manager's value stays.
# Each case starts from none of these objects and ends with them deleted through their receipts (receipts.sh), by uid, so it
# also proves each receipt names the object that is there. Refuses a cluster that holds any of them. Exits 1 if any case fails.
set -uo pipefail
KC=${1:?kubeconfig of a kind cluster}
HERE=$(cd "$(dirname "$0")" && pwd)
D=$(cd "${2:-$HERE/../kind-import}" && pwd)
FILE=$(cd "$HERE/../.." && pwd)/examples/baseline/cmapi-issuer-rbac.yaml
M=cmapi-wave1
k() { kubectl --kubeconfig="$KC" "$@"; }
case "$(k config current-context)" in kind-*) ;; *) echo "ERROR: $KC does not point at a kind cluster; this test only runs on a throwaway one" >&2; exit 2;; esac
T=$(mktemp -d); fails=0
bad() { echo "  FAIL $*"; fails=$((fails+1)); }; ok() { echo "  ok   $*"; }
# receipts.sh's teardown, on this cluster, with receipts of this run alone.
export CMAPI_RECEIPTS=$T/receipts
# shellcheck disable=SC2329  # oc_ is receipts.sh's client, called from the functions sourced below
oc_() { k "$@"; }
# shellcheck source=SCRIPTDIR/../kind-import/receipts.sh
source "$D/receipts.sh"
# In the order of creation; deleted in reverse. <kind>/<namespace or empty>/<name>, as receipts.sh takes them.
OBJECTS=(Namespace//cmapi-system ServiceAccount/cmapi-system/cmapi-issuer ValidatingAdmissionPolicy//cmapi-issuer-declared-only
  ValidatingAdmissionPolicyBinding//cmapi-issuer-declared-only ClusterRole//cmapi-issuer Role/cmapi-system/cmapi-issuer-renew
  RoleBinding/cmapi-system/cmapi-issuer-renew)
printf 'apiVersion: v1\nkind: Namespace\nmetadata: {name: cmapi-system, labels: {app.kubernetes.io/part-of: cmapi}}\n' >"$T/ns.yaml"

# each <format>: one line per object, in OBJECTS' order, of its kubectl jsonpath <format>; "-" for an object that is not there.
each() {
  local o kind ns name line
  for o in "${OBJECTS[@]}"; do
    IFS=/ read -r kind ns name <<<"$o"
    line=$(k get "$(tr '[:upper:]' '[:lower:]' <<<"$kind")" "$name" ${ns:+-n "$ns"} --ignore-not-found --show-managed-fields -o "jsonpath=$1")
    printf '%s %s\n' "$kind/$name" "${line:--}"
  done
}
uids() { each '{.metadata.uid} {.metadata.generation}'; }
# Every object's managers of cmapi-wave1, "operation" each: "Apply" alone is the state #1099 makes.
ours() { each "{range .metadata.managedFields[?(@.manager==\"$M\")]}{.operation} {end}"; }
present() { each '{.metadata.name}' | grep -cv ' -$'; }
receipts_of() { local o kind ns name; for o in "${OBJECTS[@]}"; do IFS=/ read -r kind ns name <<<"$o"; printf '%s %s\n' "$kind/$name" "$(cat "$(receipt t "$kind" "$ns" "$name")" 2>/dev/null)"; done; }
client=(kubectl --kubeconfig="$KC")
run_aio() { "$D/apply-in-order.sh" --record t "$T/ns.yaml" "$M" "${client[@]}" >"$T/out" 2>&1 &&
  "$D/apply-in-order.sh" --record t "${1:-$FILE}" "$M" "${client[@]}" >>"$T/out" 2>&1; }
# racer: kubectl, logging each verb, except that before the first JSON patch another manager labels the object, so the API server
# answers that patch 409 Conflict. On CRC the cluster-policy-controller, the pod-security label sync and the image-registry
# pull-secret controller write every new Namespace and ServiceAccount in the second of its create (their entries, read 2026-12-10).
{ printf '#!/usr/bin/env bash\nk=(kubectl --kubeconfig=%q); log=%q; raced=%q\n' "$KC" "$T/racer.log" "$T/raced"
  cat <<'R'
printf '%s\n' "$1" >>"$log"
if [ "$1" = patch ] && [ ! -e "$raced" ]; then
  : >"$raced"; document=$(cat)
  printf '%s' "$document" | "${k[@]}" label -f - --field-manager=racer example.test/raced=1 >/dev/null
  printf '%s' "$document" | exec "${k[@]}" "$@"
fi
exec "${k[@]}" "$@"
R
} >"$T/racer"
chmod +x "$T/racer"
teardown() {
  local i targets=()
  for ((i = ${#OBJECTS[@]} - 1; i >= 0; i--)); do targets+=("${OBJECTS[i]}"); done
  delete_all_recorded t "${targets[@]}" >/dev/null || bad "$1: the teardown by receipts refused or failed"
  [ "$(present)" = 0 ] && ok "$1: every object deleted through its receipt" || bad "$1: left after the teardown: $(each '{.metadata.name}' | grep -v ' -$' | tr '\n' ' ')"
}
trap 'teardown "on exit" >/dev/null 2>&1; rm -rf "$T"' EXIT

[ "$(present)" = 0 ] || { echo "ERROR: the cluster already holds some of: ${OBJECTS[*]}; this test creates and deletes its own" >&2; exit 2; }

echo "1. twice on a cluster without them (docs/13 step 7, and every run after the first)"
client=("$T/racer")
if run_aio; then ok "the first run exits 0"; else bad "the first run: $(tail -3 "$T/out" | tr '\n' ' ')"; fi
client=(kubectl --kubeconfig="$KC")
[ "$(grep -cx patch "$T/racer.log")" = 8 ] && grep -q "document 1 changed since it was read (409 Conflict); reading it again" "$T/out" \
  && ok "the handover's patch the API server refused 409 was read and sent again, and the run says so: 8 patches for 7 objects" \
  || bad "the 409: $(grep -cx patch "$T/racer.log") patches for 7 objects; $(grep -m1 -E 'Conflict|ERROR' "$T/out")"
[ "$(k get namespace cmapi-system -o 'jsonpath={.metadata.labels.example\.test/raced}')" = 1 ] && ok "and the other manager's write stays" \
  || bad "the Namespace's labels: $(k get namespace cmapi-system -o 'jsonpath={.metadata.labels}')"
first=$(uids); first_receipts=$(receipts_of)
if run_aio; then ok "the second run exits 0"; else bad "the second run: $(grep -m1 -E 'conflict|ERROR' "$T/out")"; fi
[ "$(uids)" = "$first" ] && ok "every object keeps its uid and generation" || bad "uids or generations changed: $(diff <(echo "$first") <(uids) | tr '\n' ' ')"
grep -qx 'ValidatingAdmissionPolicy/cmapi-issuer-declared-only [0-9a-f-]* 1' <<<"$first" && ok "the policy is at generation 1" || bad "the policy: $(grep ValidatingAdmissionPolicy/ <<<"$first")"
[ "$(ours | awk '{print $2, $3}' | sort -u)" = "Apply " ] && ok "each object: one entry of $M, Apply" || bad "$M's entries: $(ours | tr '\n' ' ')"
[ "$(receipts_of)" = "$first_receipts" ] && ! grep -q ' $' <<<"$first_receipts" && [ "$(receipts_of | awk '{print $2}')" = "$(uids | awk '{print $2}')" ] \
  && ok "each object has the receipt of its uid, from the run that created it" || bad "receipts: $(receipts_of | tr '\n' ' ')"
teardown "case 1"

echo "2. as CRC run 50a left it: created by the script before #1099, two of them applied by it afterwards"
: >"$T/created"
for file in "$T/ns.yaml" "$FILE"; do
  k create --field-manager="$M" -f "$file" -o 'jsonpath={.kind}|{.metadata.namespace}|{.metadata.name}|{.metadata.uid}{"\n"}' >>"$T/created" || bad "the fixture's create of $file"
done
while IFS='|' read -r kind ns name uid; do record_created t "$kind" "$ns" "$name" "$uid" || bad "the fixture's receipt of $kind $name"; done <"$T/created"
k apply --server-side --field-manager="$M" -f "$T/ns.yaml" >/dev/null && sed -n '/^kind: ServiceAccount/,/^---/p' "$FILE" |
  sed '/^---/d' | { printf 'apiVersion: v1\n'; cat; } | k apply --server-side --field-manager="$M" -f - >/dev/null || bad "the fixture's later applies"
k annotate serviceaccount cmapi-issuer -n cmapi-system --field-manager="$M" example.test/note=kept >/dev/null || bad "the fixture's annotation"
before=$(uids); before_receipts=$(receipts_of)
[ "$(ours | grep -c 'Update')" = 7 ] && grep -qE '^ServiceAccount/cmapi-issuer (Apply Update|Update Apply) $' <<<"$(ours)" \
  && ok "the fixture: an Update entry of $M on all 7, and the ServiceAccount's Apply entry beside it" || bad "the fixture: $(ours | tr '\n' ' ')"
if k apply --server-side --field-manager="$M" --dry-run=server -f "$FILE" >"$T/dry" 2>&1; then bad "the fixture does not conflict as run 50b did"
else grep -q 'conflict with "cmapi-wave1" using admissionregistration.k8s.io/v1: .spec.matchConstraints' "$T/dry" && ok "and a server-side apply of the file conflicts there as run 50b did" || bad "the fixture's dry run: $(head -2 "$T/dry" | tr '\n' ' ')"; fi
if run_aio; then ok "the script exits 0 on it"; else bad "the script on CRC's state: $(grep -m1 -E 'conflict|ERROR' "$T/out")"; fi
[ "$(uids)" = "$before" ] && ok "every object keeps its uid and generation" || bad "uids or generations changed: $(diff <(echo "$before") <(uids) | tr '\n' ' ')"
[ "$(ours | awk '{print $2, $3}' | sort -u)" = "Apply " ] && ok "no Update entry of $M is left; one Apply entry each" || bad "$M's entries: $(ours | tr '\n' ' ')"
[ "$(receipts_of)" = "$before_receipts" ] && ok "the receipts are the creates', none added" || bad "receipts changed: $(receipts_of | tr '\n' ' ')"
[ "$(k get serviceaccount cmapi-issuer -n cmapi-system -o 'jsonpath={.metadata.annotations.example\.test/note}')" = kept ] \
  && ok "no field's value was taken away: the annotation written under $M's name is still there" || bad "the ServiceAccount's annotations: $(k get serviceaccount cmapi-issuer -n cmapi-system -o 'jsonpath={.metadata.annotations}')"
[ "$(grep -c "$M's Update entry handed to its Apply entry" "$T/out")" = 7 ] && ok "the run says what it handed over, once per object" || bad "the run's log: $(grep -c handed "$T/out") handovers"

echo "3. a later edit of the file applies over CRC's handed-over objects"
sed -e '/^kind: ClusterRole$/,/^---$/s/^    verbs: \[create\]$/    verbs: [create, get]/' \
  -e '/^kind: ClusterRole$/,/^---$/s/^metadata: {name: cmapi-issuer, labels: {app.kubernetes.io\/part-of: cmapi}}$/metadata: {name: cmapi-issuer}/' \
  "$FILE" >"$T/edited.yaml"
[ "$(diff "$FILE" "$T/edited.yaml" | grep -c '^>')" = 2 ] || bad "the edit is not the 2 lines meant: $(diff "$FILE" "$T/edited.yaml" | tr '\n' ' ')"
if run_aio "$T/edited.yaml"; then ok "the edited file applies, exit 0"; else bad "the edited file: $(grep -m1 -E 'conflict|ERROR' "$T/out")"; fi
[ "$(k get clusterrole cmapi-issuer -o 'jsonpath={.rules[0].verbs}')" = '["create","get"]' ] && ok "the ClusterRole's rule is the file's" || bad "rules: $(k get clusterrole cmapi-issuer -o 'jsonpath={.rules}')"
[ -z "$(k get clusterrole cmapi-issuer -o 'jsonpath={.metadata.labels}')" ] && ok "the label the file dropped is gone: the created object's fields were handed over" || bad "labels: $(k get clusterrole cmapi-issuer -o 'jsonpath={.metadata.labels}')"
[ "$(uids)" = "$before" ] || bad "an edit of the ClusterRole changed a uid: $(diff <(echo "$before") <(uids) | tr '\n' ' ')"

echo "4. and it never forces: a field another manager took"
sed -n '/^kind: ClusterRole$/,/^---/p' "$FILE" | sed '/^---/d' | sed 's/verbs: \[create\]/verbs: [create, list]/' |
  { printf 'apiVersion: rbac.authorization.k8s.io/v1\n'; cat; } | k apply --server-side --field-manager=someone-else --force-conflicts -f - >/dev/null || bad "the other manager's apply"
if run_aio; then bad "the script went on over another manager's field"
else grep -q 'conflict with "someone-else"' "$T/out" && ok "it stops on the conflict with that manager, exit non-zero" || bad "it stopped, but not on that conflict: $(grep -m1 -E 'conflict|ERROR' "$T/out")"; fi
[ "$(k get clusterrole cmapi-issuer -o 'jsonpath={.rules[0].verbs}')" = '["create","list"]' ] && ok "and that manager's value stays" || bad "rules: $(k get clusterrole cmapi-issuer -o 'jsonpath={.rules}')"
teardown "cases 2 to 4"

echo "$fails failed"
[ "$fails" = 0 ]
