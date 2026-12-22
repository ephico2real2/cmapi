"""#1221: the hold of a restore (a revert, a rebuild) follows the live quota.

A restore raises the namespace's quota to its target from whatever quota is live. Before #1221 its reservation stored the
increase that submit measured, and a revert whose target was live at submit held nothing. When the live quota dropped while
the revert waited for approval (the failed sync of the lowering landed at last), nothing counted the restore's new
increase: another request was answered `fits`, and the revert was approved, at 132 of 128 cores.

Now the row says `restore`, and each read counts `max(target - live, 0)` for it. A plan's hold keeps its stored amount.
The first two tests are the probe of the review of #1216 (workbench notes-1216-r1/test_after_submit_probe_1216.py)."""
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import psycopg
import pytest
import yaml

from cmapi.core.capacity_backend import CapacityHold, held
from cmapi.core.db.models import ChangeRequestRow
from cmapi.core.db.repo import RequestRepo
from cmapi.core.lifecycle import Event as E
from cmapi.worker import Worker
from test_capacity_reservations_62 import holds
from test_catalog_drift_710 import NAME, OWN, QUOTA_FILE, created, patch
from test_flow import AMY, OLA, OPAL, auth
from test_quota_list_bad_row_1159_1167 import load, seed
from test_review_h_tools_migrate import empty_schema, migrate  # noqa: F401 (fixture)
from test_revert_sizing import lowered_then_sync_failed, revert_once, view

GI = 2**30
QUOTA = ("ResourceQuota", NAME, OWN)
LARGE = {"requests.cpu": "32", "requests.memory": "64Gi"}


def revert_opened_while_large_is_live(world, *, then_small_syncs: bool = True) -> str:
    """Git holds small, the cluster still holds large (the lowering did not sync), another namespace commits 80 cores. The
    revert restores large: no increase, 112 of 128 cores. With `then_small_syncs` the lowering syncs afterwards, and the
    cluster shows small's 8 cores while the revert waits for approval. Returns the revert's request ID."""
    client, ctx, _, kube, _, keys = world
    low = lowered_then_sync_failed(world)
    small = kube.objects[QUOTA]
    kube.objects[QUOTA] = {**small, "spec": {"hard": LARGE}}
    seed(kube, "other", {"requests.cpu": "80"}, {})
    load(ctx)
    assert client.post(f"/api/v1/requests/{low}:revert", headers=auth(keys, "opal", **OPAL)).status_code == 200
    assert Worker(ctx, "w").run_one()
    [rid] = [e["note"] for e in view(world, low)["events"] if e["event"] == "revert_opened"]
    assert view(world, rid)["status"] == "pending_approval", view(world, rid)
    if then_small_syncs:
        kube.objects[QUOTA] = small
        load(ctx)
    return rid


def approve_until_decided(world, rid: str) -> list[tuple[str, int, str | None]]:
    """Each approver in turn while the request waits: who, the status code and the problem's code."""
    client, _, _, _, _, keys = world
    answers = []
    for who in ("amy", "pat", "pia"):
        if view(world, rid)["status"] != "pending_approval":
            break
        r = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, who, **AMY))
        answers.append((who, r.status_code, r.json().get("code")))
    return answers


# ---- the probe's two cases: they fail on main

def test_another_request_counts_the_increase_of_a_revert_that_waits(world):
    """88 cores are live. The revert will commit 24 more. A request for 20 more cores does not fit beside it: 132 of 128."""
    _, ctx, _, _, _, _ = world
    rid = revert_opened_while_large_is_live(world)
    [hold] = holds(ctx)
    assert (hold.request_id, hold.restore, hold.target_cpu, hold.target_memory) == (rid, True, 32, 64 * GI)
    assert (hold.cpu, hold.memory) == (0, 0), "the stored amount is the increase that submit checked: none"
    cap = ctx.pipeline.capacity.check("CRC", "dev", 20, 0, namespace="third")
    assert cap.status == "exceeded", (cap.status, cap.detail)
    assert cap.detail["reserved"] == {"cpu": 24.0, "memory": 48 * GI}
    assert cap.detail["cpu"] == round((80 + 8 + 24 + 20) / 128, 3)


