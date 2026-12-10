"""#92, the load test's first part: the Kubernetes API stand-in of cluster SEED (deploy/loadtest/standin.py), the seed of the
database (seed.py) and the oracle (oracle.py), all from one plan (plan.py). Each is proven here in process, against cmapi's own
KubeClient, ClusterRegistry, watch caches, quota list and KPI code: the run on kind (PR 2 and 3) uses the same files."""
from __future__ import annotations

import ast
import http.client
import json
import os
import ssl
import subprocess
import sys
import threading
import time
from collections import defaultdict
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

import psycopg
import pytest

import cmapi.core.kpi as kpi_mod
from cmapi.core.clients.kube import KubeClient
from cmapi.core.clients.nodes import NodeCache
from cmapi.core.clients.trust import Trust
from cmapi.core.cluster_tokens import READER_IDENTITY
from cmapi.core.kpi_catalog import CATALOG, WINDOW_DAYS
from cmapi.core.registry import ClusterPolicy, ClusterRegistry, ImportSource
import conftest
from conftest import build_world
from gitserver import make_ca_and_server_cert
from test_flow import AMY, OPAL, auth, run_jobs
from test_kpis import create, documented, kpis, libpq

LOADTEST = Path(__file__).resolve().parents[3] / "deploy" / "loadtest"
sys.path.insert(0, str(LOADTEST))
import oracle  # noqa: E402
import plan as loadplan  # noqa: E402
import seed  # noqa: E402
import standin  # noqa: E402
from oracle import Expected  # noqa: E402
from plan import Cohort, Plan  # noqa: E402

TOKEN = "standin-token-0123456789"
VIEWER = dict(roles=["cmapi-viewer"], groups=[])
HOUR = 3600.0

# A plan small enough to check by hand. Each cohort's lead and wait are chosen so that the oracle's values below can be
# worked out on paper; the comment beside each expected value shows the sum.
SMALL = Plan(managed=40, unmanaged=6, reserved=4, teams=4, nodes=2, no_usage_every=5,
             snapshot_ages={"SEED": 2 * HOUR, "CRC": 60.0}, cohorts=(
                 Cohort("auto", 5, "auto", "synced", lead_seconds=(60, 120, 180, 240, 300), days=(1, 10)),
                 Cohort("platform", 3, "people", "synced", lead_seconds=(4 * HOUR, 5 * HOUR, 6 * HOUR),
                        wait_seconds=(HOUR, 2 * HOUR, 3 * HOUR), days=(2, 10)),
                 Cohort("team", 2, "people", "synced", lead_seconds=(2 * HOUR, 3 * HOUR), wait_seconds=(1800, 5400),
                        approved_for="team", days=(2, 10)),
                 Cohort("legacy", 1, "people", "synced", lead_seconds=(2 * HOUR,), wait_seconds=(HOUR,),
                        approved_for="legacy", days=(2, 10)),
                 Cohort("fallback", 2, "fallback", "synced", lead_seconds=(11 * HOUR, 22 * HOUR),
                        wait_seconds=(10 * HOUR, 20 * HOUR), days=(5, 10)),
                 Cohort("failed", 1, "auto", "failed", lead_seconds=(600,)),
                 Cohort("sync-failed", 1, "auto", "sync_failed", lead_seconds=(900,)),
                 Cohort("failed-after-merge", 1, "people", "sync_failed_after_merge", lead_seconds=(9000,),
                        wait_seconds=(1800,), approved_for="team"),
                 Cohort("reverted", 1, "auto", "reverted", lead_seconds=(1200,)),
                 Cohort("rejected", 1, "people", "rejected", wait_seconds=(2 * HOUR,)),
                 Cohort("pending", 1, "people", "pending", days=(0.05, 0.1)),
                 Cohort("auto-old", 2, "auto", "synced", lead_seconds=(60,), days=(40, 50)),
                 Cohort("people-old", 1, "people", "synced", lead_seconds=(2 * HOUR,), wait_seconds=(HOUR,), days=(40, 50)),
             ))
