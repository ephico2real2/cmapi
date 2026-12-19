"""Read independent scrapes at the timestamps of the component samples."""

import math
import time

from cluster import cm
from checks import METRIC, UNAVAILABLE, inventory, pair, unavailable
from oracle import percentile
from traffic import ClockPrecisionError, instant

FIELDS = {
    "cpuUsageSeconds": "cpu_usage_seconds_total",
    "cpuPeriods": "cpu_periods_total",
    "cpuThrottledPeriods": "cpu_throttled_periods_total",
    "cpuThrottledSeconds": "cpu_throttled_seconds_total",
    "memoryLimitBytes": "memory_limit_bytes",
    "cpuLimitCores": "cpu_limit_cores",
    "memoryBytes": "memory_bytes",
}


def clock_offset(read, report, label, source, resolution=0):
    start = time.time()
    stamp = read()
    end = time.time()
    if stamp is None:
        raise ClockPrecisionError(f"{label}: {source} returned no time")
    low, high = stamp - end, stamp + resolution - start
    report.setdefault("clockOffsets", {})[f"{label} {source}"] = dict(
        source=f"{source} minus runner UTC", lowerSeconds=low, upperSeconds=high,
        checks="component scrape brackets",
    )
    if high < low:
        raise ClockPrecisionError(f"{label}: {source} clock bracket is inverted [{low}, {high}]")
    return low, high


def sample_range(client, selector, start, before, after):
    # Poll the matrix itself. An instant vector can carry a new evaluation
    # timestamp even when the underlying scrape is stale.
    deadline = time.monotonic() + 45
    while True:
        # Anchor each range on the current Prometheus evaluation time.
        end = client.scalar("vector(time())")
        if end is None:
            raise ClockPrecisionError(f"No Prometheus evaluation time for {selector}")
        found = client.query(f"{selector}[{max(1, math.ceil(end - start) + 1)}s]", end)
        if len(found) > 1:
            raise ValueError(f"Expected one series for {selector}, got {len(found)}")
        samples = [(float(t), float(v)) for t, v in found[0]["values"]] if found else []
        if samples and samples[0][0] <= before and samples[-1][0] >= after:
            return samples
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            seen = (samples[0][0], samples[-1][0]) if samples else "no samples"
            raise ClockPrecisionError(
                f"Timed out waiting for {selector}: need samples <= {before} and >= {after}, saw {seen}"
            )
        time.sleep(min(5, remaining))


def bounds(samples, low, high):
    before = next(v for t, v in reversed(samples) if t <= low)
    after = next(v for t, v in samples if t >= high)
    return before, after


