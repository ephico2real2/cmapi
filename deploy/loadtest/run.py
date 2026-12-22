#!/usr/bin/env python3
"""Run #92 against a newly bootstrapped, receipted kind stack. See --help."""

import argparse
import gzip
import hashlib
import json
import math
import os
import re
import signal
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError

from checks import (
    METRIC,
    MUTANTS,
    TITLE,
    check_probes,
    killed,
    measured_route,
    movement,
    new_report,
    outage_ok,
    ramp_summary,
    raw_budget,
    timeline_ok,
    utc,
    write_report,
)
from cluster import (
    Client,
    HERE,
    K6,
    LOAD_NS,
    MONITOR,
    cm,
    command,
    forward,
    generator,
    guard,
    k,
    load,
    mutant_mount,
    pod_states,
    probe_sampler,
    record_k6_failure,
    until,
)
from faults import alert, memory, outages
from memory_budget import check_machine
from observe import CatalogError, compare_deltas, histograms, inspect_api, observe, snapshot
from oracle import HOW, near_limit
from traffic import ClockPrecisionError, Traffic, database_time, instant, kind_counts, measure_clock


@contextmanager
def phase(report, name):
    row = dict(name=name, start=utc())
    report["phases"].append(row)
    print(name, flush=True)
    try:
        yield
    finally:
        row["end"] = utc()


def preflight(client, traffic, report):
    c = kind_counts()
    page = client.api("/quotas?clusterId=SEED&limit=50")
    total = client.api("/quotas?limit=50")["page"]["total"]
    near = near_limit(traffic.plan)
    facets = {
        "quota-tight": 0,
        "oversized": 0,
        "idle": 0,
        "tier-outdated": 5000,
        "open-request": 30,
        "near-limit": near,
        "needs-attention": near,
    }
    report["preflight"] = dict(
        seedTotal=page["page"]["total"],
        instanceTotal=total,
        facets=page["facets"],
        expectedFacets=facets,
        kindCounts=dict(c),
    )
    if page["page"]["total"] != 5000 or total != 5000 + c["managed"] or page["facets"] != facets:
        raise ValueError("Quota cache or facets differ from the plan")
    logs = standin_logs(report)
    for coll, count in [
        ("namespaces", sum(traffic.plan.counts().values())),
        ("resourcequotas", 5000),
        ("limitranges", 0),
    ]:
        calls = [r["items"] for r in logs if r.get("event") == "list" and r["collection"] == coll]
        if not calls or sum(calls) < count:
            raise ValueError(f"Incomplete stand-in list of {coll}")
    for job in ("cmapi-api", "cmapi-worker"):
        if client.scalar(f'up{{namespace="cmapi",job="{job}"}}') != 1:
            raise ValueError(job + " is not scraped")


def standin_logs(report):
    logs = [json.loads(line) for line in cm("logs", "standin").splitlines() if line.startswith("{")]
    unexpected = [r for r in logs if r.get("event") == "unexpected_call"]
    report.setdefault("unexpectedCalls", []).extend(unexpected)
    if unexpected:
        raise ValueError("Stand-in saw unexpected calls")
    return logs


def one_api_pod(items):
    """The budget run measures one API pod of prod's size: 1 replica with limits of 2 CPUs and 1Gi (helm/values/loadtest.yaml,
    decision 58). Its report says so, so it refuses to start on anything else."""
    if len(items) != 1:
        raise ValueError(f"The budget run needs exactly 1 running API pod, found {len(items)}")
    limits = {c["name"]: c.get("resources", {}).get("limits", {}) for c in items[0]["spec"]["containers"]}.get("api", {})
    if (limits.get("cpu"), limits.get("memory")) != ("2", "1Gi"):
        raise ValueError(f"The budget run needs an API pod with limits of 2 CPUs and 1Gi, found {limits}")


