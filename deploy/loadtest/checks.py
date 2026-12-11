"""Verdicts over captured observations. Nothing here calls kubectl or reads cmapi's database."""

import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from oracle import HOW

TITLE = "#92 asked 24 · catalog 21"
METRIC = {
    "api-availability": ("cmapi_http_requests_total", "30-day availability"),
    "system-headroom": ("cmapi_process_memory_bytes and cpu usage/limits", "7-day resource p95"),
    "placement-accuracy": ("cmapi_placement_backtest_breaches", "30-day backtest of fixture snapshots"),
}
UNAVAILABLE = {k for k, how in HOW.items() if how == "not built"} | METRIC.keys()
DATABASE = {k for k, how in HOW.items() if how == "plan"} - {"managed-coverage"}
PROBES = {"/livez": (9090, 5), "/readyz": (8080, 3)}
ROUTES = ("quotas", "requests", "expirations", "namespaces", "suggest")
MUTANTS = {"M1": "lead-time-auto-p90", "M2": "managed-coverage", "M3": "cpu-saturation"}


def utc():
    return datetime.now(timezone.utc).isoformat()


def inventory(rows):
    ids = Counter(str(r.get("id")) for r in rows)
    return {i: ids[i] for i in sorted(set(HOW) | set(ids)) if i not in HOW or ids[i] != 1}


def unmeasured(row):
    return (
        "value" in row
        and row["value"] is None
        and row.get("result") == "not-measured"
        and bool(row.get("unavailableReason"))
    )


def unavailable(rows, database_down=False):
    expected = set(UNAVAILABLE)
    if database_down:
        expected.update(DATABASE | {"cpu-saturation"})
    return {
        i: unmeasured(rows.get(i, {}))
        and (
            not database_down or i not in DATABASE or rows[i]["unavailableReason"] == "the database did not answer"
        )
        for i in expected
    }


def pair(name, observed, low, high=None):
    high = low if high is None else high

    def finite(x):
        return isinstance(x, (float, int)) and math.isfinite(x)

    ok = all(finite(x) for x in (observed, low, high)) and low <= observed <= high
    return dict(
        name=name,
        observed=observed if finite(observed) else None,
        low=low if finite(low) else None,
        high=high if finite(high) else None,
        ok=ok,
    )


def outage_ok(samples):
    phases = {s["phase"] for s in samples}
    return phases == {"DB off", "DB restored", "SEED off", "SEED restored"} and all(
        s["checks"] and all(s["checks"].values()) for s in samples
    )


def movement(samples):
    return len(samples) >= 2 and all(s["ok"] for s in samples) and len({s["observed"] for s in samples}) > 1


def killed(mutant, failures):
    return set(failures) == {MUTANTS[mutant]}


def p95(values):
    if not values:
        return None
    if any(not math.isfinite(v) or v < 0 for v in values):
        raise ValueError("Invalid latency")
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


def measured_route(tags):
    # Executor counters can carry only the scenario's system tag.
    if tags.get("phase") == "measure" and tags.get("route") in ROUTES:
        return tags["route"]
    route, _, phase = tags.get("scenario", "").rpartition("_")
    return route if phase == "measure" and route in ROUTES else None


def check_probes(report, path, first, last, pods):
    stats_by_pod = {pod: {p: dict(samples=0, maxSeconds=None, atOrOver=0, timeouts=0, non200=0, errors=0) for p in PROBES}
                    for pod in pods}
    failures = []
    with path.open() as source:
        for line in source:
            row = json.loads(line)
            if not first <= datetime.fromisoformat(row["time"]).timestamp() <= last:
                continue
            route = row["path"]
            seconds = row["time_total"]
            stats = stats_by_pod[row["pod"]][route]
            stats["samples"] += 1
            if "error" in row:
                stats["errors"] += 1
                if route == "/livez":
                    failures.append(row)
                continue
            late = seconds >= PROBES[route][1]
            stats["maxSeconds"] = max(stats["maxSeconds"] or 0, seconds)
            stats["atOrOver"] += late
            stats["timeouts"] += row["curl_rc"] == 28
            stats["non200"] += row["http_code"] != 200
            if route == "/livez" and (late or row["curl_rc"] or row["http_code"] != 200 or row["size_download"] != 0):
                failures.append(row)
    probes = report.setdefault("probes", {})
    probes.update(pods=stats_by_pod, livezFailures=failures)
    probes.pop("reason", None)
    missing = [pod for pod, paths in stats_by_pod.items() if not paths["/livez"]["samples"]]
    report["criteria"]["/livez"] = "pass" if stats_by_pod and not missing and not failures else "fail"
    if failures and all(
        r["http_code"] == 404 or r["curl_rc"] == 7 or (r["http_code"] == 200 and r["size_download"] > 0)
        for r in failures
    ):
        probes["reason"] = "the image has no /livez; #1125 not deployed"
    elif missing or not stats_by_pod:
        absent = ", ".join(missing) or "no running API pods"
        probes["reason"] = f"No /livez samples in the measured k6 window: {absent}"


