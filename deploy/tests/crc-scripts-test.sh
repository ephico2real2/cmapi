#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok and bad here never fail, so A && ok || bad is if-then-else
# deploy/tests/crc-scripts-test.sh [<deploy dir>]: deploy/crc-{image,trust,reader-import,issuer-import,backup,rollback,proof}.sh on stubs of oc, curl and tmutil, for each thing they claim
# they can stop on, and for what they must never do: a credential on an argument list, a delete that does not name one object, a dump's path or content in the output. No cluster.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); SRC=$(cd "${1:-$HERE/..}" && pwd); W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
fails=0; bad() { echo "  FAIL $*"; fails=$((fails+1)); }; ok() { echo "  ok   $*"; }
want() { local label=$1 rc=$2 got=$3; if [ "$got" = "$rc" ]; then ok "$label"; else bad "$label: rc $got, not $rc"; fi; }
REAL_KUBECTL=$(command -v kubectl) || { echo "kubectl is needed: the stub renders the API's answers with its output templates"; exit 1; }; export REAL_KUBECTL
TOKEN=sha256~stub-token-value-never-to-be-seen; SECRETVAL=stub-client-secret-never-to-be-seen; DUMP_MARK=stub-dump-content-never-to-be-seen
# The token of an import already on the hub, which a verbose read would log (#895's review, finding 1), and the realm admin's
# access token, which the rollback's realm path holds (#895's second review).
OLD_TOKEN=old-import-token-never-to-be-seen; REALM_TOKEN=realm-access-token-never-to-be-seen; export OLD_TOKEN REALM_TOKEN
mkdir -p "$W/bin" "$W/repo/deploy" "$W/repo/examples"; cp "$SRC"/crc-*.sh "$SRC/baseline-crc.sh" "$W/repo/deploy/"; cp -R "$SRC/manifests" "$W/repo/deploy/"; cp -R "$SRC/../examples/cmapi-sso" "$W/repo/examples/"; export ARGV_LOG=$W/argv.log TOKEN SECRETVAL DUMP_MARK
mkdir -p "$W/repo/cmapi/src/cmapi/core"
cp "$SRC/../cmapi/src/cmapi/core/cluster_tokens.py" "$W/repo/cmapi/src/cmapi/core/"
# Every form of a credential this suite knows a script could print or pass it in: as it is, reversed, in base64 and in base64url (an
# import's data holds its token in base64). $ARGV_LOG.forms holds them for the fixtures, and the oc stub adds each whole token it hands
# out. The output and every environment oc is given are checked against them, and a self-test below shows each form is seen.
cat >"$W/forms.sh" <<'F'
forms() { local t; for t in "$@"; do printf '%s\n' "$t" "$(printf '%s' "$t" | rev)" "$(printf '%s' "$t" | base64 | tr -d '\n')" "$(printf '%s' "$t" | base64 | tr -d '\n=' | tr '+/' '-_')"; done; }
F
# shellcheck source=/dev/null
. "$W/forms.sh"; export FORMS_SH=$W/forms.sh
forms "$TOKEN" "$SECRETVAL" "$OLD_TOKEN" "$REALM_TOKEN" >"$W/argv.log.forms"
# Each whole token a stub hands out, as it is, in $ARGV_LOG.issued too: the self-test below works out its forms again from it.
: >"$W/argv.log.issued"
# Sourced by the oc and curl stubs: a credential in any of those forms in the environment the stub was given, outside the variables
# by which the harness hands the stubs their fixtures, fails the call and leaves $LEAKED_MARK, which fails the suite at its end even
# when a script swallows the failure. A list it cannot read fails the same way (#895's third review: fail closed).
cat >"$W/env-check" <<'E'
[ -s "$ARGV_LOG.forms" ] || { : >"$LEAKED_MARK"; echo "no leak list for ${0##*/} to check" >&2; exit 9; }
env | grep -vE '^(TOKEN|SECRETVAL|OLD_TOKEN|REALM_TOKEN|DUMP_MARK|STUB_REGISTRY_ERROR)=' | grep -qF -f "$ARGV_LOG.forms"
case $? in 1) ;; *) : >"$LEAKED_MARK"; echo "a credential in the environment of ${0##*/}" >&2; exit 9;; esac
E
export ENV_CHECK=$W/env-check LEAKED_MARK=$W/leaked

mkdir -p "$W/repo/deploy/kind-import"
cp "$SRC/kind-import/import-secret.py" "$SRC/kind-import/write-import.sh" "$SRC/kind-import/receipts.sh" "$W/repo/deploy/kind-import/"
# The receipts of what docs/13's run created (deploy/kind-import/receipts.sh), in a folder of the test's own: seed_receipts makes a new
# one holding those given (<Kind>/<namespace>/<name>), each with the uid the hub stub gives that object.
n_receipts=0
seed_receipts() {
  n_receipts=$((n_receipts + 1)); export CMAPI_RECEIPTS=$W/receipts$n_receipts; mkdir -p "$CMAPI_RECEIPTS/crc"
  local r kind ns name; for r in "$@"; do IFS=/ read -r kind ns name <<<"$r"
    printf 'uid-%s-%s\n' "$(tr '[:upper:]' '[:lower:]' <<<"$kind")" "$name" >"$CMAPI_RECEIPTS/crc/$kind.${ns:--}.$name"; done
}
seed_receipts
openssl req -x509 -newkey rsa:2048 -nodes -keyout /dev/null -out "$W/ca.pem" -subj "/CN=stub CA" -days 2 2>/dev/null
# The ingress bundle as measured on CRC: the site's certificate, then its CA.
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$W/ingress-ca.key" -out "$W/ingress-ca.pem" -subj "/CN=ingress-operator@1" -days 2 2>/dev/null
openssl req -newkey rsa:2048 -nodes -keyout "$W/leaf.key" -out "$W/leaf.csr" -subj "/CN=*.apps-crc.testing" 2>/dev/null
printf 'basicConstraints=critical,CA:FALSE\n' >"$W/leaf.ext"; openssl x509 -req -in "$W/leaf.csr" -CA "$W/ingress-ca.pem" -CAkey "$W/ingress-ca.key" -CAcreateserial -days 2 -extfile "$W/leaf.ext" -out "$W/leaf.pem" 2>/dev/null
cat "$W/leaf.pem" "$W/ingress-ca.pem" >"$W/ingress-bundle.pem"; export STUB_CA=$W/ca.pem STUB_INGRESS=$W/ingress-bundle.pem
cat >"$W/bin/oc" <<'OC'
#!/usr/bin/env bash
printf 'oc %s\n' "$*" >>"$ARGV_LOG"
s="$*"
# The object as the API returns it, printed with the caller's output template by the real client: no cluster, no kubeconfig.
render() { KUBECONFIG=/dev/null "$REAL_KUBECTL" label --local -f "$1" cmapi-stub=1 -o "$2"; }
# The hub's objects that the import writers and the rollback read (#895's reviews), as stored, in $ARGV_LOG.obj; fails when absent.
# Their uid is uid-<kind>-<name>, the uid a receipt records (seed_receipts). STUB_ABSENT lists the absent ones (<kind>/<name>), and
# the issuer's import is there only with STUB_ISSUER_VERSION. STUB_RESTORED lists one made again by someone else before the script ran
# (restored from a backup, labels and all): another uid. STUB_REPLACED lists one deleted and made again right after the script first
# read it: another uid and version. STUB_*_MANAGER: an import's cmapi.net/managed-by.
hub() {
  local api=v1 kind ns= version=5 labels='{"app.kubernetes.io/part-of":"cmapi"}' annotations='{}' uid
  set -- "${1%%.*}" "$2"   # a kind may come with its API group (route.route.openshift.io)
  case " ${STUB_ABSENT:-} " in *" $1/$2 "*) return 1;; esac
  [ ! -e "$ARGV_LOG.gone-$1-$2" ] || return 1
  case "$1/$2" in
    secret/cmapi-cluster-crc) kind=Secret ns=cmapi-imports version=1
      labels='{"cmapi.net/cluster-id":"CRC","cmapi.net/secret-type":"cluster","app.kubernetes.io/part-of":"cmapi"}'
      annotations="{\"cmapi.net/managed-by\":\"${STUB_READER_MANAGER-cluster-baseline}\"}";;
    secret/cmapi-issuer-crc) [ -n "${STUB_ISSUER_VERSION:-}" ] || return 1; kind=Secret ns=cmapi-imports version=$STUB_ISSUER_VERSION
      labels="{\"cmapi.net/cluster-id\":\"${STUB_ISSUER_ID-CRC}\",\"cmapi.net/secret-type\":\"token-issuer\",\"app.kubernetes.io/part-of\":\"cmapi\"}"
      annotations="{\"cmapi.net/managed-by\":\"${STUB_ISSUER_MANAGER-cluster-baseline}\"}";;
    clusterrole/cmapi-issuer|clusterrole/cmapi-reader|clusterrole/cmapi-deliverer) api=rbac.authorization.k8s.io/v1 kind=ClusterRole;;
    clusterrolebinding/cmapi-reader|clusterrolebinding/cmapi-deliverer) api=rbac.authorization.k8s.io/v1 kind=ClusterRoleBinding;;
    # The binding of a baseline before #310, which baseline-crc.sh retires: there only with STUB_LEGACY_BINDING.
    clusterrolebinding/cmapi-reader-monitoring) [ -n "${STUB_LEGACY_BINDING:-}" ] || return 1; api=rbac.authorization.k8s.io/v1 kind=ClusterRoleBinding;;
    # What the rest of docs/13's run makes (#1044): the realm's import and Secret, the workloads, the database and its PV, and
    # everything in namespace cmapi, each of the kind the API names it.
    secret/cmapi-realm-secrets) kind=Secret ns=keycloak;;
    secret/cmapi-keys|secret/cmapi-keycloak|secret/cmapi-test-users|secret/cmapi-ldap-test-users) kind=Secret ns=cmapi;;
    serviceaccount/cmapi-api|serviceaccount/cmapi-worker|serviceaccount/cmapi-jobs) kind=ServiceAccount ns=cmapi;;
    keycloakrealmimport/cmapi) api=k8s.keycloak.org/v2beta1 kind=KeycloakRealmImport ns=keycloak;;
    job/cmapi-realm-sync) api=batch/v1 kind=Job ns=cmapi;;
    job/cmapi-git-bootstrap) [ -n "${STUB_CHART:-}" ] || return 1; api=batch/v1 kind=Job ns=cmapi;;
    secret/cmapi-git-bot) [ -n "${STUB_CHART:-}" ] || return 1; kind=Secret ns=cmapi;;
    role/cmapi-imports-*|rolebinding/cmapi-imports-*)
      [ -n "${STUB_CHART:-}" ] || return 1
      api=rbac.authorization.k8s.io/v1 ns=cmapi-imports kind=Role
      [ "$1" != rolebinding ] || kind=RoleBinding;;
    deployment/cmapi-*) api=apps/v1 kind=Deployment ns=cmapi;;
    pod/cmapi-np-target) kind=Pod ns=cmapi;;
    cluster/cmapi-db) api=postgresql.cnpg.io/v1 kind=Cluster ns=cmapi;;
    persistentvolume/pv-1) kind=PersistentVolume;;
    service/cmapi-*) kind=Service ns=cmapi;;
    configmap/cmapi-*) kind=ConfigMap ns=cmapi;;
    networkpolicy/cmapi-*) api=networking.k8s.io/v1 kind=NetworkPolicy ns=cmapi;;
    route/cmapi|route/cmapi-mockup) api=route.openshift.io/v1 kind=Route ns=cmapi;;
    imagestream/cmapi|imagestream/cmapi-portal) api=image.openshift.io/v1 kind=ImageStream ns=cmapi;;
    servicemonitor/cmapi-*) api=monitoring.coreos.com/v1 kind=ServiceMonitor ns=cmapi;;
    prometheusrule/cmapi) api=monitoring.coreos.com/v1 kind=PrometheusRule ns=cmapi;;
    persesdashboard/cmapi-*) api=perses.dev/v1alpha2 kind=PersesDashboard ns=cmapi;;
    persesdatasource/cmapi-thanos) api=perses.dev/v1alpha2 kind=PersesDatasource ns=cmapi;;
    role/cmapi-issuer-renew|role/cmapi-reader-renew|role/cmapi-reader-thanos-route|role/cmapi-reader-grant-check) api=rbac.authorization.k8s.io/v1 kind=Role;;
    rolebinding/cmapi-issuer-renew|rolebinding/cmapi-reader-renew|rolebinding/cmapi-reader-thanos-route|rolebinding/cmapi-reader-grant-check|rolebinding/cmapi-reader-metrics-api)
      api=rbac.authorization.k8s.io/v1 kind=RoleBinding;;
    serviceaccount/cmapi-issuer|serviceaccount/cmapi-reader) kind=ServiceAccount;;
    validatingadmissionpolicy/cmapi-issuer-declared-only|validatingadmissionpolicy/cmapi-deliverer-managed-only) api=admissionregistration.k8s.io/v1 kind=ValidatingAdmissionPolicy;;
    validatingadmissionpolicybinding/cmapi-issuer-declared-only|validatingadmissionpolicybinding/cmapi-deliverer-managed-only) api=admissionregistration.k8s.io/v1 kind=ValidatingAdmissionPolicyBinding;;
    namespace/cmapi-imports|namespace/cmapi-system|namespace/cmapi-np-probe) kind=Namespace;;
    *) return 1;;
  esac
  uid=uid-$1-$2
  case " ${STUB_RESTORED:-} " in *" $1/$2 "*) uid=$uid-restored;; esac
  case " ${STUB_REPLACED:-} " in *" $1/$2 "*) [ ! -e "$ARGV_LOG.read-$1-$2" ] || { uid=$uid-again; version=$((version + 100)); };; esac
  HUB_UID=$uid HUB_VERSION=$version   # for the callers that need these two alone
  printf '{"apiVersion":"%s","kind":"%s","metadata":{"name":"%s",%s"uid":"%s","resourceVersion":"%s","labels":%s,"annotations":%s}%s}\n' \
    "$api" "$kind" "$2" "${ns:+\"namespace\":\"$ns\",}" "$uid" "$version" "$labels" "$annotations" \
    "$([ "$kind" != Secret ] || printf ',"data":{"token":"%s"}' "$(printf '%s' "$OLD_TOKEN" | base64)")" >"$ARGV_LOG.obj"
}
# written <document>: an import's write as the API takes it: a 409 when its resourceVersion is not the stored one, or for a create over
# one there. The document goes by stdin, never an argument.
written() {
  local name sent stored=
  name=$(printf '%s' "$1" | python3 -c 'import json,sys; print(json.load(sys.stdin)["metadata"]["name"])')
  sent=$(printf '%s' "$1" | python3 -c 'import json,sys; print(json.load(sys.stdin)["metadata"].get("resourceVersion", ""))')
  ! hub secret "$name" || stored=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["metadata"]["resourceVersion"])' "$ARGV_LOG.obj")
  [ "$sent" = "$stored" ] || { echo "Error from server (Conflict): the object has been modified" >&2; return 1; }
}
# A credential in its environment fails the call (env-check).
# shellcheck source=/dev/null
. "$FORMS_SH"
# shellcheck source=/dev/null
. "$ENV_CHECK"
# verbose_body <value>: with STUB_VERBOSE, what an oc at -v=9 logs on stderr for a Secret or a TokenRequest: the body, the value in it.
verbose_body() { [ -z "${STUB_VERBOSE:-}" ] || echo "I1208 request.go] Response Body: {\"data\":{\"value\":\"$1\"}}" >&2; }
if [ -n "${STUB_RELEASE:-}" ]; then
  case "$s" in
    whoami) echo admin; exit 0;;
    "get ns cmapi") exit 1;;
    "get ns cmapi --ignore-not-found -o name"|"create ns cmapi") exit 0;;
    "create ns cmapi -o jsonpath={.metadata.uid}") echo uid-namespace-cmapi; exit 0;;
    "get istag "*" -o jsonpath="*) printf 'sha256:%064d' 0; exit 0;;
    "get istag "*) exit 1;;
    "exec -n cmapi deploy/cmapi-api "*) git rev-parse --short=10 HEAD; exit;;
    "rollout status "*) exit 0;;
    # The conditions of a hook Job that are True, as the release's wait reads them: Complete, or Failed with STUB_JOB_STATE.
    "get job "*" -o jsonpath={.status.conditions"*) echo "${STUB_JOB_STATE:-Complete}"; exit 0;;
    "get job "*)
      if [ "${STUB_SCENARIO:-}" != foreign-job ] && [ ! -e "$ARGV_LOG.job-$3" ]; then exit 0; fi;;
    # The release's creates carry Helm's field manager, and each is then handed over: the object's metadata shows the create's
    # entry (helm, Update) until a patch at the version read made it (helm, Apply). Each patch sent is logged by its object.
    # STUB_THERE=<kind>/<name>: that object is there before the run, as the Deployment is. STUB_CONFLICTS=N: the API server answers the
    # Namespace's first N patches with a 409. STUB_SCENARIO=handover-refused refuses every patch, and replaced makes the Namespace
    # another object, with another uid, at its first patch.
    "get -f - --ignore-not-found -o name"|"create --field-manager=helm -f - -o jsonpath={.metadata.uid}"|"get -f - --show-managed-fields -o jsonpath={.items[0].metadata}"|"patch -f - --type=json -p "*" -o name")
      verbose_body "$SECRETVAL"
      python3 -c '
import json, os, sys
doc = json.load(sys.stdin)
kind, meta = doc["kind"], doc["metadata"]
name, obj = meta["name"], kind.lower() + "/" + meta["name"]
case = os.getenv("STUB_SCENARIO")
log = open(os.environ["ARGV_LOG"], "a+")
log.seek(0)
lines = log.read().splitlines()
patches = lines.count("oc-patch " + obj)
there = kind == "Deployment" or obj == os.getenv("STUB_THERE")
if "--show-managed-fields" in sys.argv:
    uid = "uid-" + obj.replace("/", "-")
    if case == "replaced" and kind == "Namespace" and patches: uid += "-replaced"
    operation = "Apply" if "oc-handed " + obj in lines else "Update"
    print(json.dumps({"uid": uid, "resourceVersion": str(7 + patches), "managedFields": [{"manager": "helm", "operation": operation, "fieldsV1": {}}]}))
elif sys.argv[1] == "patch":
    log.write("oc-patch " + obj + "\n")
    if case == "handover-refused": sys.exit("Error from server (Forbidden): " + obj + " is forbidden: " + os.environ["SECRETVAL"])
    conflicts = 1 if case == "replaced" else int(os.getenv("STUB_CONFLICTS", "0"))
    if kind == "Namespace" and patches < conflicts: sys.exit("Error from server (Conflict): the object has been modified")
    fields, version = json.loads(sys.argv[sys.argv.index("-p") + 1])
    entry, = fields["value"]
    if (entry["manager"], entry["operation"], version["value"]) != ("helm", "Apply", str(7 + patches)): sys.exit(1)
    log.write("oc-handed " + obj + "\n")
elif sys.argv[1] == "get":
    if there: print(obj)
    if kind == "Secret" and case == "denied": sys.exit(1)
else:
    if there or (kind == "Secret" and case == "conflict"): sys.exit(1)
    if kind == "Job": open(os.environ["ARGV_LOG"] + ".job-" + name, "w").close()
    elif meta["annotations"]["meta.helm.sh/release-name"] != "cmapi": sys.exit(1)
    if kind != "Secret" or case != "empty-uid": print("uid-" + obj.replace("/", "-"))
' "$@"; exit;;
  esac