SMALL_EXPECTED = {
    "lead-time-auto-p90": Expected(276.0, 5),               # 60..300: rank 0.9 * 4 = 3.6, 240 + 0.6 * 60
    # 2h 2h 3h 4h 5h 6h 11h 22h: rank 0.9 * 7 = 6.3, 11h + 0.3 * 11h = 14.3 h
    "lead-time-approved-p90": Expected(14.3 * HOUR, 8),
    # 0.5h 0.5h 1h 1h 1.5h 2h 3h 10h 20h (the failure after merge was approved too): rank 4 is 1.5 h; rank 7.2 is 10h + 0.2 * 10h
    "approval-turnaround-p50": Expected(1.5 * HOUR, 9),
    "approval-turnaround-p90": Expected(12 * HOUR, 9),
    "auto-approval-rate": Expected(8 / 10, 10),             # 8 a policy approved, of 8 + 2 that a guard stopped
    "self-service-rate": Expected(7 / 12, 12),              # 5 auto + 2 team, of 13 synced less the legacy one
    "change-failure-rate": Expected(4 / 14, 14),            # failed, sync_failed twice, reverted; 13 synced merges + 1
}


class Imports(ImportSource):
    def __init__(self, *secrets: dict[str, Any]):
        self.secrets = list(secrets)

    def list(self) -> list[dict[str, Any]]:
        return list(self.secrets)

    def issuer_imports(self, cluster_id: str | None = None) -> list[dict[str, Any]]:
        return []


def seed_import(url: str, ca: str, token: str = TOKEN) -> dict[str, Any]:
    """SEED's import, as an import Secret in cmapi-imports names it: the stand-in's URL, its token and the run's CA."""
    return {"name": "cmapi-cluster-seed", "labels": {"cmapi.net/secret-type": "cluster", "cmapi.net/cluster-id": "SEED"},
            "annotations": {}, "data": {"apiUrl": url, "token": token, "caData": ca}}


@contextmanager
def running(plan: Plan, root: Path, bookmark_seconds: float = standin.BOOKMARK_SECONDS) -> Iterator[tuple[Any, str, str]]:
    """The stand-in on a free port of 127.0.0.1, serving `plan`: yields (server, its URL, the CA that signed it)."""
    root.mkdir(exist_ok=True)
    ca, cert, key = make_ca_and_server_cert(root, "standin")
    server = standin.serve(plan, TOKEN, cert, key, host="127.0.0.1", port=0, bookmark_seconds=bookmark_seconds)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server, f"https://127.0.0.1:{server.server_address[1]}", ca.read_text()
    finally:
        server.close()


@pytest.fixture
def seed_config(test_config: Path, tmp_path: Path) -> Path:
    """The suite's configuration with cluster SEED beside CRC, as design A's kind instance lists it: dev, no writes."""
    d = tmp_path / "config"
    d.mkdir()
    for f in test_config.iterdir():
        (d / f.name).write_text(f.read_text())
    (d / "clusters.yaml").write_text((test_config / "clusters.yaml").read_text()
                                     + "  SEED:\n    environment: dev\n    gitopsPath: clusters/SEED\n    writes: false\n")
    return d


@contextmanager
def seeded_world(plan: Plan, config: Path, keys, monkeypatch, root: Path):
    """The app with CRC (the suite's fake) and SEED, read through the stand-in by cmapi's own client: yields (world, server)."""
    with running(plan, root) as (server, url, ca):
        with build_world(config, keys, monkeypatch, more_imports=(seed_import(url, ca),),
                         real_clients=frozenset({"SEED"})) as world:
            st = world[1].registry.clusters["SEED"]
            assert st.status == "connected", st.findings
            assert st.cache.wait_ready(60) and st.nodes.wait_ready(30), "the stand-in did not fill SEED's caches"
            yield world, server


