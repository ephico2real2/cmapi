"""Offline #92 verdicts. No kubeconfig, database, runtime or network needed."""

import json
import math
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[3] / "deploy/loadtest"
sys.path.insert(0, str(HERE))
from checks import (
    DATABASE,
    HOW,
    MUTANTS,
    RAMP_SHARES,
    UNAVAILABLE,
    inventory,
    killed,
    movement,
    new_report,
    p95,
    pair,
    ramp_summary,
    raw_budget,
    timeline_ok,
    unavailable,
    write_report,
)
from observe import CatalogError, compare_deltas, inspect_api
from oracle import delivery
from plan import Cohort, Plan, recovery_requests, run_plan
from run import checked_thresholds
from traffic import Traffic


def test_report_aborted_and_complete(tmp_path):
    r = new_report("kpi", None)
    for verdict in ("aborted", "pass"):
        r["verdict"] = verdict
        write_report(tmp_path, r)
        assert json.loads((tmp_path / "report.json").read_text()) == r
        assert "#92 asked 24 · catalog 21" in (tmp_path / "report.md").read_text()
        assert verdict in (tmp_path / "report.md").read_text()
        assert set(tmp_path.iterdir()) == {tmp_path / "report.md", tmp_path / "report.json"}


@pytest.mark.parametrize("change", ["missing", "duplicate", "unknown"])
def test_inventory(change):
    rows = [{"id": i} for i in HOW]
    assert len(rows) == 21 and not inventory(rows)
    if change == "missing":
        rows.pop()
    elif change == "duplicate":
        rows.append(rows[0])
    else:
        rows[-1] = {"id": "mystery"}
    assert inventory(rows)
    report = new_report("kpi", None)
    with pytest.raises(CatalogError):
        inspect_api(None, report, {"kpis": rows}, "P1")
    assert report["criteria"]["C6"] == "fail"


def test_movement_requires_independent_agreement():
    a, b = pair("baseline", 0.5, 0.5), pair("traffic", 0.75, 0.75)
    assert movement([a, b])
    assert not movement([a, a])
    assert not movement([a, pair("traffic", 0.75, 0.76)])
    assert not movement([a, pair("traffic", None, None)])
    assert not movement([])


def test_scrape_pairs_and_counter_deltas():
    def counts(auto):
        return {
            ("cmapi_change_lead_time_seconds_count", "auto", ""): auto,
            ("cmapi_change_lead_time_seconds_count", "human", ""): 1,
            ("cmapi_change_lead_time_seconds_bucket", "auto", "10"): 1,
            ("cmapi_change_lead_time_seconds_bucket", "human", "10"): 1,
            ("cmapi_auto_approvals_total", "", ""): 1,
            ("cmapi_approval_wait_seconds_count", "", ""): 1,
        }

    rows = {"lead-time-auto-p90", "lead-time-approved-p90", "approval-turnaround-p50", "auto-approval-rate"}
    requests = Plan(
        cohorts=(Cohort("a", 1, "auto", "synced", (5,)), Cohort("b", 1, "people", "synced", (7,), (2,)))
    ).requests(datetime.now(timezone.utc))
    for n, ok in [(1, True), (2, False)]:
        report = new_report("full", None)
        compare_deltas(
            report,
            {},
            counts(n),
            {i: {"samples": 9} for i in rows},
            {i: {"samples": 10} for i in rows},
            requests,
        )
        assert all(p["ok"] for p in report["pairs"]) == ok
    assert pair("counter", 3, 2, 4)["ok"] and not pair("counter", 5, 2, 4)["ok"]


def test_unavailable_never_zero_or_stale():
    null = dict(value=None, result="not-measured", unavailableReason="the database did not answer")
    rows = {i: dict(null) for i in UNAVAILABLE | DATABASE | {"cpu-saturation"}}
    assert all(unavailable(rows).values()) and all(unavailable(rows, True).values())
    rows["quota-efficiency"]["value"] = 0
    assert not unavailable(rows, True)["quota-efficiency"]
    rows["database-headroom"]["unavailableReason"] = ""
    assert not unavailable(rows)["database-headroom"]
    del rows["backup-freshness"]
    assert not unavailable(rows)["backup-freshness"]


def test_p95():
    assert p95([1000] + [2] * 19) == 2
    assert p95(list(range(1, 22))) == 20
    assert p95([]) is None
    with pytest.raises(ValueError):
        p95([float("nan")])


def point(route, value, metric="http_req_duration", phase="measure"):
    return json.dumps(
        dict(
            type="Point",
            metric=metric,
            data=dict(value=value, tags={"status": "200", "route": route, "phase": phase}),
        )
    )


def request(route, ms, status="200"):
    """The four points k6 writes for one measured request, as in the raw files of kpi4 and of #1146's run: the request's
    time, the body check and the overload check of reads.js, and k6's own count of the iteration it finished."""
    duration = json.loads(point(route, ms))
    duration["data"]["tags"]["status"] = status
    return [json.dumps(duration), point(route, 0, "invalid_body"), point(route, 0, "overloaded"), point(route, 1, "iterations")]


def one_pods_share(ms=100):
    lines = request("suggest", ms) * 4000
    for route in ("requests", "namespaces", "quotas", "expirations"):
        lines += request(route, ms) * 500
    return lines


@pytest.mark.parametrize("metric", ["invalid_body", "overloaded", "iterations"])
def test_budget_fails_a_route_whose_requests_were_not_all_checked(tmp_path, metric):
    """Review of #1128, finding 2: a file with no body check for a request passed. A complete file holds as many body
    checks, overload checks and finished iterations as requests, for each route."""
    lines = one_pods_share()
    assert {r["verdict"] for r in raw_budget(lines, 0, 0.5)["routes"].values()} == {"pass"}
    lines.remove(point("quotas", 1 if metric == "iterations" else 0, metric))
    budget = raw_budget(lines, 0, 0.5)
    rows = budget["routes"]
    assert rows["quotas"]["verdict"] == rows["pages"]["verdict"] == "fail"
    assert rows["quotas"]["samples"] == 500 and rows["quotas"]["evidence"][metric] == 499
    assert rows["suggest"]["verdict"] == rows["requests"]["verdict"] == "pass"
    report = new_report("budget", None)
    report["budget"] = dict(budget, apiThrottle=0)
    write_report(tmp_path, report)
    md = (tmp_path / "report.md").read_text()
    assert "quotas is incomplete" in md and "suggest is incomplete" not in md


def test_budget_fails_on_a_counted_503_overloaded():
    lines = one_pods_share()
    lines[lines.index(point("suggest", 0, "overloaded"))] = point("suggest", 1, "overloaded")
    row = raw_budget(lines, 0, 0.5)["routes"]["suggest"]
    assert (row["overloaded"], row["errors"], row["verdict"]) == (1, 0, "fail")


def test_budget_raw_strict_and_saturation():
    lines = request("suggest", 149) * 4000
    for route in ("requests", "namespaces", "quotas", "expirations"):
        lines += request(route, 299) * 500
    lines.append(point("quotas", 10000, phase="warmup"))
    dropped = {
        "type": "Point",
        "metric": "dropped_iterations",
        "data": {"value": 1, "tags": {"scenario": "quotas_warmup"}},
    }
    lines.append(json.dumps(dropped))
    assert all(r["verdict"] == "pass" for r in raw_budget(lines, 0, 0.5)["routes"].values())
    assert raw_budget(lines[1:], 0, 0.5)["routes"]["suggest"]["verdict"] == "fail"
    assert raw_budget(request("suggest", 150) * 4000, 0, 0.5)["routes"]["suggest"]["verdict"] == "fail"
    dropped["data"]["tags"]["scenario"] = "quotas_measure"
    for g, n, extras in [
        (0.011, 0.3, []),

        (None, 0.5, []),

    ]:
        assert raw_budget(lines + extras, g, n)["routes"]["pages"]["verdict"] == "inconclusive"

    rows = raw_budget(lines + [json.dumps(dropped)], 0, 1)["routes"]
    assert rows["quotas"]["dropped"] == 1 and rows["pages"]["verdict"] == "fail"
    assert rows["suggest"]["verdict"] == "pass"
    refused = json.loads(lines[0])
    refused["data"]["tags"]["status"] = "429"
    row = raw_budget([json.dumps(refused), *lines[1:]], 0, None)["routes"]["suggest"]
    assert row["errors"] == 1 and row["verdict"] == "fail"


