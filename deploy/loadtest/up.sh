#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=SCRIPTDIR/state.sh
source "$(dirname "$0")/state.sh"
[[ ${CMAPI_IMAGE:-} =~ ^ghcr\.io/ephico2real2/cmapi@sha256:[a-f0-9]{64}$ ]] || die "CMAPI_IMAGE requires the published GHCR digest"
[[ ${PORTAL_IMAGE:-} =~ ^ghcr\.io/ephico2real2/cmapi-portal@sha256:[a-f0-9]{64}$ ]] || die "PORTAL_IMAGE requires the published GHCR digest"
: "${CNPG_MANIFEST:?path to cnpg-1.30.1.yaml from deploy/kind-test.sh}"
sum=$(shasum -a 256 "$CNPG_MANIFEST")
[[ ${sum%% *} == 37237f145d8138256ea25ae830f87759255665ff08f8d552fdd8224a5ec032fb ]] || die "CNPG checksum mismatch"
python3 -c 'import jwt, yaml, cryptography'
lock
clusters=$(kind get clusters)
[[ $'\n'"$clusters"$'\n' != *$'\ncmapi-load\n'* ]] || die "cmapi-load already exists"
mkdir "$STATE" || die "choose a new LOADTEST_STATE directory for this run"
work=$(mktemp -d)
revoke_pending=false
helm_pid=
cleanup() {
  local user host revoke_failed=false
  if [[ -n $helm_pid ]]; then
    kill "$helm_pid" 2>/dev/null || true
    wait "$helm_pid" || true
  fi
  if "$revoke_pending"; then
    driver revoke-setup-token <"$work/admin-password" || revoke_failed=true
  fi
  for host in issuer gitea standin; do rm -f "$work/$host.key" "$work/$host.cert" "$work/$host.csr"; done
  for user in viewer-{0..19} requester approver operator admin; do rm -f "$work/users/$user"; done
  rm -f "$work"/{ca.crt,ca.key,jwks.json,admin-password,token,token.git,git-token,image.tar,api-ca,rules.yaml}
  [[ ! -d $work/users ]] || rmdir "$work/users"
  rm -rf "$work/chart"
  rmdir "$work" "$STATE.lock"
  if "$revoke_failed"; then die "could not revoke load-admin token loadtest-setup"; fi
}
trap cleanup EXIT

# kind's only write before a context can exist gets a new, private kubeconfig.
run_label=$(openssl rand -hex 12)
kind create cluster --config=- --name cmapi-load --kubeconfig "$LOADTEST_KUBECONFIG" --wait 120s \
  --image kindest/node:v1.35.8@sha256:07b2536e30b803ed61d1677a79df6115f798ce64c80f9e22f6ed45afd09323c0 <<YAML
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
nodes:
  - role: control-plane
    labels: {cmapi.net/load-run: "$run_label"}
YAML
guard
[[ $(k get node "$node" -o 'jsonpath={.metadata.labels.cmapi\.net/load-run}') == "$run_label" ]] || die "node is not from this run"
id=$(node_id)
[[ $id =~ ^[0-9a-f]{64}$ ]] || die "missing Podman node ID"
ca=$(podman exec "$id" cat /etc/kubernetes/pki/ca.crt)
config_ca=$(k config view --raw --minify -o 'jsonpath={.clusters[0].cluster.certificate-authority-data}' |
  python3 -c 'import base64,sys; sys.stdout.buffer.write(base64.b64decode(sys.stdin.read(),validate=True))')