def components(client, report, api, label, jitter):
    limits = []
    cpu = []
    headroom = []
    kernel_checks = []
    limit_checks = []
    if sorted(c["component"] for c in api["components"]) != ["api", "worker"]:
        raise ValueError("Need one sampled API and worker")
    # PromQL evaluation timestamps are truncated to milliseconds.
    prom_low, prom_high = clock_offset(lambda: client.scalar("vector(time())"), report, label, "Prometheus", 0.001)
    for c in api["components"]:
        role, pod, at, interval = c["component"], c["pod"], c["measuredAt"], c["intervalSeconds"]
        if not interval or interval <= 0:
            raise ValueError(f"Need two component samples for {pod}")
        # measuredAt is stamped by the sampler inside this pod.
        pod_low, pod_high = clock_offset(
            lambda: float(cm("exec", pod, "-c", role, "--", "python3", "-c", "import time; print(time.time())")),
            report, label, pod,
        )
        low, high = at - pod_high + prom_low, at - pod_low + prom_high
        start = low - interval - 35
        for field, metric in FIELDS.items():
            expr = f'cmapi_process_{metric}{{job="cmapi-{role}",component="{role}"}}'
            measure_jitter = field == "memoryBytes" and role not in jitter
            series = sample_range(client, expr, start, low, high + 30 if measure_jitter else high)
            lo, hi = bounds(series, low, high)
            if field == "memoryBytes":
                if measure_jitter:
                    values = [v for t, v in series if start <= t <= high + 30]
                    if not values:
                        raise ClockPrecisionError(f"{label}: no memory jitter samples for {pod}")
                    jitter[role] = max(values) - min(values)
                lo, hi = min(lo, hi) - jitter[role], max(lo, hi) + jitter[role]
            limits.append(pair(f"{label} {role} {field}", c[field], lo, hi))
        sel = f'{{namespace="cmapi",pod="{pod}",container="{role}"}}'
        deltas = []
        for metric in ["periods", "throttled_periods"]:
            series = sample_range(client, "container_cpu_cfs_" + metric + "_total" + sel, start, low - interval, high + 15)
            a, b = bounds(series, low - interval, high - interval + 15)
            x, y = bounds(series, low, high + 15)
            deltas.append((max(0, x - b), y - a))
            field = "cpuPeriods" if metric == "periods" else "cpuThrottledPeriods"
            kernel_checks.append(pair(pod + " " + field, c[field], x, y))
        periods, throttles = deltas
        if periods[1] <= 0:
            raise ValueError(f"cAdvisor saw no periods on {pod}")
        cpu.append((throttles[0] / periods[1], min(1, throttles[1] / periods[0]) if periods[0] else 1))
        series = sample_range(client, "container_memory_usage_bytes" + sel, start, low - 15, high + 25)
        mem = [v for t, v in series if low - 15 <= t <= high + 25]
        if not mem:
            raise ClockPrecisionError(f"{label}: no memory samples for {pod} in [{low - 15}, {high + 25}]")
        # PR 2 established both of these bounded cgroup v2 files on kind.
        memory_max, cpu_max = cm(
            "exec", pod, "-c", role, "--", "cat", "/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/cpu.max"
        ).splitlines()
        limit = int(memory_max)
        quota, period = map(int, cpu_max.split())
        cpu_limit = quota / period
        limit_checks.extend(
            [
                pair(pod + " memory limit", c["memoryLimitBytes"], limit),
                pair(pod + " CPU limit", c["cpuLimitCores"], cpu_limit),
            ]
        )
        usage = sample_range(client, "container_cpu_usage_seconds_total" + sel, start, low - interval, high + 15)
        a, b = bounds(usage, low - interval, high - interval + 15)
        x, y = bounds(usage, low, high + 15)
        cpu_bounds = (max(0, x - b) / (interval * cpu_limit), (y - a) / (interval * cpu_limit))
        headroom.append((c["memoryRatio"], (min(mem) - jitter[role]) / limit, (max(mem) + jitter[role]) / limit))
        headroom.append((c["cpuRatio"], *cpu_bounds))
    if label.startswith(("P1", "P3 loaded", "P3 return")):
        report["pairs"].extend(limits)
    row = next(r for r in api["kpis"] if r["id"] == "cpu-saturation")
    item = observe(
        report, "cpu-saturation", label, row["value"], max(lo for lo, _ in cpu), max(hi for _, hi in cpu)
    )
    item["result"] = row["result"]
    item["cAdvisor"] = kernel_checks
    item["ok"] &= all(p["ok"] for p in kernel_checks) and row["samples"] == len(cpu)
    observed, lo, hi = map(max, zip(*headroom))
    item = observe(report, "system-headroom", label, observed, lo, hi)
    item["resources"] = [
        pair(f"{role} {resource}", *values)
        for (role, resource), values in zip(
            [(c["component"], resource) for c in api["components"] for resource in ("memory", "cpu")], headroom
        )
    ]
    item["limits"] = limit_checks
    item["ok"] &= all(p["ok"] for p in item["resources"] + limit_checks)


def observe(report, key, label, observed, low, high=None, samples=None):
    item = pair(label, observed, low, high)
    if samples is not None:
        item.update(samples=samples[0], expectedSamples=samples[1])
        item["ok"] &= samples[0] == samples[1]
    report["kpis"][key]["observations"].append(item)
    return item


class CatalogError(ValueError):
    """The API response failed the 21-ID inventory."""


def inspect_api(client, report, api, label):
    report.setdefault("apiSamples", []).append(dict(phase=label, response=api))
    errors = inventory(api["kpis"])
    if errors:
        report["criteria"]["C6"] = "fail"
        raise CatalogError(f"{label}: catalog multiplicities {errors}")
    report["criteria"]["C6"] = "pass"
    rows = {r["id"]: r for r in api["kpis"]}
    missing = unavailable(rows)
    missing["unbuilt metrics absent"] = not client.query(
        '{namespace="cmapi",__name__=~"cmapi_db_.*|cmapi_cluster_quota_headroom|cmapi_sync_drift_total|cmapi_recommendations|cmapi_capacity_snapshot_age_seconds"}'
    )
    report.setdefault("unavailable", []).append(dict(phase=label, checks=missing))
    for i, r in rows.items():
        report["kpis"][i].update(window=r["window"], unit=r["unit"], target=r["target"], apiSource=r["source"])
    for i in UNAVAILABLE:
        report["kpis"][i]["reason"] = rows[i].get("unavailableReason")
        if i not in METRIC and missing[i]:
            report["kpis"][i]["verdict"] = "not built"
    return rows