def test_budget_accepts_the_one_arrival_k6_sends_as_the_window_ends():
    lines = request("suggest", 100) * 4001
    for route in ("requests", "namespaces", "quotas", "expirations"):
        lines += request(route, 200) * 501
    rows = raw_budget(lines, 0, 0.5)["routes"]
    assert rows["pages"]["samples"] == 2004
    assert {r["verdict"] for r in rows.values()} == {"pass"}
    # One sample more is a second run in the same file, not k6's last arrival.
    rows = raw_budget([*lines, *request("quotas", 200)], 0, 0.5)["routes"]
    assert rows["quotas"]["verdict"] == rows["pages"]["verdict"] == "fail"


def ramp_point(step, route, value, metric="http_req_duration", status="200"):
    tags = {"scenario": f"{route}_step{step}", "status": status}
    return json.dumps(dict(type="Point", metric=metric, data=dict(value=value, tags=tags)))


def test_retry_after_share_counts_all_503s_and_only_503s():
    code = (HERE / "reads.js").read_text()
    code = "\n".join(line for line in code.splitlines() if not line.startswith("import ")).replace("export ", "")
    harness = """
const open = () => 'token', __ENV = {}, exec = {scenario: {name: 'quotas_measure', iterationInTest: 0}};
const samples = [], Counter = class {
    constructor(name) { this.name = name; }
    add(value) { if (this.name === 'retry_after_on_503') samples.push(value); }
};
const replies = [
    {status: 503, body: 'overloaded', headers: {'Retry-After': '1'}},
    {status: 503, body: 'unavailable', headers: {}},
    {status: 429, body: '', headers: {'Retry-After': '1'}},
];
const http = {get: () => replies.shift()};
"""
    script = harness + code + "\nread(); read(); read(); console.log(JSON.stringify(samples));"
    samples = json.loads(subprocess.check_output(["node", "-e", script]))
    assert samples == [1, 0]
    metric = "retry_after_on_503"
    ramp = [ramp_point(1, "quotas", 10, status="503"), ramp_point(1, "quotas", 10, status="503")]
    steps = ramp_summary(ramp + [ramp_point(1, "quotas", v, metric) for v in samples])["steps"]
    assert steps[1]["retryAfterOn503Share"] == 0.5
    assert steps[0]["retryAfterOn503Share"] is None
    incomplete = ramp_summary(ramp + [ramp_point(1, "quotas", 1, metric)])
    assert incomplete["steps"][1]["retryAfterOn503Share"] is None
    budget = request("quotas", 10, "503") * 2 + [point("quotas", v, metric) for v in samples]
    rows = raw_budget(budget, 0, 0)["routes"]
    assert rows["quotas"]["retryAfterOn503Share"] == rows["pages"]["retryAfterOn503Share"] == 0.5


def test_ramp_finds_the_first_step_over_budget_and_the_first_overloaded():
    lines = [json.dumps({"type": "Metric", "metric": "overloaded"}),
             json.dumps(dict(type="Point", metric="vus", data=dict(value=1, tags={})))]
    for step in range(5):
        lines += [ramp_point(step, "quotas", 299), ramp_point(step, "suggest", 149)]
        lines.append(ramp_point(step, "quotas", 0, "overloaded"))
    # Step 3: a suggestion at its limit. Step 4: refusals in 5 ms beside a slow answer, a timeout and a dropped arrival.
    lines.append(ramp_point(3, "suggest", 150))
    lines += [ramp_point(4, "quotas", 5, status="503")] * 40 + [ramp_point(4, "quotas", 1, "overloaded")] * 40
    lines += [ramp_point(4, "quotas", 900), ramp_point(4, "suggest", 10000, status="0")]
    lines.append(ramp_point(4, "suggest", 1, "dropped_iterations"))
    ramp = ramp_summary(lines)
    assert [s["share"] for s in ramp["steps"]] == [0.25, 0.5, 1, 2, 4]
    assert ramp["firstShareOverBudget"] == 2 and ramp["firstShareOverloaded"] == 4
    assert ramp["steps"][2]["overBudget"] == [] and ramp["steps"][3]["overBudget"] == ["suggest"]
    last = ramp["steps"][4]
    assert last["statuses"] == {"200": 3, "503": 40, "0": 1} and (last["overloaded"], last["dropped"]) == (40, 1)
    # The 5 ms refusals are not answers: they must not lower the p95 of the step.
    assert last["p95_ms"]["quotas"] == last["p95_ms"]["pages"] == 900 and last["p95_ms"]["requests"] is None
    assert last["overBudget"] == ["quotas", "suggest", "pages"]
    calm = ramp_summary(lines[:17])
    assert calm["firstShareOverBudget"] is None and calm["firstShareOverloaded"] is None


def test_ramp_names_the_first_step_with_errors_or_with_a_route_that_got_no_response(tmp_path):
    """Review of #1128, finding 5: an empty ramp read as "over budget at no step", and fast errors lowered a step's p95
    with nothing in the summary to say so."""
    routes = ("quotas", "requests", "expirations", "namespaces", "suggest")
    empty = ramp_summary([])
    assert empty["steps"][0]["noResponse"] == list(routes) and empty["firstShareWithErrors"] == 0.25
    lines = [ramp_point(step, route, 100) for step in range(5) for route in routes]
    clean = ramp_summary(lines)
    assert clean["firstShareWithErrors"] is None and [s["errors"] for s in clean["steps"]] == [0] * 5
    # Step 1: 19 errors in 10 ms beside a slow answer. Step 2: a refusal only, which is not an error. Step 3: a dropped arrival.
    lines += [ramp_point(1, "quotas", 10, status="500")] * 19 + [ramp_point(1, "quotas", 700)]
    lines += [ramp_point(2, "quotas", 5, status="503"), ramp_point(2, "quotas", 1, "overloaded")]
    lines.append(ramp_point(3, "suggest", 1, "dropped_iterations"))
    ramp = ramp_summary(lines)
    assert [s["errors"] for s in ramp["steps"]] == [0, 19, 0, 0, 0]
    assert ramp["firstShareWithErrors"] == 0.5 and ramp["firstShareOverloaded"] == 1
    assert ramp_summary([line for line in lines if '"500"' not in line])["firstShareWithErrors"] == 2
    report = new_report("budget", None)
    report["ramp"] = ramp_summary(lines[5:])
    write_report(tmp_path, report)
    md = (tmp_path / "report.md").read_text()
    assert "a dropped arrival or a route with no response is at 0.25 shares" in md
    assert "At 0.25 shares there was no response at all from: quotas, requests, expirations, namespaces, suggest." in md