def budget(client, report, output, api_pods):
    # The measured window runs from the first measured request sent to the last one answered: the final iterations can
    # complete after the schedule ends. k6 stamps a request with the moment it ended (k6 lib/netext/httpext/tracer.go,
    # "Time: tr.EndTime", read 2026-12-19), so it was sent its duration earlier. Starting at the first answer instead left
    # out the /livez samples taken while the first requests waited: 0.6 s in #1146's run.
    first = last = None
    with gzip.open(output, "rt") as source:
        for line in source:
            r = json.loads(line)
            if (
                r["type"] == "Point"
                and r["metric"] in ("http_req_duration", "dropped_iterations")
                and measured_route(r["data"]["tags"]) is not None
            ):
                t = instant(r["data"]["time"]).timestamp()
                sent = t - r["data"]["value"] / 1000 if r["metric"] == "http_req_duration" else t
                first = sent if first is None else min(first, sent)
                last = t if last is None else max(last, t)
    if first is None:
        raise ValueError("k6 produced no measured durations")
    check_probes(report, output.parent / "probes.jsonl", first, last, api_pods)
    window = f"[{math.ceil(last - first) + 1}s]"

    def throttle(selector):
        return client.scalar(
            f"sum(increase(container_cpu_cfs_throttled_periods_total{selector}{window})) / "
            f"sum(increase(container_cpu_cfs_periods_total{selector}{window}))",
            last,
        )

    gen = throttle('{container="k6",pod="load-k6"}')
    node = client.scalar(f'sum(rate(container_cpu_usage_seconds_total{{id="/"}}{window})) / 4', last)
    with gzip.open(output, "rt") as source:
        result = raw_budget(source, gen, node)
    result.update(
        apiThrottle=throttle('{container="api",namespace="cmapi"}'),
        source=output.name,
        firstSample=first,
        lastSample=last,
        serverShare250ms=client.query(
            f"sum by(route)(increase(cmapi_http_request_duration_seconds_bucket"
            f'{{le="0.25"}}{window})) / sum by(route)(increase(cmapi_http_request_duration_seconds_count{window}))',
            last,
        ),
    )
    for route, row in result["routes"].items():
        if row["verdict"] == "fail":
            row["issueBody"] = (
                f"On kind-cmapi-load (4 CPUs, 8192 MiB), {report['build']}, {route} returned "
                f"{row['samples']} of {row['expected']} samples, {row['errors']} errors, "
                f"{row['dropped']} dropped iterations and p95 {row['p95_ms']} ms. "
                f"Budget < {row['limit_ms']} ms at one API pod's share of the design load: "
                f"3.3 pages/s plus 6.7 suggests/s on 1 pod with 2 CPUs. "
                f"Reproduce with up.sh then run.py --profile {report['profile']}. See {output.name}."
            )
    if report["profile"] != "budget":
        overlap = [
            r["id"]
            for r in report["receipts"]
            if r["clientStart"] and first <= instant(r["submitted"]).timestamp() <= last
        ]
        result["concurrentSubmissions"] = overlap
        if not overlap:
            for row in result["routes"].values():
                row["verdict"] = "inconclusive"
            result["reason"] = "No write submission in the measured interval"
    report["budget"] = result
    verdicts = {r["verdict"] for r in result["routes"].values()}
    report["criteria"]["C4"] = (
        "inconclusive" if "inconclusive" in verdicts else "fail" if "fail" in verdicts else "pass"
    )


def policy():
    return (
        (HERE / "premise-policy.yaml")
        .read_text()
        .replace("cmapi-load-refusal", "cmapi-load-w3")
        .replace("object.metadata.name != 'lt-people-dev'", "\"!object.metadata.name.startsWith('lt-fail-')\"")
    )


def coverage_edge(traffic, prefix):
    # One unmanaged namespace offsets nine successful creates at the 90% boundary.
    counts = kind_counts()
    managed = traffic.plan.managed + counts["managed"]
    needed = managed // 9 + 1 - counts["unmanaged"] - traffic.plan.unmanaged
    if not 0 <= needed <= 20:
        raise ValueError(f"Unexpected KIND namespace population for coverage calibration: {counts}")
    for i in range(needed):
        k("create", "namespace", f"lt-{prefix}-{i}")
    time.sleep(6)
    return needed


def writes(client, traffic, report, jitter):
    placement = client.api(
        "/capacity:place", dict(environment="dev", team="lt-placement", tier="small"), "requester"
    )
    report["placementId"] = placement["placementId"]
    for i in range(20):
        traffic.create("auto", i, "small", "auto")
    traffic.settle()
    snapshot(client, traffic, report, "P2 auto", jitter, quiet=False)
    for i in range(20, 25):
        traffic.create("auto", i, "small", "fallback")
    people = [traffic.create("people", i, "large", "people", defer=True) for i in range(20)]
    for i, rid in enumerate(people, start=1):
        traffic.approve_after(rid, 15 * i)
    for i in range(10):
        traffic.create("fail", i, "small", "auto", "sync_failed")
    for outcome in ("cancelled", "rejected"):
        for i in range(4):
            traffic.create(outcome, i, "large", "people", outcome)
    client.api("/admin/auto-approval:pause", {"reason": "#92 W5"}, "admin")
    try:
        alert(client, report, "AutoApprovalPaused", "pending", 120)
        for i in range(5):
            traffic.create("paused", i, "small", "fallback")
    finally:
        client.api("/admin/auto-approval:resume", {"reason": "#92 W5 complete"}, "admin")
    alert(client, report, "AutoApprovalPaused", "inactive", 120)
    traffic.settle()
    for cluster in ("SEED", "KIND"):
        client.api(f"/clusters/{cluster}/capacity/snapshots:run", {})
    traffic.snapshot = 1.0
    traffic.sweep(1)
    traffic.placement_at = database_time().isoformat()
    traffic.fixture("backtest", traffic.placement_at, "1000000")
    traffic.breaches = 1
    until(lambda: client.scalar("cmapi_placement_backtest_breaches"), lambda n: n == 1, 120, "backtest breach")
    report["kpis"]["placement-accuracy"]["windowEvidence"] = "real hold replayed against synthetic snapshots"


