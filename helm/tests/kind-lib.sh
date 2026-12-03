# shellcheck shell=bash
# Sourced by helm/tests/kind-charts.sh and deploy/tests/restore-test.sh: one kind cluster made, owned and deleted by the run, with the
# pinned prerequisites the charts expect, and the five charts installed as one instance.
#   CMAPI_KIND_NAME            the cluster's name (default cmapi-charts); a name already taken stops the run, nothing of it is used
#   CMAPI_KIND_KUBECONFIG      the kubeconfig the run writes and uses (default $TMPDIR); every kubectl and helm call names it
#   CMAPI_KIND_IMAGE_DIR       directory with cmapi.tar and cmapi-portal.tar, exported with the two tags given to the script
#   CMAPI_KIND_KEEP=true       keeps the cluster at the end
#   CMAPI_KIND_WITHOUT_NETPOL  true deletes the two NetworkPolicies after each install: on podman kind a NetworkPolicy drops the
#                              selected pods' DNS replies (docs/reviews/2026-11-05-deployment-design.md, D8), so nothing starts.
#                              The run then says the policies were not proved. CI's Docker runner keeps them.
# The kind provider is the caller's: KIND_EXPERIMENTAL_PROVIDER=podman on a Mac, Docker on the CI runner.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
NAME=${CMAPI_KIND_NAME:-cmapi-charts}
T=$(mktemp -d)
KC=${CMAPI_KIND_KUBECONFIG:-$T/kubeconfig}
NODE_IMAGE='kindest/node:v1.35.8@sha256:07b2536e30b803ed61d1677a79df6115f798ce64c80f9e22f6ed45afd09323c0'
CNPG_URL=https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/release-1.30/releases/cnpg-1.30.1.yaml
CNPG_SHA=37237f145d8138256ea25ae830f87759255665ff08f8d552fdd8224a5ec032fb
CHARTS="cmapi-database cmapi-instance cmapi-api cmapi-worker cmapi-portal"
t0=$(date +%s); say() { echo "[$(( $(date +%s) - t0 ))s] $*"; }
k() { kubectl --kubeconfig="$KC" "$@"; }
h() { helm --kubeconfig="$KC" "$@"; }
created=false; PF=
kind_finish() {
  rc=$?
  [ -z "$PF" ] || kill "$PF" 2>/dev/null || true
  if [ "$created" = true ] && [ "${CMAPI_KIND_KEEP:-false}" != true ]; then
    say "deleting kind cluster $NAME"; kind delete cluster --name "$NAME" --kubeconfig "$KC" >/dev/null 2>&1 || true
  fi
  rm -rf "$T"; exit "$rc"
}
trap kind_finish EXIT

# fetch <url> <sha256> <file>: a pinned download, refused on a checksum that differs.
fetch() {
  curl -fsSL --retry 5 "$1" -o "$3"
  echo "$2  $3" | shasum -a 256 -c - >/dev/null || { echo "ERROR: $1 does not have SHA-256 $2" >&2; exit 1; }
}

# kind quick start: "image archives can be loaded with" kind load image-archive.
# "The Kubernetes default pull policy is `IfNotPresent` unless the image tag is `:latest` or omitted".
# The charts set IfNotPresent explicitly. https://kind.sigs.k8s.io/docs/user/quick-start/
load_pr_image() {
  local archive=$1 tag=$2 digest ref err
  local node=( "${KIND_EXPERIMENTAL_PROVIDER:-docker}" exec "$NAME-control-plane" )
  kind load image-archive "$archive" --name "$NAME" >&2 || return 1
  # Helm requires a repository@digest. Look up the imported manifest in this single-node
  # cluster and register that exact reference for the kubelet's IfNotPresent lookup.
  digest=$("${node[@]}" ctr -n k8s.io images ls | awk -v tag="$tag" '$1 == tag { print $3 }') || return 1
  [[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "ERROR: no manifest digest for $tag in $NAME" >&2; return 1; }
  ref="${tag%:*}@$digest"
  "${node[@]}" ctr -n k8s.io images tag --force "$tag" "$ref" >&2 || return 1
  # containerd's CRI plugin adds the name when it handles the ImageCreate event, after ctr has returned
  # (internal/cri/server/events.go): ask until it answers, 10 times, 1 s apart. crictl's last answer goes in the error.
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    if err=$("${node[@]}" crictl inspecti "$ref" 2>&1 >/dev/null); then echo "$ref"; return 0; fi
    sleep 1
  done
  echo "ERROR: the CRI of $NAME does not resolve $ref after 10 tries: $err" >&2; return 1
}

kind_up() {
  local clusters
  clusters=$(kind get clusters)
  case $'\n'"$clusters"$'\n' in *$'\n'"$NAME"$'\n'*) echo "ERROR: kind cluster $NAME already exists; this run neither uses nor deletes a cluster it did not create" >&2; exit 1;; esac
  say "kind create cluster $NAME ($NODE_IMAGE)"
  # Owned only once it is made: a create that fails because another run took the name in between must not delete that run's
  # cluster on the way out. kind removes what a failed create of its own left (no --retain).
  kind create cluster --name "$NAME" --image "$NODE_IMAGE" --kubeconfig "$KC" --wait 120s >/dev/null
  created=true
  [ "$(k config current-context)" = "kind-$NAME" ] || { echo "ERROR: the kubeconfig's context is not kind-$NAME" >&2; exit 1; }
  if [ -n "${CMAPI_KIND_IMAGE_DIR:-}" ]; then
    IMAGE=$(load_pr_image "$CMAPI_KIND_IMAGE_DIR/cmapi.tar" "$IMAGE")
    PORTAL_IMAGE=$(load_pr_image "$CMAPI_KIND_IMAGE_DIR/cmapi-portal.tar" "$PORTAL_IMAGE")
  fi
  say "CloudNativePG operator 1.30.1"
  fetch "$CNPG_URL" "$CNPG_SHA" "$T/cnpg.yaml"
  k apply --server-side -f "$T/cnpg.yaml" >/dev/null
  k -n cnpg-system rollout status deploy/cnpg-controller-manager --timeout=300s >/dev/null
}