@pytest.mark.parametrize("restarts,changed", [((0, 0), []), ((1, 0), ["api-a"]), ((0, 1), ["prometheus"])])
def test_ramp_records_a_pod_that_restarted_in_it(tmp_path, monkeypatch, restarts, changed):
    """Review of #1128 (reviewer 2): the ramp overloads the pod on purpose, and nothing recorded a restart in it. The report
    names the pods, so that a restart of Prometheus is not read as one of the API pod."""
    import gzip

    import run

    def state(api, prometheus):
        return {("cmapi", "api-a"): ["uid", api], ("openshift-user-workload-monitoring", "prometheus"): ["uid2", prometheus]}

    states = iter([state(0, 0), state(*restarts)])
    monkeypatch.setattr(run, "pod_states", lambda: next(states))

    def load(script, path, duration):
        assert (script, duration) == ("reads.js", "ramp")
        with gzip.open(path, "wt") as stream:
            stream.write(ramp_point(0, "quotas", 100) + "\n")

    monkeypatch.setattr(run, "load", load)
    monkeypatch.setattr(run, "ramp_evidence", lambda since: {"since": since})
    report = new_report("budget", None)
    run.ramp(None, tmp_path, report)
    assert report["ramp"]["podsChanged"] == changed and report["ramp"]["steps"][0]["statuses"] == {"200": 1}
    assert report["ramp"]["evidence"] == {"since": report["ramp"]["since"]}
    report["ramp"]["evidence"] = dict(podWarnings=[], portalErrors=dict(count=0, first=None, last=None, kinds={}))
    write_report(tmp_path, report)
    md = (tmp_path / "report.md").read_text()
    assert ("These pods restarted, were replaced or stopped during the ramp: " + ", ".join(changed) + "." in md) == bool(changed)


def test_report_shows_what_proves_one_pods_share(tmp_path):
    report = new_report("budget", None)
    refused = json.loads(point("quotas", 5))
    refused["data"]["tags"]["status"] = "503"
    report["budget"] = raw_budget([json.dumps(refused), point("quotas", 1, "overloaded")], 0.002, 0.4)
    report["budget"]["apiThrottle"] = 0.031
    report["ramp"] = ramp_summary([ramp_point(4, "suggest", 1, "overloaded"), ramp_point(3, "suggest", 151)])
    write_report(tmp_path, report)
    md = (tmp_path / "report.md").read_text()
    assert "| quotas | 1 | 500 | 1 | 1 | 0 | 5 | 300 | fail |" in md
    assert "throttled in the measured window (None: not measured): API 0.031, k6 0.002. Node CPU 0.4." in md
    assert "p95 first passes a budget at 2 shares; the first 503 overloaded is at 4 shares" in md


@pytest.mark.parametrize("error,finding", [
    (subprocess.CalledProcessError(137, "kubectl"), "container OOM kill observed"),
    (subprocess.TimeoutExpired("kubectl", 3000), "host subprocess timeout"),
    (subprocess.CalledProcessError(-9, "kubectl"), "local subprocess signal 9"),
])
def test_k6_failure_before_cleanup(monkeypatch, tmp_path, error, finding):
    import cluster
    from run import workload_pool

    states = [{"name": "k6", "state": {"terminated": {"reason": "OOMKilled"}}, "lastState": {}}]
    events = {"items": [{"reason": "Killing"}]}
    users = {f"{role}-{i}": "fixture" for role in ("viewer", "requester") for i in range(20)}
    monkeypatch.setattr(cluster, "cm", lambda *args: json.dumps({"data": users}))

    def kubectl(*args, data=None, timeout=None):
        if data and json.loads(data)["kind"] == "Pod":
            spec = json.loads(data)["spec"]
            assert {"name": "samples", "emptyDir": {"sizeLimit": "1Gi"}} in spec["volumes"]
            assert {"name": "samples", "mountPath": "/samples"} in spec["containers"][0]["volumeMounts"]
        if "run" in args:
            assert "json=/samples/reads.json.gz" in args and timeout == 3000
            raise error
        if "get" in args:
            return json.dumps(events if "events" in args else states)
        if "cat" in args:
            return "oom_kill 0"
        if "delete" in args:
            assert (tmp_path / "k6-before-cleanup.json").exists()
            record = json.loads((tmp_path / "k6-load-failure.json").read_text())
            assert record["finding"] == finding
            assert record["events"] == events and record["containerStatuses"] == states

    monkeypatch.setattr(cluster, "k", kubectl)
    monkeypatch.setattr("run.k", kubectl)
    with pytest.raises(type(error)), cluster.generator(tmp_path), workload_pool(tmp_path) as pool:
        pool.submit(cluster.load, "reads.js", tmp_path / "reads.json.gz").result()


def scenarios(script, duration):
    # Evaluate the real scenario declarations with only the k6 imports stubbed.
    source = (HERE / script).read_text()
    code = "\n".join(line for line in source.splitlines() if not line.startswith("import ")).replace("export ", "")
    result = subprocess.check_output(["node", "-e", "const Counter = class {}, open = () => 'token';"
        + f"const __ENV = {{DURATION: '{duration}'}};" + code + "\nconsole.log(JSON.stringify(options.scenarios))"])
    return json.loads(result)


def test_one_pods_share_with_spaced_page_starts():
    declared = scenarios("reads.js", "2m")
    for phase, begin, duration in [("warmup", 0, "2m"), ("measure", 120_000, "10m")]:
        for route, offset in [("quotas", 0), ("requests", 300), ("expirations", 600), ("namespaces", 900), ("suggest", 0)]:
            s = declared[f"{route}_{phase}"]
            assert (s["startTime"], s["duration"]) == (f"{begin + offset}ms", duration)
            assert (s["rate"], s["timeUnit"]) == (40 if route == "suggest" else 5, "6s")


def test_ramp_steps_are_the_shares_the_report_names():
    declared = scenarios("reads.js", "ramp")
    assert len(declared) == 5 * len(RAMP_SHARES)
    for step, share in enumerate(RAMP_SHARES):
        for route, per_second in [("quotas", 5 / 6), ("suggest", 40 / 6)]:
            s = declared[f"{route}_step{step}"]
            assert s["startRate"] / int(s["timeUnit"][:-1]) == pytest.approx(share * per_second)


@pytest.mark.parametrize("script,duration", [("reads.js", "2m"), ("reads.js", "ramp"), ("burst.js", "38m")])
def test_scenarios_have_five_seconds_of_vus(script, duration):
    for scenario in scenarios(script, duration).values():
        rate = scenario.get("rate", scenario.get("startRate")) / int(scenario["timeUnit"][:-1])
        assert scenario["maxVUs"] == math.ceil(rate * 5)
        assert scenario["preAllocatedVUs"] <= scenario["maxVUs"]


def test_design_load_per_caller_and_no_429_retry():
    from cmapi.core.ratelimit import RateLimiter, rate_class

    # Run one minute of actual read iterations with every response refused.
    # A single http.get per arrival must still be the complete request history.
    code = (HERE / "reads.js").read_text()
    code = "\n".join(line for line in code.splitlines() if not line.startswith("import ")).replace("export ", "")
    harness = """
const open = name => name, Counter = class { add() {} }, __ENV = {};
const exec = {scenario: {}}, calls = [];
const http = {get(url, params) {
    calls.push([exec.scenario.time, new URL(url).pathname, params.headers.Authorization, params.timeout]);
    return {status: 429};
}};
"""
    schedule = """
for (const [name, scenario] of Object.entries(options.scenarios)) {
    if (!name.endsWith('_measure')) continue;
    const hz = scenario.rate / parseInt(scenario.timeUnit);
    const start = parseInt(scenario.startTime) / 1000;
    for (let n = 0; n < Math.round(hz * 60); n++) {
        exec.scenario = {name, iterationInTest: n, time: start + n / hz};
        read();
    }
}
console.log(JSON.stringify(calls));
"""
    calls = json.loads(subprocess.check_output(["node", "-e", harness + code + schedule]))
    assert len(calls) == 600 and len({row[2] for row in calls}) == 20
    limiter = RateLimiter(clock=lambda: timestamp)
    for timestamp, path, caller, timeout in sorted(calls):
        assert timeout == "10s"
        assert limiter.take(rate_class("GET", path), caller) is None