def test_the_import_check_reaches_connected_and_the_watch_cache_holds_every_seeded_object(tmp_path):
    """The stand-in answers what cmapi's import check and caches ask (design A, section 2.1), with 5,000 managed namespaces:
    the check reaches connected, each cache holds the plan's objects after its first list, a chunked read pages every
    namespace once, and managed coverage over the cache is the oracle's."""
    plan = Plan()
    with running(plan, tmp_path / "tls") as (server, url, ca):
        registry = ClusterRegistry({"SEED": ClusterPolicy("SEED", "dev", "clusters/SEED", writes=False)},
                                   Imports(seed_import(url, ca)), nodes_factory=lambda st, client: NodeCache(client, ()))
        try:
            registry.refresh()
            st = registry.clusters["SEED"]
            assert (st.status, st.findings, st.trust.source) == ("connected", [], "caData")
            assert st.cache.wait_ready(60) and st.nodes.wait_ready(30)
            assert sorted(o["metadata"]["name"] for o in st.cache.all("Namespace")) == sorted(n.name for n in plan.namespaces)
            assert sorted(o["metadata"]["namespace"] for o in st.cache.all("ResourceQuota")) == \
                sorted(n.name for n in plan.namespaces if n.state == "managed")
            assert len(plan.namespaces) == 5650 and plan.counts() == {"managed": 5000, "unmanaged": 600, "excluded": 50}
            assert (st.nodes.snapshot().state, st.nodes.snapshot().counted) == ("ok", plan.nodes)
            # The import check lists namespaces once and the cache once; every other kind once: no relist, no retry.
            assert dict(server.lists) == {"namespaces": 2, "resourcequotas": 1, "limitranges": 1, "nodes": 1}
            assert kpi_mod.namespace_counts(registry, ("ocp-*", "kubernetes-*")) == {"SEED": plan.counts()}
            expected = oracle.managed_coverage([plan.counts()])
            assert kpi_mod.managed_coverage(registry, ("ocp-*", "kubernetes-*")) == (expected.value, expected.samples)
            assert expected == Expected(5000 / 5600, 5600)
            paged = [o["metadata"]["name"] for o in st.client.pages("Namespace")]
            assert paged == [n.name for n in plan.namespaces] and server.lists["namespaces"] == 2 + 12
            assert server.unexpected == []
        finally:
            registry.stop()


def test_a_token_that_the_stand_in_does_not_hold_fails_the_import_check(tmp_path):
    with running(SMALL, tmp_path / "tls") as (server, url, ca):
        registry = ClusterRegistry({"SEED": ClusterPolicy("SEED", "dev", "clusters/SEED", writes=False)},
                                   Imports(seed_import(url, ca, token="another-token-0123456789")), start_caches=False)
        registry.refresh()
        assert registry.clusters["SEED"].status == "auth_failed"
        assert server.lists == {} and server.unexpected == []


def test_a_watch_from_the_lists_resource_version_sends_bookmarks_and_ends_at_its_timeout(tmp_path):
    """api-concepts: a BOOKMARK "only includes a .metadata.resourceVersion field", and a watch from a version the server no
    longer holds is 410 Gone. The stand-in's data never change, so its list's version is the only one it holds."""
    with running(SMALL, tmp_path / "tls", bookmark_seconds=0.2) as (server, url, ca):
        with closing(KubeClient("SEED", url, TOKEN, Trust("caData", ca_data=ca))) as client:
            version = client.list("Namespace")["metadata"]["resourceVersion"]
            began = time.monotonic()
            events = list(client.watch("Namespace", version, timeout_seconds=1))
            took = time.monotonic() - began
            gone = list(client.watch("Namespace", "1", timeout_seconds=1))
    assert 1 <= took < 5, f"the watch took {took:.2f} s, not its timeoutSeconds"
    bookmark = {"type": "BOOKMARK", "object": {"kind": "Namespace", "apiVersion": "v1", "metadata": {"resourceVersion": version}}}
    assert len(events) >= 3 and all(e == bookmark for e in events), events
    assert [(e["type"], e["object"]["code"], e["object"]["reason"]) for e in gone] == [("ERROR", 410, "Expired")]
    assert server.unexpected == []


