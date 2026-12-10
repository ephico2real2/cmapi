#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok and bad here never fail, so A && ok || bad is if-then-else
# deploy/tests/kind-import-test.sh [<deploy dir>]: deploy/kind-import/{up,down,kyverno}.sh on stubs of kind, kubectl, helm, oc, ifconfig,
# curl and openssl's s_client, for each thing they claim they stop on, and for what they must never do: a token on an argument list or
# in the output, a delete that does not name one object, a write after a moved address, a Kyverno or bundle call that is not kind's
# (#430), a bundle applied after a failed install or a refused dry run, one import written without the other (#895), and, from #895's
# review: an import or a kind cluster written or deleted that up.sh did not make, the issuer's grant applied after a refused policy, and
# a token in any reversible form (base64, reversed) or in a child's environment, under bash -x and -a too. No cluster.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); SRC=$(cd "${1:-$HERE/..}" && pwd); W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
fails=0; bad() { echo "  FAIL $*"; fails=$((fails+1)); }; ok() { echo "  ok   $*"; }
want() { local label=$1 rc=$2 got=$3; if [ "$got" = "$rc" ]; then ok "$label"; else bad "$label: rc $got, not $rc ($(tail -3 "$W/out" | tr '\n' ' '))"; fi; }
mkdir -p "$W/bin" "$W/repo/deploy"; cp -R "$SRC/kind-import" "$W/repo/deploy/"; D=$W/repo/deploy/kind-import
mkdir -p "$W/repo/cmapi/src/cmapi/core" "$W/repo/examples/baseline"
cp "$SRC/../cmapi/src/cmapi/core/cluster_tokens.py" "$W/repo/cmapi/src/cmapi/core/"
# The token issuer's baseline (#895): up.sh applies the one file every cluster gets, examples/baseline/cmapi-issuer-rbac.yaml.
cp "$SRC/../examples/baseline/cmapi-issuer-rbac.yaml" "$W/repo/examples/baseline/"

[ -d "$SRC/kyverno" ] && cp -R "$SRC/kyverno" "$W/repo/deploy/"
# A checkout of cmapi-cluster-configs with the rnd bundle committed: three files and the index, which is not a Kubernetes object.
B=$W/ccfg/policies/env/rnd; mkdir -p "$B"
for f in metadata quota limits; do printf 'apiVersion: policies.kyverno.io/v1\nkind: ValidatingPolicy\nmetadata: {name: cmapi-%s-rnd-x}\n' "$f" >"$B/cmapi-$f-rnd.yaml"; done
echo '{}' >"$B/index.json"
git -C "$W/ccfg" init -q && git -C "$W/ccfg" add -A && git -C "$W/ccfg" -c user.name=t -c user.email=t@example.invalid commit -qm bundle
CCFG=$W/ccfg; CCFG_COMMIT=$(git -C "$CCFG" rev-parse HEAD)
REAL_OPENSSL=$(command -v openssl); REAL_PYTHON3=$(command -v python3)
# The hub's objects are rendered with the caller's own output template by a real kubectl, offline, as crc-scripts-test.sh does: so a
# check passes on what the API returns, whatever template a script reads it with.
REAL_KUBECTL=$(command -v kubectl) || { echo "kubectl is needed: the oc stub renders the hub's Secrets with its output templates"; exit 1; }
# A JWT shaped as kubectl create token prints it; every part of it is the secret.
IAT=$(date +%s); EXP=$((IAT + 604800))
b64url() { python3 -c 'import base64,sys; print(base64.urlsafe_b64encode(sys.stdin.read().encode()).decode().rstrip("="))'; }
TOKEN="$(printf '{"alg":"RS256"}' | b64url).$(printf '{"sub":"system:serviceaccount:cmapi-system:cmapi-reader","iat":%s,"exp":%s}' "$IAT" "$EXP" | b64url).stub-signature-never-to-be-seen"
# The token issuer's (#895), with a signature of its own, so a leak of either is told apart.
ISSUER_TOKEN="$(printf '{"alg":"RS256"}' | b64url).$(printf '{"sub":"system:serviceaccount:cmapi-system:cmapi-issuer","iat":%s,"exp":%s}' "$IAT" "$EXP" | b64url).issuer-signature-never-to-be-seen"
cert() { "$REAL_OPENSSL" req -x509 -newkey rsa:2048 -nodes -keyout /dev/null -out "$W/$1.pem" -subj "/CN=kube-apiserver" -days 2 -addext "subjectAltName=$2" 2>/dev/null; }
cert ca "DNS:kubernetes"
cert served "DNS:cmapi-test-control-plane,DNS:host.crc.testing,DNS:localhost,IP:10.96.0.1,IP:192.168.86.110,IP:127.0.0.1"
cert other-ip "DNS:host.crc.testing,IP:192.168.86.111,IP:127.0.0.1"
cert no-crc "DNS:localhost,IP:192.168.86.110,IP:127.0.0.1"
# What must never be seen, in every form this suite knows a script could print or pass it in: each token as it is, reversed, in
# base64 and in base64url (an import's data holds it in base64), each signature alone and reversed, and the old import's token that a
# verbose GET would log. The list fails closed: the self-test below must see each form in the output and in a child's environment.
b64() { printf '%s' "$1" | base64 | tr -d '\n'; }
OLD_TOKEN=old-import-token-never-to-be-seen
for t in "$TOKEN" "$ISSUER_TOKEN" "$OLD_TOKEN" stub-signature-never-to-be-seen issuer-signature-never-to-be-seen; do
  printf '%s\n' "$t" "$(printf '%s' "$t" | rev)" "$(b64 "$t")" "$(b64 "$t" | tr '+/' '-_' | tr -d '=')"
done >"$W/leaks"
NODE_ID=$(printf 'a%.0s' $(seq 64)); NODE_CREATED="2026-12-08 10:00:00.000000001 +0000 UTC"
export ARGV_LOG=$W/argv.log TOKEN ISSUER_TOKEN OLD_TOKEN STUB_CA=$W/ca.pem STUB_SERVED=$W/served.pem REAL_OPENSSL REAL_PYTHON3 REAL_KUBECTL \
  KIND_IMPORT_KUBECONFIG=$W/kc LEAKS=$W/leaks NODE_ID NODE_CREATED LEAKED_MARK=$W/leaked
stub() { cat >"$W/bin/$1"; chmod +x "$W/bin/$1"; }
# Sourced first by every stub: a token in any of those forms in the environment the stub was given, outside the four variables by
# which this harness hands the stubs their fixtures, fails the call and leaves $LEAKED_MARK, which fails the suite at its end even
# when a script swallows the stub's failure. A list it cannot read fails the same way (#895's third review: fail closed).
cat >"$W/env-check" <<'E'
[ -s "$LEAKS" ] || { : >"$LEAKED_MARK"; echo "no leak list for ${0##*/} to check" >&2; exit 9; }
env | grep -vE '^(TOKEN|ISSUER_TOKEN|OLD_TOKEN|STUB_ISSUER_TOKEN_TEXT)=' | grep -qF -f "$LEAKS"
case $? in 1) ;; *) : >"$LEAKED_MARK"; echo "a credential in the environment of ${0##*/}" >&2; exit 9;; esac
E
export ENV_CHECK=$W/env-check
# The receipts up.sh records (deploy/kind-import/receipts.sh), in a folder of the test's own: seed_receipts makes a new one holding
# those given, as up.sh would have recorded them (node: the node's ID; a Secret's name: the uid it was created with).
n_receipts=0
seed_receipts() {
  n_receipts=$((n_receipts + 1)); export CMAPI_RECEIPTS=$W/receipts$n_receipts; mkdir -p "$CMAPI_RECEIPTS/kind-cmapi-test"
  local r; for r in "$@"; do
    case $r in
      node) printf '%s\n' "$NODE_ID|$NODE_CREATED" >"$CMAPI_RECEIPTS/kind-cmapi-test/PodmanContainer.-.cmapi-test-control-plane";;
      *) printf 'uid-%s\n' "$r" >"$CMAPI_RECEIPTS/kind-cmapi-test/Secret.cmapi-imports.$r";;
    esac
  done
}
seed_receipts node
stub kind <<'S'
#!/usr/bin/env bash
# shellcheck source=/dev/null
. "$ENV_CHECK"
printf 'kind %s\n' "$*" >>"$ARGV_LOG"
case "$*" in
  "get clusters") [ -n "${STUB_KIND_CLUSTERS:-}" ] && printf '%s\n' "$STUB_KIND_CLUSTERS"; [ -n "${STUB_KIND_CLUSTERS:-}" ] || echo "No kind clusters found." >&2; exit 0;;
  "create cluster "*) : >"$ARGV_LOG.kind-created"; exit 0;;
  "export kubeconfig "*|"delete cluster "*) exit 0;;