def test_alert_and_threshold_round_trip():
    assert timeline_ok(["inactive", "pending", "firing", "inactive"])
    assert timeline_ok(["inactive", "pending", "inactive"], paused=True)
    assert not timeline_ok(["inactive", "pending", "inactive"])
    assert not timeline_ok(["inactive", "pending", "firing"])
    r = new_report("full", None)
    samples = r["kpis"]["change-failure-rate"]["observations"]
    samples.extend(dict(observed=x) for x in (0, 0.05, 0))
    assert checked_thresholds(r)["change-failure-rate"]["ok"]
    samples.pop()
    assert not checked_thresholds(r)["change-failure-rate"]["ok"]


@pytest.mark.parametrize("mutant", MUTANTS)
def test_mutants_apply_and_require_specific_failure(tmp_path, mutant):
    source = HERE.parents[1] / "cmapi/src/cmapi/core/kpi.py"
    module = tmp_path / "kpi.py"
    module.write_bytes(source.read_bytes())
    subprocess.run(
        ["patch", "-F", "0", "--batch", "--forward", str(module), str(HERE / "mutants" / f"{mutant}.diff")],
        check=True,
    )
    assert module.read_bytes() != source.read_bytes()
    compile(module.read_bytes(), str(module), "exec")
    assert killed(mutant, [MUTANTS[mutant]])
    assert not killed(mutant, [])
    assert not killed(mutant, [MUTANTS[mutant], "other"])


def test_calibrated_delivery_round_trip():
    anchor = datetime(2026, 12, 11, tzinfo=timezone.utc)
    plan = run_plan()
    records = plan.requests(anchor)
    assert len(records) == 15000 and len({r.request_id for r in records}) == 15000

    def live(count, approval, outcome="synced"):
        return Plan(
            cohorts=(
                Cohort("traffic", count, approval, outcome, (90,), (12,) if approval != "auto" else (0,)),
            )
        ).requests(anchor)

    records += live(2, "auto") + live(1, "people")
    report = new_report("kpi", None)

    def read():
        for i, r in delivery(records, plan.platform_group, anchor - timedelta(days=30), anchor).items():
            report["kpis"][i]["observations"].append(dict(observed=r.value))

    read()
    records += live(20, "auto")
    read()
    records += live(20, "people") + live(10, "fallback") + live(10, "auto", "sync_failed")
    read()
    records[-10:] = live(10, "auto")
    records.extend(recovery_requests(anchor))
    read()
    crossings = checked_thresholds(report)
    assert all(
        crossings[k]["ok"]
        for k in DATABASE - {"auto-approval-rate", "quota-efficiency", "capacity-freshness"}
    )


def test_c3_requires_both_outages_and_recoveries():
    from checks import outage_ok

    samples = [
        dict(phase=p, checks={"figure": True}) for p in ("DB off", "DB restored", "SEED off", "SEED restored")
    ]
    assert outage_ok(samples)
    assert not outage_ok(samples[:-1])
    samples[-1]["checks"]["figure"] = False
    assert not outage_ok(samples)


def test_nonfinite_comparisons_write_failure_evidence(tmp_path):
    report = new_report("full", None)
    record = pair("absent bucket", 5, float("inf"))
    assert not record["ok"]
    report["pairs"].append(record)
    write_report(tmp_path, report)
    assert json.loads((tmp_path / "report.json").read_text())["pairs"][0]["low"] is None


def test_sync_oracle_uses_the_creation_timestamp_inside_the_receipt():
    anchor = datetime(2026, 12, 1, tzinfo=timezone.utc)
    request = recovery_requests(anchor)[0]
    finish = request.finished - timedelta(milliseconds=20)

    class API:
        def api(self, path):
            assert path == "/reports/namespaces?clusterId=KIND&createdSince=1d&limit=100"
            return {
                "items": [
                    {
                        "requestId": "real",
                        "submittedAt": request.created.isoformat(),
                        "createdAt": finish.isoformat(),
                    }
                ]
            }

    traffic = Traffic(API(), anchor, [])
    traffic.live = {"real": request}
    traffic.receipts = [{"id": "real", "status": "synced"}]
    traffic.sync_times()
    assert traffic.live["real"].finished == finish
    assert traffic.receipts[0]["finishedAt"] == finish.isoformat()
    finish = request.finished + timedelta(seconds=1)
    traffic.live["real"] = request
    del traffic.receipts[0]["finishedAt"]
    with pytest.raises(ValueError, match="outside"):
        traffic.sync_times()


@pytest.mark.parametrize("mutant", MUTANTS)
def test_mutant_verdict_uses_only_the_named_c1_failure(mutant):
    from run import check_run

    report = new_report("kpi", mutant)
    report["pairs"] = [pair("shared definition", 1, 1)]
    report["unavailable"] = [{"checks": {"null with reason": True}}]
    for key, row in report["kpis"].items():
        if HOW[key] == "not built":
            row.update(verdict="not built", reason="missing source")
        else:
            row["observations"] = [pair("before", 0, 0), pair("after", 1, 1)]
    samples = report["kpis"][MUTANTS[mutant]]["observations"]
    samples[-1] = pair("after", 0, 1)
    check_run(report)
    assert report["criteria"]["C1"] == "fail"
    assert report["criteria"]["C7"] == "pass"
    assert report["mutantFailures"] == [MUTANTS[mutant]]
    report["kpis"]["self-service-rate"]["observations"].clear()
    check_run(report)
    assert report["criteria"]["C7"] == "fail"


def test_database_offset_intersection_and_http_receipt(monkeypatch):
    import traffic as module
    from types import SimpleNamespace

    anchor = datetime(2026, 12, 11, tzinfo=timezone.utc)

    def at(seconds):
        return anchor + timedelta(seconds=seconds)

    # The lower and upper endpoints come from different round trips.
    readings = iter(at(t) for t in [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 11])
    db = iter(at(t) for t in [1.85, 2.95, 5.4, 7.4, 9.4])
    monkeypatch.setattr(module, "datetime", SimpleNamespace(now=lambda tz: next(readings), fromisoformat=datetime.fromisoformat))
    monkeypatch.setattr(module, "database_time", lambda: next(db))
    report = {}
    offset = module.measure_clock(report, "P0")
    assert offset == (timedelta(seconds=0.85), timedelta(seconds=0.95))
    row = dict(
        createdAt=at(10.9).isoformat(), namespace="lt-template-0-dev", status="synced",
        events=[dict(event=e, at=at(t).isoformat()) for e, t in [("approved", 11.4), ("synced", 11.9)]],
    )
    traffic = Traffic(SimpleNamespace(api=lambda path: row), anchor, [])
    for calibrated in [False, True]:
        traffic.offset = offset if calibrated else (timedelta(), timedelta())
        traffic.brackets["id"] = (at(10.01), at(10.49), at(10.51), traffic.offset)
        if calibrated:
            traffic.record("id", "people", "synced", at(9.99))
        else:
            with pytest.raises(ValueError, match="outside its HTTP call"):
                traffic.record("id", "people", "synced", at(9.99))


@pytest.mark.parametrize("disjoint", [False, True])
def test_unusable_clock_intersection_reports_inconclusive(monkeypatch, tmp_path, disjoint):
    import run
    import traffic as module
    from types import SimpleNamespace

    anchor = datetime(2026, 12, 11, tzinfo=timezone.utc)
    readings = iter([anchor, anchor + timedelta(seconds=3)] * 5)
    db = iter([anchor] * 4 + [anchor + timedelta(seconds=4 if disjoint else 0)])
    monkeypatch.setattr(module, "datetime", SimpleNamespace(now=lambda tz: next(readings), fromisoformat=datetime.fromisoformat))
    monkeypatch.setattr(module, "database_time", lambda: next(db))
    monkeypatch.setattr(run, "execute", lambda args, directory, state, report, stack: module.measure_clock(report, "P3"))
    monkeypatch.setenv("LOADTEST_STATE", str(tmp_path / "state"))
    out = tmp_path / "report"
    monkeypatch.setattr(run.os, "umask", lambda mask: None)
    monkeypatch.setattr(run.signal, "signal", lambda *args: None)
    monkeypatch.setattr(sys, "argv", ["run.py", "--output", str(out)])
    assert run.main() == 2
    report = json.loads((out / "report.json").read_text())
    assert report["verdict"] == "inconclusive"
    assert report["clockOffsets"]["P3"]["maxWidthSeconds"] == 2
    assert "P3" in report["error"]