def route_counts(client):
    """The burst's requests by status, as cmapi counted them. cmapi refuses a request 503 overloaded before it knows the
    route, so it counts it under the route "unmatched"; the method tells the two pages apart. docs/17 counts every 5xx
    against api-availability, so these belong in it (#1190). A refused GET of this runner, /admin/kpi in burst(), is
    counted under "quotas 503" too; burst() adds those to the counts it expects (#1209)."""
    counts = Counter()
    for tag, method, route in [
        ("plans", "POST", "/api/v1/clusters/{cluster_id}/namespaces"),
        ("quotas", "GET", "/api/v1/quotas"),
    ]:
        for labels in (f'route="{route}"', 'route="unmatched",status="503"'):
            expr = f'sum by(status)(cmapi_http_requests_total{{method="{method}",{labels}}})'
            for r in client.query(expr):
                counts[tag + " " + r["metric"]["status"]] += int(float(r["value"][1]))
    return counts


def availability(client, report, label, before, statuses):
    time.sleep(7)
    after = route_counts(client)
    delta = {s: after[s] - before[s] for s in before.keys() | after.keys() | statuses.keys()}

    def ratio(counts):
        n = sum(v for s, v in counts.items() if not s.split()[1].startswith("4"))
        return 1 - sum(v for s, v in counts.items() if s.split()[1].startswith("5")) / n if n else None

    entry = observe(report, "api-availability", label, ratio(delta), ratio(statuses))
    entry.update(metricCounts=delta, clientCounts=dict(statuses))
    entry["ok"] &= all(v == statuses[s] for s, v in delta.items()) and all(int(s.split()[1]) > 0 for s in statuses)


def success_sample(client, report, label):
    time.sleep(7)
    before = route_counts(client)
    client.api(
        "/clusters/KIND/namespaces?dryRun=true",
        dict(
            namespace="lt-probe-dev",
            tier="large",
            justification="load test",
            labels={"cmapi.net/team": "lt-probe"},
            annotations={"cmapi.net/team-dl": "lt-probe@ephico2real.com"},
        ),
        "requester",
    )
    client.api("/quotas?limit=25")
    availability(client, report, label, before, Counter({"plans 200": 1, "quotas 200": 1}))


def burst_kpi(client):
    """Allow 30 seconds for a busy pod to accept the mid-burst KPI read (#1209). Returns the read and how many times
    cmapi refused it 503 overloaded."""
    deadline = time.monotonic() + 30
    refused = 0
    while True:
        try:
            return client.api("/admin/kpi"), refused
        except HTTPError as exc:
            with exc:
                try:
                    problem = json.load(exc)
                except ValueError:
                    problem = {}
            code = problem.get("code") if isinstance(problem, dict) else None
            if exc.code != 503 or code != "overloaded":
                raise RuntimeError(f"/admin/kpi: HTTP {exc.code} {code or exc.reason}") from exc
            refused += 1

            # cmapi sends Retry-After as delay-seconds (RFC 9110 §10.2.3), normally 1 for overload.
            try:
                delay = int(exc.headers.get("Retry-After", "1"))
            except ValueError:
                delay = 1
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"/admin/kpi: HTTP 503 overloaded for 30 seconds, {refused} reads refused")
        # The last wait ends at the deadline, and one more read follows it.
        time.sleep(min(max(1, delay), 5, remaining))


