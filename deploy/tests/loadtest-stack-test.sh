#!/usr/bin/env bash
# Exercise the entry points without contacting a runtime. Stop the positive up
# at helm, after recording what every secret-producing command actually passed.
set -euo pipefail
here=$(cd "$(dirname "$0")/../loadtest" && pwd)
W=$(mktemp -d)
export W LOADTEST_STATE=$W/run CMAPI_RECEIPTS=$W/receipts CNPG_MANIFEST=$W/operator
cleanup() {
  # The fixture owns these exact files. Leave any unexpected entry for diagnosis.
  rm -f "$W"/{args,out,operator,marker,context,uid,cluster,node,ca,deleted,helm,label,mount,services,repo-created,bot-secret,volumes} "$W"/bin/{kubectl,kind,podman,helm,shasum,su,gitea}
  rm -f "$W/run"/{creation.nonce,kubeconfig,node.id,cluster.uid,kubeconfig.sha256,retired-node.id,node-volume.name,images.tsv}
  [[ ! -d $W/run ]] || rmdir "$W/run"
  rmdir "$W/bin" "$W"
}
trap cleanup EXIT
mkdir "$W/bin"
export LOADTEST_REAL_HELM
LOADTEST_REAL_HELM=$(command -v helm || true)
export PATH="$W/bin:$PATH"
digest=$(printf '%064d' 0)
portal_digest=$(printf '%064d' 1)
id=$(printf '%064d' 7)
export NODE_VOLUME
NODE_VOLUME=$(printf '%064d' 5)
other_volume=$(printf '%064d' 6)
printf '%s\n' "$NODE_VOLUME" "$other_volume" >"$W/volumes"
printf '%s\n' "$id" >"$W/node"
echo uid-original >"$W/uid"
echo kind-cmapi-load >"$W/context"
touch "$W/operator" "$W/args"
openssl req -x509 -newkey rsa:2048 -nodes -keyout /dev/null -out "$W/ca" -days 1 -subj /CN=fixture 2>/dev/null
cat >"$W/bin/kind" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
echo "kind $*" >>"$W/args"
case "$1" in
  get) if [[ -f $W/cluster ]]; then cat "$W/cluster"; fi ;;
  create)
    config=$(cat)
    sed -n 's/.*containerPath: //p' <<<"$config" >"$W/mount"
    sed -n 's/.*load-run: "\([^"]*\)".*/\1/p' <<<"$config" >"$W/label"
    [[ ${FAIL_CREATE:-0} == 0 ]] || exit 17
    touch "$W/run/kubeconfig";;
  load) echo "loaded $(cat "$3")" >>"$W/args";;
  *) exit 13 ;;
esac
STUB
cat >"$W/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
echo "kubectl $*" >>"$W/args"
case " $* " in
  *" config current-context "*) cat "$W/context";;
  *" get node "*) cat "$W/label";;
  *" config view "*) base64 <"$W/ca" | tr -d '\n';;
  *" get ns kube-system "*) cat "$W/uid";;
  *" --show-managed-fields "*) cat >/dev/null; echo '{"resourceVersion":"1"}';;
  *" get -f - "*) cat >/dev/null; echo object;;
  *" kube-root-ca.crt "*) cat "$W/ca";;
  *" create token "*)
    python3 - <<'PY'