@pytest.mark.parametrize("missing", [False, True])
def test_component_scrape_wait(monkeypatch, tmp_path, missing):
    import observe
    import run
    from types import SimpleNamespace

    now = 101.0  # One second after the component took its sample.
    queries = []

    def sleep(seconds):
        nonlocal now
        now += seconds

    def scalar(expr):
        assert expr == "vector(time())"
        return now + 0.8

    def query(expr, end):
        queries.append((expr, end))
        # Scrapes every five seconds, including one inside the clock
        # uncertainty interval. It cannot serve as either endpoint.
        times = [t + 0.8 for t in range(30, int(end) + 1, 5)]
        return [dict(values=[(t, t) for t in times if t <= end and (not missing or t < 100)])]

    def cm(*args):
        if "python3" in args:
            stamp = now + 0.25
            sleep(0.1)
            return str(stamp)
        return "1000\n100 100"

    clock = SimpleNamespace(time=lambda: now, monotonic=lambda: now, sleep=sleep)
    monkeypatch.setattr(observe, "time", clock)
    monkeypatch.setattr(observe, "cm", cm)
    api = dict(components=[
        dict.fromkeys(observe.FIELDS, 100) | dict(
            component=role, pod=role, measuredAt=100.2, intervalSeconds=30, memoryRatio=0.1, cpuRatio=1,
        ) for role in ("api", "worker")
    ], kpis=[dict(id="cpu-saturation", value=1, result="tracked", samples=2)])
    client = SimpleNamespace(query=query, scalar=scalar)

    def execute(args, directory, state, report, stack):
        observe.components(client, report, api, "P1", {})

    monkeypatch.setattr(run, "execute", execute)
    monkeypatch.setattr(run.os, "umask", lambda mask: None)
    monkeypatch.setattr(run.signal, "signal", lambda *args: None)
    monkeypatch.setenv("LOADTEST_STATE", str(tmp_path / "state"))
    out = tmp_path / "report"
    monkeypatch.setattr(sys, "argv", ["run.py", "--output", str(out)])
    assert run.main() == (2 if missing else 0)
    report = json.loads((out / "report.json").read_text())
    assert queries[0][1] == pytest.approx(101.9)
    if missing:
        assert report["verdict"] == "inconclusive"
        assert "Timed out waiting for cmapi_process_cpu_usage_seconds_total" in report["error"]
        assert now == pytest.approx(146.1)
    else:
        assert queries[1][1] - queries[0][1] == 5
        assert report["pairs"][0]["low"] == pytest.approx(95.8)
        assert report["pairs"][0]["high"] == pytest.approx(105.8)


@pytest.mark.parametrize("status,rc,seconds,verdict", [
    (200, 0, 4.999, "pass"), (200, 0, 5, "fail"), (0, 28, 4.99, "fail"),
    (404, 0, 0.01, "fail"), (0, 7, 0.001, "fail"), (503, 0, 0.01, "fail"),
])
def test_probe_window(tmp_path, status, rc, seconds, verdict):
    from checks import check_probes

    def sample(t, path, status, rc, seconds):
        return dict(time=datetime.fromtimestamp(t, timezone.utc).isoformat(), path=path,
                    http_code=status, curl_rc=rc, time_total=seconds, pod="api-a", size_download=0)

    live = sample(10, "/livez", status, rc, seconds)
    rows = [sample(9, "/livez", 404, 0, 0.01), live, sample(11, "/readyz", 200, 0, 0.001),
            sample(12, "/readyz", 503, 0, 3), sample(13, "/readyz", 0, 28, 3.2)]
    path = tmp_path / "probes.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    report = new_report("kpi", None)
    check_probes(report, path, 10, 12, ["api-a"])
    assert report["criteria"]["/livez"] == verdict
    probes = report["probes"]
    assert probes["pods"]["api-a"]["/livez"] == dict(samples=1, p95Seconds=seconds, maxSeconds=seconds, atOrOver=int(seconds >= 5),
                                             timeouts=int(rc == 28), non200=int(status != 200), errors=0)
    assert probes["pods"]["api-a"]["/readyz"] == dict(samples=2, p95Seconds=3, maxSeconds=3, atOrOver=1,
                                                              timeouts=0, non200=1, errors=0)
    assert probes["livezFailures"] == ([live] if verdict == "fail" else [])
    write_report(tmp_path, report)
    md = (tmp_path / "report.md").read_text()
    assert ("the image has no /livez; #1125 not deployed" in md) == (status == 404 or rc == 7)
    check_probes(report, path, 20, 30, ["api-a"])
    assert report["criteria"]["/livez"] != "pass"


def test_ramp_records_what_explains_an_answer_the_api_did_not_give(tmp_path, monkeypatch):
    """#1207: the trial run's last step held 240 answers of 502 in 6 seconds, each within 8 ms, and the cluster was gone
    before anyone could ask the portal's nginx or the API pod's readiness probe why."""
    import run

    events = {"items": [
        {"type": "Normal", "reason": "Started", "involvedObject": {"kind": "Pod", "name": "cmapi-api-a"}},
        {"type": "Warning", "reason": "Unhealthy", "message": "Readiness probe failed: context deadline exceeded",
         "count": 3, "firstTimestamp": "2026-12-20T05:47:50Z", "lastTimestamp": "2026-12-20T05:48:10Z",
         "involvedObject": {"kind": "Pod", "name": "cmapi-api-a"}},
        {"type": "Warning", "reason": "Unhealthy", "message": "Startup probe failed", "count": 1,
         "firstTimestamp": "2026-12-20T05:16:58Z", "lastTimestamp": "2026-12-20T05:16:58Z",
         "involvedObject": {"kind": "Pod", "name": "cmapi-api-a"}},
    ]}
    refused = ('2026/12/20 05:48:1%d [error] 30#30: *%d no live upstreams while connecting to upstream, client: 10.244.0.9, '
               'server: portal, request: "GET /api/v1/quotas?limit=50 HTTP/1.1", upstream: "http://cmapi_api/api/v1/quotas"')
    buffered = ("2026/12/20 05:40:0%d [warn] 30#30: *%d an upstream response is buffered to a temporary file "
                "/tmp/proxy_temp/%d/00/000000000%d while reading upstream, client: 10.244.0.9, server: portal")
    lines = ['{"status":502,"request":"GET /api/v1/quotas [error] in a request line is not an error line"}',
             "2026/12/20 05:36:00 [notice] 1#1: start worker processes", buffered % (1, 3, 1, 1), buffered % (2, 4, 2, 2),
             refused % (2, 7), refused % (8, 9)]
    # kubectl logs --timestamps puts the kubelet's time of each line before it.
    logs = "\n".join(f"2026-12-20T05:35:{32 + n:02d}.000000001Z {line}" for n, line in enumerate(lines))
    calls = []

    def cm(*args):
        calls.append(args)
        return json.dumps(events) if args[:2] == ("get", "events") else logs

    monkeypatch.setattr(run, "cm", cm)
    evidence = run.ramp_evidence("2026-12-20T05:35:31Z")
    assert calls[1] == ("logs", "-l", "app.kubernetes.io/component=portal", "--since-time=2026-12-20T05:35:31Z", "--tail=-1",
                        "--timestamps")
    assert [(w["pod"], w["count"], w["lastTimestamp"]) for w in evidence["podWarnings"]] == [
        ("cmapi-api-a", 3, "2026-12-20T05:48:10Z"), ("cmapi-api-a", 1, "2026-12-20T05:16:58Z")]
    assert evidence["portalErrors"] == dict(
        readFrom="2026-12-20T05:35:32.000000001Z", count=4, first="2026/12/20 05:40:01", last="2026/12/20 05:48:18",
        kinds={"an upstream response is buffered to a temporary file while reading upstream": 2,
               "no live upstreams while connecting to upstream": 2})
    report = new_report("budget", None)
    report["ramp"] = dict(ramp_summary([ramp_point(0, "quotas", 100)]), since="2026-12-20T05:35:31Z", evidence=evidence)
    write_report(tmp_path, report)
    md = (tmp_path / "report.md").read_text()
    assert "logged 4 lines at warn or above during the ramp" in md and "no live upstreams" in md
    assert "read from 2026-12-20T05:35:32.000000001Z, and the ramp began at 2026-12-20T05:35:31Z" in md
    assert "cmapi-api-a: Unhealthy, 3 times" in md and "Startup probe failed" not in md

    # The evidence is read before the cluster goes. A failure to read it is recorded and stops nothing.
    def broken(*args):
        raise RuntimeError("kubectl failed")

    monkeypatch.setattr(run, "cm", broken)
    assert run.ramp_evidence("2026-12-20T05:35:31Z") == {"error": "RuntimeError: kubectl failed"}
    report["ramp"]["evidence"] = {"error": "RuntimeError: kubectl failed"}
    write_report(tmp_path, report)
    assert "could not be read: RuntimeError: kubectl failed" in (tmp_path / "report.md").read_text()