esac
echo "stub kind: unhandled $*" >&2; exit 3
S
stub kubectl <<'S'
#!/usr/bin/env bash
# shellcheck source=/dev/null
. "$ENV_CHECK"
printf 'kubectl %s\n' "$*" >>"$ARGV_LOG"
s="$*"; s=${s#--kubeconfig=* }
# The issuer's baseline as the API server takes it: each object is created unless STUB_REFUSE_KIND names its kind, which admission
# refuses. A whole file goes on past a refused object, as kubectl apply does ("errs = append(errs, err)", ApplyOptions.Run); one
# document on stdin is that object alone. Each created object is logged "kubectl-created <kind>".
created() { local kind rc=0; while read -r kind; do
    if [ "$kind" = "${STUB_REFUSE_KIND:-}" ]; then echo "admission webhook denied the request: $kind" >&2; rc=1; else echo "kubectl-created $kind" >>"$ARGV_LOG"; fi
  done < <(awk '$1 == "kind:" && !/^[[:space:]]/ {print $2}' "$1"); return $rc; }
case "$s" in
  "apply --server-side --field-manager=cmapi-baseline -f -") doc=$(cat); created <(printf '%s\n' "$doc"); exit;;
  "config current-context") echo "${STUB_CONTEXT:-kind-cmapi-test}"; exit 0;;
  "config view --raw --minify -o jsonpath={.clusters[0].cluster.certificate-authority-data}") base64 <"$STUB_CA" | tr -d '\n'; exit 0;;
  "apply --server-side --field-manager=cmapi-baseline -f "*/reader.yaml) exit 0;;
  "apply --server-side --field-manager=cmapi-baseline -f "*/examples/baseline/cmapi-issuer-rbac.yaml) created "${*: -1}"; exit;;
  "config view --minify -o jsonpath={.clusters[0].cluster.server}") echo "${STUB_KIND_API:-https://192.168.86.110:16443}"; exit 0;;
  "wait --for=condition=Established --timeout=60s crd/validatingpolicies.policies.kyverno.io") exit 0;;
  "apply --server-side --field-manager=cmapi-policies --dry-run=server -f "*) [ -n "${STUB_DRYRUN_FAIL:-}" ] && { echo "admission webhook denied the request" >&2; exit 1; }; exit 0;;
  "apply --server-side --field-manager=cmapi-policies -f "*) exit 0;;
  "wait --for=jsonpath={.status.conditionStatus.ready}=true --timeout=120s -f "*) [ -n "${STUB_NOT_READY:-}" ] && { echo "timed out waiting for the condition" >&2; exit 1; }; exit 0;;
  "get -f "*" -o name") for i in $(seq 31); do echo "validatingpolicy.policies.kyverno.io/p$i"; done; exit 0;;
  "create token cmapi-reader -n cmapi-system --duration=168h"|"create token cmapi-reader -n cmapi-system --duration=1h") [ -n "${STUB_TOKEN_FAIL:-}" ] && { echo "error: serviceaccounts not found" >&2; exit 1; }; printf '%s\n' "$TOKEN"; exit 0;;
  # STUB_ISSUER_TOKEN_TEXT: what the cluster hands back in its place, the reader's token for one.
  "create token cmapi-issuer -n cmapi-system --duration=168h"|"create token cmapi-issuer -n cmapi-system --duration=1h") [ -n "${STUB_ISSUER_TOKEN_FAIL:-}" ] && { echo 'error: serviceaccounts "cmapi-issuer" not found' >&2; exit 1; }; printf '%s\n' "${STUB_ISSUER_TOKEN_TEXT-$ISSUER_TOKEN}"; exit 0;;
esac
echo "stub kubectl: unhandled $s" >&2; exit 3
S
stub helm <<'S'
#!/usr/bin/env bash
# shellcheck source=/dev/null
. "$ENV_CHECK"
printf 'helm %s\n' "$*" >>"$ARGV_LOG"
# helm's HELM_KUBE* variables override --kubeconfig and --kube-context: record any that reached it.
env | grep -E '^HELM_KUBE' | sed 's/^/helm-env /' >>"$ARGV_LOG"
[ -n "${STUB_HELM_FAIL:-}" ] && { echo "Error: UPGRADE FAILED: context deadline exceeded" >&2; exit 1; }
case "$*" in "--kubeconfig "*" --kube-context kind-cmapi-test upgrade --install kyverno kyverno "*) exit 0;; esac
echo "stub helm: unhandled $*" >&2; exit 3
S
stub oc <<'S'
#!/usr/bin/env bash
# shellcheck source=/dev/null
. "$ENV_CHECK"
printf 'oc %s\n' "$*" >>"$ARGV_LOG"
# STUB_VERBOSE: an oc at -v=9, whose client logs each response body on stderr (client-go rest/request.go, logBody): an import's
# body holds the token it carries.
case "$*" in "get secret "*) [ -z "${STUB_VERBOSE:-}" ] || echo "I1208 request.go] Response Body: {\"data\":{\"token\":\"$OLD_TOKEN\"}}" >&2;; esac
# The two import Secrets on the hub, as the API returns them. The reader's is there unless STUB_SECRET is empty; the issuer's only
# with STUB_ISSUER_VERSION, its resourceVersion (a cluster imported before #895 has none). STUB_*_ID, _TYPE and _MANAGER: its labels
# and its annotation, another writer's when they are not import-secret.py's. STUB_REPLACED=<name>: deleted and made again by another
# writer right after the script first read it, so it has a new uid and version. STUB_RESTORED=<name>: made again by someone else
# before the script ran (restored from a backup, labels and all), so its uid is not the one up.sh recorded.
object() { # <name>: the Secret as stored, in $ARGV_LOG.obj; fails when there is none
  local id type manager version
  case "$1" in
    cmapi-cluster-kind-cmapi-test) [ -n "${STUB_SECRET-x}" ] || return 1
      id=${STUB_SECRET_ID-KIND_CMAPI_TEST}; type=${STUB_SECRET_TYPE-cluster}; manager=${STUB_SECRET_MANAGER-cluster-baseline}; version=7;;
    cmapi-issuer-kind-cmapi-test) [ -n "${STUB_ISSUER_VERSION:-}" ] || return 1
      id=${STUB_ISSUER_SECRET_ID-KIND_CMAPI_TEST}; type=${STUB_ISSUER_TYPE-token-issuer}; manager=${STUB_ISSUER_MANAGER-cluster-baseline}; version=$STUB_ISSUER_VERSION;;
    *) return 1;;
  esac
  [ ! -e "$ARGV_LOG.gone-$1" ] || return 1
  uid=uid-$1
  [ "${STUB_RESTORED:-}" != "$1" ] || uid=$uid-restored
  if [ "${STUB_REPLACED:-}" = "$1" ] && [ -e "$ARGV_LOG.read-$1" ]; then uid=$uid-again; version=$((version + 100)); fi
  printf '{"apiVersion":"v1","kind":"Secret","type":"Opaque","metadata":{"name":"%s","namespace":"cmapi-imports","uid":"%s","resourceVersion":"%s","labels":{"cmapi.net/cluster-id":"%s","cmapi.net/secret-type":"%s","app.kubernetes.io/part-of":"cmapi"},"annotations":{"cmapi.net/managed-by":"%s"}},"data":{"token":"%s"}}\n' \
    "$1" "$uid" "$version" "$id" "$type" "$manager" "$(printf '%s' "$OLD_TOKEN" | base64)" >"$ARGV_LOG.obj"
}
case "$*" in
  "whoami --show-server") echo "${STUB_SERVER:-https://api.crc.testing:6443}"; exit 0;;
  "get secret "*" -n cmapi-imports "*)
    name=$3; out=; prev=; for a in "$@"; do [ "$prev" != -o ] || out=$a; prev=$a; done
    if ! object "$name"; then case "$*" in *--ignore-not-found*) exit 0;; esac; echo "Error from server (NotFound): secrets \"$name\" not found" >&2; exit 1; fi
    : >"$ARGV_LOG.read-$name"
    KUBECONFIG=/dev/null "$REAL_KUBECTL" label --local -f "$ARGV_LOG.obj" cmapi-stub=1 -o "$out"; exit;;
  # Each written document kept by its import, the reader's in .applied and the issuer's in .issuer, with how it was written. A
  # document's resourceVersion is checked as the API checks it: another one is a 409. STUB_ISSUER_CONFLICT: the issuer's write
  # loses to a renewal by the worker.
  "apply --server-side --field-manager=cmapi-baseline --force-conflicts -f -"|"create --field-manager=cmapi-baseline -f - -o jsonpath={.metadata.uid}")
    doc=$(cat); case "$doc" in *'"cmapi.net/secret-type": "token-issuer"'*) f=$ARGV_LOG.issuer;; *) f=$ARGV_LOG.applied;; esac
    name=$(printf '%s' "$doc" | "$REAL_PYTHON3" -c 'import json,sys; print(json.load(sys.stdin)["metadata"]["name"])')
    sent=$(printf '%s' "$doc" | "$REAL_PYTHON3" -c 'import json,sys; print(json.load(sys.stdin)["metadata"].get("resourceVersion", ""))')
    if [ "$f" = "$ARGV_LOG.issuer" ] && [ -n "${STUB_ISSUER_CONFLICT:-}" ]; then echo "Error from server (Conflict): the object has been modified" >&2; exit 1; fi
    if object "$name"; then
      [ "$1" = apply ] && [ "$sent" = "$("$REAL_PYTHON3" -c 'import json,sys; print(json.load(open(sys.argv[1]))["metadata"]["resourceVersion"])' "$ARGV_LOG.obj")" ] ||
        { echo "Error from server (Conflict): the object has been modified" >&2; exit 1; }
    else
      [ "$1" = create ] || { echo "Error from server (NotFound)" >&2; exit 1; }
    fi
    printf '%s\n' "$doc" >"$f"; printf 'oc-wrote %s %s\n' "${f##*.}" "$1" >>"$ARGV_LOG"
    # A create answers with the new object, of which the caller prints the uid.
    [ "$1" != create ] || printf 'uid-%s' "$name"; exit 0;;
  # A delete by name, as down.sh made it before #895's review: no precondition, so whatever holds the name goes.
  "delete secret "*" -n cmapi-imports")
    object "$3" || { echo "Error from server (NotFound)" >&2; exit 1; }
    : >"$ARGV_LOG.gone-$3"; printf 'oc-deleted %s %s\n' "$3" "$("$REAL_PYTHON3" -c 'import json,sys; print(json.load(open(sys.argv[1]))["metadata"]["uid"])' "$ARGV_LOG.obj")" >>"$ARGV_LOG"; exit 0;;
  # A delete with DeleteOptions preconditions: 409 unless the uid and the version are the stored ones.
  "delete --raw /api/v1/namespaces/cmapi-imports/secrets/"*" -f -")
    name=${3##*/}; body=$(cat)
    object "$name" || { echo "Error from server (NotFound)" >&2; exit 1; }
    "$REAL_PYTHON3" -c 'import json,sys
want = json.loads(sys.argv[1])["preconditions"]; got = json.load(open(sys.argv[2]))["metadata"]
sys.exit(want != {"uid": got["uid"], "resourceVersion": got["resourceVersion"]})' "$body" "$ARGV_LOG.obj" ||
      { echo "Error from server (Conflict): Operation cannot be fulfilled: Precondition failed" >&2; exit 1; }
    : >"$ARGV_LOG.gone-$name"; printf 'oc-deleted %s %s\n' "$name" "uid-$name" >>"$ARGV_LOG"; exit 0;;
  "wait --for=delete secret/"*" -n cmapi-imports --timeout=300s") object "${3#secret/}" && exit 1; exit 0;;
