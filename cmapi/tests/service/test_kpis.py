"""The KPI contract (docs/17-kpis.md): GET /api/v1/admin/kpi serves each KPI that docs/17 marks live, by its stable ID, with the
formula that docs/17 gives. #174 (BUG-45), #173 (BUG-44)."""
from __future__ import annotations

import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from sqlalchemy import event, text

import cmapi.core.kpi as kpi_mod
import conftest
from test_flow import AMY, NS, OLA, OPAL, auth, run_jobs

DOC = Path(__file__).resolve().parents[3] / "docs" / "17-kpis.md"
VIEWER = dict(roles=["cmapi-viewer"], groups=[])
HELD_SECONDS = 1.0           # how long a test's transaction is open before the KPI is read
CLOCK_MARGIN_SECONDS = 0.5   # the server's clock against the test's; on a Mac the database runs in a VM


def documented() -> dict[str, str]:
    """{KPI ID: status} from the table of docs/17."""
    rows = re.findall(r"^\| `([a-z0-9-]+)` \|.*\| `(live|built|designed)` \|$", DOC.read_text(), flags=re.M)
    assert len(rows) >= 15, "the KPI table of docs/17 was not found: its row form changed"
    return dict(rows)


def kpis(client, keys) -> dict[str, dict]:
    r = client.get("/api/v1/admin/kpi", headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text
    return {row["id"]: row for row in r.json()["kpis"]}


def create(client, keys, name: str, tier: str = "small") -> dict:
    r = client.post("/api/v1/clusters/CRC/namespaces", json={**NS, "namespace": name, "tier": tier},
                    headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}", "Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 202, r.text
    return r.json()


def test_each_kpi_of_docs_17_is_in_the_response_and_only_the_live_ones_are_computed(world):
    """#147: each KPI card of the tab has a field. A KPI that docs/17 marks live is computed; any other is null with its reason."""
    client, ctx, git, kube, validator, keys = world
    documented_ids = documented()
    served = kpis(client, keys)
    assert list(served) == list(documented_ids), "the API's KPIs are not docs/17's, in docs/17's order"
    for kpi_id, row in served.items():
        assert row["unit"] in ("seconds", "ratio", "count") and row["target"] and row["targetStatus"] == "proposed"
        assert row["name"] in DOC.read_text(), f"docs/17 does not have the name {row['name']}"
        computed = row["source"] != "not computed by cmapi"
        assert computed == (documented_ids[kpi_id] == "live"), f"{kpi_id}: docs/17 says {documented_ids[kpi_id]}"
        if not computed:
            assert row["value"] is None and row["result"] == "not-measured" and row["unavailableReason"]


def test_no_request_means_not_measured_never_zero(world):
    client, ctx, git, kube, validator, keys = world
    rows = kpis(client, keys)
    for kpi_id in kpi_mod.DELIVERY:
        assert rows[kpi_id]["value"] is None and rows[kpi_id]["samples"] == 0, kpi_id
        assert rows[kpi_id]["result"] == "not-measured" and rows[kpi_id]["unavailableReason"], kpi_id


def test_the_formulas_of_the_live_kpis(world):
    client, ctx, git, kube, validator, keys = world
    auto = create(client, keys, "payments-dev")                       # a policy approves it
    assert auto["status"] == "approved" and auto["approval"]["auto"]
    run_jobs(ctx)
    human = create(client, keys, "ledger-dev", tier="large")          # people approve it
    assert human["status"] == "pending_approval"
    assert client.post(f"/api/v1/requests/{human['requestId']}:approve", json={}, headers=auth(keys, "amy", **AMY)).status_code == 200
    run_jobs(ctx)
    with ctx.db.session() as s:
        # Known times, set by the database's clock: the auto request took 5 minutes, the approved one 10 hours with 4 hours of waiting.
        s.execute(text("UPDATE change_requests SET created_at = finished_at - interval '5 minutes' WHERE request_id = :r"), {"r": auto["requestId"]})
        s.execute(text("UPDATE change_requests SET created_at = finished_at - interval '10 hours', approved_at = finished_at - interval '6 hours' "
                       "WHERE request_id = :r"), {"r": human["requestId"]})
        # People's decision is the `approved` event (#889): 4 hours after the submit.
        s.execute(text("UPDATE request_events SET at = (SELECT finished_at - interval '6 hours' FROM change_requests WHERE request_id = :r) "
                       "WHERE request_id = :r AND event = 'approved'"), {"r": human["requestId"]})
        statuses = dict(s.execute(text("SELECT request_id, status FROM change_requests")).all())
    assert set(statuses.values()) == {"synced"}, statuses
    k = kpis(client, keys)
    assert k["lead-time-auto-p90"]["value"] == pytest.approx(300, abs=1)
    assert k["lead-time-approved-p90"]["value"] == pytest.approx(36000, abs=1)
    assert k["approval-turnaround-p50"]["value"] == pytest.approx(14400, abs=1) and k["approval-turnaround-p90"]["value"] == pytest.approx(14400, abs=1)
    assert k["auto-approval-rate"]["value"] == 1.0                    # one request matched a policy, and the policy approved it
    assert k["change-failure-rate"]["value"] == 0.0                   # two merged, none failed
    assert k["change-failure-rate"]["result"] == "on-target" and k["lead-time-approved-p90"]["result"] == "on-target"
    assert k["lead-time-auto-p90"]["samples"] == 1 and k["auto-approval-rate"]["result"] == "tracked"
    with ctx.db.session() as s:
        s.execute(text("UPDATE change_requests SET status = 'sync_failed' WHERE request_id = :r"), {"r": human["requestId"]})
        # A request that matched a policy and that a guard stopped: it counts below the line of the auto-approval rate only.
        s.execute(text("UPDATE change_requests SET requirement = requirement || '{\"auto\": null, \"autoFallback\": \"daily-team-cap\"}'::jsonb "
                       "WHERE request_id = :r"), {"r": human["requestId"]})
    k = kpis(client, keys)
    assert k["change-failure-rate"]["value"] == 0.5 and k["change-failure-rate"]["result"] == "off-target"
    assert k["auto-approval-rate"]["value"] == 0.5
    assert k["lead-time-approved-p90"]["value"] is None, "a request that is not synced has no lead time"


def test_the_component_figures_come_from_the_cgroup_files(tmp_path, monkeypatch):
    """The recorded sample has null figures because a Mac has no cgroup v2 files. With the kernel's files, each figure is a number."""
    monkeypatch.setattr(kpi_mod, "CGROUP", tmp_path / "absent")
    assert {v for key, v in kpi_mod.cgroup_figures().items() if key != "component"} == {None}
    (tmp_path / "memory.current").write_text("183500800\n")
    (tmp_path / "memory.max").write_text("536870912\n")
    (tmp_path / "cpu.max").write_text("50000 100000\n")
    (tmp_path / "cpu.stat").write_text("usage_usec 412600000\nuser_usec 1\nsystem_usec 1\nnr_periods 90210\nnr_throttled 12\nthrottled_usec 800000\n")
    monkeypatch.setattr(kpi_mod, "CGROUP", tmp_path)
    assert kpi_mod.cgroup_figures() == {"component": kpi_mod.COMPONENT, "memoryBytes": 183500800, "memoryLimitBytes": 536870912,
                                        "cpuUsageSeconds": 412.6, "cpuLimitCores": 0.5, "cpuPeriods": 90210,
                                        "cpuThrottledPeriods": 12, "cpuThrottledSeconds": 0.8}
    (tmp_path / "memory.max").write_text("max\n")                     # a container with no memory limit
    (tmp_path / "cpu.max").write_text("max 100000\n")
    figures = kpi_mod.cgroup_figures()
    assert figures["memoryLimitBytes"] is None and figures["cpuLimitCores"] is None and figures["memoryBytes"] == 183500800


def test_the_database_figures_are_numbers_and_the_report_needs_its_permission(world):
    client, ctx, git, kube, validator, keys = world
    body = client.get("/api/v1/admin/kpi", headers=auth(keys, "opal", **OPAL)).json()
    for name, value in body["database"].items():
        assert value is None or isinstance(value, (int, float)), f"database.{name} is {value!r}"
    assert isinstance(body["database"]["sizeBytes"], int) and body["database"]["connectionsMax"] > 0
    assert len(body["components"]) == 1 and body["components"][0]["component"] == "api"
    assert body["components"][0]["cpuCores"] is None, "one read gives no rate"
    assert [a["component"] for a in body["absentComponents"]] == ["worker", "capacity"]
    refused = client.get("/api/v1/admin/kpi", headers=auth(keys, "vi", **VIEWER))
    assert refused.status_code == 403 and refused.json()["code"] == "forbidden"
    assert client.get("/api/v1/admin/kpi").status_code == 401


def libpq(dbname: str | None = None) -> str:
    """The suite's database in libpq's form, or the database `dbname` on the same server."""
    url = re.sub(r"^postgres(?:ql)?\+\w+://", "postgresql://", conftest.DB_URL)
    return make_conninfo(url, dbname=dbname) if dbname else url


@contextmanager
def open_transaction(dbname: str | None = None) -> Iterator[psycopg.Connection]:
    """A session that began a transaction and took a transaction ID, and now waits: 'idle in transaction'."""
    conn = psycopg.connect(libpq(dbname))
    try:
        conn.execute("SELECT txid_current()")
        yield conn
    finally:
        conn.rollback()
        conn.close()


def oldest_transaction(client, keys) -> float:
    r = client.get("/api/v1/admin/kpi", headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text
    return r.json()["database"]["oldestTransactionSeconds"]


def test_a_transaction_in_another_database_of_the_server_is_not_cmapis():
    """#974, #1213: isolate the foreign transaction and the read itself. A concurrent local writer legitimately counts
    in the server-wide view, so a live API read cannot be assumed to return zero."""
    other = "template1" if conninfo_to_dict(libpq()).get("dbname") == "postgres" else "postgres"
    with open_transaction(other) as held, open_transaction() as writer, psycopg.connect(libpq()) as reader:
        writer.execute("CREATE TEMP TABLE kpi_writer AS SELECT 1 AS n")
        pids = (held.info.backend_pid, writer.info.backend_pid)
        active = reader.execute("SELECT pid FROM pg_stat_activity WHERE pid IN (%s, %s) AND xact_start IS NOT NULL", pids)
        assert {row[0] for row in active} == set(pids)
        assert reader.execute(kpi_mod.OLDEST_TRANSACTION).fetchone()[0] is not None
        # The same activity snapshot, restricted to the two sessions the production query must exclude.
        scope = "WITH pg_stat_activity AS (SELECT * FROM pg_catalog.pg_stat_activity WHERE pid IN (%s, pg_backend_pid())) "
        assert reader.execute(scope + kpi_mod.OLDEST_TRANSACTION, (held.info.backend_pid,)).fetchone()[0] is None


def test_an_idle_transaction_in_cmapis_database_is_reported_with_its_age(world):
    """#974: a transaction open in cmapi's database is reported, 'idle in transaction' included: an open transaction "prevents
    vacuuming away recently-dead tuples" (PostgreSQL 16, idle_in_transaction_session_timeout)."""
    client, ctx, git, kube, validator, keys = world
    began = time.monotonic()
    with open_transaction() as held, psycopg.connect(libpq(), autocommit=True) as observer:
        time.sleep(HELD_SECONDS)
        state = observer.execute("SELECT state FROM pg_stat_activity WHERE pid = %s", (held.info.backend_pid,)).fetchone()[0]
        age = oldest_transaction(client, keys)
    assert state == "idle in transaction"
    assert HELD_SECONDS <= age <= time.monotonic() - began + CLOCK_MARGIN_SECONDS


def test_a_transaction_begun_after_the_reads_own_has_no_negative_age():
    """#974: the age is taken at clock_timestamp(). The read's now() is when its transaction began, and pg_stat_activity is
    "collected when any such information is first requested within a transaction", later; a transaction begun in between has
    an xact_start after now(), and now() - xact_start would be negative."""
    with psycopg.connect(libpq()) as reader:
        reader.execute("SELECT 1")                                    # the read's transaction begins: its now() is fixed here
        time.sleep(0.2)
        began = time.monotonic()
        with open_transaction():
            age = float(reader.execute(kpi_mod.OLDEST_TRANSACTION).fetchone()[0])   # the read's first look at the activity
        reader.rollback()
    assert 0 <= age <= time.monotonic() - began + CLOCK_MARGIN_SECONDS


def test_the_age_is_read_with_the_activity_snapshot_not_after_the_slower_figures(world):
    """#974 review: "information about the current queries of all sessions is collected when any such information is first
    requested within a transaction, and the same information will be displayed throughout the transaction" (PostgreSQL 16,
    monitoring-stats 28.2.2), and clock_timestamp() does not stop there. So the age is read by the statement that takes that
    snapshot: a figure that is slow to read in between (pg_database_size walks the database's files) is not added to it."""
    client, ctx, git, kube, validator, keys = world
    slow_seconds = 2.0

    def slow_size(conn, cursor, statement, parameters, context, executemany):
        if "pg_database_size" in statement:
            time.sleep(slow_seconds)

    event.listen(ctx.db.engine, "before_cursor_execute", slow_size)
    try:
        with open_transaction():
            age = oldest_transaction(client, keys)
    finally:
        event.remove(ctx.db.engine, "before_cursor_execute", slow_size)
    assert 0 <= age < slow_seconds


def test_the_kpis_cover_the_last_30_days(world):
    """#311: "30 days · {instance}". A request synced 31 days ago is outside each delivery KPI; one synced now is inside."""
    client, ctx, git, kube, validator, keys = world
    old = create(client, keys, "payments-dev")
    run_jobs(ctx)
    new = create(client, keys, "ledger-dev")
    run_jobs(ctx)
    with ctx.db.session() as s:
        s.execute(text("UPDATE change_requests SET created_at = now() - interval '31 days 5 minutes', "
                       "finished_at = now() - interval '31 days', merged_at = now() - interval '31 days', status = 'sync_failed' "
                       "WHERE request_id = :r"), {"r": old["requestId"]})
        s.execute(text("UPDATE change_requests SET created_at = finished_at - interval '2 minutes' WHERE request_id = :r"),
                  {"r": new["requestId"]})
    body = client.get("/api/v1/admin/kpi", headers=auth(keys, "opal", **OPAL)).json()
    assert body["window"]["days"] == 30
    k = {row["id"]: row for row in body["kpis"]}
    assert k["lead-time-auto-p90"]["samples"] == 1 and k["lead-time-auto-p90"]["value"] == pytest.approx(120, abs=1)
    assert k["change-failure-rate"]["samples"] == 1 and k["change-failure-rate"]["value"] == 0.0, \
        "the failure merged 31 days ago is outside the window"
    assert k["auto-approval-rate"]["samples"] == 1


def test_the_approval_turnaround_is_the_wait_for_people_not_for_a_retry(world):
    """#889: a :retry of a failed request moves approved_at; the turnaround is the time to people's decision."""
    client, ctx, git, kube, validator, keys = world
    human = create(client, keys, "ledger-dev", tier="large")
    assert client.post(f"/api/v1/requests/{human['requestId']}:approve", json={}, headers=auth(keys, "amy", **AMY)).status_code == 200
    with ctx.db.session() as s:
        s.execute(text("UPDATE change_requests SET created_at = created_at - interval '1 hour' WHERE request_id = :r"),
                  {"r": human["requestId"]})
        s.execute(text("UPDATE request_events SET at = (SELECT created_at + interval '1 hour' FROM change_requests WHERE request_id = :r) "
                       "WHERE request_id = :r AND event = 'approved'"), {"r": human["requestId"]})
        # The pull request failed; a day later an operator retries it.
        s.execute(text("UPDATE change_requests SET status = 'failed' WHERE request_id = :r"), {"r": human["requestId"]})
        s.execute(text("DELETE FROM jobs WHERE request_id = :r"), {"r": human["requestId"]})
    assert client.post(f"/api/v1/requests/{human['requestId']}:retry", json={}, headers=auth(keys, "opal", **OPAL)).status_code == 200
    with ctx.db.session() as s:
        s.execute(text("UPDATE change_requests SET approved_at = created_at + interval '25 hours' WHERE request_id = :r"),
                  {"r": human["requestId"]})
    k = kpis(client, keys)
    for key in ("approval-turnaround-p50", "approval-turnaround-p90"):
        assert k[key]["value"] == pytest.approx(3600, abs=1), "the retry's time is not approval turnaround"


def test_no_approval_required_is_neither_people_nor_an_approval_policy(world):
    client, ctx, _, _, _, keys = world
    req = create(client, keys, "payments-dev")
    run_jobs(ctx)
    with ctx.db.session() as s:
        s.execute(text("""UPDATE change_requests SET requirement=jsonb_set(requirement, '{auto}', '"none-required"')
                          WHERE request_id=:r"""), {"r": req["requestId"]})
    rows = kpis(client, keys)
    for name in ("lead-time-auto-p90", "lead-time-approved-p90"):
        assert rows[name]["samples"] == 0 and rows[name]["value"] is None
    report = client.get("/api/v1/reports/namespaces", headers=auth(keys, "opal", **OPAL)).json()
    assert report["byApproval"] == {"none-required": 1}


def test_database_outage_accounts_for_all_components(world, monkeypatch):
    _, ctx, *_ = world
    def offline():
        raise RuntimeError("offline")
    monkeypatch.setattr(ctx.db, "session", offline)
    body = kpi_mod.kpi_report(ctx)
    assert [c["component"] for c in body["components"]] == ["api"]
    absent = {item["component"]: item["reason"] for item in body["absentComponents"]}
    assert set(absent) == {"worker", "capacity"}, "each component with no process in `components` is listed (docs/17)"
    assert absent["worker"] == "the database did not answer" and "not a process of this build" in absent["capacity"]


def test_failure_before_merge_counts_against_the_windows_merges(world):
    """docs/17: "Requests in failed, sync_failed or reverted, divided by requests with merged_at". `failed` is always before a
    merge (core/lifecycle.py: approved or pr_open, pr_failed), so a rate of the merged requests alone never counts one."""
    client, ctx, _, _, _, keys = world
    create(client, keys, "payments-dev")
    run_jobs(ctx)
    failed = create(client, keys, "orders-dev")
    with ctx.db.session() as s:
        # A minute ago, not now(): the window ends at the API's clock, and the database's may be ahead of it.
        s.execute(text("""UPDATE change_requests SET status='failed', finished_at=now() - interval '1 minute'
                          WHERE request_id=:rid"""), {"rid": failed["requestId"]})
        assert s.execute(text("SELECT merged_at FROM change_requests WHERE request_id=:rid"),
                         {"rid": failed["requestId"]}).scalar() is None
    k = kpis(client, keys)["change-failure-rate"]
    assert (k["samples"], k["value"]) == (1, 1.0), "one merge in the window, and one request that failed before any merge"


def test_approval_window_uses_decision_time_including_only_the_lower_boundary(world):
    from datetime import datetime, timedelta, timezone
    client, ctx, _, _, _, keys = world
    until = datetime(2026, 12, 1, tzinfo=timezone.utc)
    since = until - timedelta(days=30)
    req = create(client, keys, "ledger-dev", tier="large")
    assert client.post(f"/api/v1/requests/{req['requestId']}:approve", json={},
                       headers=auth(keys, "amy", **AMY)).status_code == 200
    with ctx.db.session() as s:
        for at, expected in ((since, 1), (until, 0), (since - timedelta(seconds=1), 0)):
            s.execute(text("UPDATE change_requests SET created_at=:submitted WHERE request_id=:rid"),
                      {"submitted": at - timedelta(hours=1), "rid": req["requestId"]})
            s.execute(text("UPDATE request_events SET at=:at WHERE request_id=:rid AND event='approved'"),
                      {"at": at, "rid": req["requestId"]})
            rows = kpi_mod.database_kpis(s, ctx.cfg.approvals.defaults["group"], since, until)
            for row in rows:
                if row["id"].startswith("approval-turnaround"):
                    assert row["samples"] == expected and row["value"] == (3600 if expected else None)