def test_the_quota_list_pages_each_of_the_5000_seeded_namespaces_once(fresh_db, seed_config, keys, monkeypatch, tmp_path):
    """The page that the budget of docs/01 is for, at 5,000 namespaces: paged by its cursor, every seeded namespace comes
    exactly once (design B: "Read all cursor pages once and compare distinct (cluster, name) keys"), and the near-limit count
    is the oracle's. Sorted by use, whose values tie, so the cursor's tie-break on name and cluster is what keeps each key once.
    Pages of 200, the most a page holds: each call builds all 5,000 rows, about a second in process until #1115 is fixed."""
    plan = Plan()
    with seeded_world(plan, seed_config, keys, monkeypatch, tmp_path / "tls") as ((client, *_), server):
        managed = sorted(n.name for n in plan.namespaces if n.state == "managed")
        headers = auth(keys, "vi", **VIEWER)
        seen: list[tuple[str, str]] = []
        uses: list[float] = []
        cursor, pages = None, 0
        while True:
            params = {"clusterId": "SEED", "sort": "used", "limit": 200, **({"cursor": cursor} if cursor else {})}
            r = client.get("/api/v1/quotas", params=params, headers=headers)
            assert r.status_code == 200, r.text
            body = r.json()
            pages += 1
            assert body["page"]["total"] == len(managed)
            seen += [(row["clusterId"], row["name"]) for row in body["items"]]
            uses += [row["used"] for row in body["items"]]
            cursor = body["page"]["nextCursor"]
            if cursor is None:
                break
        assert pages == 25
        assert len(uses) - len(set(uses)) > 1000, "the plan's uses must tie, or this proves nothing of the tie-break"
        assert uses == sorted(uses, reverse=True)
        assert len(seen) == len(set(seen)) == len(managed), "a namespace was skipped or listed twice"
        assert sorted(name for _, name in seen) == managed and {cid for cid, _ in seen} == {"SEED"}
        assert body["facets"]["near-limit"] == oracle.near_limit(plan)
        assert server.unexpected == []


def make_templates(client, ctx, keys):
    auto = create(client, keys, "payments-dev")
    run_jobs(ctx)
    people = create(client, keys, "ledger-dev", tier="large")
    response = client.post(f"/api/v1/requests/{people['requestId']}:approve", json={}, headers=auth(keys, "amy", **AMY))
    assert response.status_code == 200, response.text
    run_jobs(ctx)
    return {"auto": auto["requestId"], "people": people["requestId"]}