esac
echo "stub oc: unhandled $*" >&2; exit 3
S
# kind's node, as podman reads it. STUB_NODE_ID: the ID of the container now named cmapi-test-control-plane, another than the one up.sh
# recorded (NODE_ID) when someone made the cluster again by hand or deploy/kind-test.sh made its own; STUB_NO_NODE: no such container.
stub podman <<'S'
#!/usr/bin/env bash
# shellcheck source=/dev/null
. "$ENV_CHECK"
printf 'podman %s\n' "$*" >>"$ARGV_LOG"
# The cluster's node is there when kind lists cmapi-test (STUB_KIND_CLUSTERS) or kind create made it in this run.
live=${STUB_NODE_ID:-$NODE_ID}
case $'\n'"${STUB_KIND_CLUSTERS:-}"$'\n' in *$'\n'cmapi-test$'\n'*) ;; *) [ -e "$ARGV_LOG.kind-created" ] || live=none;; esac
[ -z "${STUB_NO_NODE:-}" ] || live=none
case "$*" in
  # kind's own view of the cluster: each container labelled io.x-k8s.kind.cluster=cmapi-test. STUB_EXTRA_NODE: one more.
  "ps -a --no-trunc --filter label=io.x-k8s.kind.cluster=cmapi-test --format {{.ID}}")
    [ "$live" = none ] || echo "$live"; [ -z "${STUB_EXTRA_NODE:-}" ] || echo "$STUB_EXTRA_NODE"; exit 0;;
  # STUB_NODE_CREATED: the creation time of the container now there, another generation than the recorded NODE_CREATED.
  "inspect --type container --format {{.Id}}|{{.Created}} "*) [ "${*: -1}" = "$live" ] || exit 125; echo "$live|${STUB_NODE_CREATED:-$NODE_CREATED}"; exit 0;;
esac
echo "stub podman: unhandled $*" >&2; exit 3
S
stub ifconfig <<'S'
#!/usr/bin/env bash
# shellcheck source=/dev/null
. "$ENV_CHECK"
printf 'lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n\tinet 127.0.0.1 netmask 0xff000000\nen8: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n\tinet %s netmask 0xffffff00 broadcast 192.168.86.255\n' "${STUB_ADDR:-192.168.86.110}"
S
stub openssl <<'S'
#!/usr/bin/env bash
# shellcheck source=/dev/null
. "$ENV_CHECK"
if [ "${1:-}" = s_client ]; then printf 'openssl %s\n' "$*" >>"$ARGV_LOG"; [ -n "${STUB_NO_SERVER:-}" ] && exit 1; cat "$STUB_SERVED"; exit 0; fi
# STUB_LIBRESSL: macOS's own /usr/bin/openssl, LibreSSL 3.3.6, whose x509 has no -ext (measured: "unknown option -ext", rc 1).
if [ -n "${STUB_LIBRESSL:-}" ]; then for a in "$@"; do [ "$a" = -ext ] && { echo "unknown option -ext" >&2; exit 1; }; done; fi
exec "$REAL_OPENSSL" "$@"
S
# python3 too: a token on import-secret.py's argument list is as visible in ps as one on oc's.
stub python3 <<'S'
#!/usr/bin/env bash
# shellcheck source=/dev/null
. "$ENV_CHECK"
for arg in "$@"; do
  if [[ $arg == *"$TOKEN"* || $arg == *"$ISSUER_TOKEN"* ]]; then echo "fixture credential in python argv" >&2; exit 1; fi
done
printf 'python3 %s\n' "$*" >>"$ARGV_LOG"
exec "$REAL_PYTHON3" "$@"
S
stub curl <<'S'
#!/usr/bin/env bash
# shellcheck source=/dev/null
. "$ENV_CHECK"
printf 'curl %s\n' "$*" >>"$ARGV_LOG"
exit "${STUB_CURL_RC:-0}"
S
export PATH="$W/bin:$PATH"
run() { : >"$ARGV_LOG"; rm -f "$ARGV_LOG.applied" "$ARGV_LOG.issuer" "$ARGV_LOG.kind-created" "$ARGV_LOG".gone-* "$ARGV_LOG".read-*; "$@" >"$W/out" 2>&1; echo $?; }
# Fails closed: a list or a log it cannot read is a failure, never a clean scan.
no_secret() {
  local rc=0
  { [ -s "$LEAKS" ] && [ -e "$ARGV_LOG" ] && [ -e "$W/out" ]; } || { bad "$1: the leak check has nothing to read"; return; }
  grep -qF -f "$LEAKS" "$ARGV_LOG" "$W/out" || rc=$?
  case $rc in
    0) bad "$1: a token, in some form, is on an argument list or in the output";;
    1) ok "$1: no token, in any form, on an argument list or in the output";;
    *) bad "$1: the leak check could not read its evidence (grep exit $rc)";;
  esac
}
wrote_nothing() { if grep -qE '^(oc apply|oc create|oc delete|kind create|kind delete|kubectl .*(apply|create token)|helm |podman (rm|volume rm) )' "$ARGV_LOG"; then bad "$1: it wrote first: $(grep -E '^(oc apply|oc create|oc delete|kind create|kind delete|kubectl .*(apply|create token)|helm |podman (rm|volume rm) )' "$ARGV_LOG" | head -2 | tr '\n' ' ')"; else ok "$1: and wrote nothing"; fi; }
no_bundle() { if grep -qE -- '--field-manager=cmapi-policies( -f |$)' "$ARGV_LOG"; then bad "$1: the bundle was applied"; else ok "$1: and no policy applied"; fi; }
no_import() { [ -s "$ARGV_LOG.applied" ] || [ -s "$ARGV_LOG.issuer" ] && bad "$1: an import Secret was written" || ok "$1: and no import Secret written"; }
says() { grep -qF -- "$2" "$W/out" && ok "$1: says \"$2\"" || bad "$1: the message does not say \"$2\": $(tr '\n' ' ' <"$W/out")"; }

