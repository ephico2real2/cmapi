#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=SCRIPTDIR/state.sh
source "$(dirname "$0")/state.sh"
owned
# Podman's configured memory is exact; Linux's node capacity excludes kernel reserves.
podman machine inspect --format '{{json .Resources}}' | python3 -c 'import json,sys
r=json.load(sys.stdin)
print("Podman machine:",r["CPUs"],"CPUs,",r["Memory"],"MiB")
if (r["CPUs"],r["Memory"]) != (4,5120): sys.exit("expected the design machine: 4 CPUs and 5120 MiB")'
k describe node "$node" | sed -n '/Allocated resources:/,/Events:/p'
podman stats --no-stream --format '{{.Name}} {{.CPU}} {{.MemUsage}}' "$node"
k -n cmapi exec -i deploy/cmapi-worker -- python3 - <"$HERE/snapshots.py"
driver baseline
for component in api worker; do
  k -n cmapi exec "deploy/cmapi-$component" -c "$component" -- python3 -c '
import os, pathlib, yaml
inst=yaml.safe_load(pathlib.Path("/etc/cmapi/config/instance.yaml").read_text())["instance"]
assert inst["identity"]["directory"]=="none" and not os.getenv("CMAPI_DIRECTORY_CLIENT_SECRET")
assert inst["auth"]["issuer"]=="https://issuer.cmapi.svc:8443/realms/loadtest"
assert os.environ["CMAPI_KEYCLOAK_ADMIN_URL"]=="https://issuer.cmapi.svc:8443"
assert os.environ["CMAPI_OIDC_JWKS_URL"]=="https://issuer.cmapi.svc:8443/jwks.json"
cg=pathlib.Path("/sys/fs/cgroup")
for f in ("cpu.max","cpu.stat","memory.current","memory.max"):
    print(f,(cg/f).read_text().strip())'
done
reads=$(k -n cmapi logs issuer)
[[ $reads == *"/jwks.json"* && $reads != *"unexpected issuer request"* ]] || die "unexpected issuer access or no JWKS fetch"
pod=$(k -n cmapi get pod -l app.kubernetes.io/component=api -o jsonpath='{.items[0].metadata.name}')
statcpu() { k -n cmapi exec "$pod" -c api -- cat /sys/fs/cgroup/cpu.stat; }
before=$(statcpu)
# Allow for both cAdvisor's collection interval and Prometheus's 5 s scrape.
sleep 30
samples=$(driver prometheus "$pod" <"$ROOT/deploy/manifests/environments/crc/50-monitoring.yaml")
after=$(statcpu)
python3 - "$before" "$samples" "$after" <<'PY'
import sys
def counters(raw):
    values = dict(line.split() for line in raw.splitlines())
    return [int(values[k]) for k in ("nr_periods", "nr_throttled")]
lo, samples, hi = counters(sys.argv[1]), list(map(int, sys.argv[2].split())), counters(sys.argv[3])
if len(samples) != 2 or not all(a <= x <= b for a,x,b in zip(lo,samples,hi)):
    sys.exit(f"cAdvisor counters outside cpu.stat brackets: {lo}, {samples}, {hi}")
print("api CFS periods and throttled periods (before, cAdvisor, after):", lo, samples, hi)
PY
k -n cmapi get job load-seed -o json | python3 -c 'import json,sys
from datetime import datetime
s=json.load(sys.stdin)["status"]
seconds=(datetime.fromisoformat(s["completionTime"].replace("Z","+00:00")) -
         datetime.fromisoformat(s["startTime"].replace("Z","+00:00"))).total_seconds()
print(f"Seed Job wall time {seconds:.0f}s including startup (design target 60s)")'
cat "$STATE/seed.json"