def test_livez_needs_a_sample_started_in_every_5_seconds_of_the_window(tmp_path):
    """Review of #1128: one good /livez sample in a 10-minute window passed the criterion, and so did a sampler that
    watched only the first 5 minutes (301 samples for 600 s met "one for every 2 seconds"). A gap of 5 s, the /livez
    timeout, can hold a whole probe that timed out, so no gap may be that long."""
    from checks import check_probes

    path = tmp_path / "probes.jsonl"

    def verdict(seconds):
        rows = [dict(time=datetime.fromtimestamp(t, timezone.utc).isoformat(), path="/livez", pod="api-a", http_code=200,
                     curl_rc=0, time_total=0.01, size_download=0) for t in seconds]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        report = new_report("budget", None)
        check_probes(report, path, 100, 700, ["api-a"])
        return report["criteria"]["/livez"], report["probes"].get("reason", "")

    unwatched = [range(100, 130), range(100, 401), [*range(100, 250), *range(550, 701)], range(106, 701),
                 range(100, 695), [*range(100, 300), *range(305, 701)]]
    assert [verdict(seconds)[0] for seconds in unwatched] == ["fail"] * len(unwatched)
    assert all("gap of 5 s or more with no /livez sample" in verdict(seconds)[1] for seconds in unwatched)
    assert verdict(range(100, 701)) == ("pass", "")
    assert verdict(range(100, 701, 2)) == ("pass", "")
    assert verdict([100.2 + 4.9 * n for n in range(123)]) == ("pass", "")


@pytest.mark.parametrize("size,second_status", [(1024, 200), (0, 503), (0, None)])
def test_probe_replicas(tmp_path, size, second_status):
    from checks import check_probes

    rows = [dict(pod="api-a", path="/livez", time="1970-01-01T00:00:10+00:00",
                 time_total=0.01, http_code=200, curl_rc=0, size_download=size)]
    if second_status is not None:
        rows.append(dict(rows[0], pod="api-b", http_code=second_status))
    path = tmp_path / "probes.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    report = new_report("kpi", None)
    check_probes(report, path, 10, 12, ["api-a", "api-b"])
    assert report["criteria"]["/livez"] == "fail"
    probes = report["probes"]
    assert probes["pods"]["api-b"]["/livez"]["samples"] == int(second_status is not None)
    if size:
        assert probes["reason"] == "the image has no /livez; #1125 not deployed"
    elif second_status is None:
        assert "api-b" in probes["reason"]
    else:
        assert probes["livezFailures"] == [rows[1]]


@pytest.mark.parametrize("ticks", [1, 20])
def test_probe_stream_and_cleanup(tmp_path, monkeypatch, ticks):
    import cluster

    calls = []

    def kubectl(ns, namespace, verb, *args, **kwargs):
        calls.append(verb)
        if verb == "create":
            spec = json.loads(kwargs["data"])["spec"]
            assert spec["hostNetwork"] and spec["nodeName"] == "node"
            assert spec["activeDeadlineSeconds"] > 12 * 60
            container, = spec["containers"]
            assert container["image"] == "standin-image" and container["imagePullPolicy"] == "Never"
        if verb == "logs":
            return "\n".join(["10.125 1.75 api /livez 404 0.25 22 0",
                              "11.125 2.00 api /readyz 000 3.00 0 28"] * ticks + [f"stopped {ticks}"])

    monkeypatch.setattr(cluster, "k", kubectl)
    path = tmp_path / "probes.jsonl"
    report = {}
    with pytest.raises(RuntimeError, match="traffic failed"):
        with cluster.probe_sampler(path, "node", "standin-image", {"api": "::1"}, report):
            raise RuntimeError("traffic failed")
    assert calls == ["create", "wait", "exec", "logs", "delete"]
    assert report == {}
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) == 2 * ticks
    live, ready = rows[:2]
    assert live == dict(time="1970-01-01T00:00:10.125000+00:00", clock="node", node_load1=1.75,
                        pod="api", path="/livez", http_code=404, time_total=0.25, size_download=22, curl_rc=0)
    assert (ready["curl_rc"], ready["http_code"], ready["time_total"]) == (28, 0, 3)


@pytest.mark.parametrize("logs", ["", "10.125 1.75 api /livez 200 0.01 0 0", "stopped 1"])
def test_incomplete_probe_stream(tmp_path, monkeypatch, logs):
    import cluster

    calls = []

    def kubectl(ns, namespace, verb, *args, **kwargs):
        calls.append(verb)
        return logs if verb == "logs" else ""

    monkeypatch.setattr(cluster, "k", kubectl)
    report = {}
    with pytest.raises(ValueError):
        with cluster.probe_sampler(tmp_path / "probes.jsonl", "node", "image", {"api": "::1"}, report):
            pass
    assert report["probes"]["samplerError"]
    assert calls[-1] == "delete"


def test_malformed_sample_preserves_error_row_and_run_error(tmp_path, monkeypatch):
    import cluster

    calls = []

    def kubectl(ns, namespace, verb, *args, **kwargs):
        calls.append(verb)
        if verb == "logs":
            return "10 1 api /livez 28\n10 1 api /readyz 200 0.1 0 0\nstopped 1"

    monkeypatch.setattr(cluster, "k", kubectl)
    report = {}
    path = tmp_path / "probes.jsonl"
    with pytest.raises(RuntimeError, match="traffic failed"):
        with cluster.probe_sampler(path, "node", "image", {"api": "::1"}, report):
            raise RuntimeError("traffic failed")
    assert "Invalid curl metrics" in report["probes"]["samplerError"]
    bad, good = map(json.loads, path.read_text().splitlines())
    assert bad["error"] and bad["clock"] == "node" and bad["curl_rc"] is None
    assert good["curl_rc"] == 0
    assert calls[-1] == "delete"