echo "up.sh"
want "a new cluster" 0 "$(run "$D/up.sh" "$CCFG")"; no_secret "a new cluster"
grep -qxF "kind create cluster --config $D/kind-cmapi-test.yaml --kubeconfig $W/kc --wait 180s" "$ARGV_LOG" && ok "created from kind-cmapi-test.yaml" || bad "the create: $(grep '^kind create' "$ARGV_LOG")"
python3 - "$ARGV_LOG.applied" "$STUB_CA" "$EXP" <<'PY' && ok "the import Secret is docs/02's contract" || bad "the import Secret"
import base64, datetime, json, os, sys
d = json.load(open(sys.argv[1])); m = d["metadata"]; v = {k: base64.b64decode(x).decode() for k, x in d["data"].items()}
exp = datetime.datetime.fromtimestamp(int(sys.argv[3]), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
assert m["resourceVersion"] == "7"
assert (m["name"], m["namespace"]) == ("cmapi-cluster-kind-cmapi-test", "cmapi-imports"), m
assert m["labels"]["cmapi.net/secret-type"] == "cluster" and m["labels"]["cmapi.net/cluster-id"] == "KIND_CMAPI_TEST", m
assert m["annotations"] == {"cmapi.net/managed-by": "cluster-baseline", "cmapi.net/token-expires-at": exp}, m
assert v == {"apiUrl": "https://192.168.86.110:16443", "token": os.environ["TOKEN"], "caData": open(sys.argv[2]).read(), "insecure": "false",
             "tlsServerName": "host.crc.testing"}
PY
grep -qE '^curl .*--cacert .* https://192\.168\.86\.110:16443/version$' "$ARGV_LOG" && ok "kind's CA verifies the API before the import" || bad "no verified /version"
# The token issuer (#895): its baseline on kind, and its import on the hub beside the reader's, as docs/02 "The token issuer" says.
# One document at a time, in the file's order (apply-in-order.sh): the policy and its binding before the ClusterRole they narrow.
[ "$(grep -c -xF "kubectl --kubeconfig=$W/kc apply --server-side --field-manager=cmapi-baseline -f -" "$ARGV_LOG")" = 6 ] \
  && [ "$(sed -n 's/^kubectl-created //p' "$ARGV_LOG" | tr '\n' ' ')" = "ServiceAccount ValidatingAdmissionPolicy ValidatingAdmissionPolicyBinding ClusterRole Role RoleBinding " ] \
  && ok "the issuer's baseline, examples/baseline/cmapi-issuer-rbac.yaml, applied on kind one document at a time, the policy first" \
  || bad "the issuer's baseline: $(grep -E 'cmapi-issuer|kubectl-created' "$ARGV_LOG" | head -8 | tr '\n' ' ')"
python3 - "$ARGV_LOG.issuer" "$EXP" <<'PY' && ok "the issuer's import Secret is docs/02's contract" || bad "the issuer's import Secret"
import base64, datetime, json, os, sys
d = json.load(open(sys.argv[1])); m = d["metadata"]; v = {k: base64.b64decode(x).decode() for k, x in d["data"].items()}
exp = datetime.datetime.fromtimestamp(int(sys.argv[2]), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
assert (d["kind"], d["type"]) == ("Secret", "Opaque"), d
assert "resourceVersion" not in m, m                              # none there yet: created, never written over another's
assert (m["name"], m["namespace"]) == ("cmapi-issuer-kind-cmapi-test", "cmapi-imports"), m
assert m["labels"] == {"cmapi.net/secret-type": "token-issuer", "cmapi.net/cluster-id": "KIND_CMAPI_TEST",
                       "app.kubernetes.io/part-of": "cmapi"}, m
assert m["annotations"] == {"cmapi.net/managed-by": "cluster-baseline", "cmapi.net/token-expires-at": exp}, m
assert v == {"token": os.environ["ISSUER_TOKEN"]}, sorted(v)      # a token alone: the issuer uses the reader import's connection
PY
grep -qxF "oc-wrote issuer create" "$ARGV_LOG" && grep -qxF "oc-wrote applied apply" "$ARGV_LOG" \
  && ok "the new issuer import is created, the reader's applied at its version" || bad "how the imports were written: $(grep '^oc-wrote' "$ARGV_LOG" | tr '\n' ' ')"
# What up.sh made, recorded as it made it (receipts.sh): the node's ID and the created import's uid; the reader's, written over, none.
r=$CMAPI_RECEIPTS/kind-cmapi-test
[ "$(cat "$r/PodmanContainer.-.cmapi-test-control-plane")" = "$NODE_ID|$NODE_CREATED" ] && [ "$(cat "$r/Secret.cmapi-imports.cmapi-issuer-kind-cmapi-test")" = uid-cmapi-issuer-kind-cmapi-test ] \
  && [ ! -e "$r/Secret.cmapi-imports.cmapi-cluster-kind-cmapi-test" ] && ok "and the new node and the created import are recorded, by ID and uid" || bad "the receipts: $(ls "$r")"
seed_receipts node
want "an existing cluster is reused and its token rewritten" 0 "$(STUB_KIND_CLUSTERS=$'other\ncmapi-test' run "$D/up.sh" "$CCFG")"; no_secret "a rerun"
if grep -q '^kind create' "$ARGV_LOG"; then bad "it created again"; else ok "and not created again"; fi
[ -s "$ARGV_LOG.applied" ] && ok "and the Secret written again (the rotation)" || bad "no Secret on a rerun"
want "an issuer import already there is rewritten at its version" 0 "$(STUB_ISSUER_VERSION=9 STUB_KIND_CLUSTERS=cmapi-test run "$D/up.sh" "$CCFG")"; no_secret "the issuer's rotation"
python3 -c 'import json,sys; sys.exit(json.load(open(sys.argv[1]))["metadata"].get("resourceVersion") != "9")' "$ARGV_LOG.issuer" && grep -qxF "oc-wrote issuer apply" "$ARGV_LOG" \
  && ok "and applied with resourceVersion 9, so a renewal by the worker in between wins" || bad "the issuer's rewrite: $(grep '^oc-wrote' "$ARGV_LOG" | tr '\n' ' ')"
SHORT_TOKEN="$(printf '{"alg":"RS256"}' | b64url).$(printf '{"sub":"system:serviceaccount:cmapi-system:cmapi-reader","iat":%s,"exp":%s}' "$IAT" "$((IAT + 3600))" | b64url).stub"
SHORT_ISSUER_TOKEN="$(printf '{"alg":"RS256"}' | b64url).$(printf '{"sub":"system:serviceaccount:cmapi-system:cmapi-issuer","iat":%s,"exp":%s}' "$IAT" "$((IAT + 3600))" | b64url).stub"
python3 "$HERE/token-renewal-test.py" "$STUB_CA" && ok "worker and script renewal deadlines agree" || bad "worker and script renewal deadlines differ"
want "kind short-duration fallback" 0 "$(CMAPI_TOKEN_DURATION=1h TOKEN=$SHORT_TOKEN ISSUER_TOKEN=$SHORT_ISSUER_TOKEN run "$D/up.sh" "$CCFG")"
grep -q -- '--duration=1h' "$ARGV_LOG" && ok "kind requested one hour" || bad "wrong kind duration"
grep -qE -- '^kubectl .* create token cmapi-issuer -n cmapi-system --duration=1h$' "$ARGV_LOG" && ok "and the issuer's token for the same hour" || bad "the issuer's duration: $(grep 'create token' "$ARGV_LOG" | tr '\n' ' ')"
want "a moved DHCP lease stops" 1 "$(STUB_ADDR=192.168.86.57 run "$D/up.sh" "$CCFG")"; says "a moved lease" "no longer holds 192.168.86.110"; wrote_nothing "a moved lease"
want "a served certificate for another address stops" 1 "$(STUB_KIND_CLUSTERS=cmapi-test STUB_SERVED=$W/other-ip.pem run "$D/up.sh" "$CCFG")"; says "another address" "does not name 192.168.86.110"; wrote_nothing "another address"
want "a served certificate without host.crc.testing stops" 1 "$(STUB_KIND_CLUSTERS=cmapi-test STUB_SERVED=$W/no-crc.pem run "$D/up.sh" "$CCFG")"; wrote_nothing "no host.crc.testing"
want "no API server answering stops" 1 "$(STUB_KIND_CLUSTERS=cmapi-test STUB_NO_SERVER=1 run "$D/up.sh" "$CCFG")"; wrote_nothing "no API server"
want "an oc that is not CRC's stops" 1 "$(STUB_SERVER=https://api.other.example:6443 run "$D/up.sh" "$CCFG")"; wrote_nothing "not CRC"
want "a CA that does not verify the API stops" 1 "$(STUB_KIND_CLUSTERS=cmapi-test STUB_CURL_RC=60 run "$D/up.sh" "$CCFG")"; wrote_nothing "an unverified API"
want "a failed TokenRequest stops" 1 "$(STUB_TOKEN_FAIL=1 run "$D/up.sh" "$CCFG")"
[ -s "$ARGV_LOG.applied" ] && bad "and a Secret was applied without a token" || ok "and no Secret is applied"
# Both imports are made in memory before either is written: an issuer that cannot be imported leaves the hub as it was.
want "a failed issuer TokenRequest stops" 1 "$(STUB_ISSUER_TOKEN_FAIL=1 run "$D/up.sh" "$CCFG")"; says "no issuer token" "issuer TokenRequest or import validation failed"; no_import "no issuer token"; no_secret "no issuer token"
want "the reader's token where the issuer's should be stops" 1 "$(STUB_ISSUER_TOKEN_TEXT=$TOKEN run "$D/up.sh" "$CCFG")"; no_import "the reader's token as the issuer's"; no_secret "the reader's token as the issuer's"
want "an argument is refused" 2 "$(run "$D/up.sh" --force)"
want "macOS's LibreSSL openssl (no -ext) still reads the served names" 0 "$(STUB_LIBRESSL=1 STUB_KIND_CLUSTERS=cmapi-test run "$D/up.sh" "$CCFG")"
want "and still stops on a certificate for another address" 1 "$(STUB_LIBRESSL=1 STUB_KIND_CLUSTERS=cmapi-test STUB_SERVED=$W/other-ip.pem run "$D/up.sh" "$CCFG")"; says "LibreSSL, another address" "does not name 192.168.86.110"
# Whole names: on 192.168.86.11 a certificate for 192.168.86.110 must not pass. The node and the kubeconfig are 192.168.86.11's, so it is
# the served certificate's check that stops it (before #895's review the kubeconfig's check did, and this case proved nothing of it).
cp -R "$D" "$W/repo/deploy/k11"; sed -i.bak 's/192\.168\.86\.110/192.168.86.11/g' "$W/repo/deploy/k11/kind-cmapi-test.yaml" "$W/repo/deploy/k11/pf-cmapi-kind.conf"
want "a certificate for a longer address does not pass" 1 "$(STUB_NODE_BINDINGS='{"6443/tcp":[{"HostIp":"192.168.86.11","HostPort":"16443"}]}' STUB_KIND_API=https://192.168.86.11:16443 STUB_ADDR=192.168.86.11 STUB_KIND_CLUSTERS=cmapi-test run "$W/repo/deploy/k11/up.sh" "$CCFG")"
says "a longer address" "does not name 192.168.86.11 ("; wrote_nothing "a longer address"
cp -R "$D" "$W/repo/deploy/kpf"; sed -i.bak 's/192\.168\.86\.110/192.168.86.111/' "$W/repo/deploy/kpf/pf-cmapi-kind.conf"
want "a pf anchor for another address stops" 1 "$(run "$W/repo/deploy/kpf/up.sh" "$CCFG")"; says "the pf anchor" "does not drop"; wrote_nothing "the pf anchor"
cp -R "$D" "$W/repo/deploy/ksan"; sed -i.bak 's/certSANs: \[localhost, 127.0.0.1, 192.168.86.110, host.crc.testing\]/certSANs: [localhost, 127.0.0.1, host.crc.testing]/' "$W/repo/deploy/ksan/kind-cmapi-test.yaml"
want "certSANs without the address stop" 1 "$(run "$W/repo/deploy/ksan/up.sh" "$CCFG")"; wrote_nothing "certSANs"

echo "up.sh, #895's review"
other_node=$(printf 'b%.0s' $(seq 64))
# Finding 1: an oc at -v=9 logs each response body, and an existing import's holds its token: no read of one reaches the output.
want "an existing issuer import read by a verbose oc" 0 "$(STUB_VERBOSE=1 STUB_ISSUER_VERSION=9 STUB_KIND_CLUSTERS=cmapi-test run "$D/up.sh" "$CCFG")"; no_secret "a verbose oc"
# Finding 2: a refused policy or binding stops the issuer's baseline before the ClusterRole they narrow; kubectl apply of the whole
# file would go on past the refusal and create it all the same.
for refused in ValidatingAdmissionPolicy ValidatingAdmissionPolicyBinding; do
  want "a refused $refused stops" 1 "$(STUB_REFUSE_KIND=$refused run "$D/up.sh" "$CCFG")"
  if grep -qxF 'kubectl-created ClusterRole' "$ARGV_LOG"; then bad "a refused $refused: the ClusterRole was created all the same"; else ok "a refused $refused: and no ClusterRole"; fi
  no_import "a refused $refused"
done
# Finding 4: a Secret at an import's name that import-secret.py did not write is another writer's: no token is made for it, and it is
# never written over.
for case in STUB_ISSUER_MANAGER=someone-else STUB_ISSUER_TYPE=cluster STUB_ISSUER_SECRET_ID=OTHER; do
  want "an issuer Secret that is not up.sh's ($case) stops" 1 "$(export "${case?}"; STUB_ISSUER_VERSION=9 STUB_KIND_CLUSTERS=cmapi-test run "$D/up.sh" "$CCFG")"
  says "$case" "not as import-secret.py writes it"; no_import "$case"
  if grep -q 'create token' "$ARGV_LOG"; then bad "$case: a token was made first"; else ok "$case: and no token was made"; fi
done
want "a reader Secret that is not up.sh's stops" 1 "$(STUB_SECRET_MANAGER='' STUB_KIND_CLUSTERS=cmapi-test run "$D/up.sh" "$CCFG")"; no_import "another writer's reader Secret"
want "an issuer import replaced after it was read is not written over" 1 "$(STUB_REPLACED=cmapi-issuer-kind-cmapi-test STUB_ISSUER_VERSION=9 STUB_KIND_CLUSTERS=cmapi-test run "$D/up.sh" "$CCFG")"
[ -s "$ARGV_LOG.issuer" ] && bad "the replacement was written over" || ok "and the replacement stays as it was"
# Finding 5: deploy/kind-test.sh makes a cluster by the same name; up.sh reuses only the one whose node it recorded, and exports
# nothing of another. A node made again by hand from kind-cmapi-test.yaml, same name and address, has another ID.
want "a cmapi-test that kind-test.sh made is not reused" 1 "$(STUB_NODE_ID=$other_node STUB_KIND_API=https://127.0.0.1:52345 STUB_KIND_CLUSTERS=cmapi-test run "$D/up.sh" "$CCFG")"
says "kind-test.sh's cluster" "not up.sh's"; wrote_nothing "kind-test.sh's cluster"
if grep -q '^kind export' "$ARGV_LOG"; then bad "kind-test.sh's cluster: its kubeconfig was exported over the shared file"; else ok "kind-test.sh's cluster: and its kubeconfig is not exported"; fi
# Finding 7: under bash -x and -a, with the documents' names exported by the caller, nothing of a token reaches the output, an argument
# or a child's environment (each stub fails on a base64 token in its environment). Each guard must be able to fail: a copy without it
# has to be caught.
want "up.sh under bash -ax, the documents' names exported" 0 "$(import_document=old issuer_document=old run bash -ax "$D/up.sh" "$CCFG")"; no_secret "bash -ax"
n=0
for guard in 'set +ax' 'unset import_document issuer_document'; do
  n=$((n + 1)); cp -R "$D" "$W/repo/deploy/kguard$n"
  grep -vxF "$guard" "$D/up.sh" >"$W/repo/deploy/kguard$n/up.sh"
  rc=$(import_document=old issuer_document=old run bash -ax "$W/repo/deploy/kguard$n/up.sh" "$CCFG")
  # Evidence of the leak itself, not any failure: a stub saw the token in its environment, or a form of it is in the output.
  if [ -e "$LEAKED_MARK" ] || grep -qF -f "$LEAKS" "$ARGV_LOG" "$W/out"; then ok "without '$guard' a token is seen (rc $rc)"; else bad "without '$guard' no leak was seen: the check cannot fail"; fi
  rm -f "$LEAKED_MARK"
done
# The leak checks themselves, fail-closed: every form in the list, written into the output, is seen there, and put in a child's
# environment under a name this harness does not use, makes the child fail; and the list holds the form an import's data carries.
# The list, against the forms worked out again here, independently: each token and signature as it is, reversed, in base64 and in
# base64url. A form lost from the list fails this before the injections below could pass on what is left.
"$REAL_PYTHON3" - "$LEAKS" <<'PY' && ok "the leak list holds every form of every fixture" || bad "the leak list lost a form"
import base64, os, sys
listed = set(open(sys.argv[1], "rb").read().splitlines())
for t in (os.environb[b"TOKEN"], os.environb[b"ISSUER_TOKEN"], os.environb[b"OLD_TOKEN"], b"stub-signature-never-to-be-seen", b"issuer-signature-never-to-be-seen"):
    assert {t, t[::-1], base64.b64encode(t), base64.urlsafe_b64encode(t).rstrip(b"=")} <= listed
PY
missed=0
# shellcheck disable=SC2094  # both only read the list
while IFS= read -r form; do
  printf 'before %s after\n' "$form" >"$W/out"; : >"$ARGV_LOG"
  grep -qF -f "$LEAKS" "$ARGV_LOG" "$W/out" || missed=$((missed + 1))
  LEAKED=$form "$W/bin/oc" whoami --show-server >/dev/null 2>&1; { [ $? = 9 ] && [ -e "$LEAKED_MARK" ]; } || missed=$((missed + 1))
  rm -f "$LEAKED_MARK"
done <"$LEAKS"
[ "$missed" = 0 ] && ok "the leak checks see each of the $(wc -l <"$LEAKS" | tr -d ' ') forms, in the output and in a child's environment" || bad "the leak checks missed $missed forms"
# And they fail on what they cannot read: no list, no log.
case "$(LEAKS=$W/no-such-list no_secret "no list")" in *FAIL*) ok "a missing leak list fails the output check";; *) bad "a missing leak list reads as clean";; esac
if LEAKS=$W/no-such-list "$W/bin/oc" whoami --show-server >/dev/null 2>&1; then bad "a missing leak list passes a child's check"; else ok "a missing leak list fails a child's check"; fi
rm -f "$LEAKED_MARK"
# Finding 8: the two writes commit one by one. The issuer's losing to a renewal by the worker leaves the reader's new one in place.
want "the issuer's write refused after the reader's" 1 "$(STUB_ISSUER_CONFLICT=1 STUB_ISSUER_VERSION=9 STUB_KIND_CLUSTERS=cmapi-test run "$D/up.sh" "$CCFG")"
[ -s "$ARGV_LOG.applied" ] && [ ! -s "$ARGV_LOG.issuer" ] && ok "and the reader's is written, the issuer's not" || bad "after the issuer's refused write: $(grep '^oc-wrote' "$ARGV_LOG" | tr '\n' ' ')"
grep -qF "the two writes commit one by one" "$SRC/../docs/13-crc-deployment.md" && ok "docs/13 says the two writes commit one by one" || bad "docs/13 does not say the two writes commit one by one"

