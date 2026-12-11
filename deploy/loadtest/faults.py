"""Full-profile interventions on the private stack. Restore dependencies before evaluating recovery."""

import json
import math
import time
from datetime import datetime, timezone

from checks import DATABASE, unavailable, utc
from cluster import HERE, cm, forward, patch_template, until
from observe import components, inspect_api
from oracle import managed_coverage
from traffic import kind_counts


def rules(client):
    with client.http.open(client.prom + "/api/v1/rules?type=alert", timeout=15) as response:
        groups = json.load(response)["data"]["groups"]
    return {r["name"]: r for g in groups for r in g["rules"]}


def alert(client, report, name, expected, seconds, component=None):
    name = "Cmapi" + name

    def read():
        rule = rules(client)[name]
        if rule["health"] != "ok":
            raise RuntimeError(name + " rule unhealthy")
        for job in ("cmapi-api", "cmapi-worker"):
            if client.scalar(f'up{{namespace="cmapi",job="{job}"}}') != 1:
                raise RuntimeError(job + " scrape unavailable")
        states = [
            a["state"]
            for a in rule.get("alerts", [])
            if component is None or a["labels"].get("component") == component
        ]
        state = "firing" if "firing" in states else "pending" if "pending" in states else "inactive"
        entries = report["alerts"].setdefault(name, [])
        # A writer can be busy for the whole five-minute SyncStuck hold.
        # Recover the evaluator's pending samples from that interval.
        if state == "firing" and entries and entries[-1]["state"] == "inactive":
            since = datetime.fromisoformat(entries[-1]["at"].replace("Z", "+00:00")).timestamp()
            evaluated = datetime.fromisoformat(rule["lastEvaluation"].replace("Z", "+00:00")).timestamp()
            span = max(1, math.ceil(evaluated - since) + 1)
            selector = f'alertname="{name}",alertstate="pending"'
            if component:
                selector += f',component="{component}"'
            samples = client.query("ALERTS{" + selector + "}[" + str(span) + "s]", evaluated)
            times = [t for series in samples for t, v in series["values"] if float(v) == 1 and t >= since]
            if times:
                entries.append(
                    dict(
                        at=datetime.fromtimestamp(min(times), timezone.utc).isoformat(),
                        state="pending",
                        component=component,
                    )
                )
        if not entries or entries[-1]["state"] != state:
            entries.append(dict(at=rule["lastEvaluation"], state=state, component=component))
        return state

    try:
        until(read, lambda state: state == expected, seconds, f"{name} {expected}")
    except RuntimeError:
        report["criteria"]["C5"] = "fail"
        raise


def memory(client, report):
    # Use the cache's resident peak at the same quiet load on both sides of
    # the rollout. A validator process from P4 would inflate the limit.
    time.sleep(65)
    peak = client.scalar('max_over_time(cmapi_process_memory_bytes{component="api"}[1m])')
    deployment = json.loads(cm("get", "deploy/cmapi-api", "-o", "json"))
    (container,) = [c for c in deployment["spec"]["template"]["spec"]["containers"] if c["name"] == "api"]
    original = container["resources"]["limits"]["memory"]
    old_bytes = client.scalar('cmapi_process_memory_limit_bytes{component="api"}')
    mib = math.ceil(peak / 0.85 / 2**20)
    if not 0 < mib * 2**20 < old_bytes:
        raise ValueError(f"Measured peak {peak} does not permit a lower memory limit")
    report["memory"] = dict(peak=peak, original=original, phaseLimit=f"{mib}Mi")

    def set_limit(value):
        patch_template("api", {"containers": [{"name": "api", "resources": {"limits": {"memory": value}}}]})

    alert(client, report, "MemoryNearLimit", "inactive", 120, "api")
    try:
        set_limit(f"{mib}Mi")
        alert(client, report, "MemoryNearLimit", "pending", 240, "api")
        alert(client, report, "MemoryNearLimit", "firing", 1040, "api")
        memory_sample(client, report, "P5 low limit")
    finally:
        set_limit(original)
    alert(client, report, "MemoryNearLimit", "inactive", 180, "api")
    memory_sample(client, report, "P5 restored")


def memory_sample(client, report, label):
    # Component rows outlive their pods by 90 seconds. Match the current
    # container identity after the rollout before comparing its counters.
    pod = cm(
        "get",
        "pod",
        "-l",
        "app.kubernetes.io/component=api",
        "-o",
        'jsonpath={.items[?(@.status.phase=="Running")].metadata.name}',
    ).split()[-1]

    def ready(api):
        apis = [c for c in api["components"] if c["component"] == "api"]
        return len(apis) == 1 and apis[0]["pod"] == pod and apis[0]["intervalSeconds"]

    api = until(lambda: client.api("/admin/kpi"), ready, 180, "two samples on the replacement API")
    inspect_api(client, report, api, label)
    components(client, report, api, label, report["memoryJitter"])


GAUGES = (
    "cmapi_jobs_pending",
    "cmapi_requests_in_state",
    "cmapi_open_change_requests_oldest_age_seconds",
    "cmapi_auto_approval_paused",
    "cmapi_placement_backtest_breaches",
    "cmapi_requests_stalled",
)