def raw_budget(lines, generator, node):
    times = defaultdict(list)
    failed = Counter()
    drops = Counter()
    for line in lines:
        point = json.loads(line)
        if point["type"] != "Point":
            continue
        data = point["data"]
        tags = data["tags"]
        route = measured_route(tags)
        if route is None:
            continue
        value = data["value"]
        if point["metric"] == "http_req_duration":
            times[route].append(value)
            failed[route] += tags.get("status") != "200"
        elif point["metric"] == "invalid_body":
            failed[route] += value
        elif point["metric"] == "dropped_iterations":
            drops[route] += value
    times["pages"] = [v for route in ROUTES[:-1] for v in times[route]]
    failed["pages"] = sum(failed[r] for r in ROUTES[:-1])
    reasons = []
    dropped = sum(drops.values())
    drops["pages"] = sum(drops[r] for r in ROUTES[:-1])
    if generator is None:
        reasons.append("Missing generator CPU observation")
    if generator is not None and generator > 0.01:
        reasons.append("Generator throttled in over 1% of periods")
    rows = {}
    for route in (*ROUTES, "pages"):
        values = times[route]
        limit = 150 if route == "suggest" else 300
        count = {"suggest": 12000, "pages": 6000}.get(route, 1500)
        latency = p95(values)
        ok = len(values) == count and not drops[route] and not failed[route] and latency is not None and latency < limit
        rows[route] = dict(
            samples=len(values),
            expected=count,
            errors=failed[route],
            dropped=drops[route],
            p95_ms=latency,
            limit_ms=limit,
            verdict="inconclusive" if reasons else "pass" if ok else "fail",
        )
    return dict(routes=rows, dropped=dropped, generatorThrottle=generator, nodeCpu=node, reasons=reasons)


def timeline_ok(states, paused=False):
    from itertools import groupby

    changes = [state for state, _ in groupby(states)]
    wanted = ["inactive", "pending"] + ([] if paused else ["firing"]) + ["inactive"]
    return any(changes[i : i + len(wanted)] == wanted for i in range(len(changes)))


def new_report(profile, mutant):
    rows = {}
    for k, how in HOW.items():
        status = "designed" if how == "not built" else "metric-backed" if k in METRIC else "live"
        row = dict(source=how, status=status, observations=[], verdict="unverified")
        if k in METRIC:
            row.update(liveSource=METRIC[k][0], syntheticWindow=METRIC[k][1], windowEvidence="unverified")
        rows[k] = row
    return dict(
        title=TITLE,
        profile=profile,
        mutant=mutant,
        started=utc(),
        phases=[],
        kpis=rows,
        criteria={f"C{n}": "not run" for n in range(1, 8)},
        pairs=[],
        alerts={},
        outages=[],
    )


def write_report(directory, report):
    path = Path(directory)
    tmp = path / "report.json.tmp"
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    tmp.replace(path / "report.json")
    saved = json.loads((path / "report.json").read_text())
    lines = [
        saved["title"],
        "",
        f"Profile {saved['profile']} · {saved.get('verdict', 'running')}",
        "",
        "| Criterion | Verdict |",
        "|---|---|",
    ]
    lines += [f"| {k} | {v} |" for k, v in saved["criteria"].items()]
    lines += ["", "| KPI | Verdict | Latest evidence |", "|---|---|---|"]
    for k, row in saved["kpis"].items():
        evidence = row.get("reason", "")
        if row["observations"]:
            last = row["observations"][-1]
            evidence = f"{last['name']} · {last['observed']} (expected {last['low']} … {last['high']})"
        if "windowEvidence" in row:
            evidence += " · " + row["windowEvidence"]
        lines.append(f"| {k} | {row['verdict']} | {evidence} |")
    lines += ["", "| Comparison | Observed | Expected range | Pass |", "|---|---:|---|---|"]
    for p in saved["pairs"]:
        lines.append(f"| {p['name']} | {p['observed']} | {p['low']} … {p['high']} | {p['ok']} |")
    for name, reason in saved.get("unpaired", {}).items():
        lines.append(f"| {name} | — | {reason} | — |")
    for phase, bounds in saved.get("clockOffsets", {}).items():
        width = f"maximum width {bounds['maxWidthSeconds']} s for " if "maxWidthSeconds" in bounds else ""
        lines.append(
            f"\n{phase} · {bounds['source']} · [{bounds['lowerSeconds']}, {bounds['upperSeconds']}] s"
            f" · {width}{bounds['checks']}"
        )
    for alert, events in saved["alerts"].items():
        lines.append("\n" + alert + " · " + " → ".join(e["state"] + " " + e["at"] for e in events))
    for k, v in saved.get("budget", {}).get("routes", {}).items():
        lines.append(f"\n{k} · {v['samples']} samples · p95 {v['p95_ms']} ms · {v['verdict']}")
    if "probes" in saved:
        probes = saved["probes"]
        lines += ["", "| Pod | Probe | Samples | Max seconds | At or over timeout | Curl timeouts | Non-200 | Errors |",
                  "|---|---|---:|---:|---:|---:|---:|---:|"]
        for pod, paths in probes.get("pods", {}).items():
            for route, r in paths.items():
                lines.append(f"| {pod} | {route} | {r['samples']} | {r['maxSeconds']} | {r['atOrOver']} | "
                             f"{r['timeouts']} | {r['non200']} | {r.get('errors', 0)} |")
        if "reason" in probes:
            lines += ["", probes["reason"]]
        lines += [""] + [f"- Failed /livez: `{json.dumps(r)}`" for r in probes.get("livezFailures", [])]
        if "samplerError" in probes:
            lines += ["", f"Probe sampler error: {probes['samplerError']}"]
    if "apiPodsAfter" in saved:
        after = saved["apiPodsAfter"]
        lines += ["", "| API pod after P2 | Restarts | Last termination | Current state | Events |",
                  "|---|---:|---|---|---|"]
        for pod in after["pods"]:
            reason = pod["lastState"].get("terminated", {}).get("reason", "—")
            events = ", ".join(e["reason"] or "unknown" for e in pod["events"])
            lines.append(f"| {pod['name']} | {pod['restartCount']} | {reason} | "
                         f"{', '.join(pod['state']) or '—'} | {events or '—'} |")
        if "error" in after:
            lines += ["", f"API pod diagnostics: {after['error']}"]
    if "error" in saved:
        lines += ["", saved["error"]]
    (path / "report.md").write_text("\n".join(lines) + "\n")