[[ -n $ca && $ca == "$config_ca" ]] || die "node CA differs from the run kubeconfig"
publish_receipt "$STATE/node.id" "$id"
uid=$(k get ns kube-system -o jsonpath='{.metadata.uid}')
[[ $uid =~ ^[a-zA-Z0-9-]+$ ]] || die "missing kube-system UID"
publish_receipt "$STATE/cluster.uid" "$uid"
kc_sum=$(shasum -a 256 <"$LOADTEST_KUBECONFIG")
publish_receipt "$STATE/kubeconfig.sha256" "${kc_sum%% *}"
owned
cmapi_tag=localhost/cmapi-load/cmapi:${CMAPI_IMAGE##*:}
portal_tag=localhost/cmapi-load/cmapi-portal:${PORTAL_IMAGE##*:}
load_image() {
  local pin=$1 tag=$2 digests
  if ! podman image exists "$pin"; then
    podman pull "$pin"
  fi
  digests=$(podman image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$pin")
  grep -Fxq "$pin" <<<"$digests" || die "RepoDigests lacks $pin"
  podman tag "$pin" "$tag"
  podman save -o "$work/image.tar" "$tag"
  owned
  kind load image-archive "$work/image.tar" --name cmapi-load --nodes "$node"
  printf '%s\t%s\n' "$tag" "$pin" >>"$STATE/images.tsv"
  rm "$work/image.tar"
}
load_image "$CMAPI_IMAGE" "$cmapi_tag"
load_image "$PORTAL_IMAGE" "$portal_tag"
k apply --server-side -f "$CNPG_MANIFEST" >/dev/null
k -n cnpg-system rollout status deploy/cnpg-controller-manager --timeout=180s
for ns in cmapi cmapi-imports openshift-user-workload-monitoring; do k create namespace "$ns"; done
scope='kind-cmapi-load'
ordered() { "$IMPORT/apply-in-order.sh" --record "$scope" "$1" cmapi-load "$HERE/kubectl.sh"; }
ordered "$IMPORT/reader.yaml"
ordered "$ROOT/examples/baseline/cmapi-issuer-rbac.yaml"
k -n cmapi-system get configmap kube-root-ca.crt -o jsonpath='{.data.ca\.crt}' > "$work/api-ca"
k -n cmapi-system create token cmapi-reader --duration=168h |
  python3 "$IMPORT/import-secret.py" KIND https://kubernetes.default.svc "$work/api-ca" | k create -f - >/dev/null

openssl req -x509 -newkey rsa:2048 -nodes -days 3 -subj /CN=cmapi-load-ca \
  -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,keyCertSign,cRLSign \
  -keyout "$work/ca.key" -out "$work/ca.crt" 2>/dev/null
openssl rand -hex 32 | tr -d '\n' >"$work/token"
for host in standin issuer gitea; do
  openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$host.cmapi.svc" \
    -keyout "$work/$host.key" -out "$work/$host.csr" 2>/dev/null
  openssl x509 -req -in "$work/$host.csr" -CA "$work/ca.crt" -CAkey "$work/ca.key" \
    -set_serial "0x$(openssl rand -hex 16)" -days 2 -out "$work/$host.cert" \
    -extfile <(echo "subjectAltName=DNS:$host.cmapi.svc") 2>/dev/null
  files=(--from-file="key=$work/$host.key" --from-file="cert=$work/$host.cert")
  if [[ $host == standin ]]; then files+=(--from-file="$work/token"); fi
  k -n cmapi create secret generic "$host" "${files[@]}"
done
# Discovery selects labelled Secrets. Publish SEED's label only after the stale snapshot is committed.
k -n cmapi-imports create secret generic cmapi-cluster-seed --from-file="token=$work/token" \
  --from-file="caData=$work/ca.crt" --from-literal=apiUrl=https://standin.cmapi.svc:6443
python3 "$HERE/issuer.py" mint "$work"
k -n cmapi create secret generic load-users --from-file="$work/users"
k -n cmapi create configmap loadtest-code --from-file="$work/jwks.json" --from-file="$work/ca.crt" \
  --from-file="$HERE/standin.py" --from-file="$HERE/plan.py" --from-file="$HERE/issuer.py" \
  --from-file="$HERE/driver.py" --from-file="$HERE/seed.py"
sed "s|CMAPI_TAG|$cmapi_tag|" "$HERE/services.yaml" | k create -f -
k -n cmapi wait --for=condition=Ready pod/gitea pod/load-driver --timeout=300s
gitea=(k -n cmapi exec gitea -- su -s /bin/sh -c 'exec gitea --config /data/gitea/conf/app.ini admin user "$@"' -- git gitea-cli)
# Keep the generated admin password only until the setup token has been revoked.
"${gitea[@]}" create --admin --username load-admin --email admin@load.invalid --must-change-password=false --random-password |
  sed -n "s/^.*generated random password is '\([^']*\)'.*$/\1/p" >"$work/admin-password"
[[ -s $work/admin-password ]] || die "missing generated Gitea admin password"
"${gitea[@]}" create --username cmapi-bot --email bot@load.invalid --random-password --must-change-password=false >/dev/null
"${gitea[@]}" generate-access-token --username cmapi-bot --token-name loadtest \
  --scopes write:repository,write:issue --raw >"$work/git-token"
[[ -s $work/git-token ]] || die "Gitea returned an empty bot token"
revoke_pending=true
"${gitea[@]}" generate-access-token --username load-admin --token-name loadtest-setup \
  --scopes write:admin --raw | driver create-repo
driver revoke-setup-token <"$work/admin-password"
revoke_pending=false
rm "$work/admin-password"
driver git <"$work/git-token"
# The raw CLI may add a trailing newline, which is invalid in an HTTP header.
tr -d '\r\n' <"$work/git-token" >"$work/token.git"
mv "$work/token.git" "$work/git-token"
k -n cmapi create secret generic cmapi-git-bot --from-file="token=$work/git-token"

python3 - "$ROOT/deploy/manifests/environments/crc/50-monitoring.yaml" >"$work/rules.yaml" <<'PY'
import sys, yaml
with open(sys.argv[1]) as source:
    rule, = (d for d in yaml.safe_load_all(source) if d and d["kind"] == "PrometheusRule")
yaml.safe_dump(rule["spec"], sys.stdout, sort_keys=False)
PY
k -n openshift-user-workload-monitoring create configmap load-prom --from-file="$HERE/prometheus.yaml" --from-file="$work/rules.yaml"
k create -f "$HERE/monitor.yaml"
# The shared chart requires registry digests. Use tags in this run's copy,
# including hook Jobs that some Helm versions skip during post-rendering.
cp -R "$ROOT/deploy/helm/cmapi" "$work/chart"
python3 - "$work/chart/templates/_helpers.tpl" <<'PYTHON'
from pathlib import Path
import sys
helper = Path(sys.argv[1])
source = helper.read_text()
pinned = "{{ $img.repository }}@{{ $digest }}"
if source.count(pinned) != 1:
    sys.exit("unexpected chart image helper")
helper.write_text(source.replace(pinned, "{{ $img.repository }}:{{ $img.tag }}"))
PYTHON
values=(-f "$ROOT/helm/values/loadtest.yaml" --set-file "trustedCA.certificates=$work/ca.crt"
  --set-string "cmapi.repository=${cmapi_tag%:*},cmapi.tag=${cmapi_tag##*:},cmapi.digest=${CMAPI_IMAGE#*@}"
  --set-string "cmapi_portal.repository=${portal_tag%:*},cmapi_portal.tag=${portal_tag##*:},cmapi_portal.digest=${PORTAL_IMAGE#*@}")
owned
helm install cmapi "$work/chart" -n cmapi --kubeconfig "$LOADTEST_KUBECONFIG" \
  --kube-context kind-cmapi-load "${values[@]}" --wait --timeout 12m &
helm_pid=$!
# A crash-looping migrate prevents exec into api. Its last failed lookup
# comes from the same pod and names the host the migration actually used.
while kill -0 "$helm_pid" 2>/dev/null; do
  previous=$(k -n cmapi logs deploy/cmapi-api -c migrate --previous --pod-running-timeout=1s 2>/dev/null || true)
  if [[ $previous == *"failed to resolve host 'cmapi-db-rw.cmapi'"* ]]; then
    die "API migrate could not resolve cmapi-db-rw.cmapi; check cluster DNS and NetworkPolicies"
  fi
  sleep 2
done
wait "$helm_pid"
helm_pid=
k -n cmapi exec deploy/cmapi-api -c api -- python3 -c 'import socket; socket.getaddrinfo("cmapi-db-rw.cmapi", 5432)' ||
  die "API pod DNS check failed for cmapi-db-rw.cmapi"

ordered "$HERE/premise-policy.yaml"
# Admission configuration propagates asynchronously. Verify the actual refusal
# on a server-side dry run before submitting the request that must hit it.
denial=
for _ in {1..15}; do
  if denial=$(k create namespace lt-people-dev --dry-run=server 2>&1); then sleep 2
  else break
  fi
done
[[ $denial == *cmapi-load-refusal* ]] || die "admission did not refuse the template under the test policy"
ids=$(driver templates)
read -r auto people <<<"$ids"
[[ $auto =~ ^req-[0-9]+-[0-9]+$ && $people =~ ^req-[0-9]+-[0-9]+$ ]] || die "expected two request IDs"
delete_all_recorded "$scope" ValidatingAdmissionPolicyBinding//cmapi-load-refusal ValidatingAdmissionPolicy//cmapi-load-refusal
# Wait for removal to propagate before retrying the one failed apply.
for _ in {1..15}; do
  if k create namespace lt-people-dev --dry-run=server >/dev/null 2>&1; then break; fi
  sleep 2
done
k create namespace lt-people-dev --dry-run=server >/dev/null
driver retry "$people"
sed -e "s|CMAPI_TAG|$cmapi_tag|" -e "s/AUTO_ID/$auto/" -e "s/PEOPLE_ID/$people/" "$HERE/seed-job.yaml" | k create -f -
k -n cmapi wait --for=condition=complete job/load-seed --timeout=10m
k -n cmapi logs job/load-seed | python3 -c 'import json, sys
rows = [json.loads(line) for line in sys.stdin if line.startswith("{")]
seed, = (row for row in rows if "anchor" in row)
assert seed["written"] == {"requests": 15000, "swept": 5000, "snapshots": 1}
print(json.dumps(seed))' >"$STATE/seed.json"
# KIND already has a real worker observation. Allow 30 min for baseline reads
# before another recurring snapshot can observe the newly imported SEED.
k -n cmapi exec -i deploy/cmapi-worker -- python3 - --reserve <"$HERE/snapshots.py"
k -n cmapi-imports label secret cmapi-cluster-seed cmapi.net/secret-type=cluster cmapi.net/cluster-id=SEED
driver connected
"$HERE/check.sh"