def burst(client, traffic, report, directory, pool, full, jitter):
    label = "P4" if full else "P3 pulse"
    if full:
        for name, component in [("HighErrorRate", None), ("CpuThrottled", "api")]:
            alert(client, report, name, "inactive", 480, component)
    quiet_cpu(client, report, label + " before", jitter)
    success_sample(client, report, label + " before")
    before = route_counts(client)
    path = directory / ("overload.json.gz" if full else "pulse.json.gz")
    rate = min(16, max(6, math.ceil(8 / max(0.1, report["templateSubmitSeconds"]))))
    job = pool.submit(load, "burst.js", path, "38m" if full else "2m", rate)
    if full:
        for name, component in [("HighErrorRate", None), ("CpuThrottled", "api")]:
            alert(client, report, name, "pending", 360, component)
    time.sleep(45)
    from observe import components

    api, refused = burst_kpi(client)
    inspect_api(client, report, api, label)
    components(client, report, api, label, jitter)
    if full:
        alert(client, report, "HighErrorRate", "firing", 900)
        alert(client, report, "CpuThrottled", "firing", 1700, "api")
    job.result()
    statuses = Counter()
    busy = 0
    with gzip.open(path, "rt") as source:
        for line in source:
            r = json.loads(line)
            if r["type"] != "Point":
                continue
            d = r["data"]
            if r["metric"] == "http_req_duration":
                statuses[d["tags"]["name"] + " " + d["tags"]["status"]] += 1
            if r["metric"] == "validator_busy":
                busy += d["value"]
    # route_counts counts this runner's refused /admin/kpi reads under "quotas 503", so they are expected there (#1209).
    availability(client, report, label, before, statuses + Counter({"quotas 503": refused}))
    report["kpiReadsRefused"] = refused
    report["validatorBusy"] = busy
    report["burstErrorShare"] = (
        sum(n for key, n in statuses.items() if key.split()[1].startswith("5")) / sum(statuses.values())
        if statuses
        else None
    )
    if busy == 0:
        report["kpis"]["api-availability"]["observations"][-1]["ok"] = False
    if full:
        alert(client, report, "HighErrorRate", "inactive", 480)
        alert(client, report, "CpuThrottled", "inactive", 480, "api")
    success_sample(client, report, label + " recovery")
    quiet_cpu(client, report, label + " recovery", jitter)


def quiet_cpu(client, report, label, jitter):
    from observe import components

    def quiet(api):
        (row,) = [r for r in api["kpis"] if r["id"] == "cpu-saturation"]
        return row["value"] is not None and row["value"] < 0.01

    end = time.monotonic() + 240
    api = client.api("/admin/kpi")
    while not quiet(api) and time.monotonic() < end:
        time.sleep(15)
        api = client.api("/admin/kpi")
    inspect_api(client, report, api, label)
    components(client, report, api, label, jitter)


def promtool(report):
    # Run the exact rule file mounted by up.sh with the tool in the evaluator image.
    def execute(script, data=None):
        return k("-n", MONITOR, "exec", "-i", "prometheus", "--", "sh", "-ec", script, data=data)

    case = HERE.parent / "tests/alert-rules/auto-approval-paused.test.yaml"
    for name, source in [
        ("pause", case),
        ("outage", case.with_name("database-unmeasured.test.yaml")),
        ("windows", HERE / "windows.test.yaml"),
    ]:
        script = (
            'd=$(mktemp -d); trap \'rm -f "$d"/rules.yaml "$d"/case.yaml; rmdir "$d"\' EXIT; '
            'cp /etc/loadtest/rules.yaml "$d"/rules.yaml; cat > "$d"/case.yaml; cd "$d"; promtool test rules case.yaml'
        )
        report.setdefault("promtool", {})[name] = execute(script, source.read_text())
    for key in METRIC:
        if key != "placement-accuracy":
            report["kpis"][key]["windowEvidence"] = "promtool synthetic history passed"


@contextmanager
def workload_pool(directory):
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            yield pool
        except BaseException as exc:
            record_k6_failure(directory / "k6-before-cleanup.json", exc, cancelling=True)
            # Stop in-flight k6 before the executor waits for its thread.
            k("-n", LOAD_NS, "delete", "pod/load-k6", "--wait=false", "--ignore-not-found")
            raise


def checked_thresholds(report):
    # Each required sequence is ordered. Repeated samples on the same side are fine.
    rules = {
        "lead-time-auto-p90": (600, "<"),
        "lead-time-approved-p90": (86400, "<"),
        "approval-turnaround-p50": (14400, "<="),
        "approval-turnaround-p90": (86400, "<="),
        "self-service-rate": (0.8, ">"),
        "change-failure-rate": (0.05, "<"),
        "quota-efficiency": (0.4, ">"),
        "capacity-freshness": (1, ">="),
        "managed-coverage": (0.9, ">="),
        "api-availability": (0.995, ">="),
        "system-headroom": (0.8, "<"),
        "cpu-saturation": (0.01, "<"),
        "placement-accuracy": (0, "<="),
    }
    import operator

    comparisons = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
    result = {}
    for key, (threshold, op) in rules.items():
        sides = []
        valid = True
        for obs in report["kpis"][key]["observations"]:
            if obs["observed"] is None:
                valid = False
                continue
            side = comparisons[op](obs["observed"], threshold)
            if "result" in obs:
                valid &= obs["result"] == ("on-target" if side else "off-target")
            if not sides or side != sides[-1]:
                sides.append(side)
        starts_on = key in (
            "change-failure-rate",
            "quota-efficiency",
            "api-availability",
            "system-headroom",
            "cpu-saturation",
            "placement-accuracy",
        )
        wanted = [starts_on, not starts_on, starts_on]
        seen = any(sides[n : n + 3] == wanted for n in range(len(sides)))
        result[key] = dict(sides=sides, required=wanted, ok=valid and seen)
    return result


