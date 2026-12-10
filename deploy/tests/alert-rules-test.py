#!/usr/bin/env python3
"""The alert rules under promtool (#1065), and the cases of CmapiWorkerBacklog and CmapiWorkerNotLooping (#1069) against the
expressions that are wrong.

The rules are kept in two files of this tree that must stay equal: the PrometheusRule of
deploy/manifests/environments/crc/50-monitoring.yaml, and helm/cmapi-instance/files/prometheus-rules.yaml (helm/tests/compare-plain.py
holds them equal). The old chart, deploy/helm/cmapi, renders a third copy, which cmapi/tests/service/test_plain_manifests.py holds
equal to the first. Each of the two is written as rules.yaml beside every case file of deploy/tests/alert-rules/ in a folder of
its own, then read by `promtool check rules` and run by `promtool test rules` (Prometheus, "Unit Testing for Rules":
https://prometheus.io/docs/prometheus/latest/configuration/unit_testing_rules/).

Then each expression in MUTANTS replaces CmapiWorkerBacklog's in both copies, and each in LOOP_MUTANTS replaces
CmapiWorkerNotLooping's, and the cases must fail on that alert. So the cases can fail, and they fail for each way of reading the
gauge that is wrong, the expression before the fix (#1065, #1069) first.

usage: alert-rules-test.py [<promtool>] (default: promtool on PATH). Needs PyYAML. Exit 1 on any failure."""
import pathlib
import shutil
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
CASES = ROOT / "deploy/tests/alert-rules"
PLAIN = ROOT / "deploy/manifests/environments/crc/50-monitoring.yaml"
CHART = ROOT / "helm/cmapi-instance/files/prometheus-rules.yaml"
ALERT = "CmapiWorkerBacklog"
GAUGE = 'cmapi_jobs_pending{namespace="cmapi"}'
MUTANTS = {
    "the expression before #1065: the same backlog added once for each worker pod": f"sum({GAUGE}) > 100",
    "the highest count of one kind, not the backlog": f"max({GAUGE}) > 100",
    "the highest count of each kind, added up: reads of different ages mixed": f"sum(max by (kind) ({GAUGE})) > 100",
    "one alert for each pod, whose 15 minutes start again with each new pod": f"sum without (kind) ({GAUGE}) > 100",
    "100 pending is not more than 100": f"max(sum without (kind) ({GAUGE})) >= 100",
    "the lowest pod total, not the highest": f"min(sum without (kind) ({GAUGE})) > 100",
    "the average pod total, not the highest": f"avg(sum without (kind) ({GAUGE})) > 100",
}
LOOP_ALERT = "CmapiWorkerNotLooping"
LOOP = 'cmapi_worker_last_loop_timestamp_seconds{namespace="cmapi"}'
LOOP_MUTANTS = {
    "the expression before #1069: the newest heartbeat of all worker pods": f"absent({LOOP}) or (time() - max({LOOP})) > 120",
    "the oldest heartbeat of all worker pods, with no pod named": f"absent({LOOP}) or (time() - min({LOOP})) > 120",
    "no absent(): a worker that is gone or never started": f"(time() - {LOOP}) > 120",
    "120 s is not more than 120 s": f"absent({LOOP}) or (time() - {LOOP}) >= 120",
    "a pod that is gone keeps its last heartbeat for 15 minutes":
        f"absent({LOOP}) or (time() - last_over_time({LOOP}[15m])) > 120",
}
ALERTS = {ALERT: MUTANTS, LOOP_ALERT: LOOP_MUTANTS}
promtool = sys.argv[1] if len(sys.argv) > 1 else "promtool"
fails: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        fails.append(label)


def promtool_run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([promtool, *args], capture_output=True, text=True, timeout=120)


def sources() -> dict[str, dict]:
    """Each copy of the rules, as the `groups:` document promtool reads."""
    rules = [d for d in yaml.safe_load_all(PLAIN.read_text()) if d and d.get("kind") == "PrometheusRule"]
    check(len(rules) == 1, f"{PLAIN.relative_to(ROOT)} holds one PrometheusRule")
    return {str(PLAIN.relative_to(ROOT)): rules[0]["spec"], str(CHART.relative_to(ROOT)): yaml.safe_load(CHART.read_text())}


def alert_rules(groups: dict, alert: str) -> list[dict]:
    return [r for g in groups["groups"] for r in g["rules"] if r.get("alert") == alert]


def with_expr(groups: dict, alert: str, expr: str) -> dict:
    """A copy of the rules whose `alert` has `expr`."""
    copy = yaml.safe_load(yaml.safe_dump(groups))
    for rule in alert_rules(copy, alert):
        rule["expr"] = expr
    return copy


def run_cases(groups: dict, work: pathlib.Path) -> list[subprocess.CompletedProcess]:
    """Every case file beside these rules, in a folder of its own: rule_files names rules.yaml relative to the case file."""
    work.mkdir(parents=True)
    (work / "rules.yaml").write_text(yaml.safe_dump(groups, sort_keys=False))
    results = [promtool_run("check", "rules", str(work / "rules.yaml"))]
    for case in sorted(CASES.glob("*.test.yaml")):
        shutil.copy(case, work / case.name)
        results.append(promtool_run("test", "rules", str(work / case.name)))
    return results


def main() -> int:
    if shutil.which(promtool) is None:
        check(False, f"{promtool} is an executable on PATH or a path to one")
        return 1
    version = promtool_run("--version")
    check(version.returncode == 0, f"{promtool} runs: {(version.stdout or version.stderr).splitlines()[:1]}")
    if version.returncode != 0:
        return 1
    check(bool(sorted(CASES.glob("*.test.yaml"))), f"case files in {CASES.relative_to(ROOT)}")
    with tempfile.TemporaryDirectory(prefix="alert-rules-") as tmp:
        for n, (name, groups) in enumerate(sources().items()):
            results = run_cases(groups, pathlib.Path(tmp) / f"source-{n}")
            for r in results:
                if r.returncode != 0:
                    print(r.stdout + r.stderr)
            check(all(r.returncode == 0 for r in results), f"{name}: promtool check rules and every case pass")
            for a, (alert, mutants) in enumerate(ALERTS.items()):
                check(len(alert_rules(groups, alert)) == 1, f"{name}: one {alert} rule, which the mutants replace")
                for m, (why, expr) in enumerate(mutants.items()):
                    work = pathlib.Path(tmp) / f"source-{n}-alert-{a}-mutant-{m}"
                    checked, *tests = run_cases(with_expr(groups, alert, expr), work)
                    failed = [r for r in tests if r.returncode != 0]
                    # The mutant must be valid PromQL that the cases refuse on this alert, not a file promtool cannot read.
                    refused = bool(failed) and all(f"alertname: {alert}" in r.stdout + r.stderr for r in failed)
                    check(checked.returncode == 0 and refused, f"{name}: the cases refuse {expr} ({why})")
    print("alert rule cases failed:", len(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