def test_a_sample_without_metrics_fails_livez_and_keeps_the_run(tmp_path, monkeypatch):
    import cluster
    from checks import check_probes

    logs = "10 1 api /livez 28\n10 1 api /readyz 200 0.1 0 0\n11 1 api /livez 200 0.2 0 0\n11 1 api /readyz 200 0.1 0 0\nstopped 2"
    monkeypatch.setattr(cluster, "k", lambda ns, namespace, verb, *args, **kwargs: logs if verb == "logs" else "")
    report = new_report("budget", None)
    path = tmp_path / "probes.jsonl"
    # The sampler took its samples to the end, so the run goes on to its budget.
    with cluster.probe_sampler(path, "node", "image", {"api": "10.0.0.5"}, report):
        pass
    check_probes(report, path, 10, 12, ["api"])
    live = report["probes"]["pods"]["api"]["/livez"]
    assert (live["samples"], live["errors"], live["p95Seconds"]) == (2, 1, 0.2)
    assert report["criteria"]["/livez"] == "fail"
    assert report["probes"]["samplerError"] == "Invalid curl metrics in 1 samples"


def test_a_livez_failure_while_the_first_measured_requests_wait_is_in_the_window(tmp_path):
    """Review of #1128, finding 3: the window began at the first measured answer, so a failed /livez sample taken while the
    first requests were still waiting was left out. k6 stamps a request when it ends; it was sent its duration earlier."""
    import gzip

    import cluster
    import run

    logs = ("10.01 1 api /livez 28\n10.01 1 api /readyz 200 0.1 0 0\n"
            "11 1 api /livez 200 0.1 0 0\n11 1 api /readyz 200 0.1 0 0\nstopped 2")
    cluster.write_probe_rows(tmp_path / "probes.jsonl", logs, ["api"])
    raw = tmp_path / "reads.json.gz"
    with gzip.open(raw, "wt") as stream:
        # Each route's first request is sent at second 10 and answered 100 ms later; its last answer comes at second 12.
        for route in ("quotas", "requests", "expirations", "namespaces", "suggest"):
            for ended in (10.1, 12):
                row = json.loads(point(route, 100))
                row["data"]["time"] = datetime.fromtimestamp(ended, timezone.utc).isoformat()
                stream.write(json.dumps(row) + "\n")

    class Prometheus:
        def scalar(self, expr, at):
            return 0

        def query(self, expr, at):
            return []

    report = new_report("budget", None)
    report["build"] = "fixture"
    run.budget(Prometheus(), report, raw, ["api"])
    assert report["criteria"]["/livez"] == "fail"
    assert len(report["probes"]["livezFailures"]) == 1
    assert report["budget"]["firstSample"] == pytest.approx(10.0) and report["budget"]["lastSample"] == 12


def test_the_budget_run_refuses_anything_but_one_api_pod_of_the_stated_size():
    """Review of #1128, finding 4: two API pods, or one with other limits, were measured and reported as "1 pod with 2 CPUs"."""
    import copy

    import run

    pod = {"metadata": {"name": "api-a"}, "status": {"podIP": "10.0.0.1"}, "spec": {"containers": [
        {"name": "sidecar"}, {"name": "api", "resources": {"limits": {"cpu": "2", "memory": "1Gi"}}}]}}
    run.one_api_pod([pod])
    for items in ([], [pod, pod]):
        with pytest.raises(ValueError, match="exactly 1 running API pod"):
            run.one_api_pod(items)
    for key, value in (("cpu", "4"), ("memory", "2Gi"), ("memory", None)):
        other = copy.deepcopy(pod)
        other["spec"]["containers"][1]["resources"]["limits"][key] = value
        with pytest.raises(ValueError, match="limits of 2 CPUs and 1Gi"):
            run.one_api_pod([other])
    del pod["spec"]["containers"][1]["resources"]
    with pytest.raises(ValueError, match="limits of 2 CPUs and 1Gi"):
        run.one_api_pod([pod])


def kpi_error(status=503, code="overloaded", retry_after="1", body=None):
    from io import BytesIO
    from urllib.error import HTTPError

    headers = {} if retry_after is None else {"Retry-After": retry_after}
    body = json.dumps({"code": code}).encode() if body is None else body
    return HTTPError("/api/v1/admin/kpi", status, "Service Unavailable", headers, BytesIO(body))


def counted_by_status(counted, expr):
    """Prometheus's answer to one of route_counts' queries, from cmapi's counts by (method, route, status)."""
    wanted = dict(re.findall(r'(\w+)="([^"]*)"', expr)).items()
    by_status = Counter()
    for (method, route, status), n in counted.items():
        if wanted <= {"method": method, "route": route, "status": status}.items():
            by_status[status] += n
    return [{"metric": {"status": s}, "value": [0, str(n)]} for s, n in by_status.items()]


@pytest.fixture
def burst_read(monkeypatch, tmp_path):
    """Exercise the mid-burst read without running k6 or waiting for the 45-second warmup."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    import observe
    import run

    waits = []
    monkeypatch.setattr(run, "time", SimpleNamespace(monotonic=lambda: sum(waits), sleep=waits.append))
    for name in ("quiet_cpu", "success_sample", "route_counts", "inspect_api", "availability"):
        monkeypatch.setattr(run, name, Mock())
    monkeypatch.setattr(observe, "components", Mock())
    with run.gzip.open(tmp_path / "pulse.json.gz", "wt") as log:
        log.write(json.dumps(dict(type="Point", metric="validator_busy", data={"value": 1})))
    client = Mock()

    def pulse():
        run.burst(client, None, {"templateSubmitSeconds": 1}, tmp_path, Mock(), False, 0)
        return run.inspect_api.call_args.args[2]

    return pulse, client.api, waits


@pytest.mark.parametrize("header,delay", [("3", 3), (None, 1), ("999999999", 5)])
def test_burst_retries_overloaded_and_uses_the_kpi_response(burst_read, header, delay):
    from unittest.mock import call

    pulse, api, waits = burst_read
    response = {"kpis": []}
    api.side_effect = [kpi_error(retry_after=header), response]
    assert pulse() is response
    assert api.call_args_list == [call("/admin/kpi"), call("/admin/kpi")]
    assert waits == [45, delay]


def test_burst_stops_at_the_overload_deadline(burst_read):
    """The last wait ends at the deadline, and a read follows it before the run gives up."""
    pulse, api, waits = burst_read
    api.side_effect = [kpi_error(retry_after="4") for _ in range(10)]
    with pytest.raises(TimeoutError, match="/admin/kpi.*503.*overloaded.*9 reads refused"):
        pulse()
    assert waits == [45] + [4] * 7 + [2]
    assert api.call_count == 9


@pytest.mark.parametrize(
    "error,reason",
    [
        (kpi_error(503, "validator-busy"), "503 validator-busy"),
        (kpi_error(500, "overloaded"), "500 overloaded"),
        (kpi_error(503, body=b"<html>router</html>"), "503 Service Unavailable"),
        (kpi_error(503, body=b'["overloaded"]'), "503 Service Unavailable"),
    ],
)
def test_burst_stops_immediately_for_other_errors(burst_read, error, reason):
    pulse, api, waits = burst_read
    api.side_effect = error
    with pytest.raises(RuntimeError, match=f"/admin/kpi: HTTP {reason}"):
        pulse()
    api.assert_called_once_with("/admin/kpi")
    assert waits == [45]


@pytest.mark.parametrize("refused,k6_refused", [(0, 0), (1, 0), (3, 2), (8, 1)])
def test_burst_expects_its_own_refused_kpi_reads_in_the_availability_counts(monkeypatch, tmp_path, refused, k6_refused):
    """#1209: cmapi counts a GET refused before routing under the route "unmatched", which route_counts takes as
    "quotas 503". A refused /admin/kpi read of the runner is in cmapi's counts and not in k6's, so a sound run failed.
    The runner's refusals are added to k6's own "quotas 503", never in place of them."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    import observe
    import run

    counted = Counter()

    class Cluster:
        """cmapi refuses the first `refused` /admin/kpi reads before routing and answers the next; Prometheus reads its
        counts."""

        answers = [kpi_error() for _ in range(refused)] + [{"kpis": []}]

        def api(self, path):
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                counted["GET", "unmatched", "503"] += 1
                raise answer
            return answer

        def query(self, expr):
            return counted_by_status(counted, expr)

    def k6(*args):
        counted["GET", "/api/v1/quotas", "200"] += 3
        if k6_refused:  # no series at all when k6 had no refusal, as Prometheus has none
            counted["GET", "unmatched", "503"] += k6_refused
        return Mock()

    waits = []
    monkeypatch.setattr(run, "time", SimpleNamespace(monotonic=lambda: sum(waits), sleep=waits.append))
    for name in ("quiet_cpu", "success_sample", "inspect_api"):
        monkeypatch.setattr(run, name, Mock())
    monkeypatch.setattr(observe, "components", Mock())
    with run.gzip.open(tmp_path / "pulse.json.gz", "wt") as log:
        for status in ["200"] * 3 + ["503"] * k6_refused:
            point = dict(type="Point", metric="http_req_duration", data=dict(value=5, tags=dict(name="quotas", status=status)))
            log.write(json.dumps(point) + "\n")
        log.write(json.dumps(dict(type="Point", metric="validator_busy", data={"value": 1})) + "\n")
    report = new_report("kpi", None)
    report["templateSubmitSeconds"] = 1

    run.burst(Cluster(), None, report, tmp_path, SimpleNamespace(submit=k6), False, 0)
    (pulse,) = report["kpis"]["api-availability"]["observations"]
    total = refused + k6_refused
    expected = {"quotas 200": 3} | ({"quotas 503": total} if total else {})
    assert pulse["metricCounts"] == pulse["clientCounts"] == expected
    assert pulse["ok"] and pulse["observed"] == pytest.approx(3 / (3 + total))
    assert report["kpiReadsRefused"] == refused
    assert report["burstErrorShare"] == pytest.approx(k6_refused / (3 + k6_refused))
    assert report["validatorBusy"] == 1


