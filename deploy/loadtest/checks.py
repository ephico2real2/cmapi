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
RAMP_SHARES = (0.25, 0.5, 1, 2, 4)  # the steps of reads.js's ramp, in shares of one API pod
# What a raw k6 file holds once for each measured request: k6's count of the iteration it finished, the request's time, and
# the body check and the overload check that reads.js adds.
EVIDENCE = ("iterations", "http_req_duration", "invalid_body", "overloaded")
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
    stats_by_pod = {pod: {p: dict(samples=0, p95Seconds=None, maxSeconds=None, atOrOver=0, timeouts=0, non200=0, errors=0)
                          for p in PROBES} for pod in pods}
    latencies = defaultdict(list)
    livez_times = defaultdict(list)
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
            if route == "/livez":
                livez_times[row["pod"]].append(datetime.fromisoformat(row["time"]).timestamp())
            if "error" in row:
                stats["errors"] += 1
                if route == "/livez":
                    failures.append(row)
                continue
            late = seconds >= PROBES[route][1]
            latencies[row["pod"], route].append(seconds)
            stats["atOrOver"] += late
            stats["timeouts"] += row["curl_rc"] == 28
            stats["non200"] += row["http_code"] != 200
            if route == "/livez" and (late or row["curl_rc"] or row["http_code"] != 200 or row["size_download"] != 0):
                failures.append(row)
    for (pod, route), seconds in latencies.items():
        stats_by_pod[pod][route].update(p95Seconds=p95(seconds), maxSeconds=max(seconds))
    probes = report.setdefault("probes", {})
    probes.update(pods=stats_by_pod, livezFailures=failures)
    probes.pop("reason", None)
    missing = [pod for pod, paths in stats_by_pod.items() if not paths["/livez"]["samples"]]
    # probe.sh starts a sample a second: the largest gap was 1.05 s in the counting run of 2026-12-20 (budget.1OFIvg). A
    # gap of 5 s, the /livez timeout, is long enough to hold a whole probe that timed out, unseen. So every pod needs a
    # sample started in every 5 s of the window, counted from its edges; a count of samples alone allows a long gap.
    limit = PROBES["/livez"][1]
    gaps = probes["livezLargestGapSeconds"] = {pod: largest_gap(livez_times[pod], first, last) for pod in stats_by_pod}
    sparse = [pod for pod in stats_by_pod if pod not in missing and gaps[pod] >= limit]
    report["criteria"]["/livez"] = "pass" if stats_by_pod and not missing and not sparse and not failures else "fail"
    if failures and all(
        r["http_code"] == 404 or r["curl_rc"] == 7 or (r["http_code"] == 200 and r["size_download"] > 0)
        for r in failures
    ):
        probes["reason"] = "the image has no /livez; #1125 not deployed"
    elif missing or not stats_by_pod:
        absent = ", ".join(missing) or "no running API pods"
        probes["reason"] = f"No /livez samples in the measured k6 window: {absent}"
    elif sparse:
        probes["reason"] = (f"A gap of {limit} s or more with no /livez sample in the measured k6 window: "
                            + ", ".join(sparse))


def largest_gap(times, first, last):
    """The longest stretch of the window [first, last] in which no sample started, counting from the window's edges."""
    edges = [first, *sorted(times), last]
    return max(later - earlier for earlier, later in zip(edges, edges[1:]))


def budget_ms(route):
    return 150 if route == "suggest" else 300


def retry_after_share(samples, refused):
    """One 0 or 1 per HTTP 503. No refusals or incomplete evidence means no measured share."""
    return sum(samples) / refused if refused and len(samples) == refused else None