# A line of nginx's error log at warn or above, for example:
# 2026/12/20 05:48:12 [error] 30#30: *7 no live upstreams while connecting to upstream, client: 10.244.0.9, server: ...
NGINX_ERROR = re.compile(r"^(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) \[(?:warn|error|crit|alert|emerg)\] \S+ (?:\*\d+ )?(.*)")
# nginx names a different file in each "buffered to a temporary file /tmp/proxy_temp/1/00/0000000001" warning.
TEMP_FILE = re.compile(r"temporary file \S+")


def ramp_evidence(since):
    """What explains an answer in the ramp that the API did not give, such as the portal's 502 (#1207): the warning events
    of the cmapi pods, a failed readiness probe among them, and what nginx in the portal logged as wrong. It is read
    before the cluster goes. It is evidence only, so a failure to read it is recorded and stops nothing."""
    try:
        events = json.loads(cm("get", "events", "-o", "json"))["items"]
        warnings = [dict(pod=e["involvedObject"]["name"],
                         **{key: e.get(key) for key in ("reason", "message", "count", "firstTimestamp", "lastTimestamp")})
                    for e in events if e.get("type") == "Warning" and e["involvedObject"]["kind"] == "Pod"]
        # With a label, kubectl logs gives the last 10 lines unless --tail says otherwise. It reads only the current log
        # file, which the kubelet rotates at 10 MiB (containerLogMaxSize), about 21,000 lines of nginx's access log: near
        # what a budget run writes. --timestamps gives the time of the first line read; a time well after the ramp began
        # means that the lines before it were rotated away.
        logs = cm("logs", "-l", "app.kubernetes.io/component=portal", f"--since-time={since}", "--tail=-1",
                  "--timestamps").splitlines()
        read_from = logs[0].split(" ", 1)[0] if logs else None
        lines = [line.split(" ", 1)[-1] for line in logs]
        errors = [found.groups() for found in map(NGINX_ERROR.match, lines) if found]
        times = [at for at, _ in errors]  # by nginx's own clock
        # The text before ", client:" says what went wrong. The rest names the request, which differs on every line.
        kinds = Counter(TEMP_FILE.sub("temporary file", message.split(", client:")[0]) for _, message in errors)
        return dict(podWarnings=warnings, portalErrors=dict(
            readFrom=read_from, count=len(errors), first=min(times, default=None), last=max(times, default=None),
            kinds=dict(kinds.most_common(20))))
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


def ramp(client, directory, report):
    path = directory / "ramp.json.gz"
    pods = pod_states()
    since = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    load("reads.js", path, "ramp")
    with gzip.open(path, "rt") as source:
        report["ramp"] = ramp_summary(source)
    # The ramp overloads the pod on purpose. After a restart of the API pod, the later steps measured another process.
    after = pod_states()
    changed = {key for key in pods.keys() | after.keys() if pods.get(key) != after.get(key)}
    report["ramp"]["podsChanged"] = sorted(name for _, name in changed)
    report["ramp"].update(since=since, evidence=ramp_evidence(since))