def test_the_oracle_agrees_with_cmapis_kpis_on_a_small_known_plan(fresh_db, seed_config, keys, monkeypatch, tmp_path):
    """C1's check on a plan small enough to work out by hand: the oracle's values are the hand's, and cmapi's KPI code
    (core/kpi.py, core/reports.py), reading what seed.py wrote, gives the same values and samples."""
    with seeded_world(SMALL, seed_config, keys, monkeypatch, tmp_path / "tls") as ((client, ctx, *_), server):
        templates = make_templates(client, ctx, keys)
        anchor = datetime.now(timezone.utc)
        requests = SMALL.requests(anchor)
        assert len(requests) == 22
        with ctx.db.session() as s:
            assert seed.history(s, requests, templates, "dev") == 22
            assert seed.sweep(s, SMALL, anchor, ctx.analysis) == 40
            assert seed.snapshots(s, SMALL, anchor) == 2
        platform = ctx.cfg.approvals.defaults["group"]
        since, until = anchor - timedelta(days=WINDOW_DAYS), anchor
        expected = oracle.delivery(requests, platform, since, until)
        for kpi_id, hand in SMALL_EXPECTED.items():
            assert expected[kpi_id].samples == hand.samples and expected[kpi_id].value == pytest.approx(hand.value), kpi_id
        with ctx.db.session() as s:
            measured = {row["id"]: row for row in kpi_mod.database_kpis(s, platform, since, until, cluster_id="SEED")}
        for kpi_id, e in expected.items():
            assert (measured[kpi_id]["value"], measured[kpi_id]["samples"]) == (pytest.approx(e.value, abs=1e-3), e.samples), \
                kpi_id
        # The KPIs the API computes from the sweep and the snapshots, for the whole instance: only SEED has a sweep, and CRC
        # and SEED are the connected clusters of the served environment.
        served = kpis(client, keys)
        efficiency = oracle.quota_efficiency(SMALL)
        assert efficiency.samples == 32                    # 40 managed, of which every fifth has no usage figure
        assert (served["quota-efficiency"]["value"], served["quota-efficiency"]["samples"]) == \
            (pytest.approx(efficiency.value), efficiency.samples)
        fresh = oracle.capacity_freshness(oracle.snapshot_times(SMALL, anchor), datetime.now(timezone.utc),
                                          ctx.capacity.stale_after_seconds)
        assert fresh == Expected(0.5, 2)                   # SEED's is 2 h old, past 2 intervals of 30 min; CRC's is fresh
        assert (served["capacity-freshness"]["value"], served["capacity-freshness"]["samples"]) == (fresh.value, fresh.samples)
        # The clones are requests the API reads: each one on its list, and the open ones in the quota list's open-request count.
        listed = client.get("/api/v1/requests", params={"clusterId": "SEED", "limit": 100}, headers=auth(keys, "opal", **OPAL))
        assert listed.status_code == 200, listed.text
        assert sorted(item["requestId"] for item in listed.json()["items"]) == sorted(r.request_id for r in requests)
        quotas = client.get("/api/v1/quotas", params={"clusterId": "SEED"}, headers=auth(keys, "vi", **VIEWER)).json()
        assert quotas["facets"]["open-request"] == sum(1 for r in requests if r.status in loadplan.OPEN) == 3
        assert server.unexpected == []


def test_the_seed_runs_as_a_command_on_the_two_templates(fresh_db, seed_config, keys, monkeypatch, tmp_path, capsys):
    """PR 2's seed Job runs `seed.py --auto-template ... --people-template ...` with CMAPI_DATABASE_URL: one transaction, then
    one JSON line with the anchor that the oracle takes as its "now". The plan here is the small one, so it runs in seconds."""
    with seeded_world(SMALL, seed_config, keys, monkeypatch, tmp_path / "tls") as ((client, ctx, *_), server):
        templates = make_templates(client, ctx, keys)
        monkeypatch.setattr(seed, "Plan", lambda: SMALL)
        monkeypatch.setenv("CMAPI_DATABASE_URL", conftest.DB_URL)
        before = datetime.now(timezone.utc)
        capsys.readouterr()
        seed.main(["--auto-template", templates["auto"], "--people-template", templates["people"]])
        line = json.loads(capsys.readouterr().out)
        assert line["written"] == {"requests": 22, "swept": 40, "snapshots": 2}
        assert before <= datetime.fromisoformat(line["anchor"]) <= datetime.now(timezone.utc)
        listed = client.get("/api/v1/requests", params={"clusterId": "SEED", "limit": 100}, headers=auth(keys, "opal", **OPAL))
        assert listed.json()["page"]["total"] == 22