def raw_budget(lines, generator, node):
    times = defaultdict(list)
    failed = Counter()
    overloaded = Counter()
    refused = Counter()
    retry_after = defaultdict(list)
    drops = Counter()
    points = Counter()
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
        points[route, point["metric"]] += 1
        if point["metric"] == "http_req_duration":
            times[route].append(value)
            failed[route] += tags.get("status") != "200"
            refused[route] += tags.get("status") == "503"
        elif point["metric"] == "retry_after_on_503":
            retry_after[route].append(value)
        elif point["metric"] == "invalid_body":
            failed[route] += value
        elif point["metric"] == "overloaded":
            overloaded[route] += value
        elif point["metric"] == "dropped_iterations":
            drops[route] += value
    times["pages"] = [v for route in ROUTES[:-1] for v in times[route]]
    failed["pages"] = sum(failed[r] for r in ROUTES[:-1])
    overloaded["pages"] = sum(overloaded[r] for r in ROUTES[:-1])
    refused["pages"] = sum(refused[r] for r in ROUTES[:-1])
    retry_after["pages"] = [v for r in ROUTES[:-1] for v in retry_after[r]]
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
        limit = budget_ms(route)
        count = {"suggest": 4000, "pages": 2000}.get(route, 500)
        # k6 sends a scenario's first arrival at second 0 and can send one more at the moment the window ends: at 1500
        # expected, the raw files of kpi4 and of #1146's run hold 1501 for a route. Accept that one arrival a scenario.
        extra = len(values) - count
        if route == "pages":
            complete = all(rows[r]["complete"] for r in ROUTES[:-1])
            evidence = None
        else:
            # A request with no body check, no overload check or no finished iteration was not judged, so the four counts
            # must be equal. k6 writes "iterations" only for an iteration that ran to its end (k6 internal/js/runner.go,
            # runFn: "if isFullIteration && isDefault", read 2026-12-19).
            evidence = {metric: points[route, metric] for metric in EVIDENCE}
            complete = 0 <= extra <= 1 and len(set(evidence.values())) == 1
        latency = p95(values)
        ok = (complete and not drops[route] and not failed[route] and not overloaded[route]
              and latency is not None and latency < limit)
        rows[route] = dict(
            samples=len(values),
            expected=count,
            complete=complete,
            evidence=evidence,
            errors=failed[route],
            overloaded=overloaded[route],
            retryAfterOn503Share=retry_after_share(retry_after[route], refused[route]),
            dropped=drops[route],
            p95_ms=latency,
            limit_ms=limit,
            verdict="inconclusive" if reasons else "pass" if ok else "fail",
        )
    return dict(routes=rows, dropped=dropped, generatorThrottle=generator, nodeCpu=node, reasons=reasons)