fi
case "$s" in
  "whoami --show-server") echo "${STUB_SERVER:-https://api.crc.testing:6443}"; exit 0;;
  "get secret cmapi-cluster-crc -n cmapi-imports "*|"get secret cmapi-issuer-crc -n cmapi-imports "*|"get clusterrole "*|"get clusterrolebinding "*|"get role "*|"get rolebinding "*|"get serviceaccount "*|"get validatingadmissionpolicy "*|"get validatingadmissionpolicybinding "*|"get namespace cmapi-imports "*|"get namespace cmapi-system "*)
    # STUB_VERBOSE: an oc at -v=9, whose client logs each response body on stderr (client-go rest/request.go): a Secret's holds its token.
    [ "$2" != secret ] || [ -z "${STUB_VERBOSE:-}" ] || echo "I1208 request.go] Response Body: {\"data\":{\"token\":\"$OLD_TOKEN\"}}" >&2
    if ! hub "$2" "$3"; then case "$s" in *--ignore-not-found*) exit 0;; esac; echo "Error from server (NotFound): $2 \"$3\" not found" >&2; exit 1; fi
    : >"$ARGV_LOG.read-$2-$3"; render "$ARGV_LOG.obj" "${*: -1}"; exit;;
  # receipts.sh's read of any other object's uid and version (#1044), a Secret's with a verbose client's log of its body.
  "get "*" --ignore-not-found -o jsonpath={.metadata.uid}|{.metadata.resourceVersion}")
    [ "$2" != secret ] || [ -z "${STUB_VERBOSE:-}" ] || echo "I1208 request.go] Response Body: {\"data\":{\"token\":\"$OLD_TOKEN\"}}" >&2
    hub "$2" "$3" || exit 0
    : >"$ARGV_LOG.read-${2%%.*}-$3"; printf '%s|%s' "$HUB_UID" "$HUB_VERSION"; exit 0;;
  # A delete with DeleteOptions preconditions: 409 unless the uid and the version are the stored ones.
  "delete --raw "*" -f -")
    body=$(cat); path=$3; name=${path##*/}
    # The kind is the path's plural, in the singular: /api/v1/namespaces/cmapi/secrets/x is a secret, /api/v1/namespaces/x a namespace.
    plural=${path%/*}; plural=${plural##*/}
    case "$plural" in
      validatingadmissionpolicies) kind=validatingadmissionpolicy;;
      networkpolicies) kind=networkpolicy;;
      *s) kind=${plural%s};;
      *) echo "stub oc: unhandled raw delete $path" >&2; exit 3;;
    esac
    # A delete answers with the deleted object, which a verbose client logs: a Secret's holds its values.
    [ "$kind" != secret ] || [ -z "${STUB_VERBOSE:-}" ] || echo "I1208 request.go] Response Body: {\"data\":{\"token\":\"$OLD_TOKEN\"}}" >&2
    hub "$kind" "$name" || { echo "Error from server (NotFound)" >&2; exit 1; }
    # The body is DeleteOptions with the stored uid and version as its preconditions, and Background propagation, as oc delete
    # sends it (without it a batch/v1 Job's pods are left behind), and nothing else.
    [ "$body" = "{\"apiVersion\":\"meta.k8s.io/v1\",\"kind\":\"DeleteOptions\",\"propagationPolicy\":\"Background\",\"preconditions\":{\"uid\":\"$HUB_UID\",\"resourceVersion\":\"$HUB_VERSION\"}}" ] ||
      { echo "Error from server (Conflict): Operation cannot be fulfilled: Precondition failed" >&2; exit 1; }
    : >"$ARGV_LOG.gone-$kind-$name"; printf 'oc-deleted %s/%s\n' "$kind" "$name" >>"$ARGV_LOG"; exit 0;;
  "wait --for=delete "*" --timeout=300s"|"wait --for=delete pvc/cmapi-db-1 -n cmapi --timeout=120s") exit 0;;
  "get secret keycloak-tls -n keycloak -o jsonpath={.data.ca\.crt}") verbose_body "$SECRETVAL"; base64 <"$STUB_CA"; exit 0;;
  "get cm default-ingress-cert"*) cat "$STUB_INGRESS"; exit 0;;
  # crc-image.sh (#545): the pull secret's type, GHCR's answer through the cluster's importer, the import, and the image stream tag. Each answer
  # is the object the API returns, rendered with the script's own output template by a real kubectl, offline, so a wrong path in the script fails here.
  "get secret cmapi-ghcr-pull -n cmapi --ignore-not-found -o jsonpath={.type}") verbose_body "$SECRETVAL"; [ -n "${STUB_NO_PULL_SECRET:-}" ] || printf '%s' "${STUB_PULL_SECRET_TYPE:-kubernetes.io/dockerconfigjson}"; exit 0;;
  # The proof's SubjectAccessReviews for the reader's Thanos grants (#310): each allowed by cmapi's own RoleBinding. The same API resource is refused
  # in another namespace. A review that names system:authenticated is allowed by a binding to everyone, as on CRC, so it proves nothing.
  "create -o go-template={{if .status.evaluationError}}inconclusive{{else}}{{.status.allowed}} {{.status.reason}}{{end}} -f -") body=$(cat); printf '%s\n' "$body" >>"$ARGV_LOG.sar"
    case "$body" in *system:authenticated*) printf 'true RBAC: allowed by ClusterRoleBinding "everyone"'; exit 0;; esac
    case "$body" in
      *'"name":"thanos-querier"'*) printf '%s' "${STUB_SAR_ROUTE-true RBAC: allowed by RoleBinding \"cmapi-reader-thanos-route/openshift-monitoring\" of Role \"cmapi-reader-thanos-route\" to ServiceAccount \"cmapi-reader/cmapi-system\"}";;
      *'"namespace":"openshift-user-workload-monitoring","group":"monitoring.coreos.com","resource":"prometheuses","subresource":"api","name":"k8s"'*) printf '%s' "${STUB_SAR_UWM-false }";;
      *'"namespace":"openshift-monitoring","group":"monitoring.coreos.com","resource":"prometheuses","subresource":"api","name":"k8s"'*) printf '%s' "${STUB_SAR_API-true RBAC: allowed by RoleBinding \"cmapi-reader-metrics-api/openshift-monitoring\" of Role \"cluster-monitoring-metrics-api\" to ServiceAccount \"cmapi-reader/cmapi-system\"}";;
      *'"resource":"localsubjectaccessreviews"'*) printf '%s' "${STUB_SAR_CHECK-true RBAC: allowed by RoleBinding \"cmapi-reader-grant-check/openshift-monitoring\" of Role \"cmapi-reader-grant-check\" to ServiceAccount \"cmapi-reader/cmapi-system\"}";;
      *) echo "stub oc: unhandled review $body" >&2; exit 3;;
    esac; exit 0;;
  "create token cmapi-reader -n cmapi-system --duration=10m") verbose_body "reader.$TOKEN"; printf 'reader.%s\n' "$TOKEN"; exit 0;;
  "create -f - -o jsonpath="*|"create -f - -o go-template="*) [ -z "${STUB_CREATE_ERROR:-}" ] || { echo "$STUB_CREATE_ERROR" >&2; exit 1; }; python3 "$STUB_IMAGES_PY" isi >"$ARGV_LOG.response" || exit 1; render "$ARGV_LOG.response" "${*: -1}"; exit;;
  "import-image cmapi:sha-"*|"import-image cmapi-portal:sha-"*) [ "${STUB_IMPORT_RC:-0}" = 0 ] || { echo "error: tag failed: ${STUB_REGISTRY_ERROR:-stub}" >&2; exit "$STUB_IMPORT_RC"; }
    printf '%s\n' "$@" >"$ARGV_LOG.imported"; echo "imagestream.image.openshift.io/stub imported"; exit 0;;
  "get istag cmapi:sha-"*|"get istag cmapi-portal:sha-"*)
    if python3 "$STUB_IMAGES_PY" istag "$3" >"$ARGV_LOG.response"; then render "$ARGV_LOG.response" "${*: -1}"; exit; fi
    case "$s" in *--ignore-not-found*) exit 0;; esac; echo "Error from server (NotFound): imagestreamtags.image.openshift.io \"${3%% *}\" not found" >&2; exit 1;;
  "get route thanos-querier"*) printf 'thanos.stub'; exit 0;;
  "whoami -t") printf '%s\n' "$TOKEN"; exit 0;;
  "get configmap kube-root-ca.crt"*) cat "$STUB_CA"; exit 0;;
  "create token cmapi-reader -n cmapi-system --duration=168h"|"create token cmapi-reader -n cmapi-system --duration=1h")
    life=604800; [ "${*: -1}" = "--duration=1h" ] && life=3600
    [ -z "${STUB_NO_TOKEN:-}" ] || exit 1
    issued=$(date +%s)
    payload=$(printf '{"sub":"system:serviceaccount:cmapi-system:cmapi-reader","iat":%s,"exp":%s}' "$issued" "$((issued + life))" | base64 | tr -d '=\n' | tr '+/' '-_')
    forms "stub.$payload.$TOKEN" >>"$ARGV_LOG.forms"; printf 'stub.%s.%s\n' "$payload" "$TOKEN" | tee -a "$ARGV_LOG.issued"; exit 0;;
  "apply --server-side --field-manager=crc-reader-import.sh --force-conflicts -f -"|"create --field-manager=crc-reader-import.sh -f - -o jsonpath={.metadata.uid}")
    doc=$(cat); written "$doc" || exit 1; printf '%s\n' "$doc" >"$ARGV_LOG.applied"; [ "$1" != create ] || printf 'uid-secret-cmapi-cluster-crc'; exit 0;;
  # The token issuer's import (#895): none yet unless STUB_ISSUER_VERSION, so the first is created. STUB_ISSUER_SUBJECT: the cluster
  # hands back another ServiceAccount's token, the reader's for one.
  "create token cmapi-issuer -n cmapi-system --duration=168h"|"create token cmapi-issuer -n cmapi-system --duration=1h")
    life=604800; [ "${*: -1}" = "--duration=1h" ] && life=3600
    [ -z "${STUB_NO_ISSUER_TOKEN:-}" ] || { echo 'error: serviceaccounts "cmapi-issuer" not found' >&2; exit 1; }
    issued=$(date +%s)
    payload=$(printf '{"sub":"%s","iat":%s,"exp":%s}' "${STUB_ISSUER_SUBJECT:-system:serviceaccount:cmapi-system:cmapi-issuer}" "$issued" "$((issued + life))" | base64 | tr -d '=\n' | tr '+/' '-_')
    forms "stub.$payload.$TOKEN" >>"$ARGV_LOG.forms"; printf 'stub.%s.%s\n' "$payload" "$TOKEN" | tee -a "$ARGV_LOG.issued"; exit 0;;
  "apply --server-side --field-manager=crc-issuer-import.sh --force-conflicts -f -"|"create --field-manager=crc-issuer-import.sh -f - -o jsonpath={.metadata.uid}")
    doc=$(cat); written "$doc" || exit 1; printf '%s\n' "$doc" >"$ARGV_LOG.issuer"; [ "$1" != create ] || printf 'uid-secret-cmapi-issuer-crc'; exit 0;;
  "get pod postgres-0 -n keycloak -o json") cat <<'J'
{"spec":{"containers":[{"name":"postgres","image":"registry.redhat.io/rhel9/postgresql-16:latest","resources":{"limits":{"memory":"512Mi"}},"env":[{"name":"POSTGRESQL_USER","valueFrom":{"secretKeyRef":{"name":"keycloak-db","key":"user"}}},{"name":"POSTGRESQL_PASSWORD","value":"literal-value-never-to-be-seen"}]}]}}
J
    exit 0;;
  "get pod postgres-0 -n keycloak -o jsonpath"*) printf '512Mi'; exit 0;;
  "adm top pod postgres-0"*) echo "postgres-0 5m ${STUB_DB_USED:-100Mi}"; exit 0;;
  "exec postgres-0"*"select current_setting"*) echo "${STUB_DB_SLOTS:-40}"; exit 0;;
  "exec postgres-0"*"select count(*) from realm"*) echo "${STUB_LIVE_REALMS:-6}"; exit 0;;
  "exec postgres-0"*"pg_dump"*) [ -n "${STUB_DUMP_FAIL:-}" ] && { printf 'PGDMP-part'; echo "pg_dump: error: connection lost" >&2; exit 1; }; [ -n "${STUB_DUMP_EMPTY:-}" ] && exit 0; printf 'PGDMP%s' "$DUMP_MARK"; exit 0;;
  "exec -i postgres-0"*"--list"*) cat >/dev/null; [ -n "${STUB_LIST_FAIL:-}" ] && exit 1; echo 90; exit 0;;
  "exec -i postgres-0"*"-t realm"*) cat >/dev/null; echo "${STUB_DUMP_REALMS:-6}"; exit 0;;
  "exec -i postgres-0"*"pg_restore -f /dev/null"*) cat >/dev/null; [ -n "${STUB_READ_FAIL:-}" ] && { echo "pg_restore: error: could not read from input file: end of file" >&2; exit 1; }; exit 0;;
  "get secret cmapi-keycloak -n cmapi -o jsonpath"*) [ -z "${STUB_VERBOSE:-}" ] || echo "I1208 request.go] Response Body: {\"data\":{\"realmAdminClientSecret\":\"$SECRETVAL\"}}" >&2
    printf '%s' "$SECRETVAL" | base64; exit 0;;
  # The database's claim, <owner's uid>|<its uid>|<its PV>, and the PV, <its claim's uid>/<phase>|<uid>|<version>. In the old form
  # of the two reads (before #1044) they answer as they did then.
  "get pvc cmapi-db-1 -n cmapi --ignore-not-found -o jsonpath={.spec.volumeName}") printf 'pv-1'; exit 0;;
  # STUB_NO_PVC: no claim at all. STUB_PVC_VOLUME: the claim's volumeName, empty for a claim not bound yet.
  "get pvc cmapi-db-1"*) [ -n "${STUB_NO_PVC:-}" ] || printf '%s|uid-pvc-cmapi-db-1|%s' "${STUB_PVC_OWNER:-uid-cluster-cmapi-db}" "${STUB_PVC_VOLUME-pv-1}"; exit 0;;
  "get pv  "*) echo "error: arguments in resource/name form must have a single resource and name" >&2; exit 1;;
  "get pv pv-1 -o jsonpath={.spec.claimRef.namespace}/{.spec.claimRef.name}/{.status.phase}") printf '%s' "${STUB_PV_OLD_WHO:-cmapi/cmapi-db-1/Released}"; exit 0;;
  "get pv pv-1"*) [ -z "${STUB_PV_GONE:-}" ] || exit 0; printf '%s|uid-persistentvolume-pv-1|5' "${STUB_PV_WHO:-uid-pvc-cmapi-db-1/Released}"; exit 0;;
  # The proof's containment checks (#157): server dry runs as the worker, refused by cmapi-deliverer-managed-only unless labelled managed.
  "apply --server-side --dry-run=server --field-manager=cmapi-wave1 --as=system:serviceaccount:cmapi:cmapi-worker -f -")
    case "$(cat)" in
      *'cmapi.net/managed: "true"'*) exit "${STUB_MANAGED_RC:-0}";;
      *) echo "${STUB_UNMANAGED_ERR-The namespaces \"cmapi-proof-unmanaged\" is invalid: : ValidatingAdmissionPolicy 'cmapi-deliverer-managed-only' with binding 'cmapi-deliverer-managed-only' denied request: cmapi-deliverer may only touch namespaces labelled cmapi.net/managed=true}" >&2; exit "${STUB_UNMANAGED_RC:-1}";;
    esac;;
  "label namespace default "*"--as=system:serviceaccount:cmapi:cmapi-worker"*)
    echo "${STUB_DEFAULT_ERR-Error from server (Invalid): namespaces \"default\" is invalid: : ValidatingAdmissionPolicy 'cmapi-deliverer-managed-only' denied request: cmapi-deliverer may only touch namespaces labelled cmapi.net/managed=true}" >&2; exit "${STUB_DEFAULT_RC:-1}";;
  "get namespaces -l cmapi.net/managed=true -o name") printf '%s' "${STUB_MANAGED_LEFT:-}"; exit 0;;
  "get namespace abc-proof-plan-dev --ignore-not-found -o name") printf '%s' "${STUB_PLAN_NS:-}"; exit 0;;
  # A delete answers with the deleted object, a Secret's values with it, which a verbose client logs.
  "delete secret "*) verbose_body "$SECRETVAL"; exit 0;;
  # The proof's namespace and control pod (#1044): each create answers with the uid the proof records. STUB_FOREIGN_PROBE: a
  # namespace of that name is there already, someone else's, so the create is refused.
  "create namespace cmapi-np-probe"*) [ -z "${STUB_FOREIGN_PROBE:-}" ] || { echo 'Error from server (AlreadyExists): namespaces "cmapi-np-probe" already exists' >&2; exit 1; }
    case "$s" in *"-o jsonpath={.metadata.uid}") printf 'uid-namespace-cmapi-np-probe';; esac; exit 0;;
  "run cmapi-np-target -n cmapi "*) case "$s" in *"-o jsonpath={.metadata.uid}") printf 'uid-pod-cmapi-np-target';; esac; exit 0;;
  # crc-image.sh's image stream (#1044): there only with STUB_STREAM; its create answers with the uid.
  "get imagestream.image.openshift.io "*" -n cmapi --ignore-not-found -o name") [ -z "${STUB_STREAM:-}" ] || echo "imagestream.image.openshift.io/$3"; exit 0;;
  "create imagestream "*" -n cmapi -o jsonpath={.metadata.uid}") printf 'uid-imagestream-%s' "$3"; exit 0;;
  # The owner's own objects in cmapi, made by hand: there only with STUB_OWNERS.
  "get secret cmapi-git"*" -n cmapi --ignore-not-found -o name"|"get configmap cmapi-git-bot-known-hosts -n cmapi --ignore-not-found -o name")
    [ -z "${STUB_OWNERS_FORBIDDEN:-}" ] || { echo "Error from server (Forbidden)" >&2; exit 1; }
    [ -z "${STUB_OWNERS:-}" ] || echo "$2/$3"; exit 0;;
  delete*|label*|"run np-probe"*|"wait pod/np-probe"*|"wait pod/cmapi-np-target -n cmapi "*) exit 0;;
  "get pods -n cmapi -o json") python3 -c 'import json,os
img=os.environ.get("STUB_IMAGE_ID","sha256:aaaa"); portal=os.environ.get("STUB_PORTAL_IMAGE_ID","sha256:pppp"); scc=os.environ.get("STUB_SCC","restricted-v2"); r=int(os.environ.get("STUB_RESTARTS","0")); start=os.environ.get("STUB_START","2026-11-06T10:00:00Z")
# Each container as the kubelet reports it: running since its last (re-)start, and the last termination once it has restarted. STUB_NOT_READY names a pod whose Ready is False.
def pod(n,c,i,t=start,rc=r,running=None,last=None):
    cs={"name":c,"restartCount":rc,"imageID":"x@"+i,"state":{"running":{"startedAt":running or t}} if running!="" else {"waiting":{"reason":"CrashLoopBackOff"}}}
    if last: cs["lastState"]={"terminated":{"exitCode":0,"finishedAt":last,"reason":"Completed","startedAt":t}}
    ready="False" if n==os.environ.get("STUB_NOT_READY") else "True"
    st={"phase":"Running","startTime":t,"conditions":[{"type":"Ready","status":ready}],"containerStatuses":[cs]}
    # The api and the worker run migrate first, as on CRC; STUB_MIGRATE_RESTARTS and STUB_MIGRATE_STARTED are its count and its last run.
    if c in ("api","worker"): st["initContainerStatuses"]=[{"name":"migrate","restartCount":int(os.environ.get("STUB_MIGRATE_RESTARTS","0")),"state":{"terminated":{"exitCode":0,"reason":"Completed","startedAt":os.environ.get("STUB_MIGRATE_STARTED",t),"finishedAt":os.environ.get("STUB_MIGRATE_STARTED",t)}}}]
    return {"metadata":{"name":n,"labels":{"app.kubernetes.io/component":c},"annotations":{"openshift.io/scc":scc}},"spec":{"containers":[{}]},"status":st}