def test_availability_counts_the_requests_refused_before_routing(monkeypatch):
    """#1190: cmapi counts a 503 overloaded under the route "unmatched"; k6 counts it under the page it asked for."""
    import run

    plans = "/api/v1/clusters/{cluster_id}/namespaces"
    counted = {("GET", "/api/v1/quotas", "200"): 100, ("GET", "unmatched", "503"): 10, ("GET", "unmatched", "404"): 7,
               ("GET", "/api/v1/admin/kpi", "200"): 1,
               ("POST", plans, "200"): 40, ("POST", plans, "503"): 5, ("POST", "unmatched", "503"): 3}

    class Prometheus:
        def query(self, expr):
            return counted_by_status(counted, expr)

    monkeypatch.setattr(run.time, "sleep", lambda seconds: None)
    received = Counter({"quotas 200": 100, "quotas 503": 10, "plans 200": 40, "plans 503": 8})
    report = new_report("kpi", None)
    run.availability(Prometheus(), report, "P3 pulse", Counter(), received)
    received["quotas 503"] += 1
    run.availability(Prometheus(), report, "a refusal cmapi did not count", Counter(), received)
    agreed, differs = report["kpis"]["api-availability"]["observations"]
    assert agreed["ok"] and agreed["observed"] == pytest.approx(1 - 18 / 158)
    assert agreed["metricCounts"] == agreed["clientCounts"] == {"quotas 200": 100, "quotas 503": 10, "plans 200": 40, "plans 503": 8}
    assert not differs["ok"]


def test_p2_abort_records_pod_state(monkeypatch, tmp_path):
    import run

    terminated = dict(reason="OOMKilled", exitCode=137, startedAt="start", finishedAt="end")
    state = {"running": {"startedAt": "again"}}
    api = dict(name="api", restartCount=2, lastState={"terminated": terminated}, state=state)
    pod = dict(metadata=dict(name="api-a", uid="uid-a"), status=dict(containerStatuses=[{"name": "sidecar"}, api]))
    event = dict(reason="BackOff", message="restarting", count=2, firstTimestamp="first", lastTimestamp="last")
    fixture = {
        ("get", "pods", "-l", "app.kubernetes.io/component=api", "-o", "json"): [pod],
        ("get", "events", "--field-selector", "involvedObject.uid=uid-a", "-o", "json"): [event],
    }
    monkeypatch.setattr(run, "cm", lambda *args: json.dumps(dict(items=fixture[args])))
    report = new_report("kpi", None)
    with pytest.raises(ValueError, match="run failed"):
        with run.p2_sampling(report):
            raise ValueError("run failed")
    write_report(tmp_path, report)
    saved = json.loads((tmp_path / "report.json").read_text())
    assert saved["apiPodsAfter"]["pods"] == [dict(name="api-a", uid="uid-a", restartCount=2,
                                                   lastState={"terminated": terminated}, state=state, events=[event])]
    assert "OOMKilled" in (tmp_path / "report.md").read_text()


def test_p2_diagnostics_error_preserves_abort(monkeypatch):
    import run

    def unavailable(*args):
        raise OSError("pod lookup failed")

    monkeypatch.setattr(run, "cm", unavailable)
    report = new_report("kpi", None)
    with pytest.raises(ValueError, match="run failed"):
        with run.p2_sampling(report):
            raise ValueError("run failed")
    assert report["apiPodsAfter"]["error"] == "OSError: pod lookup failed"


def test_the_fixture_pod_has_the_limits_of_the_seed_job_it_is_cloned_from(tmp_path, monkeypatch):
    """memory_budget.py counts the seed Job and load-fixture once, because they never run together. That holds only
    while the pod run.py creates is a clone of the Job's, with the same limits."""
    import run
    import yaml
    from memory_budget import pod_limit

    job = yaml.safe_load((HERE / "seed-job.yaml").read_text())
    job_spec = job["spec"]["template"]["spec"]
    (tmp_path / "seed.json").write_text('{"anchor": "2026-12-11T00:00:00+00:00"}')
    (tmp_path / "images.tsv").write_text("")
    created = []

    def cm(*args, data=None):
        if args[:2] == ("get", "job/load-seed"):
            return json.dumps(job)
        if args[0] == "create":
            created.append(json.loads(data))
        if args[0] == "wait":
            raise RuntimeError("the pod is created, stop here")

    monkeypatch.setattr(run, "cm", cm)
    monkeypatch.setattr(run, "guard", lambda state: None)
    monkeypatch.setattr(run, "command", lambda *args: "{}")
    monkeypatch.setattr(run, "check_machine", lambda machine: None)
    with pytest.raises(RuntimeError, match="stop here"), run.ExitStack() as stack:
        run.execute(None, tmp_path, tmp_path, new_report("budget", None), stack)
    pod, = created
    assert pod["metadata"]["name"] == "load-fixture"
    assert [c["resources"] for c in pod["spec"]["containers"]] == [c["resources"] for c in job_spec["containers"]]
    assert pod_limit("load-fixture", pod["spec"]) == pod_limit("load-seed", job_spec) == 768 * 1024**2


@pytest.mark.parametrize("filename", ["services.yaml", "monitor.yaml", "seed-job.yaml"])
def test_load_pod_resources(filename):
    import yaml

    for obj in yaml.safe_load_all((HERE / filename).read_text()):
        if obj["kind"] == "Pod":
            spec = obj["spec"]
        elif obj["kind"] == "Job":
            spec = obj["spec"]["template"]["spec"]
        else:
            continue
        for container in spec.get("initContainers", []) + spec["containers"]:
            resources = container.get("resources", {})
            assert resources.get("limits", {}).get("memory"), container["name"]
            assert resources["requests"]["memory"] and resources["requests"]["cpu"]