def test_the_stand_in_runs_as_a_script_with_the_standard_library_alone(tmp_path):
    """PR 2 runs `python standin.py` in a pod. Here with `python -S`, which imports no site-packages, so a third-party import
    would fail at its start; the first log line says where it serves, and cmapi's client reads its version there."""
    ca, cert, key = make_ca_and_server_cert(tmp_path, "standin")
    (tmp_path / "token").write_text(TOKEN + "\n")
    process = subprocess.Popen([sys.executable, "-S", str(LOADTEST / "standin.py"), "--cert", str(cert), "--key", str(key),
                                "--token-file", str(tmp_path / "token"), "--host", "127.0.0.1", "--port", "0"],
                               stderr=subprocess.PIPE, text=True, env={"PATH": os.environ.get("PATH", "")})
    try:
        assert process.stderr is not None
        serving = json.loads(process.stderr.readline())
        assert serving["event"] == "serving" and serving["counts"] == Plan().counts(), serving
        with closing(KubeClient("SEED", f"https://127.0.0.1:{serving['port']}", TOKEN, Trust("caData", ca_data=ca.read_text()))) \
                as client:
            assert client.version() == "v0.0.0-cmapi-standin"
    finally:
        process.terminate()
        process.wait(10)


def test_the_oracles_percentile_is_postgresqls_percentile_cont():
    """The delivery KPIs are percentile_cont in PostgreSQL; the oracle's own percentile must be the same function."""
    vectors = ([5.0], [1.0, 2.0], [3.0, 1.0, 2.0], [60.0, 120.0, 180.0, 240.0, 300.0], [0.1, -2.5, 0.7, 1e6, 3.3, 3.3, 0.2],
               [float(v) for v in range(1, 102)], [7200.0, 7200.0, 10800.0, 14400.0, 18000.0, 21600.0, 39600.0, 79200.0])
    with psycopg.connect(libpq()) as conn:
        for values in vectors:
            for fraction in (0.0, 0.1, 0.5, 0.9, 0.95, 1.0):
                pg = conn.execute("SELECT percentile_cont(%s) WITHIN GROUP (ORDER BY v) FROM unnest(%s::float8[]) AS v",
                                  (fraction, values)).fetchone()[0]
                assert oracle.percentile(values, fraction) == pytest.approx(pg, rel=1e-12, abs=1e-12), (values, fraction)
        empty = conn.execute("SELECT percentile_cont(0.9) WITHIN GROUP (ORDER BY v) FROM unnest(%s::float8[]) AS v",
                             ([],)).fetchone()[0]
    assert empty is None and oracle.percentile([], 0.9) is None


def test_the_oracle_names_each_kpi_of_the_catalog_once_and_in_its_order():
    """A KPI that the catalog adds, drops or moves must change the oracle too (design B: a missing, duplicate or unknown ID
    fails the run). The oracle computes from the plan exactly the live KPIs whose value a run generates."""
    assert list(oracle.HOW) == [d.id for d in CATALOG]
    statuses = documented()
    assert {k for k, how in oracle.HOW.items() if how == "not built"} == {k for k, s in statuses.items() if s == "designed"}
    assert {k for k, how in oracle.HOW.items() if how == "plan"} == \
        {k for k, s in statuses.items() if s == "live"} - {"cpu-saturation"}
    assert loadplan.WINDOW_DAYS == WINDOW_DAYS and standin.READER_IDENTITY == READER_IDENTITY


def test_the_plan_the_oracle_and_the_stand_in_use_the_standard_library_alone():
    """The oracle is independent of the code it checks only if it imports none of it; the stand-in runs in any Python."""
    for name in ("plan.py", "oracle.py", "standin.py"):
        for node in ast.walk(ast.parse((LOADTEST / name).read_text())):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            else:
                continue
            for module in modules:
                top = module.split(".")[0]
                assert top in sys.stdlib_module_names or top == "plan", f"{name} imports {module}"


def test_every_planned_path_is_one_that_cmapis_lifecycle_allows():
    """seed.py checks each request's events with core/lifecycle.py's transition() before it writes, so a seeded status is
    always one the lifecycle reaches: every outcome of the plan passes, and a path it refuses is never written."""
    anchor = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    for request in Plan().requests(anchor) + SMALL.requests(anchor):
        seed.check_path(request)
    good = SMALL.requests(anchor)[0]
    skipped = loadplan.Request(**{**good.__dict__, "events": (good.events[0], ("merged", good.created)), "status": "merged"})
    with pytest.raises(ValueError, match="refuses merged"):
        seed.check_path(skipped)