def check_run(report):
    for i, row in report["kpis"].items():
        if HOW[i] != "not built":
            row["verdict"] = "proven under load" if movement(row["observations"]) else "failed"
    failures = [i for i, r in report["kpis"].items() if r["verdict"] == "failed"]
    report["criteria"]["C1"] = "fail" if failures else "pass"
    report["criteria"]["C2"] = "pass" if report["pairs"] and all(p["ok"] for p in report["pairs"]) else "fail"
    if not all(
        r["verdict"] == "not built" and r.get("reason") for i, r in report["kpis"].items() if HOW[i] == "not built"
    ):
        report["criteria"]["C6"] = "fail"
    report["crossings"] = checked_thresholds(report)
    outages = report["outages"]
    nulls = all(all(x["checks"].values()) for x in report["unavailable"])
    if report["profile"] == "full":
        report["criteria"]["C3"] = "pass" if nulls and outage_ok(outages) else "fail"
        timelines = {
            n: timeline_ok([e["state"] for e in report["alerts"].get("Cmapi" + n, [])], n == "AutoApprovalPaused")
            for n in ("HighErrorRate", "CpuThrottled", "SyncStuck", "MemoryNearLimit", "AutoApprovalPaused")
        }
        report["timelinesPassed"] = timelines
        report["criteria"]["C5"] = (
            "pass"
            if all(r["ok"] for r in report["crossings"].values())
            and all(timelines.values())
            and (report.get("burstErrorShare") or 0) > 0.02
            and report["promtool"]["pause"]
            else "fail"
        )
    else:
        if not nulls:
            report["criteria"]["C3"] = "fail"
        # P5 is the full profile's memory intervention. All other crossings
        # have a stimulus and a recovery in the short profile.
        scoped = {i: r for i, r in report["crossings"].items() if i != "system-headroom"}
        if not all(r["ok"] for r in scoped.values()):
            report["criteria"]["C5"] = "fail"
    if report["mutant"]:
        specific = killed(report["mutant"], failures) and report["criteria"]["C2"] == "pass"
        samples = report["kpis"][MUTANTS[report["mutant"]]]["observations"]
        specific &= any(not s["ok"] for s in samples)
        if report["mutant"] == "M3":
            specific &= all(s["observed"] == 0 for s in samples)
        report["criteria"]["C7"] = "pass" if specific else "fail"
        report["mutantFailures"] = failures


@contextmanager
def p2_sampling(report):
    try:
        with ExitStack() as sampling:
            yield sampling
    finally:
        after = report["apiPodsAfter"] = {"pods": []}
        try:
            pods = json.loads(cm("get", "pods", "-l", "app.kubernetes.io/component=api", "-o", "json"))
            for pod in pods["items"]:
                meta = pod["metadata"]
                api = next((c for c in pod["status"].get("containerStatuses", []) if c["name"] == "api"), {})
                row = dict(name=meta["name"], uid=meta["uid"], restartCount=api.get("restartCount"),
                           lastState=api.get("lastState", {}), state=api.get("state", {}), events=[])
                after["pods"].append(row)
                events = cm("get", "events", "--field-selector", f"involvedObject.uid={meta['uid']}", "-o", "json")
                row["events"] = [{k: e.get(k) for k in ("reason", "message", "count", "firstTimestamp", "lastTimestamp")}
                                 for e in json.loads(events)["items"]]
        except Exception as exc:
            after["error"] = f"{type(exc).__name__}: {exc}"