# The CloudNativePG instance, labelled as on CRC (component database), which no step of docs/13 recreates (#425).
db_rc=int(os.environ.get("STUB_CMAPI_DB_RESTARTS",r))
db=pod("cmapi-db-1","database","sha256:dddd",rc=db_rc,running=os.environ.get("STUB_CMAPI_DB_RUNNING"),last=os.environ.get("STUB_CMAPI_DB_LAST","2026-11-06T09:44:56Z") if db_rc else None)
items=[pod("a","api",img),pod("w","worker",img),db]+([] if os.environ.get("STUB_NO_PORTAL") else [pod("p","portal",portal,os.environ.get("STUB_PORTAL_START",start))])
print(json.dumps({"items":items}))'; exit 0;;
  "get networkpolicy cmapi-metrics"*|"get networkpolicy cmapi-front-door"*) case "$*" in *"${STUB_NP_GONE:-none}"*) echo "Error from server (NotFound)" >&2; exit 1;; esac; printf '2026-11-06T09:00:00Z'; exit 0;;
  "get pod cmapi-np-target -n cmapi -o jsonpath"*) printf '%s' "${STUB_TARGET_IP-10.0.0.9}"; exit 0;;
  "exec np-probe"*"http://10.0.0.9:8080/"*) exit "${STUB_CONTROL_RC:-0}";;
  "exec np-probe"*"cmapi-api.cmapi.svc"*) : >"$ARGV_LOG.probed"; echo "${STUB_BLOCK_ERR-wget: download timed out}" >&2; exit "${STUB_BLOCK_RC:-1}";;
  "exec np-probe"*"cmapi-portal.cmapi.svc"*) : >"$ARGV_LOG.probed"; echo "${STUB_FRONT_BLOCK_ERR-wget: download timed out}" >&2; exit "${STUB_FRONT_BLOCK_RC:-1}";;
  "get secret cmapi-test-users"*) printf '%s' "$SECRETVAL" | base64; exit 0;;
  "get secret cmapi-ldap-test-users"*) verbose_body "$SECRETVAL"; case "$s" in *"${STUB_NO_PASSWORD:-none}"*) exit 0;; esac; printf '%s' "$SECRETVAL" | base64; exit 0;;
  "get pods -n ldap-testing --no-headers") echo "openldap-server-1 1/1 Running 0 1d"; exit 0;;
  # A measurement reads "a" until the script has deleted in LDAP, and STUB_LDAP_AFTER from then on: the directory moving while the removal runs. The rollback
  # measures three times (its check before any delete, then before and after the removal), so "the first read" no longer tells the two sides apart.
  # The identities script's programs, told apart by what they run. Its real behaviour is deploy/tests/ldap-identities-test.sh, on a real server: here, only what the rollback gives it.
  "exec -i -n ldap-testing"*'printf %s "$LDAP_BASE_DN"'*) printf 'dc=ephico2real,dc=com'; exit 0;;
  "exec -i -n ldap-testing"*"sha256sum"*) cat >/dev/null; o=a; [ ! -s "$ARGV_LOG.ldap-deleted" ] || o=${STUB_LDAP_AFTER:-a}; printf 'others=%s\ngate=g\nidp=2\nidp_cmapi=0\n' "$o"; exit 0;;
  "exec -i -n ldap-testing"*"ldapdelete"*) cat >>"$ARGV_LOG.ldap-deleted"; exit 0;;
  "exec -i -n ldap-testing"*'echo "stranger $dn"'*) sed -n 's/^dn: /same /p'; exit 0;;
  "exec -i -n ldap-testing"*) cat; exit 0;;
  "delete secret cmapi-ldap-test-users"*) exit 0;;
  # The reader's list of Kyverno's reports in every namespace (#387), before the wide checks that must answer no.
  "auth can-i list "*"policyreports.wgpolicyk8s.io --all-namespaces --as=system:serviceaccount:cmapi-system:cmapi-reader") echo "${STUB_READER_REPORTS:-yes}"; exit 0;;
  "auth can-i"*"--all-namespaces"*) echo "${STUB_READER_WIDE:-no}"; exit 0;;
  # The adoption plan's count of ServiceAccounts and RoleBindings (#748).
  "auth can-i list serviceaccounts --as=system:serviceaccount:cmapi-system:cmapi-reader"|"auth can-i list rolebindings.rbac.authorization.k8s.io --as=system:serviceaccount:cmapi-system:cmapi-reader") echo "${STUB_READER_ADOPTION:-yes}"; exit 0;;
  "auth can-i"*"cmapi-reader"*) echo yes; exit 0;;
  "auth can-i"*) echo "${STUB_WRITER:-no}"; exit 0;;
  # CNPG's peer map on OpenShift: the pod's arbitrary UID signs in as a mapped role, never one named after itself. The read needs
  # pg_monitor, not a superuser, so only the monitoring role answers here (#278).
  "exec cmapi-db-1"*"psql -U cnpg_metrics_exporter "*) echo "${STUB_SSL:-3|0}"; exit 0;;
  "exec cmapi-db-1"*) echo 'psql: error: FATAL:  Peer authentication failed for user "1000720000"' >&2; exit 2;;
  "exec deploy/cmapi-"*) echo "${STUB_SSLMODE:-verify-full}"; exit "${STUB_SSLMODE_RC:-0}";;
  # Discovery as the reader (#387): the served groups, CRC's as measured on 2026-11-17 by default, and the Policies tab's group.
  "get --raw /apis --as=system:serviceaccount:cmapi-system:cmapi-reader")
    [ -z "${STUB_GROUPS_RC:-}" ] || { echo "Unable to connect to the server: EOF" >&2; exit "$STUB_GROUPS_RC"; }
    g='{"name":"apps","versions":[{"groupVersion":"apps/v1","version":"v1"}]},{"name":"wgpolicyk8s.io","versions":[{"groupVersion":"wgpolicyk8s.io/v1alpha2","version":"v1alpha2"}]}'
    printf '{"kind":"APIGroupList","groups":[%s]}\n' "${STUB_GROUPS-$g}"; exit 0;;
  "get --raw /apis/wgpolicyk8s.io/v1alpha2 --as=system:serviceaccount:cmapi-system:cmapi-reader")
    r='{"name":"clusterpolicyreports","kind":"ClusterPolicyReport"},{"name":"policyreports","kind":"PolicyReport"},{"name":"policyreports/status","kind":"PolicyReport"}'
    printf '{"kind":"APIResourceList","groupVersion":"wgpolicyk8s.io/v1alpha2","resources":[%s]}\n' "${STUB_REPORTS-$r}"; exit 0;;
esac
echo "stub oc: unhandled $s" >&2; exit 3
OC
# Nothing may build or push an image on this Mac (#545): each tool is a stub that records its call and does nothing, so a call is seen, never run.
for tool in podman skopeo docker buildah; do
  # shellcheck disable=SC2016  # "$*" and $ARGV_LOG are the stub's own, expanded when it runs
  printf '#!/usr/bin/env bash\nprintf "%s %%s\\n" "$*" >>"$ARGV_LOG"\nexit 0\n' "$tool" >"$W/bin/$tool"
done
# The registry's side of crc-image.sh, as the API returns it. isi: the ImageStreamImport (import: false) answered with GHCR's image, or the importer's
# NotFound or Unauthorized (openshift-apiserver importer.go). istag: the image stream tag, before the import (STUB_ISTAG digest|policy|label) or
# after it (the imported digest, unless STUB_REGISTRY_DIGEST; the policy the import asked for, unless STUB_IMPORT_POLICY); absent otherwise.
cat >"$W/images.py" <<'PY'
import json, os, subprocess, sys
log = os.environ["ARGV_LOG"]; e = os.environ.get
commit = subprocess.run(["git", "-C", os.environ["REPO"], "rev-parse", "--short=10", "HEAD"], capture_output=True, text=True).stdout.strip()
def image(digest, label):
    return {"metadata": {"name": digest}, "dockerImageMetadata": {"kind": "DockerImage", "apiVersion": "image.openshift.io/1.0", "Config": {"Labels": {"org.opencontainers.image.revision": label}}}}
if sys.argv[1] == "isi":
    req = json.load(sys.stdin); json.dump(req, open(log + ".isi", "w"))
    ref = req["spec"]["images"][0]["from"]["name"]; mode = e("STUB_GHCR", "found")
    if mode == "found":
        st = {"metadata": {}, "status": "Success"}; img = image(e("STUB_GHCR_DIGEST", os.environ["IMAGE_DIGEST"]), e("STUB_GHCR_LABEL", commit))
        img["dockerImageReference"] = ref.rsplit(":", 1)[0] + "@" + img["metadata"]["name"]
    elif mode == "missing":
        st = {"metadata": {}, "status": "Failure", "reason": "NotFound", "code": 404, "message": 'dockerimage.image.openshift.io "%s" not found' % ref}; img = None
    else:
        st = {"metadata": {}, "status": "Failure", "reason": "Unauthorized", "code": 401, "message": e("STUB_REGISTRY_ERROR", 'you may not have access to the container image "%s"' % ref)}; img = None
    req["status"] = {"images": [{"tag": "", "status": st, **({"image": img} if img else {})}]}
    json.dump(req, sys.stdout); raise SystemExit
name = sys.argv[2] if len(sys.argv) > 2 else "cmapi:sha-x"
if os.path.exists(log + ".imported"):
    args = open(log + ".imported").read().split("\n"); frm = next(a for a in args if a.startswith("--from=")); pol = next(a for a in args if a.startswith("--reference-policy="))
    digest, policy, label = e("STUB_REGISTRY_DIGEST", frm.rsplit("@", 1)[1]), e("STUB_IMPORT_POLICY", pol.split("=", 1)[1].capitalize()), e("STUB_LABEL", commit)
elif e("STUB_ISTAG"):
    digest, policy, label = e("STUB_ISTAG").split("|")
else:
    raise SystemExit(1)
obj = {"apiVersion": "image.openshift.io/v1", "kind": "ImageStreamTag", "metadata": {"name": name, "namespace": "cmapi"}, "image": image(digest, label)}
if policy: obj["tag"] = {"name": name.split(":")[1], "referencePolicy": {"type": policy}}
json.dump(obj, sys.stdout)
PY
export STUB_IMAGES_PY=$W/images.py
cat >"$W/bin/curl" <<'P'
#!/usr/bin/env bash
printf 'curl %s\n' "$*" >>"$ARGV_LOG"
# A credential in its environment fails the call, as oc's does (env-check).
# shellcheck source=/dev/null
. "$ENV_CHECK"
# STUB_REALM: Keycloak's two answers to the rollback's realm path, the realm admin's access token and the realm's delete.
if [ -n "${STUB_REALM:-}" ]; then
  # STUB_CURLRC: a ~/.curlrc that sets a trace, which writes what curl sends (the client secret, the token) to stderr here. curl
  # reads no curlrc when -q is its first argument (curl's manual, -q).
  if [ -n "${STUB_CURLRC:-}" ] && [ "${1:-}" != -q ]; then echo "== trace: $(cat)" >&2; else cat >/dev/null; fi
  case "$*" in
    *openid-connect/token*) printf '{"access_token":"%s"}' "$REALM_TOKEN"; exit 0;;
    *"-X DELETE "*/admin/realms/cmapi) printf 204; exit 0;;
  esac
fi
if [ -n "${STUB_PROOF:-}" ]; then
  # The proof's curl: by URL. Anything on stdin is what a token must travel on, and it is swallowed here.
  url=; code=; for a in "$@"; do case "$a" in http*) url=$a;; esac; done; case "$*" in *-w*) wants=1;; *) wants=;; esac
  STDIN_SEEN=; [ ! -p /dev/stdin ] || STDIN_SEEN=$(cat); export STDIN_SEEN
  # STUB_CURLRC, as above: without -q first, a traced call writes what it sent on stdin (#1152).
  [ -z "${STUB_CURLRC:-}" ] || [ "${1:-}" = -q ] || echo "== trace: $STDIN_SEEN" >&2
  case "$url" in
    # The front door: its own health, the API's paths through it, and the portal's page for any other path.
    */healthz) code=${STUB_HEALTHZ:-200}; case "$url" in http://*) code=302;; esac;;
    */api/v1/version) [ -n "$wants" ] || { printf '{"commit":"%s"}' "${STUB_COMMIT:-$(git -C "$REPO" rev-parse --short=10 HEAD)}"; exit 0; }
      code=${STUB_VERSION_CODE:-200}; [ ! -e "$ARGV_LOG.probed" ] || code=${STUB_AFTER:-$code};;
    */metrics) code=${STUB_METRICS:-200 text/html};;
    */readyz) code=${STUB_READYZ_PAGE:-200 text/html};;
    */) case "$*" in *"-D -"*) printf '%s' "${STUB_HEADERS-HTTP/1.1 200 OK
Strict-Transport-Security: max-age=63072000; includeSubDomains
X-Content-Type-Options: nosniff
Content-Security-Policy: default-src 'self'; script-src 'self'
}"; exit 0;; esac;;
    */api/v1/me) case "$*" in *--config*) printf '{"username":"%s","roles":%s}' "${STUB_ME:-cmapi-automation}" "${STUB_ME_ROLES:-[\"cmapi-automation\"]}"; exit 0;; *) code=401;; esac;;
    */portal.html) code=200;;
    */token) python3 "$STUB_TOKEN_PY"; exit 0;;
    # Without -w, the viewer's list: CRC and the kind cluster, each as cmapi's import check left it (#724).
    */api/v1/clusters) [ -n "$wants" ] || { printf '{"items":[%s]}' "${STUB_CLUSTERS-{\"clusterId\":\"CRC\",\"status\":\"connected\",\"findings\":[]\},{\"clusterId\":\"KIND_CMAPI_TEST\",\"status\":\"connected\",\"findings\":[\"usage: the cluster serves no monitoring.coreos.com/v1, so it has no OpenShift monitoring\"]\}}"; exit 0; }
      case "$STDIN_SEEN" in *cmapi.noaccess*) code=${STUB_NOACCESS:-403};; *) code=${STUB_VIEWER:-200};; esac;;
    # STUB_PLAN_SECONDS: how long the plan takes. curl's own -m decides, as the real one does: past it, curl's exit 28 (#275).
    */namespaces*) m=; prev=; for a in "$@"; do [ "$prev" = -m ] && m=$a; prev=$a; done
      if [ -n "${STUB_PLAN_SECONDS:-}" ] && [ -n "$m" ] && [ "$STUB_PLAN_SECONDS" -gt "$m" ]; then
        echo "curl: (28) Operation timed out after ${m}000 milliseconds with 0 bytes received" >&2; exit 28
      fi
      printf '%s\n%s' "${STUB_PLAN_BODY-{\"changes\":{\"clusters/CRC/namespaces/abc-proof-plan-dev/namespace.yaml\":\"+\"\}\}}" "${STUB_PLAN:-200}"; exit 0;;
    # Prometheus's answer: a series per target, each with its job label, as the ServiceMonitors make them (job is the Service's name).
    */api/v1/query*) api='{"metric":{"job":"cmapi-api"},"value":[0,"1"]}'; wrk='{"metric":{"job":"cmapi-worker"},"value":[0,"1"]}'; quotas='{"metric":{},"value":[0,"108"]}'
      case "$*" in
        *'count(kube_resourcequota)'*)
          case "$STDIN_SEEN" in *"reader.$TOKEN"*) ;; *) exit 22;; esac
          for arg in partial_response=false dedup=true timeout=10s; do
            case " $* " in *" --data-urlencode $arg "*) ;; *) exit 22;; esac
          done
          while [ "$1" != --cacert ]; do shift || exit 22; done
          cmp -s "$2" "$STUB_CA" || exit 60
          printf '{"status":"success","warnings":%s,"data":{"resultType":"vector","result":[%s]}}' "${STUB_WARNINGS-[]}" "${STUB_QUOTAS-$quotas}";;
        *cluster_token_expiry_seconds*' > bool 0'*) printf '{"data":{"result":[%s]}}' "${STUB_EXPIRY-$api,$wrk}";; *cluster_status*) printf '{"data":{"result":[%s]}}' "${STUB_CONNECTED-$api,$wrk}";; *) printf '{"data":{"result":[%s]}}' "${STUB_UP:-$api,$wrk}";; esac; exit 0;;
  esac
  [ -z "$wants" ] || printf '%s' "$code"; exit 0
fi
cat >/dev/null 2>&1 </dev/null
exit_code=${STUB_CURL_RC:-0}; [ "$exit_code" = 0 ] || exit "$exit_code"
out=; while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done; [ -z "$out" ] || : >"$out"; printf '%s' "${STUB_CURL_CODE:-200}"
P
printf '#!/bin/sh\nexit 0\n' >"$W/bin/tmutil"
# The token for whoever signed in: claims from the table, and $TOKEN in the signature, so a token on an argument is found. STUB_CLAIMS changes one claim of one user: uid:claim:json.
cat >"$W/token.py" <<'TOK'
import base64, json, os, urllib.parse
form = urllib.parse.parse_qs(os.environ.get("STDIN_SEEN", "")); user = form.get("username", ["service-account-cmapi-automation"])[0]
# The token endpoint takes client credentials. It refuses the password grant, unless STUB_PASSWORD_GRANT says that the realm still has it.
if form.get("grant_type") == ["password"] and not os.environ.get("STUB_PASSWORD_GRANT"):
    print('{"error":"unauthorized_client","error_description":"Client not allowed for direct access grants"}'); raise SystemExit
if form.get("grant_type") == ["password"]:
    print('{"error":"invalid_grant","error_description":"Invalid user credentials"}'); raise SystemExit
if user == os.environ.get("STUB_NO_SIGN_IN"):
    print('{"error":"invalid_grant"}'); raise SystemExit
claims = {"preferred_username": user}
for line in open(os.environ["REPO"] + "/examples/cmapi-sso/ldap/test-identities.tsv"):
    if line.startswith("#") or not line.strip(): continue
    uid, number, groups, roles = line.rstrip("\n").split("\t")
    if uid == user:
        claims = {"preferred_username": uid, "employee_id": number}
        if groups != "-": claims["groups"] = ["/cmapi/" + g for g in groups.split(",")]
        if roles != "-": claims["resource_access"] = {"cmapi-nonprod": {"roles": roles.split(",")}}
if os.environ.get("STUB_CLAIMS"):
    uid, name, value = os.environ["STUB_CLAIMS"].split(":", 2)
    if uid == user: claims[name] = json.loads(value)
enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
print(json.dumps({"access_token": ".".join([enc({"alg": "none"}), enc(claims), os.environ["TOKEN"] + "-" + user])}))
TOK
export STUB_TOKEN_PY=$W/token.py
# The stand-in for deploy/oidc-login.py: the token of --username, from the same table. The password comes on stdin and is swallowed here.
cat >"$W/bin/oidc-login-stub" <<'P'
#!/usr/bin/env bash
printf 'oidc-login %s\n' "$*" >>"$ARGV_LOG"
cat >/dev/null
user=; while [ $# -gt 0 ]; do [ "$1" = --username ] && user=$2; shift; done
STDIN_SEEN="grant_type=authorization_code&username=$user" python3 "$STUB_TOKEN_PY" | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(1) if "access_token" not in d else print(d["access_token"])'
P
export CMAPI_OIDC_LOGIN=$W/bin/oidc-login-stub
chmod +x "$W/bin/"*; export PATH="$W/bin:$PATH"
cd "$W/repo" || exit 1; git init -q .; git -c user.email=t@t -c user.name=t commit -q --allow-empty -m t; export REPO=$W/repo; mkdir -p cmapi; printf 'version = "0.2.0"\n' >cmapi/pyproject.toml
D=$W/repo/deploy; TRUST=$D/manifests/environments/crc/30-trust.yaml
# Fails closed: a list or a log it cannot read is a failure, never a clean scan.
no_secret() {
  local rc=0
  { [ -s "$ARGV_LOG.forms" ] && [ -e "$ARGV_LOG" ] && [ -e "$1" ]; } || { bad "$2: the leak check has nothing to read"; return; }
  grep -qF -f "$ARGV_LOG.forms" "$ARGV_LOG" "$1" || rc=$?
  case $rc in
    0) bad "$2: a credential reached an argument or the output";;
    1) ok "$2: no credential on an argument or in the output";;
    *) bad "$2: the leak check could not read its evidence (grep exit $rc)";;
  esac
}
run() { : >"$ARGV_LOG"; : >"$ARGV_LOG.ldap-deleted"; rm -f "$ARGV_LOG".gone-* "$ARGV_LOG".read-*; "$@" >"$W/out" 2>&1; echo $?; }

