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
  machine) printf '{"CPUs":%s,"Memory":%s}\n' "${CPUS:-4}" "${MEMORY:-8192}";;
  inspect) printf '%064d\n' "${NODE:-9}";;
  ps)
    echo cmapi-load-control-plane
    [[ -z ${OTHER:-} ]] || echo "$OTHER"
    # Not a kind node, so kind's label filter leaves it out.
    [[ " $* " == *' --filter label=io.x-k8s.kind.cluster '* ]] || echo cmapi-test-pg;;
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
reject paused 'Pause the other kind nodes' OTHER=cmapi-test-control-plane
reject another-cluster 'decision 53): cmapi-helm-1173-control-plane' OTHER=cmapi-helm-1173-control-plane
reject missing-seed 'seed.json'
# Append one rendered workload to the normal manifests using a Helm stub.
cat >"$work/bin/helm" <<'STUB'
#!/usr/bin/env bash
[[ $1 == template ]] || exit 1
cat <<YAML
kind: Pod
metadata: {name: extra-pod}
spec:
  containers:
    - name: extra
      resources: {requests: {cpu: 10m, memory: 1Mi}, limits: {memory: ${EXTRA_LIMIT-1Mi}}}
YAML
STUB
chmod +x "$work/bin/helm"
reject_budget() {
  local expected=$1
  shift
  if env "$@" "$here/check.sh" --preflight >"$work/log" 2>&1; then exit 1; fi
  grep -F "$expected" "$work/log" || { cat "$work/log"; exit 1; }
}
reject_budget 'exceeds machine memory' EXTRA_LIMIT=8Gi
# The Helm stub above renders no chart, so this sum is not the real stack's 5,760 MiB of limits. Without the extra workload
# and the 64 MiB probe it is 5,696 MiB: the 2,048 MiB node reserve plus 3,648 MiB of limits in services.yaml, monitor.yaml,
# the k6 pod and seed-job.yaml (its container counts once, as the Job and the pod cloned from it never run together).
# 2432 MiB more and the probe fill the machine. 2433 is over, and so is a probe left out of the sum.
env EXTRA_LIMIT=2432Mi "$here/check.sh" --preflight | grep -F '= 8192 MiB'
reject_budget 'exceeds machine memory' EXTRA_LIMIT=2433Mi
reject_budget 'extra-pod/extra missing memory limit' EXTRA_LIMIT=
reject_budget '4 CPUs and 8192 MiB' CPUS=5
reject_budget '4 CPUs and 8192 MiB' MEMORY=8191
"$here/check.sh" --preflight
echo replacement >>"$LOADTEST_STATE/kubeconfig"
reject digest 'changed load-test kubeconfig'
[[ ! -d $LOADTEST_STATE.lock ]]
echo 'PASS: run ownership, lock, paused cluster, changed kubeconfig and aborted reports'

# Exercise the real sampler lifecycle and curl arguments without a cluster.
cat >"$work/bin/date" <<'STUB'
#!/usr/bin/env bash
[[ $1 == +%s.%N ]] || exit 1
echo 10.125000000
STUB
cat >"$work/bin/cat" <<'STUB'
#!/usr/bin/env bash
if [[ "$*" == /proc/loadavg ]]; then
  echo "1.75 1.50 0.75 1/99 123"
else
  exec /bin/cat "$@"
fi
STUB
cat >"$work/bin/curl" <<'STUB'
#!/usr/bin/env bash
set -eu
[[ " $* " == *" --noproxy * "* && " $* " == *'%{size_download}'* ]]
case "${!#}" in
  http://10.0.0.[56]:9090/livez) [[ " $* " == *" --max-time 5 "* ]];;
  http://10.0.0.[56]:8080/readyz) [[ " $* " == *" --max-time 3 "* ]];;
  *) exit 99;;
esac
echo "${!#}" >>"$FIXTURE/probe-starts"
sleep 1.5
touch "$FIXTURE/probe-done"
echo '200 1.500 0'
STUB
chmod +x "$work/bin/cat" "$work/bin/date" "$work/bin/curl"
PYTHONPATH="$here" python3 - "$work" <<'PY'
import json, os, subprocess, sys, time
from pathlib import Path
from checks import check_probes, new_report
import cluster

path = Path(sys.argv[1]) / "probes.jsonl"
pods = {"api-a": "10.0.0.5", "api-b": "10.0.0.6"}
report = new_report("kpi", None)
# Run the actual pod command locally. Map kubectl stop/log/delete to this process.
os.environ["TMPDIR"] = str(path.parent)
calls = []
def kubectl(ns, namespace, verb, *args, **kwargs):
    global proc
    calls.append(verb)
    if verb == "create":
        command = json.loads(kwargs["data"])["spec"]["containers"][0]["command"]
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
    elif verb == "exec":
        subprocess.run(args[2:], check=True)
    elif verb == "logs":
        output, _ = proc.communicate(timeout=8)
        assert proc.returncode == 0
        return output
    elif verb == "delete":
        assert proc.poll() == 0

cluster.k = kubectl
try:
    with cluster.probe_sampler(path, "fixture-node", "standin-image", pods, report):
        starts = path.parent / "probe-starts"
        deadline = time.monotonic() + 5
        while not starts.exists() or len(starts.read_text().splitlines()) < 8:
            assert time.monotonic() < deadline, "slow probes delayed the next sample"
            time.sleep(0.02)
        assert not (path.parent / "probe-done").exists(), "slow probes delayed the second tick"
        raise RuntimeError("k6 failed")
except RuntimeError as exc:
    assert str(exc) == "k6 failed"
rows = [json.loads(line) for line in path.read_text().splitlines()]
for pod in pods:
    assert sorted(r["path"] for r in rows if r["pod"] == pod) == ["/livez"] * 2 + ["/readyz"] * 2
assert all(r["clock"] == "node" and r["node_load1"] == 1.75 for r in rows)
check_probes(report, path, 10.125, 10.125, pods)
assert report["criteria"]["/livez"] == "pass"
assert all(r["curl_rc"] == 0 and r["http_code"] == 200 for r in rows)
assert calls == ["create", "wait", "exec", "logs", "delete"]
PY
echo 'PASS: node probes joined on run failure'