def snapshot(client, traffic, report, label, jitter, *, quiet=True):
    api = client.api("/admin/kpi")
    expected = traffic.expected(instant(api["window"]["until"]))
    rows = inspect_api(client, report, api, label)
    for i, e in expected.items():
        tolerance = 0.001 if rows[i]["unit"] == "seconds" else 1e-12
        item = observe(
            report,
            i,
            label,
            rows[i]["value"],
            e.value - tolerance,
            e.value + tolerance,
            (rows[i]["samples"], e.samples),
        )
        item.update(expected=e.value, result=rows[i]["result"])
        if i == "auto-approval-rate":
            item["ok"] &= rows[i]["result"] == "tracked"
    if quiet:
        components(client, report, api, label, jitter)
        coverage = rows["managed-coverage"]
        counts = {
            s: client.scalar(f'sum(cmapi_namespaces{{job="cmapi-api",state="{s}"}})')
            for s in ("managed", "unmanaged")
        }
        total = sum(counts.values())
        report["pairs"].extend(
            [
                pair(label + " managed coverage", coverage["value"], counts["managed"] / total),
                pair(label + " counted namespaces", coverage["samples"], total),
            ]
        )
        states = client.query('cmapi_requests_in_state{job="cmapi-worker"}')
        if not states:
            raise ValueError("worker exported no state counts")
        for r in states:
            state = r["metric"]["state"]
            count = client.api("/requests?limit=25&status=" + state)["page"]["total"]
            report["pairs"].append(pair(label + " " + state, count, float(r["value"][1])))
    observe(
        report, "placement-accuracy", label, client.scalar("cmapi_placement_backtest_breaches"), traffic.breaches
    )
    return rows


def histograms(client):
    counts = {}
    for metric in (
        "cmapi_change_lead_time_seconds_count",
        "cmapi_change_lead_time_seconds_bucket",
        "cmapi_approval_wait_seconds_count",
        "cmapi_auto_approvals_total",
        "cmapi_auto_approval_fallbacks_total",
    ):
        for r in client.query(metric):
            labels = r["metric"]
            if labels["job"] != ("cmapi-worker" if metric.startswith("cmapi_change_lead") else "cmapi-api"):
                continue
            key = (metric, labels.get("approval", ""), labels.get("le", ""))
            counts[key] = counts.get(key, 0) + int(float(r["value"][1]))
    return counts


def compare_deltas(report, before, after, rows_a, rows_b, generated):
    delta = {key: after.get(key, 0) - before.get(key, 0) for key in before.keys() | after.keys()}
    pairs = report["pairs"]
    for metric, kpi, approval in [
        ("cmapi_change_lead_time_seconds_count", "lead-time-auto-p90", "auto"),
        ("cmapi_change_lead_time_seconds_count", "lead-time-approved-p90", "human"),
        ("cmapi_approval_wait_seconds_count", "approval-turnaround-p50", ""),
    ]:
        count = rows_b[kpi]["samples"] - rows_a[kpi]["samples"]
        pairs.append(pair(metric + " " + approval, delta.get((metric, approval, "")), count))
        if approval:
            values = [
                (r.finished - r.created).total_seconds()
                for r in generated
                if r.status == "synced" and (r.approval == "auto") == (approval == "auto")
            ]
            buckets = sorted(
                (float(le), n)
                for (m, a, le), n in delta.items()
                if a == approval and m == "cmapi_change_lead_time_seconds_bucket"
            )
            # percentile_cont interpolates between two ranks; bracket both ranks' buckets.
            rank = 0.9 * (len(values) - 1)
            low = max([0] + [le for le, n in buckets if n <= math.floor(rank)])
            high = next((le for le, n in buckets if n > math.ceil(rank)), None)
            if high == math.inf:
                high = 1e308
            pairs.append(pair("generated p90 / " + approval + " buckets", percentile(values, 0.9), low, high))
    auto = sum(
        n
        for (m, a, le), n in delta.items()
        if m in ("cmapi_auto_approvals_total", "cmapi_auto_approval_fallbacks_total")
    )
    pairs.append(
        pair(
            "matched policy submissions",
            auto,
            rows_b["auto-approval-rate"]["samples"] - rows_a["auto-approval-rate"]["samples"],
        )
    )
    report["unpaired"] = {
        "self-service-rate": "No metric counts the credited platform approvals",
        "change-failure-rate": "Worker state gauges have no 30-day merge denominator",
        "quota-efficiency": "No sweep-median metric",
        "capacity-freshness": "No matching freshness ratio",
        **{i: "The API gives a reason and no numeric KPI value" for i in sorted(UNAVAILABLE)},
    }