def execute(args, directory, state, report, stack):
    guard(state)
    if (state / "run.started").exists():
        raise ValueError("This seed has already been used. Bring up a fresh stack for each run.")
    seed = json.loads((state / "seed.json").read_text())
    anchor = instant(seed["anchor"])
    report.update(
        cluster="kind-cmapi-load",
        seed=seed,
        images=(state / "images.tsv").read_text().splitlines(),
        k6=K6,
        revision=command("git", "-C", str(HERE), "rev-parse", "HEAD"),
        machine=json.loads(command("podman", "machine", "inspect", "--format", "{{json .Resources}}")),
        provider=command("podman", "--version"),
        kind=command("kind", "version"),
        nodeImage=command("podman", "inspect", "--format", "{{.ImageName}}", "cmapi-load-control-plane"),
        designLoad={"pagesPerSecond": 10, "suggestionsPerSecond": 20},
        sentLoad={"shareOfDesignLoad": "1/3", "pageStartsMs": [0, 300, 600, 900]},  # decisions 58 and 59
    )
    check_machine(report["machine"])
    seed_spec = json.loads(cm("get", "job/load-seed", "-o", "json"))["spec"]["template"]["spec"]
    args_seed = seed_spec["containers"][0]["command"]
    templates = [args_seed[args_seed.index("--" + key + "-template") + 1] for key in ("auto", "people")]
    if "--run-plan" not in args_seed:
        raise ValueError("Seed Job lacks the calibrated run plan")
    spec = dict(seed_spec)
    spec["containers"][0]["command"] = ["sleep", "14400"]
    cm(
        "create",
        "-f",
        "-",
        data=json.dumps(dict(apiVersion="v1", kind="Pod", metadata={"name": "load-fixture"}, spec=spec)),
    )
    stack.callback(cm, "delete", "pod/load-fixture", "--wait=false")
    cm("wait", "--for=condition=Ready", "pod/load-fixture", "--timeout=120s")
    if args.mutant:
        report["mount"] = stack.enter_context(mutant_mount(args.mutant))
        time.sleep(95)  # old component samples expire
    stack.enter_context(generator(directory))
    portal = stack.enter_context(forward("cmapi", "svc/cmapi-portal", 8080))
    prom = stack.enter_context(forward(MONITOR, "svc/prometheus", 9090))
    client = Client(portal, prom)
    traffic = Traffic(client, anchor, templates)
    live_pods = json.loads(k("get", "pods", "-A", "-o", "json"))["items"]
    report["podImages"] = {
        p["metadata"]["name"]: [
            dict(name=c["name"], image=c["image"], resources=c.get("resources", {}))
            for c in p["spec"]["containers"]
        ]
        for p in live_pods
        if p["metadata"]["namespace"] in ("cmapi", LOAD_NS, MONITOR)
    }
    report["kernel"] = json.loads(k("get", "node", "cmapi-load-control-plane", "-o", "json"))["status"]["nodeInfo"]
    report["receipts"] = traffic.receipts
    report["build"] = client.api("/version")
    jitter = report["memoryJitter"] = {}
    with phase(report, "P0 setup"):
        traffic.offset = measure_clock(report, "P0")
        for rid, approval in zip(templates, ("auto", "people")):
            traffic.record(rid, approval, "synced")
        if args.profile != "budget":
            api = client.api("/admin/kpi")
            initial = inspect_api(client, report, api, "P0 seed readiness")["capacity-freshness"]
            if (initial["value"], initial["samples"]) != (0.5, 2):
                raise ValueError("Expected fresh KIND and stale SEED before traffic. Use a fresh up.sh.")
        with (state / "run.started").open("x") as marker:
            marker.write(report["started"])
        start = time.monotonic()
        report["templateRequestId"] = traffic.create("template", 0, "small", "auto")
        report["templateSubmitSeconds"] = time.monotonic() - start
        traffic.settle()
        report["templateSeconds"] = time.monotonic() - start
        preflight(client, traffic, report)
        inspect_api(client, report, client.api("/admin/kpi"), "P0")
    with workload_pool(directory) as pool:
        if args.profile != "budget":
            with phase(report, "P1 baseline"):
                coverage_edge(traffic, "baseline")
                traffic.baseline_kind = kind_counts()
                traffic.bootstrap_ids = set(traffic.live)
                manifest = dict(
                    seed=asdict(traffic.plan),
                    anchor=seed["anchor"],
                    baseline={i: asdict(v) for i, v in traffic.expected(database_time()).items()},
                    kindNamespaces=traffic.baseline_kind,
                    templates=templates,
                    interventions=[
                        "20 auto + 5 allowance fallbacks",
                        "20 platform approvals",
                        "10 refused applies",
                        "4 rejected + 4 cancelled",
                        "5 paused fallbacks",
                        "refresh KIND and SEED",
                        "sweep 0.1..0.3",
                        "1 breached placement",
                        "8 slow auto + 40 slow human recovery",
                    ],
                )
                data = json.dumps(manifest, sort_keys=True).encode()
                (directory / "oracle.json").write_bytes(data)
                report["oracleSha256"] = hashlib.sha256(data).hexdigest()
                baseline = snapshot(client, traffic, report, "P1", jitter)
                hist_before = histograms(client)
                existing = set(traffic.live)
                alert(client, report, "AutoApprovalPaused", "inactive", 120)
                alert(client, report, "SyncStuck", "inactive", 120)
                promtool(report)
        with phase(report, "P2 traffic"), p2_sampling(report) as sampling:
            preflight(client, traffic, report)
            pods = pod_states()
            raw = directory / "reads.json.gz"
            api = cm("get", "pods", "-l", "app.kubernetes.io/component=api",
                     "--field-selector=status.phase=Running", "-o", "json")
            items = json.loads(api)["items"]
            if args.profile == "budget":
                one_api_pod(items)
            api_pods = {p["metadata"]["name"]: p["status"]["podIP"] for p in items}
            standin = json.loads(cm("get", "pod", "standin", "-o", "json"))["spec"]
            sampling.enter_context(probe_sampler(directory / "probes.jsonl", standin["nodeName"],
                                                 standin["containers"][0]["image"], api_pods, report))
            start = time.monotonic()
            job = pool.submit(load, "reads.js", raw)
            if args.profile != "budget":
                k("create", "-f", "-", data=policy())
                stack.callback(k, "delete", "-f", "-", "--ignore-not-found=true", data=policy())
                try:
                    writes(client, traffic, report, jitter)
                except HTTPError as exc:
                    report["writeError"] = str(exc)
                    # Preserve C4 even when the concurrent write workload aborts.
                    job.result()
                    sampling.__exit__(*sys.exc_info())
                    budget(client, report, raw, api_pods)
                    raise
                report["writesSeconds"] = time.monotonic() - start
            job.result()
            sampling.close()
            budget(client, report, raw, api_pods)
            if pods != pod_states():
                raise RuntimeError("Pod identity or restart count changed during budget measurement")
        if args.profile == "budget":
            ramp(client, directory, report)
            return
        with phase(report, "P3 settle and compare"):
            traffic.offset = measure_clock(report, "P3")
            loaded = snapshot(client, traffic, report, "P3 loaded", jitter)
            compare_deltas(
                report,
                hist_before,
                histograms(client),
                baseline,
                loaded,
                [r for i, r in traffic.live.items() if i not in existing],
            )

            def clear_sync():
                alert(client, report, "SyncStuck", "firing", 400)
                k("delete", "-f", "-", data=policy())
                until(lambda: admission_open(), bool, 60, "admission policy removal")
                traffic.retry()
                alert(client, report, "SyncStuck", "inactive", 180)

            if args.profile == "kpi":
                clear_sync()
            traffic.replay()
            traffic.sweep(2)
            traffic.fixture("stale")
            traffic.snapshot = 0.5
            traffic.fixture("backtest", traffic.placement_at, "0")
            traffic.breaches = 0
            until(
                lambda: client.scalar("cmapi_placement_backtest_breaches"),
                lambda n: n == 0,
                120,
                "backtest recovery",
            )
            traffic.baseline_kind["unmanaged"] += coverage_edge(traffic, "return")
            snapshot(client, traffic, report, "P3 return", jitter)
            if args.profile == "kpi":
                burst(client, traffic, report, directory, pool, False, jitter)
        if args.profile == "full":
            with phase(report, "P4 overload"):
                burst(client, traffic, report, directory, pool, True, jitter)
            with phase(report, "P5 sync and memory"):
                clear_sync()
                # The recurring worker refreshes snapshots during the long overload.
                for cluster in ("KIND", "SEED"):
                    client.api(f"/clusters/{cluster}/capacity/snapshots:run", {})
                traffic.snapshot = 1.0
                time.sleep(20)
                snapshot(client, traffic, report, "P5 retried", jitter)
                memory(client, report)
            with phase(report, "P6 outages"):
                standin_logs(report)
                outages(client, report, traffic)
            ramp(client, directory, report)
    standin_logs(report)
    if "unexpected issuer request" in cm("logs", "issuer"):
        raise ValueError("Unexpected request to the local issuer")
    check_run(report)