# crc-trust.sh
# The file in Git is what --write produces: its own bundle read back through a stub oc gives the same bytes, so --check and a later rotation mean the same file.
sed -n 's/^    //p' "$TRUST" >"$W/committed.pem"; cp "$TRUST" "$W/committed.yaml"
want "the committed bundle holds one CA, and it is not kind's" 1 "$(grep -c 'BEGIN CERTIFICATE' "$W/committed.pem")"
openssl x509 -in "$W/committed.pem" -noout -subject 2>/dev/null | grep -q 'CN *= *LDAP Enterprise Root CA' && ok "the committed CA is LDAP Enterprise Root CA" || bad "the committed CA: $(openssl x509 -in "$W/committed.pem" -noout -subject 2>&1)"
want "trust --write from the committed certificate" 0 "$(STUB_CA=$W/committed.pem run "$D/crc-trust.sh" --write)"
cmp -s "$TRUST" "$W/committed.yaml" && ok "30-trust.yaml is byte for byte what --write produces" || bad "30-trust.yaml differs from what --write produces"
# Under pipefail, "openssl | grep -q" can kill openssl with SIGPIPE when grep leaves early, and a real CA would be refused. This openssl goes on writing after the match.
mkdir "$W/noisy"; cat >"$W/noisy/openssl" <<NOISY
#!/usr/bin/env bash
$(command -v openssl) "\$@"; rc=\$?
case "\$*" in *-text*) head -c 2000000 /dev/zero | tr '\\0' x; exit \$?;; esac
exit \$rc
NOISY
chmod +x "$W/noisy/openssl"
want "a CA whose openssl goes on writing is still a CA" 0 "$(PATH="$W/noisy:$PATH" run "$D/crc-trust.sh" --write)"
want "trust --write" 0 "$(run "$D/crc-trust.sh" --write)"; grep -q 'BEGIN CERTIFICATE' "$TRUST" || bad "no certificate in the file"
# #1044: an oc at -v=9 logs the body of each Secret it reads on stderr; none of it reaches the output.
want "trust --write with a verbose oc" 0 "$(STUB_VERBOSE=1 run "$D/crc-trust.sh" --write)"; no_secret "$W/out" "#1044, crc-trust.sh, a verbose oc"
if grep -qE 'tls\.key|-o (yaml|json)( |$)' "$ARGV_LOG"; then bad "trust --write asked for more than ca.crt"; else ok "trust --write asks for ca.crt alone"; fi
grep -q 'name: cmapi-trust' "$TRUST" && [ "$(grep -c 'BEGIN CERTIFICATE' "$TRUST")" = 1 ] && ok "the file declares cmapi-trust" || bad "the trust file"
printf -- '-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n' >"$W/key.pem"
cp "$TRUST" "$W/keep"; want "trust --extra-ca refuses a private key" 1 "$(run "$D/crc-trust.sh" --write --extra-ca "$W/key.pem")"; cmp -s "$TRUST" "$W/keep" && ok "and the file stays" || bad "a refused --write changed the file"
want "trust --check passes" 0 "$(run "$D/crc-trust.sh" --check)"
if grep -q 'keycloak-tls' "$ARGV_LOG"; then bad "--check read the Secret"; else ok "--check reads no Secret"; fi
grep -q -- '--cacert' "$ARGV_LOG" && ok "--check verifies with the file" || bad "--check did not use --cacert"
want "trust --check: a failed handshake stops" 1 "$(STUB_CURL_RC=60 run "$D/crc-trust.sh" --check)"
want "trust --check: not 200 stops" 1 "$(STUB_CURL_CODE=503 run "$D/crc-trust.sh" --check)"
mkdir "$W/mac"; want "trust --mac-ca" 0 "$(run "$D/crc-trust.sh" --mac-ca "$W/mac/crc-ca.pem")"; cp "$W/mac/crc-ca.pem" "$W/mac.pem"; [ "$(grep -c 'BEGIN CERTIFICATE' "$W/mac.pem")" = 2 ] && ok "both CAs in the Mac's bundle" || bad "the Mac's bundle"
fp() { openssl x509 -in "$1" -noout -fingerprint -sha1; }
[ "$(fp "$W/mac/ingress-ca.pem")" = "$(fp "$W/ingress-ca.pem")" ] && ok "ingress-ca.pem is the ingress CA, though the bundle starts with the site's certificate" || bad "ingress-ca.pem: $(fp "$W/mac/ingress-ca.pem")"
[ "$(grep -c 'BEGIN CERTIFICATE' "$W/mac/keycloak-ca.pem")" = 1 ] && [ "$(grep -c 'BEGIN CERTIFICATE' "$W/mac/ingress-ca.pem")" = 1 ] && ok "one certificate in each file" || bad "a file holds more than one certificate"
if awk '/BEGIN/{c=""} {c=c $0 "\n"} /END/{printf "%s", c | "openssl x509 -noout -subject"; close("openssl x509 -noout -subject")}' "$W/mac.pem" | grep -q 'apps-crc.testing'; then bad "the site's certificate is in the Mac's bundle"; else ok "the site's certificate is nowhere in the Mac's bundle"; fi
openssl verify -CAfile "$W/mac.pem" "$W/leaf.pem" >/dev/null 2>&1 && ok "and the CA alone still verifies the site" || bad "the Mac's bundle no longer verifies the site"
mkdir "$W/mac3"; want "a CA whose openssl goes on writing is still a CA for --mac-ca" 0 "$(PATH="$W/noisy:$PATH" run "$D/crc-trust.sh" --mac-ca "$W/mac3/x.pem")"
mkdir "$W/mac2"; want "trust --mac-ca: a bundle with no CA stops" 1 "$(STUB_INGRESS=$W/leaf.pem run "$D/crc-trust.sh" --mac-ca "$W/mac2/x.pem")"; [ ! -e "$W/mac2/ingress-ca.pem" ] && ok "and writes no ingress-ca.pem" || bad "a leaf was written as the ingress CA"
cat "$W/ingress-ca.pem" "$W/ca.pem" >"$W/two-cas.pem"; want "trust --mac-ca: a bundle with two CAs stops: which to trust is not a guess" 1 "$(STUB_INGRESS=$W/two-cas.pem run "$D/crc-trust.sh" --mac-ca "$W/mac2/x.pem")"
# A trust file that also holds an external database's CA (--write --extra-ca, docs/12): --mac-ca still works, the keychain's file is Keycloak's, and the Mac's bundle keeps every CA the pods trust.
openssl req -x509 -newkey rsa:2048 -nodes -keyout /dev/null -out "$W/db-ca.pem" -subj "/CN=external-db-ca" -days 2 2>/dev/null
cp "$TRUST" "$W/keep-trust"; want "trust --write --extra-ca" 0 "$(run "$D/crc-trust.sh" --write --extra-ca "$W/db-ca.pem")"
mkdir "$W/mac4"; want "trust --mac-ca with an extra CA in the trust file" 0 "$(run "$D/crc-trust.sh" --mac-ca "$W/mac4/crc-ca.pem")"
[ -e "$W/mac4/keycloak-ca.pem" ] && [ "$(fp "$W/mac4/keycloak-ca.pem")" = "$(fp "$W/ca.pem")" ] && ok "keycloak-ca.pem is Keycloak's CA, not the extra one" || bad "keycloak-ca.pem with an extra CA in the trust file"
[ -e "$W/mac4/crc-ca.pem" ] && [ "$(grep -c 'BEGIN CERTIFICATE' "$W/mac4/crc-ca.pem")" = 3 ] && ok "the Mac's bundle holds Keycloak's, the extra one and the ingress CA" || bad "the Mac's bundle with an extra CA in the trust file"
cp "$W/keep-trust" "$TRUST"
if grep -rqE -- '(^|[^-])(-k |--insecure|--tls-verify=false)' "$D"/crc-*.sh; then bad "TLS verification off in a script"; else ok "no script turns TLS verification off"; fi

# crc-image.sh (#545): CI's image, imported by digest; nothing built or pushed from here.
irun() { rm -f "$ARGV_LOG.imported" "$ARGV_LOG.isi"; run "$@"; }
IMAGE_DIGEST=sha256:$(printf '%064d' 1); export IMAGE_DIGEST
HEAD10=$(git rev-parse --short=10 HEAD)
built() { if grep -qE '^(podman|skopeo|docker|buildah) ' "$ARGV_LOG"; then bad "$1: an image tool ran: $(grep -E '^(podman|skopeo|docker|buildah) ' "$ARGV_LOG" | head -1)"; else ok "$1: no podman, skopeo, docker or buildah"; fi; }
imported() { if [ -e "$ARGV_LOG.imported" ]; then bad "$1: it imported"; else ok "$1: and imports nothing"; fi; }
want "image: imports CI's image and prints" 0 "$(irun "$D/crc-image.sh")"
tail -1 "$W/out" | grep -qxF "image-registry.openshift-image-registry.svc:5000/cmapi/cmapi@$IMAGE_DIGEST" && ok "the last line is GHCR's digest, in the reference render.sh takes" || bad "the image line: $(tail -1 "$W/out")"
built "image"; no_secret "$W/out" "image"
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); i=d["spec"]["images"][0]["from"]; sys.exit(0 if d["kind"]=="ImageStreamImport" and d["spec"]["import"] is False and d["metadata"]["namespace"]=="cmapi" and i=={"kind":"DockerImage","name":"ghcr.io/ephico2real2/cmapi:sha-"+sys.argv[2]} else 1)' "$ARGV_LOG.isi" "$HEAD10" \
  && ok "GHCR's sha-<commit> is resolved with import: false" || bad "the lookup: $(cat "$ARGV_LOG.isi")"
grep -qxF -e "--from=ghcr.io/ephico2real2/cmapi@$IMAGE_DIGEST" "$ARGV_LOG.imported" && grep -qxF -e '--reference-policy=local' "$ARGV_LOG.imported" && grep -qxF "cmapi:sha-$HEAD10" "$ARGV_LOG.imported" \
  && ok "the import is of that digest, never the tag, with referencePolicy local" || bad "the import: $(tr '\n' ' ' <"$ARGV_LOG.imported")"
if grep -qE '^oc (whoami -t|get route default-route|get cm default-ingress-cert)' "$ARGV_LOG"; then bad "image: it read a token or the registry's route"; else ok "image: no session token and no registry route"; fi
grep -q '^oc get secret cmapi-ghcr-pull -n cmapi --ignore-not-found -o jsonpath={.type}$' "$ARGV_LOG" && ! grep -E '^oc get secret' "$ARGV_LOG" | grep -qv 'jsonpath={.type}$' \
  && ok "image: the pull secret's type is read, never a value" || bad "image: the secret reads: $(grep '^oc get secret' "$ARGV_LOG")"
# #1044: the pull secret read by a verbose oc; and the image stream, created here when it is not there, is recorded for the rollback.
want "image with a verbose oc" 0 "$(STUB_VERBOSE=1 irun "$D/crc-image.sh")"; no_secret "$W/out" "#1044, crc-image.sh, a verbose oc"
[ "$(cat "$CMAPI_RECEIPTS/crc/ImageStream.cmapi.cmapi" 2>/dev/null)" = uid-imagestream-cmapi ] && ok "the image stream it creates is recorded for the rollback" || bad "no receipt of image stream cmapi"
seed_receipts; want "image with the image stream there already" 0 "$(STUB_STREAM=1 irun "$D/crc-image.sh")"
if grep -q '^oc create imagestream' "$ARGV_LOG" || [ -e "$CMAPI_RECEIPTS/crc/ImageStream.cmapi.cmapi" ]; then bad "an image stream that was there was created again or recorded"; else ok "an image stream that was there gets no receipt"; fi
want "image cmapi-portal: imports and prints" 0 "$(irun "$D/crc-image.sh" cmapi-portal)"
tail -1 "$W/out" | grep -qxF "image-registry.openshift-image-registry.svc:5000/cmapi/cmapi-portal@$IMAGE_DIGEST" && ok "the last line is the front door's reference" || bad "the portal image line: $(tail -1 "$W/out")"
grep -qxF -e "--from=ghcr.io/ephico2real2/cmapi-portal@$IMAGE_DIGEST" "$ARGV_LOG.imported" && grep -qxF "cmapi-portal:sha-$HEAD10" "$ARGV_LOG.imported" && ok "into its own image stream, from its own package" || bad "the portal import: $(tr '\n' ' ' <"$ARGV_LOG.imported")"
built "image cmapi-portal"
want "image: an unknown name stops" 2 "$(irun "$D/crc-image.sh" cmapi-other)"; if grep -q . "$ARGV_LOG"; then bad "an unknown name called $(head -1 "$ARGV_LOG")"; else ok "and calls nothing"; fi
want "image: no image for this commit in GHCR stops" 1 "$(STUB_GHCR=missing irun "$D/crc-image.sh")"; imported "no image"; built "no image"
grep -q "GHCR has no ghcr.io/ephico2real2/cmapi:sha-$HEAD10" "$W/out" && ok "and says that CI has not pushed it" || bad "the no-image message: $(cat "$W/out")"
want "image: GHCR refusing the pull secret stops" 1 "$(STUB_GHCR=denied irun "$D/crc-image.sh")"; imported "refused"
grep -q "Secret cmapi-ghcr-pull cannot read the package" "$W/out" && ok "and names the secret" || bad "the refused message: $(cat "$W/out")"
want "image: no pull secret stops" 1 "$(STUB_NO_PULL_SECRET=1 irun "$D/crc-image.sh")"; imported "no pull secret"
grep -q 'Secret cmapi-ghcr-pull is not in namespace cmapi' "$W/out" && ok "and says the owner creates it" || bad "the no-secret message: $(cat "$W/out")"
if grep -q '^oc create' "$ARGV_LOG"; then bad "no pull secret: it asked GHCR anyway"; else ok "no pull secret: and asks GHCR nothing"; fi
want "image: a pull secret of another type stops" 1 "$(STUB_PULL_SECRET_TYPE=Opaque irun "$D/crc-image.sh")"; imported "an Opaque secret"
for invalid in sha256: sha256:abcd "${IMAGE_DIGEST}0" "${IMAGE_DIGEST%?}z"; do
  want "image: malformed GHCR digest $invalid stops" 1 "$(STUB_GHCR_DIGEST="$invalid" irun "$D/crc-image.sh")"
  imported "malformed digest"
done
want "image: an image stream digest that is not GHCR's stops" 1 "$(STUB_REGISTRY_DIGEST=sha256:bbbb irun "$D/crc-image.sh")"
grep -qF "holds sha256:bbbb, GHCR's is $IMAGE_DIGEST" "$W/out" && ok "and names both digests" || bad "the digest message: $(cat "$W/out")"
want "image: an image stream revision label that is not this commit stops" 1 "$(STUB_LABEL=other irun "$D/crc-image.sh")"
want "image: GHCR's image labelled with another commit stops before the import" 1 "$(STUB_GHCR_LABEL=other irun "$D/crc-image.sh")"; imported "GHCR's label"
wrong_label="$HEAD10"$'\nextra'
want "image: the whole GHCR label must match" 1 "$(STUB_GHCR_LABEL="$wrong_label" irun "$D/crc-image.sh")"; imported "multiline GHCR label"
want "image: the whole stream label must match" 1 "$(STUB_LABEL="$wrong_label" irun "$D/crc-image.sh")"
want "image: a failed lookup stops" 1 "$(STUB_CREATE_ERROR="error: You must be logged in to the server (Unauthorized)" irun "$D/crc-image.sh")"; imported "failed lookup"
grep -qF "You must be logged in to the server" "$W/out" && ok "and shows oc's own reason" || bad "the failed-lookup message: $(cat "$W/out")"
want "image: a registry error is safe to log" 1 "$(STUB_GHCR=denied STUB_REGISTRY_ERROR="$SECRETVAL" irun "$D/crc-image.sh")"
no_secret "$W/out" "registry error"
want "image: an imported tag whose reference policy is not Local stops" 1 "$(STUB_IMPORT_POLICY=Source irun "$D/crc-image.sh")"
want "image: a failed import stops" 7 "$(STUB_IMPORT_RC=7 STUB_REGISTRY_ERROR="$SECRETVAL" irun "$D/crc-image.sh")"
no_secret "$W/out" "failed import"
want "image: an existing tag holding GHCR's digest is reused" 0 "$(STUB_ISTAG="$IMAGE_DIGEST|Local|$HEAD10" irun "$D/crc-image.sh")"; imported "reused"
tail -1 "$W/out" | grep -qxF "image-registry.openshift-image-registry.svc:5000/cmapi/cmapi@$IMAGE_DIGEST" && ok "and printed" || bad "the reused line: $(tail -1 "$W/out")"
want "image: an existing tag of this commit built elsewhere stops" 1 "$(STUB_ISTAG="sha256:cccc||$HEAD10" irun "$D/crc-image.sh")"; imported "built elsewhere"
grep -q 'oc delete istag cmapi:sha-' "$W/out" && ok "and says how to clear it" || bad "the stale-tag message: $(cat "$W/out")"
printf 'broken index' >"$W/invalid-index"
want "image: git status failing stops" 128 "$(GIT_INDEX_FILE="$W/invalid-index" irun "$D/crc-image.sh")"
if [ -s "$ARGV_LOG" ]; then bad "failed status: contacted the cluster"; else ok "failed status: no cluster call"; fi
printf x >>cmapi/pyproject.toml; git add -A >/dev/null; want "image: a dirty tree stops" 1 "$(irun "$D/crc-image.sh")"; git -c user.email=t@t -c user.name=t commit -q -m t2

# crc-reader-import.sh
want "reader import" 0 "$(run "$D/crc-reader-import.sh")"; no_secret "$W/out" "reader import"
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); m=d["metadata"]; sys.exit(0 if m["namespace"]=="cmapi-imports" and m["labels"]["cmapi.net/cluster-id"]=="CRC" and m["labels"]["cmapi.net/secret-type"]=="cluster" and set(d["data"])=={"apiUrl","token","caData","insecure"} else 1)' "$ARGV_LOG.applied" && ok "the import Secret is what the registry reads" || bad "the import Secret"
python3 "$HERE/token-renewal-test.py" "$STUB_CA" && ok "worker and script renewal deadlines agree" || bad "worker and script renewal deadlines differ"
want "CRC short-duration fallback" 0 "$(CMAPI_TOKEN_DURATION=1h run "$D/crc-reader-import.sh")"
grep -q -- '--duration=1h' "$ARGV_LOG" && ok "CRC requested one hour" || bad "wrong CRC duration"
want "reader import: a refused TokenRequest stops" 1 "$(STUB_NO_TOKEN=1 run "$D/crc-reader-import.sh")"