def test_the_approval_of_a_revert_checks_its_increase_again(world):
    """Another namespace grows to 100 cores while the revert waits. Its approval would commit 132 of 128 cores."""
    _, ctx, _, kube, _, _ = world
    rid = revert_opened_while_large_is_live(world)
    seed(kube, "other", {"requests.cpu": "100"}, {})
    load(ctx)
    answers = approve_until_decided(world, rid)
    assert answers[-1][1:] == (422, "capacity-exceeded"), (answers, view(world, rid)["status"])
    assert view(world, rid)["status"] == "pending_approval"


# ---- the approval-time check (confirm)

def test_the_approval_of_a_revert_passes_while_its_new_increase_fits(world):
    """88 cores are live and the revert commits 24 more: 112 of 128. The hold counts it until the quota is live."""
    _, ctx, _, _, _, _ = world
    rid = revert_opened_while_large_is_live(world)
    answers = approve_until_decided(world, rid)
    assert answers[-1][1] == 200 and view(world, rid)["status"] == "approved", answers
    cap = ctx.pipeline.capacity.check("CRC", "dev", 0, 0)
    assert cap.detail["reserved"]["cpu"] == 24.0 and cap.detail["cpu"] == round(112 / 128, 3)


def test_a_revert_that_raises_nothing_is_approved_on_a_cluster_over_its_limit(world):
    """Large stays live, and another namespace grows to 100 cores: 132 of 128 already. The revert adds nothing to that, so
    its approval is not refused: as before #1221, when such a revert held nothing and was not checked at approval."""
    _, ctx, _, kube, _, _ = world
    rid = revert_opened_while_large_is_live(world, then_small_syncs=False)
    seed(kube, "other", {"requests.cpu": "100"}, {})
    load(ctx)
    answers = approve_until_decided(world, rid)
    assert answers[-1][1] == 200 and view(world, rid)["status"] == "approved", answers


# ---- the sum of the holds (held)

def row(*, restore: bool, cpu: int, memory: int = 0) -> SimpleNamespace:
    return SimpleNamespace(namespace="ns", cpu=Decimal(cpu), memory=memory, target_cpu=Decimal(32), target_memory=64 * GI,
                           restore=restore)


def live(cpu: int, memory: int) -> dict[str, dict[str, Decimal]]:
    return {"ns": {"cpu": Decimal(cpu), "memory": Decimal(memory)}}


def test_a_restore_counts_from_its_target_whatever_amount_it_stored():
    """The stored amount of a restore is submit's measure, or the estimate kept while the check answered unknown. Neither
    is counted: 0 stored counts 24 at a live 8, and 24 stored counts 16 at a live 16. At or above the target it counts 0."""
    assert held([row(restore=True, cpu=0)], live(8, 16 * GI)) == {"cpu": 24, "memory": 48 * GI}
    assert held([row(restore=True, cpu=24, memory=48 * GI)], live(16, 32 * GI)) == {"cpu": 16, "memory": 32 * GI}
    assert held([row(restore=True, cpu=24, memory=48 * GI)], live(32, 64 * GI)) == {"cpu": 0, "memory": 0}
    assert held([row(restore=True, cpu=24, memory=48 * GI)], live(40, 80 * GI)) == {"cpu": 0, "memory": 0}


def test_a_plan_counts_its_stored_amount_until_its_target_is_live():
    """A plan's increase is over Git's quota (#710), so the live quota does not size it: 24 at a live 4, 8 and 16."""
    plan = row(restore=False, cpu=24, memory=48 * GI)
    for cpu in (4, 8, 16):
        assert held([plan], live(cpu, 16 * GI)) == {"cpu": 24, "memory": 48 * GI}
    assert held([plan], live(32, 64 * GI)) == {"cpu": 0, "memory": 0}