def admission_open():
    import subprocess

    try:
        k("create", "ns", "lt-fail-probe-dev", "--dry-run=server")
    except subprocess.CalledProcessError:
        return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("kpi", "budget", "full"), default="full")
    parser.add_argument("--mutant", choices=MUTANTS, help="mount a mutant for a fresh kpi run (expected exit 1)")
    parser.add_argument(
        "--output", type=Path, help="new evidence directory (defaults to a timestamped sibling of the state)"
    )
    args = parser.parse_args()
    if args.mutant and args.profile != "kpi":
        parser.error("--mutant requires --profile kpi")
    state = Path(
        os.getenv("LOADTEST_STATE")
        or Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state") / "cmapi/loadtest"
    ).resolve()
    directory = args.output or state.parent / ("run-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    os.umask(0o077)
    directory.mkdir(parents=True)
    report = new_report(args.profile, args.mutant)
    # A hard interruption can bypass finally. Publish a valid abort record first.
    write_report(directory, {**report, "verdict": "aborted", "error": "Interrupted before final report"})
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("SIGTERM"))
    try:
        with ExitStack() as stack:
            lock = Path(str(state) + ".lock")
            lock.mkdir()
            stack.callback(lock.rmdir)
            execute(args, directory, state, report, stack)
        statuses = set(report["criteria"].values())
        report["verdict"] = (
            "fail"
            if "fail" in statuses or args.mutant
            else "inconclusive"
            if "inconclusive" in statuses
            else "pass"
        )
    except ClockPrecisionError as exc:
        report.update(verdict="inconclusive", error=str(exc))
    except CatalogError as exc:
        report.update(verdict="fail", error=str(exc))
    except (Exception, KeyboardInterrupt, SystemExit) as exc:
        report.update(verdict="aborted", error=f"{type(exc).__name__}: {exc}")
    finally:
        with phase(report, "P7 report"):
            report["ended"] = utc()
        write_report(directory, report)
        print(TITLE, report["verdict"], directory / "report.md")
    return {"pass": 0, "fail": 1, "inconclusive": 2, "aborted": 3}[report["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