def test_the_plan_refuses_a_history_that_reaches_past_the_anchor_or_sits_on_the_windows_start():
    anchor = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    late = Plan(managed=2, unmanaged=0, reserved=0, cohorts=(Cohort("late", 1, "auto", "synced", lead_seconds=(2 * 86400,), days=(1, 1)),))
    with pytest.raises(ValueError, match="after the anchor"):
        late.requests(anchor)
    edge = Plan(managed=2, unmanaged=0, reserved=0,
                cohorts=(Cohort("edge", 1, "auto", "synced", lead_seconds=(60,), days=(29.5, 30.5)),))
    with pytest.raises(ValueError, match="KPI window's start"):
        edge.requests(anchor)
    crowded = Plan(managed=1, unmanaged=0, reserved=0, cohorts=(Cohort("open", 2, "people", "pending", days=(0.1, 0.2)),))
    with pytest.raises(ValueError, match="more open requests than managed namespaces"):
        crowded.requests(anchor)


def test_default_allocation_respects_every_namespace_lock():
    anchor = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    by_namespace = defaultdict(list)
    for r in Plan().requests(anchor):
        by_namespace[r.namespace].append(r)
    assert len(by_namespace) == 5000
    for namespace, requests in by_namespace.items():
        assert len(requests) == 3, namespace
        ordered = sorted(requests, key=lambda r: r.created)
        for earlier, later in zip(ordered, ordered[1:]):
            assert earlier.status not in loadplan.OPEN and earlier.finished <= later.created, namespace

    # A sync failure has a finished_at but keeps the lock. Try the next namespace,
    # including when the first closed request is still busy and a later one is free.
    cohorts = (Cohort("busy", 1, "auto", "synced", (3 * 86400,), days=(5, 5)),
               Cohort("short", 1, "auto", "synced", (60,), days=(4, 4)),
               Cohort("held", 1, "auto", "sync_failed", (60,), days=(3, 3)))
    plan = Plan(managed=2, cohorts=cohorts)
    busy, short, held = plan.requests(anchor)
    assert busy.namespace != short.namespace == held.namespace
    with pytest.raises(ValueError, match="more open requests"):
        replace(plan, cohorts=cohorts + (Cohort("extra", 1, "people", "pending", days=(2.5, 2.5)),)).requests(anchor)


def test_custom_cluster_and_snapshot_overrides():
    plan = Plan(cluster="ALT", managed=1, cohorts=(Cohort("pending", 1, "people", "pending"),))
    anchor = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    assert plan.requests(anchor)[0].cluster_id == "ALT"
    assert oracle.snapshot_times(plan, anchor) == {"ALT": anchor - timedelta(hours=2)}
    assert oracle.snapshot_times(replace(plan, snapshot_ages={}), anchor) == {}