# crc-issuer-import.sh (#895): the token issuer's import beside the reader's, docs/02 "The token issuer"
irun_issuer() { rm -f "$ARGV_LOG.issuer"; run "$D/crc-issuer-import.sh" "$@"; }
want "issuer import" 0 "$(irun_issuer)"; no_secret "$W/out" "issuer import"
python3 - "$ARGV_LOG.issuer" <<'PY' && ok "the issuer's import Secret is docs/02's contract" || bad "the issuer's import Secret: $(cat "$ARGV_LOG.issuer" 2>/dev/null | head -c 300)"
import base64, datetime, json, sys
d = json.load(open(sys.argv[1])); m = d["metadata"]; v = {k: base64.b64decode(x).decode() for k, x in d["data"].items()}
claims = json.loads(base64.urlsafe_b64decode(v["token"].split(".")[1] + "=="))
exp = datetime.datetime.fromtimestamp(claims["exp"], datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
assert (d["kind"], d["type"]) == ("Secret", "Opaque"), d
assert (m["name"], m["namespace"]) == ("cmapi-issuer-crc", "cmapi-imports"), m
assert "resourceVersion" not in m, m
assert m["labels"] == {"cmapi.net/secret-type": "token-issuer", "cmapi.net/cluster-id": "CRC", "app.kubernetes.io/part-of": "cmapi"}, m
assert m["annotations"] == {"cmapi.net/managed-by": "cluster-baseline", "cmapi.net/token-expires-at": exp}, m
assert list(v) == ["token"] and claims["sub"] == "system:serviceaccount:cmapi-system:cmapi-issuer", sorted(v)
PY
grep -qxF "oc create --field-manager=crc-issuer-import.sh -f - -o jsonpath={.metadata.uid}" "$ARGV_LOG" && [ "$(cat "$CMAPI_RECEIPTS/crc/Secret.cmapi-imports.cmapi-issuer-crc")" = uid-secret-cmapi-issuer-crc ] \
  && ok "a first issuer import is created, never written over another's, and its uid recorded for the rollback" || bad "the issuer's first write: $(grep -E '^oc (apply|create)' "$ARGV_LOG")"
grep -q "renewal due" "$W/out" && ok "and it prints the renewal the worker will make" || bad "no renewal deadline printed: $(cat "$W/out")"
want "issuer import over an existing one" 0 "$(STUB_ISSUER_VERSION=4 irun_issuer)"; no_secret "$W/out" "issuer import over an existing one"
python3 -c 'import json,sys; sys.exit(json.load(open(sys.argv[1]))["metadata"].get("resourceVersion") != "4")' "$ARGV_LOG.issuer" \
  && grep -qxF "oc apply --server-side --field-manager=crc-issuer-import.sh --force-conflicts -f -" "$ARGV_LOG" \
  && ok "and applied at resourceVersion 4, so a renewal by the worker in between wins" || bad "the issuer's rewrite: $(grep -E '^oc (apply|create)' "$ARGV_LOG")"
want "issuer import: the short-duration fallback" 0 "$(CMAPI_TOKEN_DURATION=1h irun_issuer)"
grep -qxF -- "oc create token cmapi-issuer -n cmapi-system --duration=1h" "$ARGV_LOG" && ok "the issuer requested one hour" || bad "the issuer's duration: $(grep 'create token' "$ARGV_LOG")"
want "issuer import: a refused TokenRequest stops" 1 "$(STUB_NO_ISSUER_TOKEN=1 irun_issuer)"; no_secret "$W/out" "a refused issuer TokenRequest"
[ -s "$ARGV_LOG.issuer" ] && bad "and an issuer import was written without a token" || ok "and no issuer import is written"
want "issuer import: the reader's token in its place stops" 1 "$(STUB_ISSUER_SUBJECT=system:serviceaccount:cmapi-system:cmapi-reader irun_issuer)"; no_secret "$W/out" "the reader's token as the issuer's"
[ -s "$ARGV_LOG.issuer" ] && bad "and the reader's token was imported as the issuer's" || ok "and nothing is written"
want "issuer import: an argument is refused" 2 "$(irun_issuer --force)"; [ -s "$ARGV_LOG" ] && bad "it called oc first: $(head -2 "$ARGV_LOG" | tr '\n' ' ')" || ok "and nothing is called"
# #895's review. Finding 1: an oc at -v=9 logs each response body, and an existing import's holds its token: no read reaches the output.
want "issuer import read by a verbose oc" 0 "$(STUB_VERBOSE=1 STUB_ISSUER_VERSION=4 irun_issuer)"; no_secret "$W/out" "issuer import, a verbose oc"
want "reader import read by a verbose oc" 0 "$(STUB_VERBOSE=1 run "$D/crc-reader-import.sh")"; no_secret "$W/out" "reader import, a verbose oc"
# Finding 4: a Secret at an import's name that import-secret.py did not write is another writer's: no token is made, nothing written.
for case in STUB_ISSUER_MANAGER=someone-else STUB_ISSUER_ID=OTHER; do
  want "issuer import: a Secret that is not an import ($case) stops" 1 "$(export "${case?}"; STUB_ISSUER_VERSION=4 irun_issuer)"
  [ ! -s "$ARGV_LOG.issuer" ] && ! grep -q 'create token' "$ARGV_LOG" && ok "$case: no token made, nothing written" || bad "$case: $(grep -E 'create token|^oc (apply|create)' "$ARGV_LOG" | tr '\n' ' ')"
done
rm -f "$ARGV_LOG.applied"; want "reader import: a Secret that is not an import stops" 1 "$(STUB_READER_MANAGER='' run "$D/crc-reader-import.sh")"
[ ! -s "$ARGV_LOG.applied" ] && ! grep -q 'create token' "$ARGV_LOG" && ok "another writer's reader Secret: no token made, nothing written" || bad "another writer's reader Secret was written over"
want "issuer import: one replaced after it was read is not written over" 1 "$(STUB_REPLACED=secret/cmapi-issuer-crc STUB_ISSUER_VERSION=4 irun_issuer)"
# Finding 7: under bash -x and -a, with the document's name exported by the caller, nothing of a token reaches the output or a child's
# environment (the stub fails on a base64 token in it). Each guard must be able to fail: a copy without it has to be caught.
for script in crc-issuer-import.sh crc-reader-import.sh; do
  want "$script under bash -ax, the document's name exported" 0 "$(import_document=old run bash -ax "$D/$script")"; no_secret "$W/out" "$script, bash -ax"
  for guard in 'set +ax' 'unset import_document'; do
    grep -vxF "$guard" "$D/$script" >"$D/guard-$script"
    rc=$(import_document=old run bash -ax "$D/guard-$script")
    # Evidence of the leak itself, not any failure: a stub saw the token in its environment, or a form of it is in the output.
    if [ -e "$LEAKED_MARK" ] || grep -qF -f "$ARGV_LOG.forms" "$ARGV_LOG" "$W/out"; then ok "$script without '$guard': a token is seen (rc $rc)"; rm -f "$LEAKED_MARK"; else bad "$script without '$guard': no leak was seen, the check cannot fail"; fi
  done
done
# The leak checks themselves, fail-closed (#895's second review): every form in the list, written into the output, is seen there,
# and put in oc's environment under a name the harness does not use, makes oc fail; and the list holds the base64 and the reversed
# signature of a whole token a stub handed out.
# The list first, against the forms worked out again here, independently, from the fixtures and from each whole token a stub handed
# out ($ARGV_LOG.issued): as it is, reversed, in base64 and in base64url. A form lost from the list fails this before the injections
# below could pass on what is left.
python3 - "$ARGV_LOG.forms" "$ARGV_LOG.issued" <<'PY' && ok "the leak list holds every form of every fixture and handed-out token" || bad "the leak list lost a form"
import base64, os, sys
listed = set(open(sys.argv[1], "rb").read().splitlines())
issued = [t for t in open(sys.argv[2], "rb").read().splitlines() if t]
assert issued
for t in [os.environb[k] for k in (b"TOKEN", b"SECRETVAL", b"OLD_TOKEN", b"REALM_TOKEN")] + issued:
    assert {t, t[::-1], base64.b64encode(t), base64.urlsafe_b64encode(t).rstrip(b"=")} <= listed
PY
missed=0
# shellcheck disable=SC2094  # both only read the list
while IFS= read -r form; do
  printf 'before %s after\n' "$form" >"$W/out"; : >"$ARGV_LOG"
  grep -qF -f "$ARGV_LOG.forms" "$ARGV_LOG" "$W/out" || missed=$((missed + 1))
  LEAKED=$form "$W/bin/oc" whoami --show-server >/dev/null 2>&1; { [ $? = 9 ] && [ -e "$LEAKED_MARK" ]; } || missed=$((missed + 1))
  rm -f "$LEAKED_MARK"
done <"$ARGV_LOG.forms"
[ "$missed" = 0 ] && ok "the leak checks see each of the $(wc -l <"$ARGV_LOG.forms" | tr -d ' ') forms, in the output and in oc's environment" || bad "the leak checks missed $missed forms"
# And they fail on what they cannot read.
cp "$ARGV_LOG.forms" "$W/forms.kept"; : >"$ARGV_LOG.forms"
case "$(no_secret "$W/out" "no list")" in *FAIL*) ok "an empty leak list fails the output check";; *) bad "an empty leak list reads as clean";; esac
if "$W/bin/oc" whoami --show-server >/dev/null 2>&1; then bad "an empty leak list passes oc's check"; else ok "an empty leak list fails oc's check"; fi
cp "$W/forms.kept" "$ARGV_LOG.forms"; rm -f "$LEAKED_MARK"

# crc-backup.sh
B=$W/backup; export CMAPI_BACKUP_DIR=$B
want "backup --inspect" 0 "$(run "$D/crc-backup.sh" --inspect)"; if grep -q 'literal-value' "$W/out"; then bad "--inspect printed a value"; else ok "--inspect prints names, never a value"; fi
grep -q 'POSTGRESQL_USER' "$W/out" && ok "--inspect names the variables" || bad "--inspect names nothing"
want "backup" 0 "$(run "$D/crc-backup.sh")"
f=$(find "$B" -type f -name 'keycloak-*.dump'); [ -n "$f" ] && ok "a dump in the directory" || bad "no dump"
# The GNU form first: GNU's -f writes the file system's details on stdout before it fails, while BSD's stat refuses -c with nothing on stdout (#90).
m() { stat -c '%a' "$1" 2>/dev/null || stat -f '%Lp' "$1"; }; [ "$(m "$B")" = 700 ] && [ "$(m "$f")" = 600 ] && ok "directory 0700, file 0600" || bad "modes $(m "$B") $(m "$f")"
if grep -qF -e "$DUMP_MARK" -e "$f" "$W/out" "$ARGV_LOG"; then bad "the dump's content or path reached the output"; else ok "no content and no path in the output"; fi
if grep -qE 'pg_dump.*(> *[/a-z]|-f )' "$ARGV_LOG"; then bad "the dump is written inside the pod"; else ok "the dump goes to stdout"; fi
if grep -qE 'exec (-[a-z]+ )*-t' "$ARGV_LOG"; then bad "a TTY would corrupt the stream"; else ok "no TTY on the stream"; fi
rm -rf "$B"
stop() { local label=$1; shift; local got; got=$(env "$@" "$D/crc-backup.sh" >"$W/out" 2>&1; echo $?); [ "$got" != 0 ] && ok "backup stops: $label" || bad "backup did not stop: $label"; if find "$B" -type f 2>/dev/null | grep -q .; then bad "$label: left a file"; fi; rm -rf "$B"; }
stop "a dump that fails partway" STUB_DUMP_FAIL=1
stop "an empty dump" STUB_DUMP_EMPTY=1
stop "a list that fails" STUB_LIST_FAIL=1
stop "an archive that does not read to its end" STUB_READ_FAIL=1
stop "realm counts that differ" STUB_DUMP_REALMS=5
stop "too little room under the limit" STUB_DB_USED=450Mi
stop "too few free connections" STUB_DB_SLOTS=2
ln -s "$W" "$B"; got=$("$D/crc-backup.sh" >"$W/out" 2>&1; echo $?); [ "$got" != 0 ] && ok "backup stops: a symbolic link for the directory" || bad "the link was followed"; rm -f "$B"
"$D/crc-backup.sh" >/dev/null 2>&1; want "backup --delete" 0 "$(run "$D/crc-backup.sh" --delete)"; [ ! -e "$B" ] && ok "the backup is gone" || bad "the backup is still there"

# crc-proof.sh
export STUB_PROOF=1 CMAPI_PROOF_SCRAPE_TRIES=1 CMAPI_CRC_CA=$W/mac.pem; P=$W/rendered; mkdir -p "$P"; printf 'image-registry.openshift-image-registry.svc:5000/cmapi/cmapi@sha256:aaaa\n' >"$P/IMAGE"; printf 'image-registry.openshift-image-registry.svc:5000/cmapi/cmapi-portal@sha256:pppp\n' >"$P/PORTAL_IMAGE"
: >"$ARGV_LOG.sar"; want "proof passes when all is right" 0 "$(run "$D/crc-proof.sh" "$P")"; [ "$(tail -1 "$W/out")" = "proof: all passed" ] || bad "the proof's last line: $(tail -1 "$W/out")"
# The reader's Thanos grants (#310) and the import check's review of them (#724): each review for the reader and its own
# groups alone, its own token's query, and cmapi's own check of CRC with no usage finding.
grep -qxF "proof: cmapi's import check finds the reader's own usage grants on CRC: no usage finding" "$W/out" \
  && ok "the proof records cmapi's import check of the usage grants" || bad "the import check's record: $(grep -i 'usage' "$W/out" | head -1)"
grep -qxF 'proof: the reader has the two cmapi Thanos grants in openshift-monitoring: count(kube_resourcequota) = 108' "$W/out" \
  && ok "the proof records the reader's Thanos grants and its query" || bad "the reader's Thanos record: $(grep -i thanos "$W/out" | head -1)"
[ "$(grep -c '"user":"system:serviceaccount:cmapi-system:cmapi-reader","groups":\["system:serviceaccounts","system:serviceaccounts:cmapi-system"\]' "$ARGV_LOG.sar")" = 4 ] \
  && ! grep -q 'system:authenticated' "$ARGV_LOG.sar" && ok "each review names the reader's groups without system:authenticated" || bad "the reviews: $(cat "$ARGV_LOG.sar")"
# The Policies tab's premise, recorded as the reader's discovery serves it (#387): the request the API's own probe makes.
grep -qxF 'proof: discovery, as cmapi-reader, serves wgpolicyk8s.io/v1alpha2 with clusterpolicyreports policyreports, the reports of the Policies tab; openreports.io: not served' "$W/out" \
  && grep -qxF 'oc get --raw /apis/wgpolicyk8s.io/v1alpha2 --as=system:serviceaccount:cmapi-system:cmapi-reader' "$ARGV_LOG" \
  && ok "the proof records the report groups that discovery serves to the reader" || bad "the report groups' record: $(grep -i 'discovery' "$W/out" | head -1)"
for res in serviceaccounts rolebindings.rbac.authorization.k8s.io; do
  grep -qxF "oc auth can-i list $res --as=system:serviceaccount:cmapi-system:cmapi-reader" "$ARGV_LOG" \
    && ok "the proof asks whether the reader may list $res, the adoption plan's count (#748)" || bad "no can-i list $res as the reader"
done
for kind in clusterpolicyreports policyreports; do
  grep -qxF "oc auth can-i list $kind.wgpolicyk8s.io --all-namespaces --as=system:serviceaccount:cmapi-system:cmapi-reader" "$ARGV_LOG" \
    && ok "the proof asks whether the reader may list $kind in every namespace" || bad "no can-i list $kind as the reader in every namespace"
done
# #1044: the proof's Secret reads and its TokenRequest by an oc at -v=9. And a namespace cmapi-np-probe that someone else made:
# the proof fails at its create, and its cleanup deletes neither that namespace nor anything else.
want "proof passes with a verbose oc" 0 "$(STUB_VERBOSE=1 run "$D/crc-proof.sh" "$P")"; no_secret "$W/out" "#1044, crc-proof.sh, a verbose oc"
rc=$(STUB_FOREIGN_PROBE=1 STUB_RESTORED=namespace/cmapi-np-probe STUB_ABSENT=pod/cmapi-np-target run "$D/crc-proof.sh" "$P")
[ "$rc" != 0 ] && ! grep -qE '^oc delete ' "$ARGV_LOG" && ok "#1044, proof: a namespace cmapi-np-probe it did not create is not deleted" || bad "#1044, proof with a foreign cmapi-np-probe: rc $rc, $(grep -E '^oc delete' "$ARGV_LOG" | tr '\n' ' ')"
# Review of #1151, finding 2: another run's namespace and control pod, each with its valid receipt. This run's create is refused,
# and its cleanup deletes neither: it deletes only what this run created.
seed_receipts Namespace//cmapi-np-probe Pod/cmapi/cmapi-np-target; rc=$(STUB_FOREIGN_PROBE=1 run "$D/crc-proof.sh" "$P")
[ "$rc" != 0 ] && ! grep -qE '^oc delete ' "$ARGV_LOG" && ok "proof: another run's probe namespace and control pod, recorded, are not deleted" || bad "proof deleted another run's probe objects: rc $rc, $(grep -E '^oc delete' "$ARGV_LOG" | tr '\n' ' ')"
seed_receipts
# #1152: a ~/.curlrc that traces would write the client secret and the tokens the proof sends on stdin; -q first reads none.
want "proof with a curlrc that traces and a verbose oc" 0 "$(STUB_CURLRC=1 STUB_VERBOSE=1 run "$D/crc-proof.sh" "$P")"; no_secret "$W/out" "#1152, crc-proof.sh, a curlrc that traces"
if grep '^curl ' "$ARGV_LOG" | grep -qv '^curl -q '; then bad "a curl of the proof reads ~/.curlrc (no -q first): $(grep '^curl ' "$ARGV_LOG" | grep -v '^curl -q ' | head -1 | cut -c1-100)"; else ok "every curl of the proof has -q first, so none reads ~/.curlrc"; fi
want "proof passes with openreports.io served beside wgpolicyk8s.io" 0 "$(STUB_GROUPS='{"name":"wgpolicyk8s.io","versions":[{"groupVersion":"wgpolicyk8s.io/v1alpha2","version":"v1alpha2"}]},{"name":"openreports.io","versions":[{"groupVersion":"openreports.io/v1alpha1","version":"v1alpha1"}]}' run "$D/crc-proof.sh" "$P")"
grep -q '; openreports.io: v1alpha1$' "$W/out" && ok "and records openreports.io's version" || bad "openreports.io's record: $(grep -i 'discovery' "$W/out" | head -1)"
# The plan, the slowest call, may take as long as the front door gives it: CRC's first answered 200 after 27.7 s (#275).
want "proof passes when the plan takes 28 s" 0 "$(: >"$ARGV_LOG"; STUB_PLAN_SECONDS=28 "$D/crc-proof.sh" "$P" >"$W/out" 2>&1; echo $?)"
# Each call's own bound, read from what curl was given: the plan the Route's timeout, every other call 15 s. A grep for one
# call that some other line also matches (crc-proof.sh's plain-HTTP curl names /healthz with -m 15 too) could not fail.
route_s=$(sed -n 's/^ *haproxy.router.openshift.io\/timeout: \([0-9][0-9]*\)s$/\1/p' "$D/manifests/environments/crc/40-routes.yaml")
plan_m=$(grep -- '/namespaces?dryRun=true' "$ARGV_LOG" | sed -n 's/^curl -q -sS -m \([^ ]*\) .*/\1/p')
[ -n "$route_s" ] && [ "$plan_m" = "$route_s" ] && ok "the plan waits as long as the Route: -m $plan_m" || bad "the plan's bound is -m ${plan_m:-none}, the Route's timeout ${route_s:-unread} s"
others=$(grep '^curl ' "$ARGV_LOG" | grep -v -- '/namespaces?dryRun=true')
[ "$(printf '%s\n' "$others" | grep -c .)" -ge 10 ] && ! printf '%s\n' "$others" | grep -qv '^curl -q -sS -m 15 ' && ok "every other call keeps its 15 s bound" || bad "a call other than the plan lost its 15 s bound: $(printf '%s\n' "$others" | grep -v '^curl -q -sS -m 15 ' | head -1 | cut -c1-120)"
no_secret "$W/out" "proof"
pstop() { local label=$1; shift; local got; rm -f "$ARGV_LOG.probed"; got=$(: >"$ARGV_LOG"; env "$@" "$D/crc-proof.sh" "$P" >"$W/out" 2>&1; echo $?); [ "$got" != 0 ] && ok "proof fails: $label" || bad "proof did not fail: $label"; }
pstop "a pod under another SCC" STUB_SCC=anyuid
pstop "a restart" STUB_RESTARTS=1
pstop "another image running" STUB_IMAGE_ID=sha256:bbbb
pstop "a pod started before the policy" STUB_START=2026-11-06T08:00:00Z
pstop "the front door on another image" STUB_PORTAL_IMAGE_ID=sha256:bbbb
pstop "no front door pod" STUB_NO_PORTAL=1
pstop "the front door started before its policy" STUB_PORTAL_START=2026-11-06T08:00:00Z
pstop "the front door's /healthz not 200" STUB_HEALTHZ=503
pstop "NetworkPolicy cmapi-metrics not there" STUB_NP_GONE=cmapi-metrics
grep -qxF "FAIL: NetworkPolicy cmapi-metrics cannot be read" "$W/out" && ok "and it says which policy" || bad "the missing policy is not named: $(tail -1 "$W/out")"
pstop "NetworkPolicy cmapi-front-door not there" STUB_NP_GONE=cmapi-front-door
pstop "another commit" STUB_COMMIT=other
pstop "/metrics reaching the API through the Route" 'STUB_METRICS=200 text/plain; version=0.0.4'
pstop "/readyz reaching the API through the Route" 'STUB_READYZ_PAGE=200 application/json'
pstop "the portal's page without HSTS" 'STUB_HEADERS=HTTP/1.1 200 OK
X-Content-Type-Options: nosniff
Content-Security-Policy: default-src '"'self'"'
'
pstop "the portal's page without a Content-Security-Policy" 'STUB_HEADERS=HTTP/1.1 200 OK
Strict-Transport-Security: max-age=63072000; includeSubDomains
X-Content-Type-Options: nosniff
'
pstop "the probe reaching the api: the policy not enforced" STUB_BLOCK_RC=0
pstop "the probe reaching the front door: its policy not enforced" STUB_FRONT_BLOCK_RC=0
pstop "the front door refusing the probe: broken, not blocked" "STUB_FRONT_BLOCK_ERR=wget: can't connect to remote host (10.0.0.2): Connection refused"
pstop "the control failing: the block would prove nothing" STUB_CONTROL_RC=1
pstop "the control pod with no address" STUB_TARGET_IP=
pstop "the api's name not resolving: broken, not blocked" "STUB_BLOCK_ERR=wget: bad address 'cmapi-api.cmapi.svc:8080'"
pstop "a refused connection: broken, not blocked" "STUB_BLOCK_ERR=wget: can't connect to remote host (10.0.0.1): Connection refused"
pstop "the api answering 503: not blocked" "STUB_BLOCK_ERR=wget: server returned error: HTTP/1.0 503 down"
pstop "oc exec failing: nothing was probed" "STUB_BLOCK_ERR=Error from server: error dialing backend: EOF"
pstop "no reason at all" STUB_BLOCK_ERR=
pstop "a timeout from an instance that then does not answer the router" STUB_AFTER=503
pstop "an api that may write" STUB_WRITER=yes
pstop "the worker creating an unmanaged namespace: not contained" STUB_UNMANAGED_RC=0
pstop "the worker refused, but not by the policy" "STUB_UNMANAGED_ERR=Error from server (Forbidden): namespaces is forbidden: User cannot create"
pstop "the worker refused a managed namespace: nothing could be delivered" STUB_MANAGED_RC=1
pstop "the worker labelling namespace default: not contained" STUB_DEFAULT_RC=0
pstop "namespace default refused, but not by the policy" "STUB_DEFAULT_ERR=error: unable to connect"
pstop "a reader reading Secrets" STUB_READER_WIDE=yes
pstop "a reader that may not count an adoption's ServiceAccounts and RoleBindings (#748)" STUB_READER_ADOPTION=no
grep -qxF 'FAIL: the reader may not list serviceaccounts' "$W/out" && ok "and it names the missing grant" || bad "the missing grant was not named: $(tail -1 "$W/out")"
# Each stopped by the discovery check itself, not by something after it that the stub does not answer.
says() { grep -qxF "$1" "$W/out" && ok "and it says why" || bad "the proof stopped without saying '$1': $(tail -1 "$W/out")"; }
pstop "wgpolicyk8s.io not served: the Policies tab reads Kyverno not installed" 'STUB_GROUPS={"name":"apps","versions":[{"groupVersion":"apps/v1","version":"v1"}]}'
says 'FAIL: discovery as cmapi-reader does not serve wgpolicyk8s.io/v1alpha2 (wgpolicyk8s.io: not served; openreports.io: not served): the Policies tab reads "Kyverno not installed" (#382)'
pstop "only openreports.io served (#382)" 'STUB_GROUPS={"name":"openreports.io","versions":[{"groupVersion":"openreports.io/v1alpha1","version":"v1alpha1"}]}'
says 'FAIL: discovery as cmapi-reader does not serve wgpolicyk8s.io/v1alpha2 (wgpolicyk8s.io: not served; openreports.io: v1alpha1): the Policies tab reads "Kyverno not installed" (#382)'
pstop "wgpolicyk8s.io served at another version alone" 'STUB_GROUPS={"name":"wgpolicyk8s.io","versions":[{"groupVersion":"wgpolicyk8s.io/v1beta1","version":"v1beta1"}]}'
says 'FAIL: discovery as cmapi-reader does not serve wgpolicyk8s.io/v1alpha2 (wgpolicyk8s.io: v1beta1; openreports.io: not served): the Policies tab reads "Kyverno not installed" (#382)'
pstop "wgpolicyk8s.io/v1alpha2 without clusterpolicyreports" 'STUB_REPORTS={"name":"policyreports","kind":"PolicyReport"}'
says "FAIL: wgpolicyk8s.io/v1alpha2 serves 'policyreports', without clusterpolicyreports"
pstop "discovery failing: nothing was read" STUB_GROUPS_RC=1
says 'FAIL: discovery as cmapi-reader gave no list of the served groups'
pstop "a reader that may not list the reports in every namespace" STUB_READER_REPORTS=no
says 'FAIL: cmapi-reader may not list clusterpolicyreports.wgpolicyk8s.io in every namespace: the Policies tab reads "no access to the reports"'
pstop "a plan refused" STUB_PLAN=422
pstop "a plan that names no file" STUB_PLAN_BODY='{"changes":{}}'
pstop "a dry run that left the namespace" STUB_PLAN_NS=namespace/abc-proof-plan-dev
pstop "a plan that outlasts the Route" STUB_PLAN_SECONDS=200
# Stopped by the proof, which names the step, not by set -e on curl's exit with only curl's own line.
grep -q '^FAIL: the dry-run namespace plan got no answer: curl exit 28' "$W/out" && ok "a plan with no answer says which step stopped" || bad "a plan with no answer stopped without naming the step: $(tail -1 "$W/out")"
for v in abc 0 -5 1.5; do pstop "a plan bound of '$v'" CMAPI_PROOF_PLAN_SECONDS=$v
  ! grep -q '^oc ' "$ARGV_LOG" && grep -q '^FAIL: CMAPI_PROOF_PLAN_SECONDS' "$W/out" && ok "a plan bound of '$v' stops before the cluster is touched" || bad "a plan bound of '$v' was not refused first: $(tail -1 "$W/out")"; done
