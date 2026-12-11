#!/usr/bin/env bash
# Exercise the entry points without contacting a runtime. Stop the positive up
# at helm, after recording what every secret-producing command actually passed.
set -euo pipefail
here=$(cd "$(dirname "$0")/../loadtest" && pwd)
W=$(mktemp -d)
export W LOADTEST_STATE=$W/run CMAPI_RECEIPTS=$W/receipts CNPG_MANIFEST=$W/operator
cleanup() {
  # The fixture owns these exact files. Leave any unexpected entry for diagnosis.
  rm -f "$W"/{args,out,operator,marker,context,uid,cluster,node,ca,deleted,helm,label,services,revoked,bot-secret} "$W"/bin/{kubectl,kind,podman,helm,shasum,su,gitea}
  rm -f "$W/run"/{kubeconfig,node.id,cluster.uid,kubeconfig.sha256,retired-node.id,images.tsv}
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
  create) sed -n 's/.*load-run: "\([^"]*\)".*/\1/p' >"$W/label"; touch "$W/run/kubeconfig" ;;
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
  *" /code/driver.py create-repo "*) [[ $(cat) == opaque-admin-marker ]];;
  *" /code/driver.py revoke-setup-token "*)
    [[ $(cat) == opaque-password-marker ]]
    touch "$W/revoked";;
  *" secret generic cmapi-git-bot "*)
    [[ -f $W/revoked && ${!#} == --from-file=token=* ]]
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
    if [[ " $* " == *" --username load-admin "* ]]; then
      [[ $6 == --admin ]]
      echo "generated random password is 'opaque-password-marker'"
    fi;;
  generate-access-token)
    case "${*:6}" in
      "--username cmapi-bot --token-name loadtest --scopes write:repository,write:issue --raw") echo opaque-git-marker;;
      "--username load-admin --token-name loadtest-setup --scopes write:admin --raw") echo opaque-admin-marker;;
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
 exec) cat "$W/ca";;
 inspect) cat "$W/node";;
 image)
   case "$2" in
     exists) [[ $3 == "$PORTAL_IMAGE" ]];;
     inspect)
       [[ $3 == --format && $4 == *'.RepoDigests'* ]]
       if [[ $5 == "$CMAPI_IMAGE" ]]; then grep -Fxq "podman pull $5" "$W/args"; fi
       echo "${5%@*}@sha256:ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
       if [[ ${WRONG_IMAGE:-0} == 0 ]]; then echo "$5"; fi;;
     *) exit 12;;
   esac;;
 pull|tag) ;;
 save) [[ $# == 4 && $2 == -o ]]; printf '%s\n' "$4" >"$3";;
 rm) echo "$*" >"$W/deleted";;
 *) exit 12;;
esac
STUB
cat >"$W/bin/helm" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
echo "helm $*" >>"$W/args"
if [[ -n $LOADTEST_REAL_HELM ]]; then
  chart=$3
  while [[ $1 != -f ]]; do shift; done
  # up.sh ends its install arguments with --wait --timeout 12m.
  "$LOADTEST_REAL_HELM" template cmapi "$chart" -n cmapi "${@:1:$#-3}" |
    python3 -c 'import sys, yaml
docs = [d for d in yaml.safe_load_all(sys.stdin) if d]
assert any(d["kind"] == "Deployment" for d in docs)
assert all(d["kind"] != "NetworkPolicy" for d in docs)'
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
unset CMAPI_IMAGE PORTAL_IMAGE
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
refused env WRONG_IMAGE=1 "$here/up.sh"
grep -Fxq "ERROR: RepoDigests lacks $CMAPI_IMAGE" "$W/out"
if grep -Eq '^podman (tag|save) |^kind load ' "$W/args"; then exit 1; fi
rm "$W/run"/{kubeconfig,node.id,cluster.uid,kubeconfig.sha256}
rmdir "$W/run"
: >"$W/args"
refused bash -x "$here/up.sh"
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
grep -Fq "cmapi.repository=localhost/cmapi-load/cmapi,cmapi.tag=$digest" "$W/args"
grep -Fq "cmapi_portal.repository=localhost/cmapi-load/cmapi-portal,cmapi_portal.tag=$portal_digest" "$W/args"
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
refused "$here/down.sh"
[[ ! -e $W/deleted ]]
: >"$W/run/kubeconfig"
"$here/down.sh"
[[ $(cat "$W/deleted") == "rm --force --volumes $id" ]]
echo "PASS: digests, existing cluster, context guards, secret arguments and receipts"
