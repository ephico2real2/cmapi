#!/usr/bin/env bash
# Exercise run.py as the coordinator calls it. A rejected target leaves no workload writes.
set -euo pipefail
here=$(cd "$(dirname "$0")/../loadtest" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export LOADTEST_STATE=$work/state FIXTURE=$work
mkdir "$LOADTEST_STATE" "$work/bin"
printf 'fixture\n' >"$LOADTEST_STATE/kubeconfig"
shasum -a 256 <"$LOADTEST_STATE/kubeconfig" | cut -d' ' -f1 >"$LOADTEST_STATE/kubeconfig.sha256"
printf '%064d\n' 9 >"$LOADTEST_STATE/node.id"
echo owned >"$LOADTEST_STATE/cluster.uid"
cat >"$work/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
set -eu
[[ "$1" == "--kubeconfig=$LOADTEST_STATE/kubeconfig" ]]
case " $* " in
  *' config current-context '*) echo "${CONTEXT:-kind-cmapi-load}" ;;
  *' get ns kube-system '*) echo "${CLUSTER_UID:-owned}" ;;
  *) touch "$FIXTURE/unexpected"; exit 99 ;;
esac
STUB
cat >"$work/bin/podman" <<'STUB'
#!/usr/bin/env bash
set -eu
case $1 in
  inspect) printf '%064d\n' "${NODE:-9}";;
  ps) echo "${OTHER:-cmapi-load-control-plane}";;
  *) touch "$FIXTURE/unexpected"; exit 99 ;;
esac
STUB
chmod +x "$work/bin/"*
export PATH="$work/bin:$PATH"
reject() {
  local name=$1 expected=$2 rc=0
  shift 2
  env "$@" python3 "$here/run.py" --profile kpi --output "$work/$name" >"$work/log" 2>&1 || rc=$?
  [[ $rc == 3 && ! -e $work/unexpected && ! -e $LOADTEST_STATE/run.started ]]
  grep -Fq "$expected" "$work/log" "$work/$name/report.json"
  python3 - "$work/$name/report.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
assert r['verdict'] == 'aborted' and r['ended'] and len(r['kpis']) == 21
PY
}
mkdir "$LOADTEST_STATE.lock"
reject lock FileExistsError
rmdir "$LOADTEST_STATE.lock"
reject context 'outside kind-cmapi-load' CONTEXT=kind-cmapi-test
reject node 'node does not match' NODE=8
reject uid 'cluster UID changed' CLUSTER_UID=other
reject paused 'Pause cmapi-test' OTHER=cmapi-test-control-plane
reject missing-seed 'seed.json'
echo replacement >>"$LOADTEST_STATE/kubeconfig"
reject digest 'changed load-test kubeconfig'
[[ ! -d $LOADTEST_STATE.lock ]]
echo 'PASS: run ownership, lock, paused cluster, changed kubeconfig and aborted reports'