pstop "a connection without TLS" "STUB_SSL=3|1"
pstop "no connection at all" "STUB_SSL=0|0"
pstop "a connection that does not verify the server" STUB_SSLMODE=prefer
pstop "a container that cannot say how it connects" STUB_SSLMODE_RC=1
# The reader's Thanos grants (#310), each by cmapi's own RoleBinding, proven without system:authenticated, and its own token's query.
pstop "the reader without its Route grant" 'STUB_SAR_ROUTE=false '
pstop "Thanos allowed to the reader only through a binding to everyone" 'STUB_SAR_API=true RBAC: allowed by ClusterRoleBinding "monitoring-view-for-everyone" of ClusterRole "cluster-monitoring-view" to Group "system:authenticated"'
# The import check's own grant and its outcome (#724), each stopped by its own line, not by an earlier step.
pstop "the reader without the import check's review" 'STUB_SAR_CHECK=false '
grep -q '^FAIL: the reader may not create localsubjectaccessreviews/ in openshift-monitoring by RoleBinding cmapi-reader-grant-check' "$W/out" && ok "the missing review grant is named" || bad "the missing review grant was not named: $(tail -1 "$W/out")"
pstop "a usage finding of cmapi's import check on CRC" 'STUB_CLUSTERS={"clusterId":"CRC","status":"connected","findings":["usage: missing grant in openshift-monitoring: x"]}'
grep -q "^FAIL: cmapi's import check of CRC is not connected without usage findings: connected usage: missing grant" "$W/out" && ok "a usage finding on CRC is named" || bad "a usage finding on CRC was not named: $(tail -1 "$W/out")"
pstop "CRC not connected" 'STUB_CLUSTERS={"clusterId":"CRC","status":"forbidden","findings":[]}'
pstop "the named monitoring API grant extends to another namespace" 'STUB_SAR_UWM=true RBAC: allowed by ClusterRoleBinding "x" of ClusterRole "cluster-monitoring-view" to ServiceAccount "cmapi-reader/cmapi-system"'
pstop "a positive count with a Thanos store warning" 'STUB_WARNINGS=["store unavailable"]'
pstop "an inconclusive scope review" 'STUB_SAR_UWM=inconclusive'
pstop "no kube_resourcequota series as the reader" STUB_QUOTAS=
pstop "kube_resourcequota counted 0 as the reader" 'STUB_QUOTAS={"metric":{},"value":[0,"0"]}'
pstop "a target Prometheus does not scrape" 'STUB_UP={"value":[0,"1"]}'
pstop "two api targets up and no worker" 'STUB_UP={"metric":{"job":"cmapi-api"},"value":[0,"1"]},{"metric":{"job":"cmapi-api"},"value":[0,"1"]}'
pstop "worker has not observed the bounded import" 'STUB_EXPIRY={"metric":{"job":"cmapi-api"},"value":[0,"1"]}'
pstop "no cmapi_cluster_status series at all" STUB_CONNECTED=
pstop "cmapi_cluster_status connected at 0" 'STUB_CONNECTED={"value":[0,"0"]},{"value":[0,"0"]}'
pstop "one target's series missing" 'STUB_CONNECTED={"value":[0,"1"]}'
pstop "one of the two targets not connected" 'STUB_CONNECTED={"value":[0,"1"]},{"value":[0,"0"]}'
pstop "two api series and no worker's" 'STUB_CONNECTED={"metric":{"job":"cmapi-api"},"value":[0,"1"]},{"metric":{"job":"cmapi-api"},"value":[0,"1"]}'
pstop "a test user who cannot sign in" STUB_NO_SIGN_IN=cmapi.auditor
pstop "a realm where cmapi-automation still takes the password grant" STUB_PASSWORD_GRANT=1
pstop "the automation token is of another caller" STUB_ME=bot-user
pstop "the automation token still holds cmapi-onboarding (#841)" 'STUB_ME_ROLES=["cmapi-onboarding"]'
pstop "the automation token holds cmapi-onboarding beside the bot role (#841)" 'STUB_ME_ROLES=["cmapi-automation","cmapi-onboarding"]'
pstop "a test user with no password in the Secret" 'STUB_NO_PASSWORD=cmapi\.auditor'
pstop "a token with a group the table does not give" 'STUB_CLAIMS=cmapi.viewer:groups:["/cmapi/app-cmapi-rbac-viewer","/cmapi/app-cmapi-rbac-admin"]'
pstop "a token missing its group" 'STUB_CLAIMS=cmapi.requester:groups:[]'
pstop "an approver with the wrong role" 'STUB_CLAIMS=cmapi.approver-qa:resource_access:{"cmapi-nonprod":{"roles":["cmapi-admin"]}}'
pstop "the operator without its second role" 'STUB_CLAIMS=cmapi.operator:resource_access:{"cmapi-nonprod":{"roles":["cmapi-operator"]}}'
pstop "cmapi.noaccess holding a role" 'STUB_CLAIMS=cmapi.noaccess:resource_access:{"cmapi-nonprod":{"roles":["cmapi-viewer"]}}'
pstop "cmapi.noaccess in a group" 'STUB_CLAIMS=cmapi.noaccess:groups:["/cmapi/app-cmapi-rbac-viewer"]'
pstop "the wrong employee_id" 'STUB_CLAIMS=cmapi.admin:employee_id:"1"'
pstop "cmapi.noaccess answered 200" STUB_NOACCESS=200
pstop "the control: cmapi.viewer not answered 200" STUB_VIEWER=403
# A restart is the run's only from the run's start on (#425): CMAPI_PROOF_SINCE, step 2's first time in docs/13's step 23.
# Here the run began at 10:30; each pod started at 10:00, after the policies (09:00).
since=2026-11-06T10:30:00Z
want "proof passes with the database restarted before the run" 0 "$(CMAPI_PROOF_SINCE=$since STUB_CMAPI_DB_RESTARTS=1 STUB_CMAPI_DB_RUNNING=2026-11-06T09:45:24Z run "$D/crc-proof.sh" "$P")"
grep -qxF '    cmapi-db-1 restarted before the run, which began 2026-11-06T10:30:00Z (container database: 1 restarts, last terminated 2026-11-06T09:44:56Z, Completed, exit 0; running since 2026-11-06T09:45:24Z): reported, not failed' "$W/out" \
  && ok "and reports the pod, its count, its last termination's time and reason" || bad "the restart before the run is not reported: $(grep -i 'cmapi-db-1' "$W/out" | head -2)"
grep -qxF "proof: pods under restricted-v2 and Ready, no restart since the run began at $since, api and worker on sha256:aaaa, the front door on sha256:pppp" "$W/out" \
  && [ "$(tail -1 "$W/out")" = "proof: all passed" ] && ok "and every later proof ran" || bad "the proof after the pods: $(tail -1 "$W/out")"
pstop "the database restarted during the run" CMAPI_PROOF_SINCE=$since STUB_CMAPI_DB_RESTARTS=1 STUB_CMAPI_DB_RUNNING=2026-11-06T10:41:07Z STUB_CMAPI_DB_LAST=2026-11-06T10:41:00Z
says "FAIL: pods"; grep -q '^cmapi-db-1 restarted during the run, which began 2026-11-06T10:30:00Z (container database: 1 restarts, last terminated 2026-11-06T10:41:00Z, Completed, exit 0; running since 2026-11-06T10:41:07Z)$' "$W/out" \
  && ok "and names the pod, its termination and its start" || bad "the restart during the run is not named: $(head -1 "$W/out")"
pstop "a container back at the run's very second" CMAPI_PROOF_SINCE=$since STUB_CMAPI_DB_RESTARTS=1 STUB_CMAPI_DB_RUNNING=$since
pstop "a container down since before the run, not running" CMAPI_PROOF_SINCE=$since STUB_CMAPI_DB_RESTARTS=1 STUB_CMAPI_DB_RUNNING=
pstop "the api, worker and front door restarted after their rollout" CMAPI_PROOF_SINCE=$since STUB_START=2026-11-06T10:45:00Z STUB_RESTARTS=1 STUB_CMAPI_DB_RESTARTS=0
pstop "the database not Ready" STUB_NOT_READY=cmapi-db-1
says "FAIL: pods"; grep -q '^cmapi-db-1 not Ready$' "$W/out" && ok "and says which pod is not Ready" || bad "the pod not Ready is not named: $(head -1 "$W/out")"
pstop "the database restarted before the run and not Ready" CMAPI_PROOF_SINCE=$since STUB_CMAPI_DB_RESTARTS=1 STUB_CMAPI_DB_RUNNING=2026-11-06T09:45:24Z STUB_NOT_READY=cmapi-db-1
pstop "the front door not Ready" STUB_NOT_READY=p
pstop "a restart before the run with no run start given" STUB_CMAPI_DB_RESTARTS=1 STUB_CMAPI_DB_RUNNING=2026-11-06T09:45:24Z
pstop "migrate run again during the run" CMAPI_PROOF_SINCE=$since STUB_START=2026-11-06T10:45:00Z STUB_MIGRATE_RESTARTS=1 STUB_MIGRATE_STARTED=2026-11-06T10:46:10Z
says "FAIL: pods"; grep -q '^a restarted during the run, which began 2026-11-06T10:30:00Z (init container migrate: 1 restarts, last terminated unrecorded, no reason recorded, exit unrecorded; last run started 2026-11-06T10:46:10Z)' "$W/out" \
  && ok "and names the init container" || bad "the init container's restart is not named: $(head -1 "$W/out")"
want "proof passes with migrate run again before the run" 0 "$(CMAPI_PROOF_SINCE=$since STUB_MIGRATE_RESTARTS=2 STUB_MIGRATE_STARTED=2026-11-06T10:00:30Z run "$D/crc-proof.sh" "$P")"
pstop "the database back since the run began with its count at 0" CMAPI_PROOF_SINCE=$since STUB_CMAPI_DB_RESTARTS=0 STUB_CMAPI_DB_RUNNING=2026-11-06T10:41:07Z
want "proof passes with pods the run rolled, each at 0" 0 "$(CMAPI_PROOF_SINCE=$since STUB_START=2026-11-06T10:45:00Z run "$D/crc-proof.sh" "$P")"
for v in "" 2026-11-06 "2026-11-06 10:30:00" 2026-11-06T10:30:00+00:00 2026-13-06T10:30:00Z; do pstop "a run start of '$v'" "CMAPI_PROOF_SINCE=$v"
  ! grep -q '^oc ' "$ARGV_LOG" && grep -q '^FAIL: CMAPI_PROOF_SINCE' "$W/out" && ok "a run start of '$v' stops before the cluster is touched" || bad "a run start of '$v' was not refused first: $(tail -1 "$W/out")"; done
unset STUB_PROOF