import base64,json,time
now=int(time.time())
payload=dict(iat=now,exp=now+604800,sub="system:serviceaccount:cmapi-system:cmapi-reader")
print("header."+base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()+".reader-marker")
PY
    ;;
  *" exec gitea "*)
    while [[ $1 != -- ]]; do shift; done
    shift
    [[ $1 == su ]]
    exec "$@";;
  *" secret generic standin "*)
    for arg in "$@"; do
      case "$arg" in
        --from-file=*/token) cat "${arg#--from-file=}" >"$W/marker";;
        --from-file=cert=*)
          cert=${arg#--from-file=cert=}
          openssl verify -x509_strict -purpose sslserver -verify_hostname standin.cmapi.svc \
            -CAfile "$(dirname "$cert")/ca.crt" "$cert" >/dev/null;;
      esac
    done;;
  *" secret generic cmapi-cluster-seed "*)
    for arg in "$@"; do
      case "$arg" in --from-file=token=*) cmp "$W/marker" "${arg#--from-file=token=}" ;; esac
    done;;
  *" /code/driver.py create-repo "*)
    [[ $(cat) == opaque-password-marker ]]
    touch "$W/repo-created";;
  *" secret generic cmapi-git-bot "*)
    [[ -f $W/repo-created && ${!#} == --from-file=token=* ]]
    token_file=${!#}
    printf %s opaque-git-marker | cmp - "${token_file#--from-file=token=}"
    [[ " $* " == *" generic cmapi-git-bot ${!#} " ]]
    touch "$W/bot-secret";;
  *" /code/driver.py git "*) [[ $(cat) == opaque-git-marker ]];;
  *" -f - "*) cat >>"$W/services";;
esac
STUB
cat >"$W/bin/su" <<'STUB'
#!/usr/bin/env python3
import getopt
import os
import sys

# Model the permuting parser used by su in the Gitea image.
os.environ.pop("POSIXLY_CORRECT", None)
try:
    options, operands = getopt.gnu_getopt(sys.argv[1:], "s:c:")
except getopt.GetoptError as error:
    sys.exit(f"stub su: {error}")
assert dict(options)["-s"] == "/bin/sh"
user, arg0, *args = operands
assert (user, arg0) == ("git", "gitea-cli")
os.execv("/bin/sh", ["sh", "-c", dict(options)["-c"], arg0, *args])
STUB
cat >"$W/bin/gitea" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
[[ $1 == --config && $2 == /data/gitea/conf/app.ini && $3 == admin && $4 == user ]]
case "$5" in
  create)
    [[ " $* " == *" --username cmapi-bot "* && " $* " != *" --admin "* ]]
    echo "generated random password is 'opaque-password-marker'";;
  generate-access-token)
    [[ -f $W/repo-created ]]
    case "${*:6}" in
      "--username cmapi-bot --token-name loadtest --scopes write:repository,write:issue --raw") echo opaque-git-marker;;
      *) exit 1;;
    esac;;
  *) exit 1;;