def test_clone_has_its_own_stored_files_and_assignable_decisions(world):
    from cmapi.core.db.models import ChangeRequestRow
    from cmapi.core.db.repo import RequestRepo
    from cmapi.core.render.manifests import folder
    from cmapi.jobs.delivery import rendered

    client, ctx, _, _, _, keys = world
    templates = make_templates(client, ctx, keys)
    plan = replace(SMALL, cluster="ALTERNATE", team_key="example.org/team")
    requests = plan.requests(datetime(2026, 12, 10, 12, tzinfo=timezone.utc))
    with ctx.db.session() as s:
        seed.history(s, requests, templates, plan.environment, plan.team_key)
        repo = RequestRepo(s)
        for r in requests:
            row = s.get(ChangeRequestRow, r.request_id)
            assert row.cluster_id == r.cluster_id == plan.cluster
            assert row.pr is None and row.merge_sha is None and row.base_sha is None
            files = rendered(ctx, row)
            path = folder(plan.cluster, r.namespace) + "namespace.yaml"
            assert set(files) == {path}
            meta = json.loads(files[path])["metadata"]
            assert (meta["name"], meta["annotations"]["cmapi.net/request-id"], meta["labels"][plan.team_key]) == (
                r.namespace, r.request_id, r.team)
            facts = row.plan["facts"]
            assert (facts["clusterId"], facts["namespace"], facts["environment"], facts["team"]) == (
                plan.cluster, r.namespace, plan.environment, r.team)
            if r.approval == "fallback":
                assert row.requirement["autoFallback"] == r.auto_fallback == "paused"
            ledger = repo.ledger(row)
            if r.approved:
                decision, = repo.approvals(row.request_id)
                assert ledger.met and decision.counted_for == r.counted_for[0]
                if decision.counted_for is not None:
                    assert ledger.counted_for() == {decision.approver_sub: decision.counted_for}
            elif r.approval != "auto":
                assert not ledger.met

        broken = replace(requests[0], events=(requests[0].events[0], ("merged", requests[0].created)))
        with pytest.raises(ValueError, match="refuses merged"):
            seed.history(s, [broken], templates, plan.environment)


def test_snapshot_boundary_changes_the_freshness_verdict(fresh_db):
    from cmapi.capacity.snapshots import SnapshotRepo

    anchor = datetime(2026, 12, 10, 12, 14, 59, tzinfo=timezone.utc)
    plan = Plan(snapshot_ages={"ALT": 1})
    expected = anchor.replace(minute=0, second=0)
    with fresh_db.session() as s:
        seed.snapshots(s, plan, anchor, interval_seconds=900)
        assert SnapshotRepo(s).latest(["ALT"])["ALT"].complete_at == expected
    times = oracle.snapshot_times(plan, anchor, interval_seconds=900)
    assert times == {"ALT": expected}
    assert oracle.capacity_freshness(times, anchor, 600) == Expected(0.0, 1)


def test_unexpected_methods_are_reported_without_the_bearer(tmp_path, caplog):
    with running(SMALL, tmp_path / "tls") as (server, url, ca):
        endpoint = urlsplit(url)
        for method in ("PATCH", "HEAD", "OTHER"):
            with closing(http.client.HTTPSConnection(endpoint.hostname, endpoint.port,
                                                     context=ssl.create_default_context(cadata=ca))) as conn:
                conn.request(method, f"/unexpected/{TOKEN}", headers={"Authorization": f"Bearer {TOKEN}"})
                response = conn.getresponse()
                assert response.status == 404
                body = response.read()
                if method == "HEAD":
                    assert body == b""
                else:
                    assert json.loads(body)["reason"] == "NotFound"
        assert server.unexpected == [f"{m} /unexpected/[redacted]" for m in ("PATCH", "HEAD", "OTHER")]
        assert TOKEN not in caplog.text


def test_blank_token_refuses_startup(tmp_path):
    _, cert, key = make_ca_and_server_cert(tmp_path, "standin")
    with pytest.raises(ValueError, match="nonempty bearer token"):
        standin.serve(SMALL, "", cert, key, host="127.0.0.1", port=0).server_close()


def test_none_required_has_no_human_or_policy_lead():
    anchor = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    request = replace(SMALL.requests(anchor)[0], approval="none-required")
    values = oracle.delivery([request], SMALL.platform_group, anchor - timedelta(days=30), anchor)
    assert values["lead-time-approved-p90"] == values["lead-time-auto-p90"] == Expected(None, 0)
    assert values["self-service-rate"] == Expected(1.0, 1)
    assert values["change-failure-rate"] == Expected(0.0, 1)
    assert values["auto-approval-rate"] == Expected(None, 0)
    stopped = replace(request, auto_fallback="paused")
    values = oracle.delivery([stopped], SMALL.platform_group, anchor - timedelta(days=30), anchor)
    assert values["auto-approval-rate"] == Expected(0.0, 1)
    assert values["lead-time-approved-p90"] == Expected(None, 0)