def test_the_hold_of_a_plan_is_unchanged_when_the_live_quota_moves(world):
    """The control: payments-dev's change from small to large holds 24 cores over Git's 8. The row is no restore, and another
    request's check counts the 24 whether the cluster shows 4, 8 or 16 cores for the namespace."""
    _, ctx, _, kube, _, _ = world
    created(world)
    response = patch(world, {"tier": "large"}, dry_run=False)
    assert response.status_code == 202, response.text
    [hold] = holds(ctx)
    assert (hold.request_id, hold.cpu, hold.memory, hold.pods) == (response.json()["requestId"], 24, 48 * GI, 150)
    assert (hold.target_cpu, hold.target_memory) == (32, 64 * GI)
    assert getattr(hold, "restore", False) is False        # read so, the control also runs on a tree without the column
    for cpu in ("4", "8", "16"):
        kube.objects[QUOTA] = {**kube.objects[QUOTA], "spec": {"hard": {"requests.cpu": cpu, "requests.memory": "16Gi"}}}
        load(ctx)
        cap = ctx.pipeline.capacity.check("CRC", "dev", 0, 0, namespace="third")
        assert cap.detail["reserved"] == {"cpu": 24.0, "memory": 48 * GI}, (cpu, cap.detail)


# ---- fractional quantities (the review of #1221 by Codex gpt-6.3-astra, F1 and F2)

@pytest.mark.parametrize("resource,target,other", [
    ("requests.cpu", "31.9995", "96.001"),
    ("requests.memory", "68719476735.5", "274877906945"),
])
def test_fractional_restore_cannot_cross_the_limit(world, resource, target, other):
    """Reviewer 1's test. The restore's target is a fraction of a millicore, or of a byte, under large's. Rounded down as a
    plan's target is, it read 31.999 cores, and 96.001 + 31.999 was approved as exactly 128 while 128.0005 is committed."""
    _, ctx, _, kube, _, _ = world
    low = lowered_then_sync_failed(world)
    with ctx.db.session() as s:
        request = s.get(ChangeRequestRow, low)
        prev = dict(request.plan["prev"])
        quota = yaml.safe_load(prev[QUOTA_FILE])
        quota["spec"]["hard"][resource] = target
        prev[QUOTA_FILE] = yaml.safe_dump(quota, sort_keys=False)
        request.plan = {**request.plan, "prev": prev}
    rid = revert_once(world, low)
    assert rid
    assert view(world, rid)["status"] == "pending_approval"
    seed(kube, "other", {resource: other}, {})
    load(ctx)
    cap = ctx.pipeline.capacity.check("CRC", "dev", 0, 0, namespace="third")
    answers = approve_until_decided(world, rid)
    assert cap.status == "exceeded", cap.detail
    assert answers[-1][1:] == (422, "capacity-exceeded"), answers
    assert view(world, rid)["status"] == "pending_approval"


def test_a_restore_target_is_stored_rounded_up_and_counts_under_one_unit_once_live(world):
    """What rounding up costs: with the exact quota live (31.9995 cores, 64Gi less half a byte), the hold still counts the
    rounding, half a millicore and half a byte, until the request releases it. It never counts less than the restore raises."""
    _, ctx, _, _, _, _ = world
    created(world)
    rid = patch(world, {"labels": {"cmapi.net/cost-center": "cc-9000"}}, dry_run=False).json()["requestId"]
    cpu, memory = Decimal("31.9995"), Decimal("68719476735.5")
    with ctx.db.session() as s:
        ctx.pipeline.capacity.reserve(s, rid, "CRC", CapacityHold("restored", Decimal(0), Decimal(0), 0, cpu, memory, True),
                                      timedelta(hours=1))
    [hold] = holds(ctx)
    assert (hold.target_cpu, hold.target_memory) == (32, 64 * GI)
    exact = {"restored": {"cpu": cpu, "memory": memory}}
    assert held([hold], exact) == {"cpu": Decimal("0.0005"), "memory": Decimal("0.5")}
    assert held([hold], {"restored": {"cpu": Decimal(8), "memory": Decimal(16 * GI)}}) == {"cpu": 24, "memory": 48 * GI}