def outages(client, report, traffic):
    def gauges():
        return {g: client.query(g + '{job="cmapi-worker"}') for g in GAUGES}

    prior = gauges()
    baseline = client.api("/admin/kpi")
    before = inspect_api(client, report, baseline, "P6 before")
    # readyz deliberately removes the API from Service endpoints when Postgres stops.
    # Forward to the same API pod, with the same authenticated request.
    with forward("cmapi", "deploy/cmapi-api", 8080) as direct:
        try:
            cm("annotate", "cluster.postgresql.cnpg.io/cmapi-db", "cnpg.io/hibernation=on", "--overwrite")
            until(
                lambda: cm("get", "pod", "-l", "cnpg.io/cluster=cmapi-db", "-o", "name"),
                lambda pods: not pods,
                240,
                "CNPG hibernation",
            )
            time.sleep(20)  # worker gauge refresh and one scrape
            end = time.monotonic() + 180
            while True:
                api = client.api("/admin/kpi", base=direct)
                rows = inspect_api(client, report, api, "P6 database")
                tests = unavailable(rows, database_down=True)
                tests["database"] = all(
                    api["database"][k] is None
                    for k in ("connections", "connectionsMax", "sizeBytes", "walBytes", "oldestTransactionSeconds")
                )
                tests["worker absent"] = any(
                    a["component"] == "worker" and a["reason"] == "the database did not answer"
                    for a in api["absentComponents"]
                )
                tests["coverage"] = rows["managed-coverage"]["value"] == before["managed-coverage"]["value"]
                tests["worker scraped"] = client.scalar('up{job="cmapi-worker",namespace="cmapi"}') == 1
                current = gauges()
                for name, samples in current.items():
                    tests[name] = all(math.isnan(float(r["value"][1])) for r in samples)
                report["outages"].append(dict(phase="DB off", at=utc(), checks=tests, gauges=current))
                if time.monotonic() >= end:
                    break
                time.sleep(15)
        finally:
            cm("annotate", "cluster.postgresql.cnpg.io/cmapi-db", "cnpg.io/hibernation=off", "--overwrite")
            cm("wait", "--for=condition=Ready", "cluster.postgresql.cnpg.io/cmapi-db", "--timeout=5m", timeout=310)
        api = until(
            lambda: client.api("/admin/kpi", base=direct),
            lambda a: any(c["component"] == "worker" and c["intervalSeconds"] for c in a["components"]),
            180,
            "worker recovered",
        )
    rows = inspect_api(client, report, api, "P6 database restored")
    checks = {i: rows[i]["value"] == before[i]["value"] for i in DATABASE | {"managed-coverage"}}
    checks["cpu measured"] = rows["cpu-saturation"]["value"] is not None
    recovered = gauges()
    for name, samples in prior.items():
        if any(math.isfinite(float(r["value"][1])) for r in samples):
            checks[name] = bool(recovered[name]) and all(
                math.isfinite(float(r["value"][1])) for r in recovered[name]
            )
    for name, value in baseline["database"].items():
        if value is not None:
            checks[name] = api["database"][name] is not None
    report["outages"].append(dict(phase="DB restored", at=utc(), checks=checks, gauges=recovered))

    # PR 2 deploys a bare Pod. Recreate its original desired manifest after stopping it.
    import yaml

    (manifest,) = [
        d
        for d in yaml.safe_load_all((HERE / "services.yaml").read_text())
        if d["kind"] == "Pod" and d["metadata"]["name"] == "standin"
    ]
    manifest["spec"]["containers"][0]["image"] = cm(
        "get", "pod/standin", "-o", "jsonpath={.spec.containers[0].image}"
    )
    cm("delete", "pod/standin", "--wait=true")
    try:
        client.api("/clusters/SEED:probe", {})
        until(lambda: client.api("/clusters/SEED")["status"], lambda s: s != "connected", 90, "SEED offline")
        time.sleep(12)
        rows = inspect_api(client, report, client.api("/admin/kpi"), "P6 SEED down")
        coverage = managed_coverage([kind_counts()])
        checks = {
            "series absent": not client.query('cmapi_namespaces{cluster_id="SEED",job="cmapi-api"}'),
            "api scraped": client.scalar('up{job="cmapi-api",namespace="cmapi"}') == 1,
            "coverage": (rows["managed-coverage"]["value"], rows["managed-coverage"]["samples"])
            == (coverage.value, coverage.samples),
            "freshness": (rows["capacity-freshness"]["value"], rows["capacity-freshness"]["samples"]) == (1, 1),
        }
        report["outages"].append(
            dict(
                phase="SEED off",
                at=utc(),
                checks=checks,
                quotas=client.api("/quotas?clusterId=SEED&limit=25")["page"],
            )
        )
    finally:
        cm("create", "-f", "-", data=json.dumps(manifest))
        cm("wait", "--for=condition=Ready", "pod/standin", "--timeout=120s")
        until(
            lambda: client.api("/clusters/SEED:probe", {}),
            lambda _: client.api("/clusters/SEED")["status"] == "connected",
            120,
            "SEED connected",
        )
    until(
        lambda: client.api("/quotas?clusterId=SEED&limit=25")["page"]["total"],
        lambda n: n == 5000,
        120,
        "SEED cache",
    )
    rows = inspect_api(client, report, client.api("/admin/kpi"), "P6 SEED restored")
    report["outages"].append(
        dict(
            phase="SEED restored",
            at=utc(),
            checks={
                i: (rows[i]["value"], rows[i]["samples"]) == (before[i]["value"], before[i]["samples"])
                for i in ("managed-coverage", "capacity-freshness")
            },
        )
    )
