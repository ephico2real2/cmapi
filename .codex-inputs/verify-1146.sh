#!/usr/bin/env bash
# Run on the coordinator with cmapi-test paused and the 4 CPU / 8192 MiB VM running.
set -euo pipefail
cd /Users/olasumbo/gitRepos/workbench/cmapi/wt-92-pr3
export PATH="/Users/olasumbo/gitRepos/workbench/cmapi/wt-655-outputs/venv-merged/bin:$PATH" KIND_EXPERIMENTAL_PROVIDER=podman
export CNPG_MANIFEST=${CNPG_MANIFEST:-/private/tmp/claude-501/-Users-olasumbo-gitRepos-cmapi-design/f7ded52b-75f6-4c7e-b4dc-532bcd598fb3/scratchpad/cnpg-1.30.1.yaml}
pins=../out-92-pr3/kpi8c.8z9L8Q/state/images.tsv
export CMAPI_IMAGE PORTAL_IMAGE
CMAPI_IMAGE=$(awk '$2 ~ /\/cmapi@/ {print $2}' "$pins")
PORTAL_IMAGE=$(awk '$2 ~ /\/cmapi-portal@/ {print $2}' "$pins")
proof=$(mktemp -d "$PWD/../out-92-pr3/issue-1146.XXXXXX")
export LOADTEST_STATE="$proof/state" CMAPI_RECEIPTS="$proof/receipts"
export LOADTEST_KUBECONFIG="$LOADTEST_STATE/kubeconfig"
echo "Evidence: $proof"
trap 'deploy/loadtest/down.sh >"$proof/down.log" 2>&1' EXIT
deploy/loadtest/up.sh >"$proof/up.log" 2>&1
deploy/loadtest/kubectl.sh -n cmapi exec standin -- sh -ec 'date +%s.%N; curl --version' >"$proof/tools.log"
since=$(podman machine ssh date +%s)
python deploy/loadtest/run.py --profile kpi --output "$proof/kpi" >"$proof/run.log" 2>&1 &
runner=$!
: >"$proof/vm-counts.tsv"
while kill -0 "$runner" 2>/dev/null; do
    if grep -qx 'P2 traffic' "$proof/run.log" && ! grep -Eq '^P[3-7] ' "$proof/run.log"; then
        # ps runs inside the VM. The monitor never execs into the kind node.
        podman machine ssh sh -s >>"$proof/vm-counts.tsv" <<'VM'
ps -eo comm= | awk -v t="$(date +%s)" '$1=="podman"{p++} $1=="conmon"{c++} END{print t,p+0,c+0}'
VM
    fi
    sleep 5
done
rc=0
wait "$runner" || rc=$?
podman machine ssh sudo journalctl -k --since "@$since" --no-pager >"$proof/kernel.log"
if grep -Ei 'global_oom|invoked oom-killer|out of memory:|killed process [0-9]+' "$proof/kernel.log"; then exit 1; fi
python - "$proof" <<'PY'
import json, sys
from datetime import datetime
from pathlib import Path
proof = Path(sys.argv[1])
counts = [tuple(map(int, line.split())) for line in (proof / "vm-counts.tsv").read_text().splitlines()]
assert len(counts) >= 2, "missing VM count series"
pairs = {(p, c) for _, p, c in counts}
assert len(pairs) == 1, f"P2 podman/conmon counts changed: {pairs}"
report = json.loads((proof / "kpi/report.json").read_text())
assert "samplerError" not in report.get("probes", {}), report.get("probes")
rows = (proof / "kpi/probes.jsonl").read_text().splitlines()
times = [datetime.fromisoformat(json.loads(row)["time"]).timestamp() for row in rows]
assert counts[0][0] <= min(times) + 10 and counts[-1][0] >= max(times) - 10, "incomplete P2 coverage"
print(len(counts), "VM snapshots; flat (podman, conmon)", pairs.pop(), "; KPI verdict", report["verdict"])
PY
exit "$rc"