def ramp_summary(lines):
    """One row per step of the ramp, and one pod's measured capacity (#1126): the first step whose p95 passes a budget,
    the first step with a 503 overloaded, and the first step where something else went wrong (a timeout or another error
    status, a dropped arrival, or a route with no response at all). Each is in shares of one pod, None when no step
    reaches it. The pod held the steps before the first of the three."""
    latencies = defaultdict(list)
    statuses = defaultdict(Counter)
    answered = Counter()
    overloaded = Counter()
    retry_after = defaultdict(list)
    dropped = Counter()
    for line in lines:
        point = json.loads(line)
        if point["type"] != "Point":
            continue
        tags = point["data"]["tags"]
        route, _, step = tags.get("scenario", "").rpartition("_step")
        if route not in ROUTES:
            continue
        value = point["data"]["value"]
        if point["metric"] == "http_req_duration":
            statuses[int(step)][tags["status"]] += 1
            answered[int(step), route] += 1
            # A 503 is refused at once. Its short time would hide how long the answered requests took.
            if tags["status"] != "503":
                latencies[int(step), route].append(value)
        elif point["metric"] == "overloaded":
            overloaded[int(step)] += value
        elif point["metric"] == "retry_after_on_503":
            retry_after[int(step)].append(value)
        elif point["metric"] == "dropped_iterations":
            dropped[int(step)] += value
    steps = []
    for number, share in enumerate(RAMP_SHARES):
        times = {route: latencies[number, route] for route in ROUTES}
        times["pages"] = [v for route in ROUTES[:-1] for v in times[route]]
        latency = {route: p95(values) for route, values in times.items()}
        steps.append(dict(
            share=share,
            statuses=dict(statuses[number]),
            # Timeouts and error statuses count in the p95 below, so a step with errors has no clean p95.
            errors=sum(n for status, n in statuses[number].items() if status not in ("200", "503")),
            noResponse=[route for route in ROUTES if not answered[number, route]],
            overloaded=overloaded[number],
            retryAfterOn503Share=retry_after_share(retry_after[number], statuses[number]["503"]),
            dropped=dropped[number],
            p95_ms=latency,
            overBudget=[route for route, ms in latency.items() if ms is not None and ms >= budget_ms(route)],
        ))
    return dict(
        steps=steps,
        firstShareOverBudget=next((s["share"] for s in steps if s["overBudget"]), None),
        firstShareOverloaded=next((s["share"] for s in steps if s["overloaded"]), None),
        firstShareWithErrors=next((s["share"] for s in steps if s["errors"] or s["dropped"] or s["noResponse"]), None),
    )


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
    if "budget" in saved:
        budget = saved["budget"]
        lines += ["", "| Budget | Samples | Expected | Errors | 503 overloaded | Dropped | p95 ms | Limit ms | Verdict |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---|"]
        for k, v in budget["routes"].items():
            lines.append(f"| {k} | {v['samples']} | {v['expected']} | {v['errors']} | {v['overloaded']} | {v['dropped']} | "
                         f"{v['p95_ms']} | {v['limit_ms']} | {v['verdict']} |")
        for k, v in budget["routes"].items():
            if v.get("evidence") and not v["complete"]:
                lines += ["", f"{k} is incomplete: {v['expected']} requests expected (one more is accepted), and the file "
                              f"holds these points, which must be equal: {v['evidence']}."]
        lines += ["", "Share of CFS periods throttled in the measured window (None: not measured): "
                      f"API {budget['apiThrottle']}, k6 {budget['generatorThrottle']}. Node CPU {budget['nodeCpu']}."]
    if "ramp" in saved:
        ramp = saved["ramp"]
        lines += ["", "| Ramp, shares of one pod | Statuses | 503 overloaded | Dropped | p95 ms | Over budget |",
                  "|---:|---|---:|---:|---|---|"]
        for s in ramp["steps"]:
            lines.append(f"| {s['share']} | {s['statuses']} | {s['overloaded']} | {s['dropped']} | {s['p95_ms']} | "
                         f"{', '.join(s['overBudget']) or '—'} |")
        lines += ["", f"p95 first passes a budget at {ramp['firstShareOverBudget']} shares; the first 503 overloaded is at "
                      f"{ramp['firstShareOverloaded']} shares (None: at no step).",
                  "", "The first step with a timeout, another error status, a dropped arrival or a route with no response is at "
                      f"{ramp['firstShareWithErrors']} shares (None: at no step). From that step on, the p95 is not of clean "
                      "answers."]
        lines += [f"At {s['share']} shares there was no response at all from: {', '.join(s['noResponse'])}."
                  for s in ramp["steps"] if s["noResponse"]]
        if ramp.get("podsChanged"):
            lines += ["", f"These pods restarted, were replaced or stopped during the ramp: {', '.join(ramp['podsChanged'])}. "
                          "If the API pod is one, the steps after it measured another process."]
        evidence = ramp.get("evidence", {})
        if "error" in evidence:
            lines += ["", f"The pods' warning events and the portal's nginx errors could not be read: {evidence['error']}"]
        elif evidence:
            nginx = evidence["portalErrors"]
            lines += ["", f"nginx in the portal logged {nginx['count']} lines at warn or above during the ramp, from "
                          f"{nginx['first']} to {nginx['last']} (None: no line): {nginx['kinds']}. Its log was read from "
                          f"{nginx.get('readFrom')}, and the ramp began at {ramp['since']}: a later time means lines were "
                          "rotated away."]
            # Event times are whole seconds in UTC, written like ramp["since"], so they compare as text.
            lines += [f"Warning event of {w['pod']}: {w['reason']}, {w['count']} times from {w['firstTimestamp']} to "
                      f"{w['lastTimestamp']}: {w['message']}"
                      for w in evidence["podWarnings"] if (w["lastTimestamp"] or "") >= ramp["since"]]
    if "probes" in saved:
        probes = saved["probes"]
        lines += ["", "| Pod | Probe | Samples | p95 seconds | Max seconds | At or over timeout | Curl timeouts | Non-200 | Errors |",
                  "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
        for pod, paths in probes.get("pods", {}).items():
            for route, r in paths.items():
                lines.append(f"| {pod} | {route} | {r['samples']} | {r['p95Seconds']} | {r['maxSeconds']} | {r['atOrOver']} | "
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