# crc-rollback.sh: every delete names one object, from a fixed list, and goes only as recorded when the object was created
# (deploy/kind-import/receipts.sh; #895 for the imports, the issuer and the reader, #1044 for the rest), in this order. The two
# namespaces cmapi-imports and cmapi-system stay.
workloads=(KeycloakRealmImport/keycloak/cmapi Job/cmapi/cmapi-realm-sync Deployment/cmapi/cmapi-api Deployment/cmapi/cmapi-worker
  Deployment/cmapi/cmapi-portal ClusterRoleBinding//cmapi-deliverer ClusterRole//cmapi-deliverer
  ValidatingAdmissionPolicyBinding//cmapi-deliverer-managed-only ValidatingAdmissionPolicy//cmapi-deliverer-managed-only Pod/cmapi/cmapi-np-target)
in_cmapi=(Service/cmapi/cmapi-api Service/cmapi/cmapi-api-pods Service/cmapi/cmapi-worker Service/cmapi/cmapi-portal
  NetworkPolicy/cmapi/cmapi-metrics NetworkPolicy/cmapi/cmapi-front-door Route/cmapi/cmapi Route/cmapi/cmapi-mockup
  ServiceMonitor/cmapi/cmapi-api ServiceMonitor/cmapi/cmapi-worker PrometheusRule/cmapi/cmapi
  PersesDashboard/cmapi/cmapi-service-health PersesDashboard/cmapi/cmapi-change-flow PersesDashboard/cmapi/cmapi-approvals
  PersesDashboard/cmapi/cmapi-capacity-placement PersesDashboard/cmapi/cmapi-namespace-efficiency PersesDashboard/cmapi/cmapi-fleet-dependencies
  PersesDashboard/cmapi/cmapi-access PersesDashboard/cmapi/cmapi-system-resources PersesDatasource/cmapi/cmapi-thanos
  ConfigMap/cmapi/cmapi-env ConfigMap/cmapi/cmapi-config ConfigMap/cmapi/cmapi-trust ConfigMap/cmapi/cmapi-trusted-ca ConfigMap/cmapi/cmapi-portal-config
  Secret/cmapi/cmapi-keys Secret/cmapi/cmapi-keycloak Secret/cmapi/cmapi-test-users
  ServiceAccount/cmapi/cmapi-api ServiceAccount/cmapi/cmapi-worker ServiceAccount/cmapi/cmapi-jobs
  ImageStream/cmapi/cmapi ImageStream/cmapi/cmapi-portal Namespace//cmapi-np-probe)
imports=(Secret/cmapi-imports/cmapi-issuer-crc Secret/cmapi-imports/cmapi-cluster-crc RoleBinding/cmapi-system/cmapi-issuer-renew
  Role/cmapi-system/cmapi-issuer-renew ServiceAccount/cmapi-system/cmapi-issuer ClusterRole//cmapi-issuer
  ValidatingAdmissionPolicyBinding//cmapi-issuer-declared-only ValidatingAdmissionPolicy//cmapi-issuer-declared-only
  RoleBinding/openshift-monitoring/cmapi-reader-metrics-api RoleBinding/openshift-monitoring/cmapi-reader-thanos-route
  RoleBinding/openshift-monitoring/cmapi-reader-grant-check Role/openshift-monitoring/cmapi-reader-thanos-route
  Role/openshift-monitoring/cmapi-reader-grant-check RoleBinding/cmapi-system/cmapi-reader-renew Role/cmapi-system/cmapi-reader-renew
  ServiceAccount/cmapi-system/cmapi-reader ClusterRoleBinding//cmapi-reader ClusterRole//cmapi-reader)
# The test users' Secret goes last, after the users themselves (#1153).
recorded=("${workloads[@]}" Cluster/cmapi/cmapi-db "${in_cmapi[@]}" "${imports[@]}" Secret/cmapi/cmapi-ldap-test-users)
want "rollback needs --yes" 2 "$(run "$D/crc-rollback.sh")"; [ ! -s "$ARGV_LOG" ] && ok "and does nothing without it" || bad "it ran without --yes"
seed_receipts "${recorded[@]}"
: >"$ARGV_LOG.ldap-deleted"; want "rollback" 0 "$(STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes)"
check_deletes() { python3 - "$ARGV_LOG" "${recorded[@]}" <<'PY'
import re,sys
# Nothing by name, the LDAP script's Secret included (#1153). Everything goes only at its own path, with the recorded uid as a
# precondition (#895's second review, #1044): the path worked out here, apart from the scripts' own table.
ok={"--raw /api/v1/persistentvolumes/pv-1 -f -"}
apis={"Secret":"/api/v1","ServiceAccount":"/api/v1","ConfigMap":"/api/v1","Service":"/api/v1","Pod":"/api/v1","Namespace":"/api/v1",
      "Role":"/apis/rbac.authorization.k8s.io/v1","RoleBinding":"/apis/rbac.authorization.k8s.io/v1",
      "ClusterRole":"/apis/rbac.authorization.k8s.io/v1","ClusterRoleBinding":"/apis/rbac.authorization.k8s.io/v1",
      "ValidatingAdmissionPolicy":"/apis/admissionregistration.k8s.io/v1","ValidatingAdmissionPolicyBinding":"/apis/admissionregistration.k8s.io/v1",
      "Deployment":"/apis/apps/v1","Job":"/apis/batch/v1","NetworkPolicy":"/apis/networking.k8s.io/v1","Route":"/apis/route.openshift.io/v1",
      "ImageStream":"/apis/image.openshift.io/v1","ServiceMonitor":"/apis/monitoring.coreos.com/v1","PrometheusRule":"/apis/monitoring.coreos.com/v1",
      "PersesDashboard":"/apis/perses.dev/v1alpha2","PersesDatasource":"/apis/perses.dev/v1alpha2","Cluster":"/apis/postgresql.cnpg.io/v1",
      "KeycloakRealmImport":"/apis/k8s.keycloak.org/v2beta1"}
plurals={"ValidatingAdmissionPolicy":"validatingadmissionpolicies","NetworkPolicy":"networkpolicies"}
for r in sys.argv[2:]:
    kind, ns, n = r.split("/")
    ok.add("--raw " + apis[kind] + (f"/namespaces/{ns}" if ns else "") + "/" + plurals.get(kind, kind.lower() + "s") + f"/{n} -f -")
bad=[]
for line in open(sys.argv[1]):
    if not line.startswith("oc delete "): continue
    words=[w for w in line[len("oc delete "):].split() if not w.startswith(("--ignore-not-found","--wait","--timeout"))]
    if " ".join(words) not in ok: bad.append(line.strip())
print("\n".join(bad)); sys.exit(1 if bad else 0)
PY
}
if out=$(check_deletes); then ok "rollback deletes only named objects from its list"; else bad "rollback deleted: $out"; fi
lower_names() { local r kind name; for r in "$@"; do IFS=/ read -r kind _ name <<<"$r"; printf '%s/%s,' "$(tr '[:upper:]' '[:lower:]' <<<"$kind")" "$name"; done; }
# The database's PV has no receipt of its own: it goes last, once its claim is gone, as the volume of the claim the Cluster owned.
want_order=$(lower_names "${workloads[@]}" Cluster/cmapi/cmapi-db "${in_cmapi[@]}" "${imports[@]}")persistentvolume/pv-1,secret/cmapi-ldap-test-users,
[ "$(sed -n 's/^oc-deleted //p' "$ARGV_LOG" | tr '\n' ',')" = "$want_order" ] \
  && ok "it deletes each recorded object, each import before its identity, a binding before its Role, the issuer's grant before its policy" || bad "rollback's recorded deletes: $(sed -n 's/^oc-deleted //p' "$ARGV_LOG" | tr '\n' ',')"
if grep -qE '^oc delete (namespace cmapi-(imports|system)|--raw /api/v1/namespaces/cmapi-(imports|system) )' "$ARGV_LOG"; then bad "a namespace was deleted whole"; else ok "and namespaces cmapi-imports and cmapi-system stay, with whatever else is in them"; fi
# Kept (#895's third review): a gone object's uid authorizes nothing, and keeping it means no teardown takes away a newer receipt.
[ "$(find "$CMAPI_RECEIPTS/crc" -type f | wc -l | tr -d ' ')" = "${#recorded[@]}" ] && ok "and the receipts are kept" || bad "receipts: $(find "$CMAPI_RECEIPTS/crc" -type f)"
# LDAP: only the 23 full names of what the run added, and no other.
sed -n 's/^dn: //p' "$W/repo/examples/cmapi-sso/ldap/cmapi-groups.ldif" >"$W/ldap-want"; awk -F'\t' '!/^#/ && NF {print "cn=" $1 ",ou=People,dc=ephico2real,dc=com"}' "$W/repo/examples/cmapi-sso/ldap/test-identities.tsv" >>"$W/ldap-want"
[ "$(LC_ALL=C sort "$ARGV_LOG.ldap-deleted")" = "$(LC_ALL=C sort "$W/ldap-want")" ] && [ "$(wc -l <"$W/ldap-want" | tr -d ' ')" = 23 ] && ok "rollback gives ldapdelete exactly the 10 new groups and 13 test users, by full dn" || bad "rollback's LDAP deletes: $(cat "$ARGV_LOG.ldap-deleted")"
if grep -qE 'cmapi-(viewers|requesters|onboarding|prod-approvers)|john\.doe' "$ARGV_LOG.ldap-deleted"; then bad "rollback reached an entry the run did not add"; else ok "rollback reaches no other LDAP entry"; fi
if grep -qE 'delete .*(namespace cmapi( |$)|--raw /api/v1/namespaces/cmapi |cmapi-ldap-bind|realm-secrets)' "$ARGV_LOG"; then bad "rollback touched namespace cmapi, the bind Secret or the realm's Secret"; else ok "namespace cmapi, cmapi-ldap-bind and the realm's Secret stay"; fi
if grep -qF 'admin/realms' "$ARGV_LOG"; then bad "rollback touched the realm without being asked"; else ok "the realm stays unless asked"; fi
: >"$ARGV_LOG"; [ "$(STUB_MANAGED_LEFT=namespace/team-a run "$D/crc-rollback.sh" --yes)" != 0 ] && ok "rollback stops while a namespace cmapi delivered is there" || bad "rollback went on with a delivered namespace there"
if grep -q '^oc delete ' "$ARGV_LOG"; then bad "and it deleted before stopping"; else ok "and deleted nothing"; fi
# #895's second review: one of those objects there without its receipt (made before receipts, or by someone else), or with another
# uid (restored from a backup, labels and all), stops the rollback before any delete, and says the command to delete it by hand; so
# does an oc that is not CRC's. One replaced after the check is refused (409), and nothing recorded goes.
stops_first() { # <label>: the last rollback stopped before any delete
  # An LDAP delete is a multi-line program in the argv log: the stub's own record of what ldapdelete was given counts, not a grep.
  [ "$rc" != 0 ] && ! grep -qE '^oc delete ' "$ARGV_LOG" && [ ! -s "$ARGV_LOG.ldap-deleted" ] && ok "rollback, $1: stops before any delete" \
    || bad "rollback, $1: rc $rc, $(grep -E '^oc delete' "$ARGV_LOG" | head -3 | tr '\n' ' ')"
}
says_too() { grep -qF -- "$1" "$W/out" && ok "and it says: $1" || bad "the message does not say \"$1\": $(tr '\n' ' ' <"$W/out" | head -c 300)"; }
seed_receipts; rc=$(STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes); stops_first "no receipts at all"
says_too "oc delete clusterrole cmapi-issuer"; says_too "oc delete secret cmapi-cluster-crc -n cmapi-imports"
seed_receipts "${workloads[@]}" Cluster/cmapi/cmapi-db "${in_cmapi[@]}" "${imports[@]:0:5}" "${imports[@]:6}"; rc=$(STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes); stops_first "no receipt for the issuer's ClusterRole"
for case in STUB_RESTORED=clusterrole/cmapi-issuer STUB_RESTORED=secret/cmapi-cluster-crc STUB_SERVER=https://api.other.example:6443; do
  seed_receipts "${recorded[@]}"; rc=$(export "${case?}"; STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes); stops_first "$case"
done
seed_receipts "${recorded[@]}"; rc=$(STUB_REPLACED=clusterrole/cmapi-issuer STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes)
[ "$rc" != 0 ] && ! grep -q '^oc-deleted ' "$ARGV_LOG" && ok "a ClusterRole replaced after the check: no recorded object is deleted" \
  || bad "a replaced ClusterRole: rc $rc, $(grep '^oc-deleted' "$ARGV_LOG" | tr '\n' ' ')"
# #1044: the rest of what the rollback deletes goes by receipt too. Here every object of the run is there, and receipts only for
# what #895 recorded: as far as any receipt says, the workloads, the database and cmapi's objects are someone else's of the same
# name. The rollback stops before any delete and says the command for each; so it does for one restored by someone else (another uid).
seed_receipts "${imports[@]}"; rc=$(STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes); stops_first "#1044, the workloads, the database and cmapi's objects there without receipts"
says_too "oc delete deployment cmapi-api -n cmapi"; says_too "oc delete cluster.postgresql.cnpg.io cmapi-db -n cmapi"; says_too "oc delete clusterrolebinding cmapi-deliverer"
for case in STUB_RESTORED=deployment/cmapi-api STUB_RESTORED=secret/cmapi-keycloak STUB_RESTORED=cluster/cmapi-db STUB_RESTORED=route/cmapi STUB_RESTORED=namespace/cmapi-np-probe; do
  seed_receipts "${recorded[@]}"; rc=$(export "${case?}"; STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes); stops_first "#1044, $case"
done
says_too "oc delete namespace cmapi-np-probe"   # finding 9: a namespace there without its receipt is named with its command too
# The database's claim and PV have no receipt: each goes only through the Cluster's. A claim another Cluster owns stays, with its PV.
seed_receipts "${recorded[@]}"; want "rollback with a claim cmapi-db-1 that another Cluster owns" 0 "$(STUB_PVC_OWNER=uid-of-another-cluster STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes)"
if grep -qE '^oc delete (pvc|pv|--raw /api/v1/persistentvolumes)' "$ARGV_LOG"; then bad "a claim or PV that is not this run's was deleted"; else ok "and that claim and its PV stay"; fi
says_too "oc delete pvc cmapi-db-1 -n cmapi"
# Review of #1151, finding 10: each half of the PV's check alone (another claim's uid; this claim's, but Bound), each through run, so
# the rollback must reach the PV's read and finish.
for who in uid-of-another-claim/Released uid-pvc-cmapi-db-1/Bound; do
  seed_receipts "${recorded[@]}"; rc=$(STUB_PV_WHO=$who STUB_PV_OLD_WHO=inkcast/other/Bound STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes)
  [ "$rc" = 0 ] && grep -q '^oc get pv pv-1 ' "$ARGV_LOG" && ! grep -qE '^oc delete (pv |--raw /api/v1/persistentvolumes)' "$ARGV_LOG" && grep -q '^note .*PV pv-1 left alone' "$W/out" \
    && ok "a PV that is not ours stays: $who" || bad "the PV, $who: rc $rc, $(grep -E '^oc (get pv|delete --raw /api/v1/persistentvolumes)' "$ARGV_LOG" | tr '\n' ' ')"
done
# Review of #1151, finding 5: no claim, a claim not bound yet, or a volume already gone each leave a note, and the rollback goes on to
# LDAP and the rest: an empty volume name must never reach oc get pv, which fails on it and would end the rollback halfway.
for case in STUB_NO_PVC=1 STUB_PVC_VOLUME= STUB_PV_GONE=1; do
  seed_receipts "${recorded[@]}"; : >"$ARGV_LOG.ldap-deleted"
  want "rollback, $case" 0 "$(export "${case?}"; STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes)"
  grep -q '^note .*PV' "$W/out" && [ -s "$ARGV_LOG.ldap-deleted" ] && ! grep -qE '^oc (get pv  |delete --raw /api/v1/persistentvolumes)' "$ARGV_LOG" \
    && ok "and it notes the PV, deletes none, and goes on to LDAP" || bad "rollback, $case: $(grep '^note' "$W/out" | head -2 | tr '\n' ' ')"
done
# What the owner made by hand has no receipt: it stays, and the rollback says how to delete each.
seed_receipts "${recorded[@]}"; want "rollback with the owner's own Secrets there" 0 "$(STUB_OWNERS=1 STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes)"
if grep -qE '^oc delete .*cmapi-git' "$ARGV_LOG"; then bad "the owner's own Secret or ConfigMap was deleted"; else ok "and the owner's cmapi-git* objects stay"; fi
says_too "oc delete secret cmapi-git-bot -n cmapi"; says_too "oc delete configmap cmapi-git-bot-known-hosts -n cmapi"
# Review of #1151, finding 9: a read of the owner's objects that fails is not "not there": the rollback still names each.
seed_receipts "${recorded[@]}"; want "rollback when the owner's objects cannot be read" 0 "$(STUB_OWNERS_FORBIDDEN=1 STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes)"
says_too "cannot tell whether secret cmapi-git-bot is in cmapi"
# Review of #1151, finding 1 (#1153): the test users' Secret goes by its receipt, never by name. One restored by someone else
# (another uid) stops the rollback before any delete, in LDAP too, and the rollback says the command.
seed_receipts "${recorded[@]}"; rc=$(STUB_RESTORED=secret/cmapi-ldap-test-users STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes)
stops_first "#1153, Secret cmapi-ldap-test-users restored by someone else"; says_too "oc delete secret cmapi-ldap-test-users -n cmapi"
# A verbose oc through the whole rollback: the Secrets it deletes and the one the LDAP script deletes answer with their bodies.
seed_receipts "${recorded[@]}"; : >"$ARGV_LOG.ldap-deleted"
want "rollback with a verbose oc" 0 "$(STUB_VERBOSE=1 STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes)"; no_secret "$W/out" "#1044, the rollback, a verbose oc"
# The realm path, under bash -x and -a with an oc at -v=9, a ~/.curlrc that traces, and the names secret and token exported by the
# caller: the realm admin's client secret and its access token reach no output and no child's environment (#895's second review,
# #1044). The realm's copy of its secrets goes by its receipt, like the rest.
seed_receipts "${recorded[@]}" Secret/keycloak/cmapi-realm-secrets
want "rollback --delete-realm under bash -ax, a verbose oc, a curlrc that traces" 0 "$(CMAPI_CRC_CA=$W/ca.pem STUB_REALM=1 STUB_CURLRC=1 STUB_VERBOSE=1 STUB_ISSUER_VERSION=4 secret=old token=old run bash -ax "$D/crc-rollback.sh" --yes --delete-realm --owner-approved)"
no_secret "$W/out" "#1044, the realm path under bash -ax"; grep -qF "realm cmapi deleted" "$W/out" && ok "and the realm is deleted" || bad "the realm path: $(tail -3 "$W/out" | tr '\n' ' ')"
if grep '^curl ' "$ARGV_LOG" | grep -qv '^curl -q '; then bad "a curl of the realm path reads ~/.curlrc (no -q first)"; else ok "every curl of the realm path has -q first, so it reads no ~/.curlrc"; fi
grep -qxF 'oc-deleted secret/cmapi-realm-secrets' "$ARGV_LOG" && ! grep -q '^oc delete secret cmapi-realm-secrets' "$ARGV_LOG" \
  && ok "and the realm's Secret goes by its receipt" || bad "the realm's Secret: $(grep 'realm-secrets' "$ARGV_LOG" | tr '\n' ' ')"
seed_receipts "${recorded[@]}"; rc=$(CMAPI_CRC_CA=$W/ca.pem STUB_REALM=1 STUB_ISSUER_VERSION=4 run "$D/crc-rollback.sh" --yes --delete-realm --owner-approved)
stops_first "#1044, --delete-realm with the realm's Secret there without its receipt"
if grep -qF 'admin/realms' "$ARGV_LOG"; then bad "and the realm was deleted all the same"; else ok "and the realm stays"; fi
want "rollback: --delete-realm alone is refused" 2 "$(run "$D/crc-rollback.sh" --yes --delete-realm)"
if grep -qE 'delete ' "$ARGV_LOG"; then bad "it deleted something first"; fi
seed_receipts "${recorded[@]}"
cp "$ARGV_LOG" "$W/rollback-argv"; : >"$ARGV_LOG.ldap-deleted"; [ "$(STUB_ISSUER_VERSION=4 STUB_LDAP_AFTER=b run "$D/crc-rollback.sh" --yes)" != 0 ] && ok "rollback fails when the rest of the directory moved" || bad "rollback passed with the rest of the directory moved"

# #1153: a release on an empty CRC. The chart includes a Secret, a cluster object, a hook
# and a Deployment that is already there. Only the create replies can supply a receipt.
cp "$SRC/release-crc.sh" "$D/"
if [ -f "$SRC/release-chart.py" ]; then cp "$SRC/release-chart.py" "$D/"; fi
cp "$SRC/kind-import/handover.py" "$D/kind-import/"
cp -R "$SRC/environments" "$D/"
cat >"$W/bin/podman" <<'P'
#!/usr/bin/env bash
echo "podman $*" >>"$ARGV_LOG"
case "$1" in
  run) git rev-parse --short=10 HEAD;;
  login) [ -z "${STUB_LOGIN_REFUSED:-}" ] && [ "${*: -2:1}" = --password-stdin ] && [ "$(cat)" = "$TOKEN" ] || { echo "Error: logging in: invalid username/password" >&2; exit 1; };;
esac
P
cat >"$W/bin/helm" <<'H'
#!/usr/bin/env bash
echo "helm $*" >>"$ARGV_LOG"
echo "$SECRETVAL" >&2  # the diagnostic of a verbose client
case "$1" in
  status)
    # The objects of the template below, without its hook: the same set, or that set less the bot Secret.
    same='kind: Namespace\nmetadata: {name: cmapi-imports}\n---\nkind: Secret\nmetadata: {name: cmapi-keys, namespace: cmapi}\n---\nkind: RoleBinding\nmetadata: {name: cmapi-imports-reader, namespace: cmapi-imports}\n---\nkind: Role\nmetadata: {name: cmapi-imports-reader, namespace: cmapi-imports}\n---\nkind: Deployment\nmetadata: {name: cmapi-api, namespace: cmapi}'
    all="$same"'\n---\nkind: Secret\nmetadata: {name: cmapi-git-bot, namespace: cmapi}'
    foreign='kind: Service\nmetadata: {namespace: cmapi, name: foreign}'
    answer() { printf '{"info":{"status":"%s"},"manifest":"%s"}\n' "$1" "$2"; }
    # helm status [--revision N] <release>: the last revision, or the one asked for. After a failed upgrade (failed-upgrade*),
    # revision 1 is the deployed one Helm upgrades from, and revision 2 the failed one.
    revision=; if [ "$2" = --revision ]; then revision=$3; fi
    case "${STUB_SCENARIO:-}/$revision" in
      prune/) answer deployed "$foreign";;
      upgrade-added/) answer deployed "$same";;
      upgrade-same/|someone-changed-a-field/) answer deployed "$all";;
      failed-install/) answer failed "$all";;
      failed-upgrade/) answer failed "$all"'\n---\n'"$foreign";;
      failed-upgrade/1) answer deployed "$all";;
      failed-upgrade-prune/) answer failed "$all";;
      failed-upgrade-prune/1) answer deployed "$foreign";;
      *) echo "Error: release: not found" >&2; exit 1;;
    esac;;
  history)
    case "${STUB_SCENARIO:-}" in
      failed-install) echo '[{"revision":1,"status":"failed"}]';;
      failed-upgrade*) echo '[{"revision":1,"status":"deployed"},{"revision":2,"status":"failed"}]';;
      *) exit 2;;
    esac;;
  template)
    if [ "${STUB_SCENARIO:-}" = owned-elsewhere ]; then
      echo 'Error: Unable to continue with install: Namespace "cmapi-imports" in namespace "" exists and cannot be imported into the current release: invalid ownership metadata; current value is '"$SECRETVAL" >&2
      exit 1
    fi
    cat <<EOF
kind: Namespace
metadata: {name: cmapi-imports}
---
kind: Secret
metadata: {name: cmapi-keys, namespace: cmapi}
stringData: {token: $SECRETVAL}
---
kind: Secret
metadata: {name: cmapi-git-bot, namespace: cmapi}
---
kind: RoleBinding
metadata: {name: cmapi-imports-reader, namespace: cmapi-imports}
---
kind: Role
metadata: {name: cmapi-imports-reader, namespace: cmapi-imports}
---
kind: Deployment
metadata: {name: cmapi-api, namespace: cmapi}
---
kind: Job
metadata: {name: cmapi-realm-sync, namespace: cmapi, annotations: {helm.sh/hook: "post-install,post-upgrade", helm.sh/hook-weight: "10"}}
---
kind: Job
metadata: {name: cmapi-git-bootstrap, namespace: cmapi, annotations: {helm.sh/hook: "post-install,post-upgrade", helm.sh/hook-weight: "5"}}
EOF
    ;;
  install|upgrade)
    # Helm 4's server-side apply, refused on a field that another manager changed on the cluster since the last release. Helm joins the
    # errors of several objects with " && " (pkg/kube/client.go, joinErrors), so a webhook's message, a value in it, is on the same line.
    # The third field has a value right after it: only the field's name may be printed, whatever follows it.
    if [ "${STUB_SCENARIO:-}" = someone-changed-a-field ]; then
      printf '%s\n' 'Error: UPGRADE FAILED: conflict occurred while applying object cmapi/cmapi-api apps/v1, Kind=Deployment: Apply failed with 3 conflicts: conflicts with "kubectl-edit" using apps/v1:' \
        '- .spec.replicas' '- .spec.template.spec.containers[name="api"].image' \
        "- .data.password=$SECRETVAL"' && server-side apply failed for object cmapi/cmapi-keys /v1, Kind=Secret: admission webhook "check" denied the request: the password conflicts with "'"$SECRETVAL"'"' \
        "- .data.password=$SECRETVAL" >&2
      exit 1
    fi;;
  *) exit 2;;
esac
H
chmod +x "$W/bin/helm" "$W/bin/podman"
seed_receipts
release() { rm -f "$ARGV_LOG".job-*; STUB_RELEASE=1 STUB_CHART=1 STUB_VERBOSE=1 run "$D/release-crc.sh" "$@"; }
# release-chart.py needs PyYAML: a python3 without it stops the release before its first write.
mkdir -p "$W/nosite"; printf '#!/bin/sh\nexec %s -S "$@"\n' "$(command -v python3)" >"$W/nosite/python3"; chmod +x "$W/nosite/python3"
rc=$(PATH="$W/nosite:$PATH" release)
[ "$rc" != 0 ] && ! grep -qE '^(oc create|podman push|helm )' "$ARGV_LOG" && grep -q PyYAML "$W/out" \
  && ok "release without PyYAML stops before a write" || bad "release without PyYAML went on: rc $rc"