echo "Kyverno and the rnd bundle on kind (#430)"
want "up.sh with the bundle" 0 "$(run "$D/up.sh" "$CCFG")"; no_secret "with the bundle"
k=$(grep -c '^kubectl ' "$ARGV_LOG"); notkind=$(grep '^kubectl ' "$ARGV_LOG" | grep -vF "kubectl --kubeconfig=$W/kc ")
[ "$k" -gt 0 ] && [ -z "$notkind" ] && ok "each of its $k kubectl calls names kind's kubeconfig" || bad "a kubectl call without kind's kubeconfig: $notkind"
want_helm="helm --kubeconfig $W/kc --kube-context kind-cmapi-test upgrade --install kyverno kyverno --repo https://kyverno.github.io/kyverno/ --version 3.10.0 -n kyverno --create-namespace -f $D/../kyverno/kind-values.yaml --wait --timeout 8m"
[ "$(grep '^helm ' "$ARGV_LOG")" = "$want_helm" ] && ok "one helm call: chart 3.10.0 with kind-values.yaml, kind's kubeconfig and context" || bad "the helm calls: $(grep '^helm ' "$ARGV_LOG")"
[ -f "$D/../kyverno/kind-values.yaml" ] && ok "and deploy/kyverno/kind-values.yaml is there" || bad "no deploy/kyverno/kind-values.yaml"
files="-f $B/cmapi-metadata-rnd.yaml -f $B/cmapi-quota-rnd.yaml -f $B/cmapi-limits-rnd.yaml"
grep -qxF "kubectl --kubeconfig=$W/kc apply --server-side --field-manager=cmapi-policies --dry-run=server $files" "$ARGV_LOG" && ok "the server dry run names the three files" || bad "the dry run: $(grep -- '--dry-run=server' "$ARGV_LOG")"
grep -qxF "kubectl --kubeconfig=$W/kc apply --server-side --field-manager=cmapi-policies $files" "$ARGV_LOG" && ok "the apply names the three files, not index.json or the folder" || bad "the apply: $(grep -- '--field-manager=cmapi-policies -f' "$ARGV_LOG")"
# The order: the reader, Kyverno, the dry run, the apply, the readiness, then the import's token.
order=$(awk -v kc="kubectl --kubeconfig=$W/kc " '
  index($0, kc "apply --server-side --field-manager=cmapi-baseline -f -") == 1 { if (!issuer++) print "issuer"; next }
  index($0, kc "apply --server-side --field-manager=cmapi-baseline") == 1 { print "reader" }
  /^helm / { print "helm" }
  index($0, kc "apply --server-side --field-manager=cmapi-policies --dry-run=server") == 1 { print "dryrun"; next }
  index($0, kc "apply --server-side --field-manager=cmapi-policies -f") == 1 { print "apply" }
  index($0, kc "wait --for=jsonpath=") == 1 { print "ready" }
  index($0, kc "create token cmapi-reader ") == 1 { print "token" }
  index($0, kc "create token cmapi-issuer ") == 1 { print "issuer-token" }
  /^oc-wrote / { print "write" }' "$ARGV_LOG" | tr '\n' ' ')
[ "$order" = "reader issuer helm dryrun apply ready token issuer-token write write " ] \
  && ok "in order: reader, issuer, helm, dry run, apply, ready, both tokens, then both writes" || bad "the order: $order"
says "the commit" "at commit $CCFG_COMMIT"; says "the count" "31 policies of rnd applied and ready"
want "a failed Kyverno install stops" 1 "$(STUB_HELM_FAIL=1 run "$D/up.sh" "$CCFG")"; says "a failed install" "the Kyverno install failed"; no_bundle "a failed install"; no_import "a failed install"
if grep -q -- '--dry-run=server' "$ARGV_LOG"; then bad "a failed install: the dry run ran"; else ok "a failed install: and no dry run"; fi
want "a refused server dry run stops" 1 "$(STUB_DRYRUN_FAIL=1 run "$D/up.sh" "$CCFG")"; says "a refused dry run" "nothing was applied"; no_bundle "a refused dry run"; no_import "a refused dry run"
want "a policy not ready stops" 1 "$(STUB_NOT_READY=1 run "$D/up.sh" "$CCFG")"; says "not ready" "is not ready"; no_import "not ready"
want "a kubeconfig that talks to CRC stops" 1 "$(STUB_KIND_CLUSTERS=cmapi-test STUB_KIND_API=https://api.crc.testing:6443 run "$D/up.sh" "$CCFG")"; says "CRC's server" "not kind's https://192.168.86.110:16443"; wrote_nothing "CRC's server"
want "a kubeconfig of another context stops" 1 "$(STUB_KIND_CLUSTERS=cmapi-test STUB_CONTEXT=crc-admin run "$D/up.sh" "$CCFG")"; wrote_nothing "another context"
want "no checkout is refused" 2 "$(run "$D/up.sh")"; wrote_nothing "no checkout"
want "two arguments are refused" 2 "$(run "$D/up.sh" "$CCFG" "$CCFG")"; wrote_nothing "two arguments"
mkdir -p "$W/empty"; git -C "$W/empty" init -q; git -C "$W/empty" -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m none
want "a checkout without the rnd files stops" 1 "$(run "$D/up.sh" "$W/empty")"; says "no rnd files" "no cmapi-metadata-rnd.yaml"; wrote_nothing "no rnd files"
mkdir -p "$W/plain/policies/env/rnd"; cp "$B"/*.yaml "$W/plain/policies/env/rnd/"
want "files that are no commit stop" 1 "$(run "$D/up.sh" "$W/plain")"; says "no commit" "is not a git checkout"; wrote_nothing "no commit"
cp -R "$CCFG" "$W/dirty"; echo '# local edit' >>"$W/dirty/policies/env/rnd/cmapi-quota-rnd.yaml"
want "a changed policies/env/rnd stops" 1 "$(run "$D/up.sh" "$W/dirty")"; says "a working copy" "apply a commit, not a working copy"; wrote_nothing "a working copy"
want "kyverno.sh alone, after a bundle change" 0 "$(STUB_KIND_CLUSTERS=cmapi-test run "$D/kyverno.sh" "$CCFG")"
if grep -q '^oc ' "$ARGV_LOG"; then bad "kyverno.sh called oc: $(grep '^oc ' "$ARGV_LOG" | head -2 | tr '\n' ' ')"; else ok "and nothing of it goes to CRC (no oc call)"; fi
# helm reads HELM_KUBEAPISERVER, HELM_KUBETOKEN, HELM_KUBECAFILE and the rest over its flags (measured on helm 4.3.1: the server
# named by HELM_KUBEAPISERVER is dialled despite --kubeconfig and --kube-context), so an inherited one must never reach it.
want "kyverno.sh with CRC's HELM_KUBE* in the environment" 0 "$(HELM_KUBEAPISERVER=https://api.crc.testing:6443 HELM_KUBETOKEN=crc-token HELM_KUBECAFILE=/dev/null HELM_KUBEINSECURE_SKIP_TLS_VERIFY=true HELM_KUBETLS_SERVER_NAME=api.crc.testing HELM_KUBEASUSER=kubeadmin HELM_KUBEASGROUPS=system:masters HELM_KUBECONTEXT=crc-admin STUB_KIND_CLUSTERS=cmapi-test run "$D/kyverno.sh" "$CCFG")"
if grep -q '^helm-env ' "$ARGV_LOG"; then bad "helm inherited $(grep '^helm-env ' "$ARGV_LOG" | cut -d' ' -f2 | cut -d= -f1 | tr '\n' ' ')"; else ok "and helm inherits none of them"; fi
want "kyverno.sh with no checkout is refused" 2 "$(run "$D/kyverno.sh")"; wrote_nothing "kyverno.sh, no checkout"
want "kyverno.sh on CRC's kubeconfig stops" 1 "$(STUB_KIND_API=https://api.crc.testing:6443 run "$D/kyverno.sh" "$CCFG")"; wrote_nothing "kyverno.sh on CRC's"
# The bundle is the environment of KIND_CMAPI_TEST in the registry: rnd on both sides, or the tab reads it off its bundle.
reg=$(awk '/^  KIND_CMAPI_TEST:/ { f = 1; next } f && /^  [^ ]/ { exit } f && $1 == "environment:" { print $2; exit }' "$SRC/environments/crc.yaml")
env=$(awk -F= '$1 == "ENVIRONMENT" { print $2 }' "$D/common.sh")
[ -n "$reg" ] && [ "$reg" = "$env" ] && ok "kind's bundle is its registry environment ($env)" || bad "deploy/environments/crc.yaml has KIND_CMAPI_TEST in '$reg', common.sh applies '$env'"

echo "down.sh"
# down.sh deletes what up.sh recorded when it made it (receipts.sh): each Secret with its recorded uid as a precondition, and the node
# by kind's own delete when its one node is the recorded one. Nothing of podman is removed by this script (#895's third review).
both=(cmapi-issuer-kind-cmapi-test cmapi-cluster-kind-cmapi-test)
seed_receipts node "${both[@]}"
want "deletes both Secrets, then the cluster" 0 "$(STUB_ISSUER_VERSION=9 STUB_KIND_CLUSTERS=$'other\ncmapi-test' run "$D/down.sh")"
deletes=$(grep -E '^(oc delete|kind delete|kubectl .* delete |podman .*rm )' "$ARGV_LOG")
# The issuer's first: an issuer import whose cluster has no reader import fails the worker's renewal on every scan (#895).
[ "$deletes" = "oc delete --raw /api/v1/namespaces/cmapi-imports/secrets/cmapi-issuer-kind-cmapi-test -f -
oc delete --raw /api/v1/namespaces/cmapi-imports/secrets/cmapi-cluster-kind-cmapi-test -f -
kind delete cluster --name cmapi-test --kubeconfig $W/kc" ] && ok "the issuer's Secret, the reader's, then the cluster by kind's own delete, nothing else" || bad "the deletes: $deletes"
[ "$(grep '^oc-deleted ' "$ARGV_LOG" | tr '\n' ' ')" = "oc-deleted cmapi-issuer-kind-cmapi-test uid-cmapi-issuer-kind-cmapi-test oc-deleted cmapi-cluster-kind-cmapi-test uid-cmapi-cluster-kind-cmapi-test " ] \
  && ok "and each delete carried its recorded uid" || bad "what was deleted: $(grep '^oc-deleted ' "$ARGV_LOG" | tr '\n' ' ')"
# Kept: a gone object's uid authorizes nothing, and keeping it means no teardown can take away a newer generation's receipt.
[ "$(find "$CMAPI_RECEIPTS/kind-cmapi-test" -type f | wc -l | tr -d ' ')" = 3 ] && ok "and the receipts are kept" || bad "receipts: $(ls "$CMAPI_RECEIPTS/kind-cmapi-test")"
seed_receipts node "${both[@]}"
want "a moved DHCP lease stops" 1 "$(STUB_KIND_CLUSTERS=cmapi-test STUB_ADDR=192.168.86.57 run "$D/down.sh")"; says "down, a moved lease" "--stale"; wrote_nothing "down, a moved lease"
want "--stale deletes both after a move" 0 "$(STUB_ISSUER_VERSION=9 STUB_KIND_CLUSTERS=cmapi-test STUB_ADDR=192.168.86.57 STUB_NO_SERVER=1 run "$D/down.sh" --stale)"
[ "$(grep -cE '^(oc delete --raw /api/v1/namespaces/cmapi-imports/secrets/cmapi-(issuer|cluster)-kind-cmapi-test -f -|kind delete cluster --name cmapi-test --kubeconfig .*)$' "$ARGV_LOG")" = 3 ] && ok "and deletes the two Secrets and the recorded cluster" || bad "--stale: $(grep -E 'delete|podman' "$ARGV_LOG")"
seed_receipts node "${both[@]}"
want "a served certificate for another address stops" 1 "$(STUB_KIND_CLUSTERS=cmapi-test STUB_SERVED=$W/other-ip.pem run "$D/down.sh")"; wrote_nothing "down, another address"
seed_receipts node cmapi-cluster-kind-cmapi-test
want "a cluster imported before #895, with no issuer import" 0 "$(STUB_KIND_CLUSTERS=cmapi-test run "$D/down.sh")"
[ "$(grep -E '^oc delete' "$ARGV_LOG")" = "oc delete --raw /api/v1/namespaces/cmapi-imports/secrets/cmapi-cluster-kind-cmapi-test -f -" ] && ok "and only the reader's Secret goes" || bad "the deletes: $(grep -E '^oc delete' "$ARGV_LOG")"
want "an oc that is not CRC's stops" 1 "$(STUB_SERVER=https://api.other.example:6443 run "$D/down.sh")"; wrote_nothing "down, not CRC"
seed_receipts
want "nothing there: nothing deleted" 0 "$(STUB_SECRET='' run "$D/down.sh")"; wrote_nothing "nothing there"
want "an unknown argument is refused" 2 "$(run "$D/down.sh" --all)"; wrote_nothing "--all"
echo "down.sh, #895's reviews"
# Finding 1: no read of an import reaches the output, at -v=9 too.
seed_receipts node "${both[@]}"
want "down.sh with a verbose oc" 0 "$(STUB_VERBOSE=1 STUB_ISSUER_VERSION=9 STUB_KIND_CLUSTERS=cmapi-test run "$D/down.sh")"; no_secret "down.sh, a verbose oc"
# Second review: only what up.sh recorded goes. With no receipt (made before receipts, or by someone else), with a receipt of another
# uid (restored from a backup with the same labels), or replaced after it was read (409), a Secret stops the script with nothing
# deleted, and the message gives the command to delete it by hand.
seed_receipts node cmapi-cluster-kind-cmapi-test
want "an issuer import with no receipt is left" 1 "$(STUB_ISSUER_VERSION=9 STUB_KIND_CLUSTERS=cmapi-test run "$D/down.sh")"; wrote_nothing "no receipt"
says "no receipt" "oc delete secret cmapi-issuer-kind-cmapi-test -n cmapi-imports"
seed_receipts node "${both[@]}"
want "an import restored with the same labels is left" 1 "$(STUB_RESTORED=cmapi-cluster-kind-cmapi-test STUB_ISSUER_VERSION=9 STUB_KIND_CLUSTERS=cmapi-test run "$D/down.sh")"; wrote_nothing "a restored import"
want "an issuer import replaced after it was read is not deleted" 1 "$(STUB_REPLACED=cmapi-issuer-kind-cmapi-test STUB_ISSUER_VERSION=9 STUB_KIND_CLUSTERS=cmapi-test run "$D/down.sh")"
if grep -qE '^(oc-deleted|kind delete|podman rm)' "$ARGV_LOG"; then bad "a replacement or what follows it was deleted: $(grep -E '^(oc-deleted|kind delete|podman rm)' "$ARGV_LOG" | tr '\n' ' ')"; else ok "and the replacement stays, with all after it"; fi
# The cluster: deploy/kind-test.sh's cmapi-test, or one made again by hand from kind-cmapi-test.yaml (same name, same address), has a
# node of another ID than the one recorded, and survives down.sh, --stale included; so does a cmapi-test with no receipt at all.
seed_receipts node "${both[@]}"
want "kind-test.sh's cmapi-test survives down.sh --stale" 1 "$(STUB_NODE_ID=$other_node STUB_ISSUER_VERSION=9 STUB_KIND_CLUSTERS=cmapi-test STUB_ADDR=192.168.86.57 STUB_NO_SERVER=1 run "$D/down.sh" --stale)"
says "down, kind-test.sh's cluster" "not up.sh's"; says "down, kind-test.sh's cluster" "kind delete cluster --name cmapi-test"; wrote_nothing "down --stale, kind-test.sh's cluster"
seed_receipts "${both[@]}"
want "a cmapi-test with no node receipt survives" 1 "$(STUB_ISSUER_VERSION=9 STUB_KIND_CLUSTERS=cmapi-test STUB_ADDR=192.168.86.57 STUB_NO_SERVER=1 run "$D/down.sh" --stale)"; wrote_nothing "no node receipt"
seed_receipts node "${both[@]}"
want "a recorded node that is gone, and no cluster: the Secrets go" 0 "$(STUB_NO_NODE=1 STUB_ISSUER_VERSION=9 run "$D/down.sh")"
if grep -q '^kind delete' "$ARGV_LOG"; then bad "a cluster was deleted that was not there"; else ok "and no cluster is deleted"; fi
# Third review: the receipt holds the node's generation too. A node of the recorded ID but another creation time, or a second node
# under kind's label (which kind's own delete would remove with it), stops down.sh with nothing deleted. Nothing of podman is ever
# removed here: kind's delete removes its own nodes and their volumes, never a volume this script could only guess is the node's.
for case in "STUB_NODE_CREATED=2026-12-08 11:00:00.000000001 +0000 UTC" "STUB_EXTRA_NODE=$other_node"; do
  seed_receipts node "${both[@]}"
  want "down.sh, ${case%%=*}: refused" 1 "$(export "${case?}"; STUB_ISSUER_VERSION=9 STUB_KIND_CLUSTERS=cmapi-test run "$D/down.sh")"; wrote_nothing "down.sh, ${case%%=*}"
  seed_receipts node
  want "up.sh, ${case%%=*}: not reused" 1 "$(export "${case?}"; STUB_KIND_CLUSTERS=cmapi-test run "$D/up.sh" "$CCFG")"; wrote_nothing "up.sh, ${case%%=*}"
done
if grep -qE 'podman +((container|volume) +)?rm( |$)' "$D"/*.sh; then bad "a kind-import script removes a podman container or volume itself"; else ok "no kind-import script removes a podman container or volume itself"; fi
seed_receipts node

echo "apply-in-order.sh and kind-test.sh's issuer proof (#895's third review)"
# A read that fails is no proof of absence: with --record, apply-in-order.sh stops there and never creates.
stub denied-client <<'S'
#!/usr/bin/env bash
printf 'denied-client %s\n' "$*" >>"$ARGV_LOG"
case "$1" in get) echo "Error from server (Forbidden)" >&2; exit 1;; *) cat >/dev/null; echo "uid"; exit 0;; esac
S
: >"$ARGV_LOG"
if CMAPI_RECEIPTS=$W/receipts-denied "$D/apply-in-order.sh" --record crc "$W/repo/examples/baseline/cmapi-issuer-rbac.yaml" m denied-client >"$W/out" 2>&1; then
  bad "apply-in-order.sh went on after a refused read"
elif grep -qE '^denied-client (create|apply)' "$ARGV_LOG"; then bad "apply-in-order.sh wrote after a refused read: $(grep -E '^denied-client (create|apply)' "$ARGV_LOG" | head -1)"
else ok "apply-in-order.sh stops at a refused read, with nothing created"; fi
# The handover's loop (#1099, the #1100 review): the object is there with m's Update entry. A 409 is read and patched again; five
# patches are the most; any other refusal stops it at once; and a patch the API server answers as taken but did not take (it keeps
# the live managedFields when it cannot use the ones sent) is caught by the read after it. Nothing is applied unless the entry went.
# STUB_PATCH: a number refuses that many patches with 409 and takes the next; forbidden refuses with 403; ignored takes none.
stub handover-client <<'S'
#!/usr/bin/env bash
printf 'handover-client %s\n' "$*" >>"$ARGV_LOG"
cat >/dev/null
case "$*" in
  "get -f - --ignore-not-found -o name") echo clusterrole/x;;
  "get -f - --show-managed-fields -o jsonpath={.items[0].metadata}")
    operation=Update; [ -e "$STUB_HANDED" ] && operation=Apply
    printf '{"resourceVersion":"7","managedFields":[{"manager":"m","operation":"%s","apiVersion":"rbac.authorization.k8s.io/v1","fieldsType":"FieldsV1","fieldsV1":{"f:rules":{}}}]}' "$operation";;
  "patch -f - --type=json -p "*" -o name")
    case "$STUB_PATCH" in
      forbidden) echo 'Error from server (Forbidden): clusterroles.rbac.authorization.k8s.io "x" is forbidden' >&2; exit 1;;
      ignored) echo clusterrole/x;;
      *) if [ "$(grep -c '^handover-client patch ' "$ARGV_LOG")" -le "$STUB_PATCH" ]; then
           echo 'Error from server (Conflict): Operation cannot be fulfilled on clusterroles.rbac.authorization.k8s.io "x": the object has been modified; please apply your changes to the latest version and try again' >&2; exit 1
         fi
         : >"$STUB_HANDED"; echo clusterrole/x;;
    esac;;
  "apply --server-side --field-manager=m -f -") echo "clusterrole/x serverside-applied";;
  *) echo "handover-client: unexpected call: $*" >&2; exit 9;;
esac
S
printf 'apiVersion: rbac.authorization.k8s.io/v1\nkind: ClusterRole\nmetadata: {name: x}\nrules: []\n' >"$W/one.yaml"
# handover_case <label> <STUB_PATCH> <exit code> <patches> <applies>
handover_case() {
  local label=$1 rc
  : >"$ARGV_LOG"
  CMAPI_RECEIPTS=$W/receipts-handover STUB_PATCH=$2 STUB_HANDED=$W/handed.$2 "$D/apply-in-order.sh" --record crc "$W/one.yaml" m handover-client >"$W/out" 2>&1; rc=$?
  if [ "$rc" = "$3" ] && [ "$(grep -c '^handover-client patch ' "$ARGV_LOG")" = "$4" ] && [ "$(grep -c '^handover-client apply ' "$ARGV_LOG")" = "$5" ] && ! grep -q unexpected "$W/out"; then
    ok "the handover, $label: exit $3, $4 patches, $5 applies"
  else bad "the handover, $label: rc $rc, $(grep -c '^handover-client patch ' "$ARGV_LOG") patches, $(grep -c '^handover-client apply ' "$ARGV_LOG") applies ($(tail -2 "$W/out" | tr '\n' ' '))"; fi
}
handover_case "taken at once" 0 0 1 1
handover_case "two 409s, then taken" 2 0 3 1
handover_case "a 409 every time" 99 1 5 0
grep -qF "still has m's Update entry after 5 patches" "$W/out" && ok "and it says the entry is still there after 5 patches" || bad "the cap's message: $(tail -2 "$W/out" | tr '\n' ' ')"
handover_case "another refusal (403)" forbidden 1 1 0
grep -qF "(Forbidden)" "$W/out" && ok "and the refusal is printed" || bad "the refusal is not printed: $(tail -2 "$W/out" | tr '\n' ' ')"
handover_case "a patch answered as taken that the server did not take" ignored 1 5 0
# The issuer proof keeps nothing of kubectl's output: a verbose client logs the answer, a token in it, on stderr. Its own issue()
# and refused(), run on a k that succeeds verbosely and then one that the policy refuses.
sed -n '/^issue() {/,/^refused() {/p' "$SRC/kind-test.sh" | sed '$d' >"$W/proof.sh"
sed -n '/^refused() {/,/^}$/p' "$SRC/kind-test.sh" >>"$W/proof.sh"
# shellcheck disable=SC2034,SC2329  # ISSUER and k are the proof's, used by the functions sourced from kind-test.sh
proof=$(T=$W/proof-t; mkdir -p "$T"; ISSUER=fixture
  k() { echo "I1208 request.go] Response Body: {\"status\":{\"token\":\"$ISSUER_TOKEN\"}}" >&2; printf '%s\n' "$ISSUER_TOKEN"; }
  # shellcheck source=/dev/null
  . "$W/proof.sh"; set -o pipefail
  issue listed ns 1h && echo "minted:${issue_denial:-}"
  grep -rl -F "$ISSUER_TOKEN" "$T" 2>/dev/null
  k() { echo "Error from server (Forbidden): ValidatingAdmissionPolicy 'cmapi-issuer-declared-only' denied request" >&2; return 1; }
  if issue unlisted ns 1h; then echo minted-unlisted; else (refused "x") && echo "denied:$issue_denial"; fi
  grep -rl -F "$ISSUER_TOKEN" "$T" 2>/dev/null; true)
[ "$proof" = "minted:
denied:denied" ] && ok "kind-test.sh's issue() keeps no diagnostic, and still tells the policy's refusal" || bad "kind-test.sh's issue(): $(printf '%s' "$proof" | tr '\n' ' ' | head -c 200)"

echo "the scripts, read"
# No broad delete, ever, and every kind delete names the cluster. Both rules must be able to fail: a mutant has to be caught.
# shellcheck disable=SC2016  # the one allowed form, as written in down.sh, not expanded
named='kind delete cluster --name "$NAME" --kubeconfig "$KC"'
# And the one delete with a body, write-import.sh's: the DeleteOptions on stdin, its preconditions the object's uid and version.
# shellcheck disable=SC2016  # as written in write-import.sh
raw='oc_ delete --raw "$path" -f - >/dev/null 2>&1 ||'
# An echo is a message (recorded_node prints the command to delete a cluster by hand), not a delete.
broad() { cat "$@" | grep -vE '^[[:space:]]*(#|echo )' | grep -nE '(oc_|oc|kc|kubectl) delete .*( --all| -l | --selector| -f | -R)|--prune|kind delete|podman (rm|volume rm) ' | grep -vF -e "$named" -e "$raw"; }
if broad "$D"/*.sh; then bad "a broad delete in a script"; else ok "no broad delete in deploy/kind-import"; fi
printf 'kind delete clusters --all\n' >"$W/mut.sh"; if broad "$W/mut.sh" >/dev/null; then ok "and that rule can fail (kind delete clusters --all)"; else bad "the broad-delete rule caught nothing"; fi
printf 'kind delete cluster\n' >"$W/mut.sh"; if broad "$W/mut.sh" >/dev/null; then ok "and a kind delete without --name is caught"; else bad "a kind delete without --name passed"; fi
printf 'oc_ delete secret -n cmapi-imports -l cmapi.net/secret-type=cluster\n' >"$W/mut.sh"; if broad "$W/mut.sh" >/dev/null; then ok "and a label-selector delete is caught"; else bad "a selector delete passed"; fi
printf 'oc_ delete --raw /api/v1/namespaces/cmapi-imports/secrets -f - >/dev/null\n' >"$W/mut.sh"; if broad "$W/mut.sh" >/dev/null; then ok "and a raw delete of another form is caught"; else bad "a raw delete of the whole collection passed"; fi
# shellcheck disable=SC2016  # a line of a script, not expanded
printf 'podman rm -f -v "$NODE"\n' >"$W/mut.sh"; if broad "$W/mut.sh" >/dev/null; then ok "and a node removed by its name is caught"; else bad "a podman rm by name passed"; fi

# The pf rule is this lab Mac's, never cmapi's: cmapi consumes a hub-to-cluster path and manages no firewall (docs/13).
doc=$SRC/../docs/13-crc-deployment.md
grep -qF "it is not part of cmapi" "$doc" && grep -qF "never opens, closes or manages a firewall" "$doc" && ok "docs/13: the pf rule is lab only, not cmapi's" || bad "docs/13 does not say the pf rule is lab only and not part of cmapi"
grep -qF "Lab only: this Mac's firewall, not part of cmapi" "$D/pf-cmapi-kind.conf" && ok "pf-cmapi-kind.conf says it is lab only" || bad "pf-cmapi-kind.conf does not say it is lab only and not part of cmapi"

[ ! -e "$LEAKED_MARK" ] && ok "no stub saw a credential in its environment, anywhere in the suite" || bad "a stub saw a credential in its environment"
echo "kind import cases failed: $fails"; [ "$fails" = 0 ]