# instance_up <namespace> <imports namespace> <cmapi image> <portal image> <values files...>: the namespaces, the Secrets that
# deploy/secrets.sh writes, and the five charts, each its own release, in the order of helm/README.md.
instance_up() {
  local ns=$1 imports=$2 image=$3 portal=$4 chart n; shift 4
  local values=(); for f in "$@"; do values+=(-f "$f"); done
  for n in "$ns" "$imports"; do k get namespace "$n" >/dev/null 2>&1 || k create namespace "$n" >/dev/null; done
  "$ROOT/deploy/secrets.sh" --namespace "$ns" --realm-namespace "$imports" --kubectl "kubectl --kubeconfig=$KC" --no-ldap-bind --no-issuer-check >/dev/null
  for chart in $CHARTS; do
    h install "$chart" "$ROOT/helm/$chart" --namespace "$ns" "${values[@]}" --set "importsNamespace=$imports" \
      --set "images.cmapi=$image" --set "images.portal=$portal" >/dev/null
  done
  say "$ns: five releases installed ($(h list -n "$ns" -q | tr '\n' ' '))"
  netpol_off "$ns"
}

netpol_off() {
  [ "${CMAPI_KIND_WITHOUT_NETPOL:-false}" = true ] || return 0
  k -n "$1" delete networkpolicy cmapi-metrics cmapi-front-door --ignore-not-found >/dev/null
  say "$1: NetworkPolicies deleted (CMAPI_KIND_WITHOUT_NETPOL=true): this run proves nothing about them"
}

# db_ready <namespace> [<timeout s>]: the Cluster cmapi-db in a healthy state.
db_ready() {
  local ph=
  for _ in $(seq 1 "$(( ${2:-600} / 5 ))"); do
    ph=$(k -n "$1" get cluster cmapi-db -o jsonpath='{.status.phase}' 2>/dev/null || true)
    [ "$ph" = "Cluster in healthy state" ] && { say "$1: cmapi-db healthy ($(k -n "$1" get cluster cmapi-db -o jsonpath='{.status.readyInstances}/{.spec.instances}') ready)"; return 0; }
    sleep 5
  done
  k -n "$1" get cluster cmapi-db -o yaml | tail -40 >&2; echo "ERROR: $1: cmapi-db is '$ph'" >&2; exit 1
}

apps_ready() {
  local d
  for d in cmapi-api cmapi-worker cmapi-portal; do k -n "$1" rollout status "deploy/$d" --timeout=600s >/dev/null; done
  say "$1: api, worker and front door rolled out: $(k -n "$1" get pods -l 'app.kubernetes.io/component in (api,worker,portal)' -o custom-columns=N:.metadata.name,READY:.status.containerStatuses[0].ready --no-headers | tr -s ' ' | tr '\n' ';')"
}

# psql_db <namespace> <sql>: as postgres on the primary's own socket, in the instance pod.
psql_db() {
  local primary
  primary=$(k -n "$1" get cluster cmapi-db -o jsonpath='{.status.currentPrimary}')
  k -n "$1" exec "$primary" -c postgres -- psql -d cmapi -v ON_ERROR_STOP=1 -Atc "$2"
}

# http_get <namespace> <service> <port> <path> [<Host>]: the status and body of one GET through a port-forward.
http_get() {
  local port=$(( 20000 + RANDOM % 20000 )) out
  kubectl --kubeconfig="$KC" -n "$1" port-forward "svc/$2" "$port:$3" >/dev/null 2>&1 & PF=$!
  for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$PF" 2>/dev/null || break; curl -s -m 2 -o /dev/null "http://127.0.0.1:$port/" && break; sleep 1; done
  kill -0 "$PF" 2>/dev/null || { echo "ERROR: the port-forward to $1/$2 died" >&2; exit 1; }
  out=$(curl -s -m 10 -w '\n%{http_code}' ${5:+-H "Host: $5"} "http://127.0.0.1:$port$4")
  kill "$PF" 2>/dev/null || true; wait "$PF" 2>/dev/null || true; PF=
  printf '%s\n' "$out"
}

# api_answers <namespace> <commit>: /readyz is 200 on the API, and /api/v1/version through the front door is 200 and names the commit. Tried
# 30 times, 3 s apart (90 s and the time of the calls): 2 s after the API rolled out, the front door answered an HTML error page instead (measured on kind, 2026-12-02).
# Inferred cause: nginx re-resolves the headless Service only when its last answer expires, and it first resolved it before any
# API pod was ready.
api_answers() {
  local ready='' answer='' version='' _
  for _ in $(seq 1 30); do
    ready=$(http_get "$1" cmapi-api 8080 /readyz | tail -1)
    answer=$(http_get "$1" cmapi-portal 8080 /api/v1/version)
    version=$(printf '%s\n' "$answer" | head -1)
    case "$ready $(printf '%s\n' "$answer" | tail -1) $version" in "200 200 "*"\"commit\":\"$2\""*) say "$1: /readyz 200; through the front door: $version"; return 0;; esac
    sleep 3
  done
  echo "ERROR: $1: /readyz $ready; /api/v1/version through the front door answered $(printf '%s\n' "$answer" | tail -1), not the commit $2: $(printf '%s' "$answer" | head -c 300)" >&2
  exit 1
}