def test_fractional_restore_reservation_is_reported_rounded_up(world):
    """Reviewer 1's test. The live quota is 0.4 millicores and half a byte under the restore's target: the check counts
    that, so POST /capacity:check does not report 0 reserved."""
    client, ctx, _, kube, _, keys = world
    revert_opened_while_large_is_live(world, then_small_syncs=False)
    kube.objects[QUOTA] = {**kube.objects[QUOTA],
                           "spec": {"hard": {"requests.cpu": "31.9996", "requests.memory": "68719476735.5"}}}
    load(ctx)
    response = client.post("/api/v1/capacity:check", json={"clusterId": "CRC", "tier": "small"},
                           headers=auth(keys, "ola", **OLA))
    assert response.status_code == 200, response.text
    assert response.json()["reserved"] == {"cpu": 1, "memory": 1}


# ---- migration 0022

def test_0022_adds_restore_as_false_for_the_rows_held_and_the_downgrade_drops_it(empty_schema):  # noqa: F811
    def run(revision, *args):
        proc = migrate(empty_schema, revision, *args)
        output = proc.communicate()[0]
        assert proc.returncode == 0, output[-1500:]

    def columns(conn):
        return {name: (nullable, default) for name, nullable, default in conn.execute(
            "SELECT column_name, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_schema = 'mig' AND table_name = 'capacity_reservations'")}

    # As a pod of the release before writes a hold: it does not name the column.
    insert = ("INSERT INTO capacity_reservations (reservation_id, cluster_id, cpu, memory, pods, expires_at) "
              "VALUES (gen_random_uuid(), 'CRC', 24, 1024, 0, now() + interval '1 hour')")
    run("0021")
    with psycopg.connect(empty_schema, autocommit=True) as conn:
        assert "restore" not in columns(conn)
        conn.execute(insert)
    run("0022")
    with psycopg.connect(empty_schema, autocommit=True) as conn:
        assert columns(conn)["restore"] == ("NO", "false")
        conn.execute(insert)
        assert conn.execute("SELECT restore, cpu FROM capacity_reservations").fetchall() == [(False, 24), (False, 24)]
    run("0021", "--downgrade")
    with psycopg.connect(empty_schema, autocommit=True) as conn:
        assert "restore" not in columns(conn)
        assert conn.execute("SELECT count(*) FROM capacity_reservations").fetchone() == (2,)


# ---- :retry (reviewer 2 of #1221)

def test_a_retry_of_a_revert_sizes_its_increase_from_the_target_again(world):
    """failed releases the revert's hold, and :retry takes it again (ReservationRepo.reacquire) and checks it (`confirm`).
    The hold taken again must still be a restore's: large was live at submit, so the stored increase is 0, and counted as a
    plan's it would let the retry commit 132 of 128 cores. 80 + 8 + 24 = 112 fits; then the other namespace grows to 100."""
    client, ctx, _, kube, _, keys = world
    rid = revert_opened_while_large_is_live(world)
    answers = approve_until_decided(world, rid)
    assert answers[-1][1] == 200 and view(world, rid)["status"] == "approved", answers
    with ctx.db.session() as s:
        repo = RequestRepo(s)
        repo.move(repo.get(rid), E.PR_FAILED, "worker", "test")
    assert holds(ctx) == []
    seed(kube, "other", {"requests.cpu": "100"}, {})
    load(ctx)
    r = client.post(f"/api/v1/requests/{rid}:retry", headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 422 and r.json()["code"] == "capacity-exceeded", r.text
    assert view(world, rid)["status"] == "failed"
    seed(kube, "other", {"requests.cpu": "80"}, {})
    load(ctx)
    r = client.post(f"/api/v1/requests/{rid}:retry", headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    [hold] = holds(ctx)
    assert (hold.request_id, hold.restore, hold.cpu) == (rid, True, 0)
    assert ctx.pipeline.capacity.check("CRC", "dev", 0, 0).detail["reserved"]["cpu"] == 24.0