esac
STUB
cat >"$W/bin/podman" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
echo "podman $*" >>"$W/args"
case "$1" in
 machine) echo '{"CPUs":4,"Memory":8192}';;
 exec)
   if [[ ${FAIL_CREATE:-0} == 0 ]]; then cat "$W/ca"; exit; fi
   case "${*:3}" in
     "crictl ps -a --name "*)
       printf '%s\n' aabb ccdd;;
     "cat /etc/kubernetes/manifests/"*.yaml)
       printf '%s\n' 'kind: Pod' 'spec:' '  containers:' '  - env:' '    - name: API_TOKEN' '      value: fixture-token-marker' '    - name: PEM' '      value: |' '        -----BEGIN PRIVATE KEY-----' '        fixture-pki-marker' '        -----END PRIVATE KEY-----';;
     "journalctl -u containerd"*) echo partial-journal; exit 23;;
     *) echo "${*:3}";;
   esac;;
 ps) cat "$W/node";;
 inspect)
   if [[ $5 == *'.Id'*Mounts* ]]; then echo "$(cat "$W/node") $(cat "$W/mount")"
   elif [[ $5 == *'eq .Type "volume"'*'eq .Destination "/var"'* && $6 == "$(cat "$W/node")" ]]; then echo "$NODE_VOLUME"
   elif [[ $5 == *Mounts* && $6 == "$(cat "$W/node")" ]]; then cat "$W/mount"
   else cat "$W/node"; fi;;
 image)
   case "$2" in
     exists) [[ $3 == "$PORTAL_IMAGE" ]];;
     inspect)
       if [[ $4 == '{{.ID}}' && $5 == -- && $6 == localhost/cmapi:pr ]]; then echo "$LOCAL_ID"; exit; fi
       [[ $3 == --format && $4 == *'.RepoDigests'* ]]
       if [[ $5 == "${CMAPI_IMAGE:-}" ]]; then grep -Fxq "podman pull $5" "$W/args"; fi
       echo "${5%@*}@sha256:ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
       if [[ ${WRONG_IMAGE:-0} == 0 ]]; then echo "$5"; fi;;
     *) exit 12;;
   esac;;
 pull|tag) ;;
 save) [[ $# == 4 && $2 == -o ]]; printf '%s\n' "$4" >"$3";;
 rm) echo "$*" >"$W/deleted";;
 volume)
   if [[ "${*:2}" == "ls --format {{.Name}}" ]]; then cat "$W/volumes"; exit; fi
   # As Podman does, refuse a volume whose container is still there, or that another container uses (VOLUME_BUSY). Take
   # one exact name and no flag.
   [[ $# == 3 && $2 == rm && -e $W/deleted && ${VOLUME_BUSY:-0} == 0 ]]
   grep -Fxq -- "$3" "$W/volumes"
   left=$(grep -Fxv -- "$3" "$W/volumes" || true)
   echo "$left" >"$W/volumes";;
 *) exit 12;;
esac
STUB
cat >"$W/bin/helm" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
for key in HELM_KUBEAPISERVER HELM_KUBETOKEN HELM_KUBECAFILE HELM_KUBEINSECURE_SKIP_TLS_VERIFY \
  HELM_KUBETLS_SERVER_NAME HELM_KUBEASUSER HELM_KUBEASGROUPS HELM_KUBECONTEXT; do
  ! printenv "$key" >/dev/null || exit 18
done
if [[ $1 == template ]]; then
  if [[ -n $LOADTEST_REAL_HELM ]]; then exec "$LOADTEST_REAL_HELM" "$@"; fi
  exit 0
fi
echo "helm $*" >>"$W/args"
if [[ -n $LOADTEST_REAL_HELM ]]; then
  chart=$3
  while [[ $1 != -f ]]; do shift; done
  # up.sh ends its install arguments with --wait --timeout 12m.
  "$LOADTEST_REAL_HELM" template cmapi "$chart" -n cmapi "${@:1:$#-3}" --set git.bootstrap.enabled=true |
    python3 -c 'import os, sys, yaml
docs = [d for d in yaml.safe_load_all(sys.stdin) if d]
assert any(d["kind"] == "Deployment" for d in docs)
assert all(d["kind"] != "NetworkPolicy" for d in docs)
for d in docs:
    if d["kind"] in {"Deployment", "Job"}:
        spec = d["spec"]["template"]["spec"]
        portal = d["metadata"]["name"] == "cmapi-portal"
        if not portal and os.environ.get("CMAPI_LOCAL_IMAGE"):
            repo, digest = "cmapi", os.environ["LOCAL_ID"]
        else:
            repo, digest = os.environ["PORTAL_IMAGE" if portal else "CMAPI_IMAGE"].split("@sha256:")
        for c in spec.get("initContainers", []) + spec["containers"]:
            assert c["image"] == "localhost/cmapi-load/" + repo.split("/")[-1] + ":" + digest
            assert c["imagePullPolicy"] == "Never"'
fi
touch "$W/helm"
exit 19
STUB
cat >"$W/bin/shasum" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
if [[ $# == 2 ]]; then openssl dgst -sha256 -r; exit; fi
echo '37237f145d8138256ea25ae830f87759255665ff08f8d552fdd8224a5ec032fb  stub'
STUB
chmod +x "$W"/bin/*
refused() { if "$@" >"$W/out" 2>&1; then echo "unexpected success: $*" >&2; exit 1; fi; }
unset CMAPI_IMAGE CMAPI_LOCAL_IMAGE PORTAL_IMAGE
refused "$here/up.sh"
export CMAPI_IMAGE=ghcr.io/ephico2real2/cmapi@sha256:$digest
export PORTAL_IMAGE=ghcr.io/ephico2real2/cmapi-portal:dev
refused "$here/up.sh"
export PORTAL_IMAGE=ghcr.io/ephico2real2/cmapi-portal@sha256:$portal_digest
[[ ! -s $W/args ]]
echo cmapi-load >"$W/cluster"
refused "$here/up.sh"
[[ ! -d $LOADTEST_STATE ]]
rm "$W/cluster"
create_rc=0
FAIL_CREATE=1 "$here/up.sh" >"$W/out" 2>&1 || create_rc=$?
[[ $create_rc == 17 ]]
[[ -f $W/run/creation.nonce && ! -e $W/run/node.id && ! -e $W/run/kubeconfig ]]
evidence=$W/run/kind-failure
for file in crictl-ps.log kubelet.log containerd.log loadavg free df kernel.log \
  {kube-apiserver,etcd}-{aabb,ccdd}.log manifests/{kube-apiserver,etcd,kube-controller-manager,kube-scheduler}.yaml; do
  [[ -s $evidence/$file ]] || { echo "missing evidence: $file" >&2; exit 1; }
done
grep -Fxq 'crictl logs ccdd' "$evidence/etcd-ccdd.log"
grep -q 'containerd.log.*23' "$evidence/errors.log"
grep -q 'kind: Pod' "$evidence/manifests/kube-apiserver.yaml"
if grep -rE 'fixture-(pki|token)-marker' "$W/run"; then exit 1; fi
grep -Eq '^kind create .* --retain( |$)' "$W/args"
grep -Eq '^podman machine ssh sudo journalctl -k --since @[0-9]+' "$W/args"
[[ $(cat "$W/run/retired-node.id") == "$id" && $(cat "$W/deleted") == "rm --force --volumes $id" ]]
# down.sh deletes the volume that the node mounts at /var, and no other (#1148).
[[ $(cat "$W/volumes") == "$other_volume" && $(cat "$W/run/node-volume.name") == "$NODE_VOLUME" ]]
# Nothing is left, so a second down.sh does nothing. Then the fixture gets its volume back for the next case.
"$here/down.sh"
[[ $(cat "$W/volumes") == "$other_volume" ]]
echo "$NODE_VOLUME" >>"$W/volumes"
# Model an interrupted up, before retirement, for the ownership mismatch check.
rm "$W/deleted" "$W/run/retired-node.id"
rm -r "$evidence"
mount=$(cat "$W/mount")
echo /run/different >"$W/mount"
refused "$here/down.sh"
[[ ! -e $W/deleted ]]
echo "$mount" >"$W/mount"
# A name that is not a whole generated one could match another volume: nothing is deleted.
for name in '' 0005; do
  refused env NODE_VOLUME="$name" "$here/down.sh"
  [[ ! -e $W/deleted && $(wc -l <"$W/volumes") -eq 2 ]]
done
# Another container uses the volume when the node goes: down.sh fails, and fails again on each retry until Podman lets the
# volume go. The retry used to report success and leave the volume (review of #1128, finding 6).
refused env VOLUME_BUSY=1 "$here/down.sh"
[[ $(cat "$W/run/retired-node.id") == "$id" && $(cat "$W/deleted") == "rm --force --volumes $id" ]]
refused env VOLUME_BUSY=1 "$here/down.sh"
grep -Fq "its volume is not" "$W/out"
grep -Fxq "$NODE_VOLUME" "$W/volumes"
"$here/down.sh"
[[ $(cat "$W/deleted") == "rm --force --volumes $id" ]]
[[ $(cat "$W/volumes") == "$other_volume" ]]
echo "$NODE_VOLUME" >>"$W/volumes"
rm "$W/deleted" "$W/run/creation.nonce" "$W/run/retired-node.id" "$W/run/node-volume.name"
rmdir "$W/run"
refused env WRONG_IMAGE=1 "$here/up.sh"
grep -Fxq "ERROR: RepoDigests lacks $CMAPI_IMAGE" "$W/out"
if grep -Eq '^podman (tag|save) |^kind load ' "$W/args"; then exit 1; fi
rm "$W/run"/{kubeconfig,node.id,cluster.uid,kubeconfig.sha256}
rmdir "$W/run"
# A PR's moving tag is resolved once before cluster creation. Only its full ID reaches Podman tag and Helm.
export LOCAL_ID
LOCAL_ID=$(printf '%064d' 9)
refused env CMAPI_LOCAL_IMAGE=localhost/cmapi:pr "$here/up.sh"
[[ ! -d $W/run ]]
refused env -u CMAPI_IMAGE CMAPI_LOCAL_IMAGE=localhost/cmapi:pr LOCAL_ID=short "$here/up.sh"
[[ ! -d $W/run ]]
: >"$W/args"
refused env -u CMAPI_IMAGE CMAPI_LOCAL_IMAGE=localhost/cmapi:pr "$here/up.sh"
tag=localhost/cmapi-load/cmapi:$LOCAL_ID
grep -Fxq "podman tag $LOCAL_ID $tag" "$W/args"
grep -Fxq "loaded $tag" "$W/args"
grep -Fxq "$tag"$'\t'"$LOCAL_ID" "$W/run/images.tsv"
[[ -f $W/helm && $(grep -Fc "image: $tag" "$W/services") == 3 ]]
if grep -q '^podman pull ' "$W/args"; then exit 1; fi
rm "$W/run"/{kubeconfig,node.id,cluster.uid,kubeconfig.sha256,images.tsv} "$W"/{helm,services,repo-created,bot-secret,marker}
rmdir "$W/run"
: >"$W/args"
refused env HELM_KUBEAPISERVER=https://unused.invalid HELM_KUBETOKEN=fixture HELM_KUBECAFILE=/unused \
  HELM_KUBEINSECURE_SKIP_TLS_VERIFY=true HELM_KUBETLS_SERVER_NAME=unused HELM_KUBEASUSER=fixture \
  HELM_KUBEASGROUPS=fixture HELM_KUBECONTEXT=fixture bash -x "$here/up.sh"
if grep '^stub su:' "$W/out" >&2; then exit 1; fi
[[ -f $W/helm && -s $W/marker && -f $W/bot-secret ]]
for pin in "$CMAPI_IMAGE" "$PORTAL_IMAGE"; do
  repo=${pin%@*}
  tag=localhost/cmapi-load/${repo##*/}:${pin##*:}
  grep -Fxq "podman image exists $pin" "$W/args"
  grep -Fxq "podman tag $pin $tag" "$W/args"
  grep -Fxq "loaded $tag" "$W/args"
  grep -Fxq "$tag"$'\t'"$pin" "$W/run/images.tsv"
done
grep -Fxq "podman pull $CMAPI_IMAGE" "$W/args"
if grep -Fxq "podman pull $PORTAL_IMAGE" "$W/args"; then exit 1; fi
[[ $(grep -Fc "image: localhost/cmapi-load/cmapi:$digest" "$W/services") == 3 ]]
grep -Fq "cmapi.digest=sha256:$digest" "$W/args"
grep -Fq "cmapi_portal.digest=sha256:$portal_digest" "$W/args"
python3 - "$W" <<'PYTHON'
from pathlib import Path
import sys
root = Path(sys.argv[1])
observed = (root / "args").read_bytes() + (root / "out").read_bytes()
assert all(value not in observed for value in
           [b"reader-marker", b"opaque-git-marker", b"opaque-admin-marker", b"opaque-password-marker", (root / "marker").read_bytes().strip()])
PYTHON
for context in kind-cmapi-test kind-cmapi-ci crc; do
  echo "$context" >"$W/context"
  refused "$here/down.sh"
  refused env LOADTEST_KUBECONFIG="$W/run/kubeconfig" "$here/kubectl.sh" create namespace forbidden
done
! grep -F 'create namespace forbidden' "$W/args" >/dev/null || exit 1
echo kind-cmapi-load >"$W/context"
refused env LOADTEST_KUBECONFIG="$W/run/kubeconfig" "$here/kubectl.sh" --context=crc create namespace forbidden
mv "$W/run/node.id" "$W/saved"
refused "$here/down.sh"
mv "$W/saved" "$W/run/node.id"
printf '%064d\n' 8 >"$W/node"
refused "$here/down.sh"
echo "$id" >"$W/node"
echo replacement >"$W/uid"
refused "$here/down.sh"
echo uid-original >"$W/uid"
echo changed >>"$W/run/kubeconfig"
refused env LOADTEST_KUBECONFIG="$W/run/kubeconfig" "$here/kubectl.sh" create namespace changed-config
! grep -F 'create namespace changed-config' "$W/args" >/dev/null || exit 1
refused "$here/down.sh"
[[ ! -e $W/deleted && $(wc -l <"$W/volumes") -eq 2 ]]
: >"$W/run/kubeconfig"
"$here/down.sh"
[[ $(cat "$W/deleted") == "rm --force --volumes $id" ]]
[[ $(cat "$W/volumes") == "$other_volume" ]]
echo "PASS: digests, existing cluster, context guards, secret arguments, receipts and the node's volume"