# Review of #1173 (reviewer 2): a refused registry login ends with a message, before anything is created; podman's own output is withheld.
rc=$(STUB_LOGIN_REFUSED=1 release)
[ "$rc" != 0 ] && grep -q 'ERROR: podman login to .* failed' "$W/out" && ! grep -qE '^(oc create|podman push|helm )' "$ARGV_LOG" \
  && ok "a refused registry login stops the release with a message" || bad "a refused registry login: rc $rc, $(tail -1 "$W/out")"
want "release creates the missing objects" 0 "$(release)"
no_secret "$W/out" "release including the login and chart Secret"
for obj in Namespace//cmapi ImageStream/cmapi/cmapi ImageStream/cmapi/cmapi-portal Namespace//cmapi-imports Secret/cmapi/cmapi-keys Job/cmapi/cmapi-realm-sync Job/cmapi/cmapi-git-bootstrap; do
  IFS=/ read -r kind ns name <<<"$obj"
  uid=$(cat "$CMAPI_RECEIPTS/crc/$kind.${ns:--}.$name" 2>/dev/null)
  want "release records the create uid for $obj" "uid-$(tr '[:upper:]' '[:lower:]' <<<"$kind")-$name" "$uid"
done
[ ! -e "$CMAPI_RECEIPTS/crc/Deployment.cmapi.cmapi-api" ] && ok "no receipt for an existing deployment" || bad "release adopted an existing deployment"
grep -Eq '^helm (install|upgrade) .*--no-hooks' "$ARGV_LOG" && grep -qxF 'oc-deleted job/cmapi-realm-sync' "$ARGV_LOG" \
  && ok "the hook runs and goes by receipt" || bad "the hook is left to Helm's by-name cleanup"
# The template lists the weight-10 Job first: the weight-5 one still runs, and goes, before it (Helm's own order of hooks).
[ "$(grep -x 'oc-deleted job/cmapi-.*' "$ARGV_LOG" | tr '\n' ' ')" = "oc-deleted job/cmapi-git-bootstrap oc-deleted job/cmapi-realm-sync " ] \
  && ok "the hooks run in weight order" || bad "the hooks' order: $(grep -x 'oc-deleted job/cmapi-.*' "$ARGV_LOG" | tr '\n' ' ')"
# Review of #1173 (second and third pass): Helm 4 applies server-side, and its apply conflicts with a create by any other field manager
# (measured on kind: every install and upgrade failed). So each create carries Helm's manager, and its entry is made Helm's Apply
# entry before Helm runs. Never handed over: a hook Job, which Helm does not apply, and the Deployment, which holds no receipt.
chart_objects="namespace/cmapi-imports role/cmapi-imports-reader rolebinding/cmapi-imports-reader secret/cmapi-git-bot secret/cmapi-keys "
handed_over() { # <label> <objects, sorted>: exactly these were handed over, each before Helm ran, and nothing after it (a hook Job, say)
  local handed after
  handed=$(awk '/^helm (install|upgrade) / { exit } /^oc-handed / { print $2 }' "$ARGV_LOG" | sort | tr '\n' ' ')
  after=$(awk '/^helm (install|upgrade) / { helm = 1 } helm && /^oc-(patch|handed) / { print $2 }' "$ARGV_LOG" | sort -u | tr '\n' ' ')
  [ "$handed" = "$2" ] && [ -z "$after" ] && grep -qE '^helm (install|upgrade) ' "$ARGV_LOG" && ok "$1: handed to Helm's Apply entry before Helm runs: $handed" \
    || bad "$1: handed over before Helm: '$handed', not '$2'; patched after Helm: '$after'"
}
handed_over "a first install" "$chart_objects"
want "and all 7 creates carry Helm's field manager" "7 0" "$(grep -c '^oc create --field-manager=helm -f - ' "$ARGV_LOG") $(grep -c '^oc create -f - ' "$ARGV_LOG")"
# Rollback sees just the chart Secrets, imports grants and streams from this release.
absent=
for obj in "${recorded[@]}"; do
  case "$obj" in Secret/cmapi/cmapi-keys|ImageStream/*) continue;; esac
  IFS=/ read -r kind ns name <<<"$obj"
  absent="$absent $(tr '[:upper:]' '[:lower:]' <<<"$kind")/$name"
done
want "rollback with only release receipts" 0 "$(STUB_CHART=1 STUB_ABSENT="$absent job/cmapi-git-bootstrap role/cmapi-imports-renewer rolebinding/cmapi-imports-renewer" STUB_NO_PVC=1 run "$D/crc-rollback.sh" --yes)"
for obj in secret/cmapi-keys secret/cmapi-git-bot role/cmapi-imports-reader rolebinding/cmapi-imports-reader imagestream/cmapi imagestream/cmapi-portal; do
  grep -qxF "oc-deleted $obj" "$ARGV_LOG" && ok "rollback deleted $obj by its release receipt" || bad "rollback missed $obj from the release"
done
# Receipts are never removed: a chart-made bot Secret that is gone, then the owner's own of that name. The rollback leaves the
# owner's and goes on; it must not stop on the old receipt.
want "rollback with an old bot Secret receipt and the owner's Secret" 0 "$(STUB_CHART=1 STUB_RESTORED=secret/cmapi-git-bot STUB_ABSENT="$absent job/cmapi-git-bootstrap role/cmapi-imports-renewer rolebinding/cmapi-imports-renewer" STUB_NO_PVC=1 run "$D/crc-rollback.sh" --yes)"
! grep -qxF "oc-deleted secret/cmapi-git-bot" "$ARGV_LOG" && ok "the owner's bot Secret stays" || bad "rollback deleted the owner's bot Secret"
for scenario in conflict denied empty-uid foreign-job prune; do
  seed_receipts
  rc=$(STUB_SCENARIO=$scenario release --deploy-only)
  [ "$rc" != 0 ] && ! grep -q '^oc delete ' "$ARGV_LOG" \
    && ok "release stops without a delete on $scenario" || bad "release did not stop safely on $scenario"
  if [ "$scenario" != foreign-job ] && [ -e "$CMAPI_RECEIPTS/crc/Secret.cmapi.cmapi-keys" ]; then bad "$scenario left a Secret receipt"; fi
  if [ "$scenario" = prune ] && grep -q '^helm upgrade ' "$ARGV_LOG"; then bad "Helm was allowed to prune"; fi
  ! grep -q Traceback "$W/out" && ok "release $scenario stops with a message, not a traceback" || bad "release $scenario ended in a traceback"
  no_secret "$W/out" "release $scenario"
done
# An object changed since it was read (409) is read and patched again, five times at most. The fifth patch counts when it is taken.
seed_receipts
want "a handover taken at the fifth patch goes on" 0 "$(STUB_CONFLICTS=4 release --deploy-only)"
handed_over "four conflicts" "$chart_objects"
# <scenario> <conflicts> <patches of the Namespace> <what it says>: a handover that fails stops the release before Helm runs.
for case in "handover-refused 0 1 Error from server (Forbidden)" "- 99 5 after 5 patches"; do
  read -r scenario conflicts patches says <<<"$case"
  seed_receipts
  rc=$(STUB_SCENARIO=$scenario STUB_CONFLICTS=$conflicts release --deploy-only)
  [ "$rc" != 0 ] && ! grep -qE '^helm (install|upgrade) ' "$ARGV_LOG" && [ "$(grep -c '^oc-patch ' "$ARGV_LOG")" = "$patches" ] && grep -qF "$says" "$W/out" && grep -q 'Namespace//cmapi-imports' "$W/out" \
    && ok "the release stops before Helm, at patch $patches, and names the object: $says" || bad "'$says': rc $rc, $(grep -c '^oc-patch ' "$ARGV_LOG") patches, $(tail -1 "$W/out")"
  no_secret "$W/out" "a handover that fails: $says"
done
# Someone deletes our Namespace and makes another of that name between our read and our patch: it has another uid, and is left alone.
seed_receipts
want "release with an object replaced by someone else" 0 "$(STUB_SCENARIO=replaced release --deploy-only)"
want "the replacement gets no patch after the refused one" 1 "$(grep -c '^oc-patch namespace/cmapi-imports' "$ARGV_LOG")"
handed_over "a replaced object" "${chart_objects#namespace/cmapi-imports }"
# A run that stopped between a create and its handover: the next run finds the object there, with its receipt, and hands it over.
seed_receipts Namespace//cmapi-imports
want "release after a run that stopped before a handover" 0 "$(STUB_SCENARIO=upgrade-same STUB_THERE=namespace/cmapi-imports release --deploy-only)"
handed_over "an object of an interrupted run" "$chart_objects"
# A receipt that cannot be read (its mode, here) stops the release before Helm, and the message names the object. Root reads any file.
if [ "$(id -u)" != 0 ]; then
  seed_receipts Namespace//cmapi-imports; chmod 000 "$CMAPI_RECEIPTS/crc/Namespace.-.cmapi-imports"
  rc=$(STUB_SCENARIO=upgrade-same STUB_THERE=namespace/cmapi-imports release --deploy-only)
  [ "$rc" != 0 ] && ! grep -qE '^(helm (install|upgrade)|oc-patch) ' "$ARGV_LOG" && grep -q 'cannot read the receipt of Namespace//cmapi-imports' "$W/out" \
    && ok "a receipt that cannot be read stops the release before Helm, and the message names the object" || bad "an unreadable receipt: rc $rc, $(tail -1 "$W/out")"
  no_secret "$W/out" "a receipt that cannot be read"
  chmod 600 "$CMAPI_RECEIPTS/crc/Namespace.-.cmapi-imports"
fi
# The pattern of what may be printed is searched in a time that grows with the output, not with its square: the base64 of a text is
# one long run of letters, and a client that prints a Secret prints such a run. 40000 letters took 11 s before the \b.
python3 - "$D/release-chart.py" <<'PY' && ok "a long run of letters in a client's output is searched at once" || bad "the pattern takes over 2 s on 40000 letters"
import re, sys, time
source = open(sys.argv[1]).read()
exec(source[source.index('NAME = r"'):source.index("def run(")])
start = time.perf_counter(); SAFE.findall("A" * 40000)
sys.exit(time.perf_counter() - start > 2)
PY
# A field someone changed on the cluster between two releases: Helm 4 refuses to overwrite it, and the release says which
# object, whose change and which fields, and nothing else of Helm's output.
seed_receipts
rc=$(STUB_SCENARIO=someone-changed-a-field release --deploy-only)
[ "$rc" != 0 ] && grep -q 'object cmapi/cmapi-api apps/v1, Kind=Deployment' "$W/out" && grep -q 'conflicts with "kubectl-edit"' "$W/out" && grep -qF -- '- .spec.replicas' "$W/out" && grep -qF -- '- .spec.template.spec.containers[name="api"].image' "$W/out" \
  && ok "a conflict with someone's change names the object, the manager and the fields" || bad "the conflict was hidden: $(tail -1 "$W/out")"
no_secret "$W/out" "release someone-changed-a-field"
# Helm refuses an object it does not own; the release says which one, and nothing else of Helm's output.
seed_receipts
rc=$(STUB_SCENARIO=owned-elsewhere release --deploy-only)
[ "$rc" != 0 ] && grep -q 'Namespace "cmapi-imports" in namespace "" exists and cannot be imported' "$W/out" \
  && ok "release names the object Helm will not adopt" || bad "release hid why Helm refused: $(tail -1 "$W/out")"
no_secret "$W/out" "release owned-elsewhere"
# Helm's rollback deletes by name what the failed upgrade added (pkg/action/rollback.go, Update from the failed release to the last
# good one): --atomic only for the same set of objects, and only when asked.
for case in "upgrade-same true --atomic" "upgrade-added true" "upgrade-same false"; do
  read -r scenario atomic flag <<<"$case"
  seed_receipts
  want "release on $scenario with RELEASE_ATOMIC=$atomic" 0 "$(RELEASE_ATOMIC=$atomic STUB_SCENARIO=$scenario release --deploy-only)"
  line=$(grep '^helm upgrade ' "$ARGV_LOG")
  if [ -n "$flag" ]; then [[ $line == *" --atomic"* ]] && ok "$scenario upgrades with --atomic" || bad "$scenario upgraded without --atomic"
  else [ -n "$line" ] && [[ $line != *"--atomic"* ]] && ok "$scenario upgrades without --atomic" || bad "$scenario: no upgrade, or --atomic"; fi
  handed_over "$scenario" "$chart_objects"
  # Helm's default keeps 10 revision records, each a copy of the rendered Secrets, and prunes its own older ones: no --history-max 0.
  [[ $line != *--history-max* ]] && ok "$scenario leaves Helm's history limit at its default" || bad "$scenario changes Helm's history limit"
  no_secret "$W/out" "release $scenario"
done
# Review of #1173 (reviewer 2): a failed release is run again, not left for a person. Helm upgrades from the last deployed revision,
# or from the failed one when nothing was ever deployed (helm pkg/action/upgrade.go: v4.3.1 :251-270, v3.19.0 :222-236): the prune check reads that
# revision, and --atomic needs a deployed one to roll back to.
seed_receipts
want "release again after a failed install" 0 "$(STUB_SCENARIO=failed-install release --deploy-only)"
line=$(grep '^helm upgrade ' "$ARGV_LOG")
[ -n "$line" ] && [[ $line != *"--atomic"* ]] && ! grep -q '^helm install ' "$ARGV_LOG" \
  && ok "a failed install is upgraded, without --atomic" || bad "after a failed install: '$line'"
seed_receipts
want "release again after a failed upgrade" 0 "$(STUB_SCENARIO=failed-upgrade release --deploy-only)"
grep -q '^helm status --revision 1 ' "$ARGV_LOG" && [[ $(grep '^helm upgrade ' "$ARGV_LOG") == *" --atomic"* ]] \
  && ok "a failed upgrade is compared with the deployed revision, not the failed one" || bad "after a failed upgrade: $(grep '^helm ' "$ARGV_LOG" | tr '\n' ';')"
seed_receipts
rc=$(STUB_SCENARIO=failed-upgrade-prune release --deploy-only)
[ "$rc" != 0 ] && ! grep -q '^helm upgrade ' "$ARGV_LOG" && grep -q 'Helm would delete by name' "$W/out" \
  && ok "after a failed upgrade, an object only the deployed revision holds still stops the release" || bad "Helm was allowed to prune the deployed revision's object: rc $rc"
no_secret "$W/out" "release after a failed release"
# A hook Job that fails stops the release at once and is kept, with its receipt, for the next run to delete.
seed_receipts
rc=$(STUB_JOB_STATE=Failed release --deploy-only)
[ "$rc" != 0 ] && grep -q 'ERROR: Job cmapi-git-bootstrap failed' "$W/out" && ! grep -q '^oc-deleted job/' "$ARGV_LOG" \
  && [ "$(cat "$CMAPI_RECEIPTS/crc/Job.cmapi.cmapi-git-bootstrap" 2>/dev/null)" = uid-job-cmapi-git-bootstrap ] \
  && ok "a failed hook Job stops the release and is kept with its receipt" || bad "a failed hook Job: rc $rc, $(tail -1 "$W/out")"
no_secret "$W/out" "release with a failed hook Job"

# The reader baseline's advice must not undo the script's receipt check.
reader="$SRC/../examples/baseline/cmapi-reader-rbac.yaml"
if grep -q 'deploy/baseline-crc.sh' "$reader" && ! grep -q 'oc delete clusterrolebinding cmapi-reader-monitoring' "$reader"; then
  ok "the reader upgrade points to the receipt check"
else
  bad "the reader upgrade bypasses the receipt check"
fi

# baseline-crc.sh (#1044): the binding of an earlier baseline goes only by its receipt. One there without a receipt (made before
# receipts, or someone else's of that name) is left, and the baseline fails with the command to delete it by hand.
printf '#!/bin/sh\nexit 0\n' >"$D/kind-import/apply-in-order.sh"; chmod +x "$D/kind-import/apply-in-order.sh"
seed_receipts
want "baseline with no earlier binding" 0 "$(run "$D/baseline-crc.sh")"
rc=$(STUB_LEGACY_BINDING=1 run "$D/baseline-crc.sh")
[ "$rc" != 0 ] && ! grep -q '^oc delete ' "$ARGV_LOG" && ok "baseline: a binding cmapi-reader-monitoring with no receipt is left, and the baseline fails" || bad "baseline: rc $rc, $(grep '^oc delete' "$ARGV_LOG" | tr '\n' ' ')"
says_too "oc delete clusterrolebinding cmapi-reader-monitoring"
seed_receipts ClusterRoleBinding//cmapi-reader-monitoring
want "baseline with the earlier binding it recorded" 0 "$(STUB_LEGACY_BINDING=1 run "$D/baseline-crc.sh")"
grep -qxF 'oc-deleted clusterrolebinding/cmapi-reader-monitoring' "$ARGV_LOG" && ok "and that binding goes, by its receipt" || bad "baseline: the recorded binding stayed"
rm -f "$D/kind-import/apply-in-order.sh"

# #1044, the static rule: every call in these scripts that reads, writes or deletes a Secret, or asks for a token, sends the
# client's stderr nowhere (a verbose client logs the body there). It must be able to fail.
# Lines continued with a backslash are joined first, so a redirect on the next line counts. secrets.sh creates its Secrets with
# kc create -f -, which names no Secret, so that form counts too. Only /dev/null counts as nowhere: 2>&1 into a variable is shown.
# #1152 adds release-crc.sh and apply-bind-user.sh.
loud() {
  local f
  for f in "$@"; do
    awk '/\\$/ { sub(/\\$/, ""); printf "%s", $0; next } { print }' "$f" | grep -vE '^[[:space:]]*#' |
      grep -E '(oc_|oc|kc) (get|delete|create|patch) (secret|token) |kc create -f -' | grep -vE '2>/dev/null|>/dev/null 2>&1' | sed "s|^|$f: |"
  done | grep .
}
if loud "$D"/crc-*.sh "$D/baseline-crc.sh" "$SRC/secrets.sh" "$SRC/release-crc.sh" "$W/repo/examples/cmapi-sso/ldap/apply-test-identities.sh" "$W/repo/examples/cmapi-sso/ldap/apply-bind-user.sh"; then bad "a Secret or token call shows the client's stderr"; else ok "no Secret or token call shows the client's stderr"; fi
# shellcheck disable=SC2016  # the mutants' own lines, not expanded here
for mut in 'x=$(oc_ get secret s -n cmapi -o name)' 'x=$(oc_ get secret s 2>&1)' 'printf x | kc create -f - -o name' 'oc create secret generic s \\\n  --from-file=x=y >/dev/null'; do
  printf '%b\n' "$mut" >"$W/mut.sh"; if loud "$W/mut.sh" >/dev/null; then ok "and that rule can fail: $mut"; else bad "the stderr rule missed: $mut"; fi
done
# #1152: no credential on podman's argument list, where ps shows it: the session token goes by --password-stdin.
if grep -nE 'podman login .*(-p |--password[ =])' "$SRC/release-crc.sh"; then bad "podman login takes a password on its argument list"; else ok "podman login takes its password on stdin"; fi
# The static rule, on every script: no broad delete, no prune, ever. It must be able to fail: a copy with --all has to be caught.
broad() { cat "$@" | grep -vE '^[[:space:]]*#' | grep -nE '(oc_|oc|kc) delete .*( --all| -l | --selector| -f | -R)|(^|[[:space:]])del .*( --all| -l | --selector| -f | -R)|--prune'; }
if broad "$D"/crc-*.sh; then bad "a broad delete in a script"; else ok "no broad delete in any script"; fi
# The CRC import has its own field manager. All other scripts use the wave manager.
unmanaged() {
  local f manager
  for f in "$@"; do
    manager=cmapi-wave1
    [ "${f##*/}" != crc-reader-import.sh ] || manager=crc-reader-import.sh
    grep -vE '^[[:space:]]*#' "$f" | grep -E '(oc_|oc|kc) apply' | grep -vE -- "apply --server-side( --dry-run=server)? --field-manager=$manager " && return 0
  done
  return 1
}
if unmanaged "$D"/crc-*.sh; then bad "an apply without its field manager"; else ok "every apply is server-side with its field manager"; fi
printf 'oc_ apply --server-side -f -\n' >"$W/mut.sh"; if unmanaged "$W/mut.sh" >/dev/null; then ok "and that rule can fail"; else bad "the field-manager rule caught nothing"; fi
printf 'oc_ delete keycloakrealmimport --all -n keycloak\n' >"$W/mut.sh"; if broad "$W/mut.sh" >/dev/null; then ok "and that rule can fail"; else bad "the broad-delete rule caught nothing"; fi

[ ! -e "$LEAKED_MARK" ] && ok "no stub saw a credential in its environment, anywhere in the suite" || bad "a stub saw a credential in its environment"
echo "crc script cases failed: $fails"; [ "$fails" = 0 ]
