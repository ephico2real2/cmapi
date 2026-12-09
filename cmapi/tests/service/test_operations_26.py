"""Story #26, criterion 3: "Built-in cluster-onboard, rebuild-verify, reconcile and tier re-render operations report progress,
survive retries and honor approvals; optional workflow engines are not required."

The built-in engine (core/operations.py) runs each template's steps (cmapi/ops) in the worker, with their state in PostgreSQL:
nothing here runs Argo Workflows or Tekton. Each test drives the API and the worker's jobs end to end with the suite's fakes.
"""
from __future__ import annotations

import shutil
import uuid

import pytest
import yaml
from sqlalchemy import select, text, update

from cmapi.core.db.models import ChangeRequestRow, JobRow, OperationRow
from cmapi.core.db.repo import JobRepo, SwitchRepo, utcnow
from cmapi.core.git.workspace import BRANCH_PREFIX
from cmapi.jobs import HANDLERS
from conftest import build_world
from test_flow import AMY, NS, OLA, OPAL, auth, run_jobs
from test_review_h_tools_migrate import empty_schema, migrate  # noqa: F401  (empty_schema is a fixture)

URL = "/api/v1/operations"
ADMIN = dict(roles=["cmapi-admin"], groups=["/cmapi/app-cmapi-rbac-admin"])
VIEWER = dict(roles=["cmapi-viewer"], groups=[])
SMALL_CPU = "8"                     # the nonprod catalog's tier small (examples/instances/nonprod/tiers.yaml)


def created(world, name: str) -> None:
    """A namespace on tier small, created, merged and synced (auto-approved in dev)."""
    client, ctx, git, kube, validator, keys = world
    r = client.post("/api/v1/clusters/CRC/namespaces", json={**NS, "namespace": name}, headers=auth(keys, "ola", **OLA))
    assert r.status_code == 202, r.text
    run_jobs(ctx)
    assert client.get(f"/api/v1/requests/{r.json()['requestId']}", headers=auth(keys, "ola", **OLA)).json()["status"] == "synced"


def outdated(world, name: str, cpu: str, used_cpu: str | None = None) -> None:
    """Git and the cluster hold <ns>-quota as an older catalog rendered it: requests.cpu `cpu` and another tier hash. The watch
    cache is relisted, and from then on follows each apply as a watch event (FakeKube.live_watch), so the read that ends each
    request of the run sees what the delivery applied. `used_cpu`: what the namespace's pods request now."""
    client, ctx, git, kube, validator, keys = world
    kube.live_watch = True
    path = f"clusters/CRC/namespaces/{name}/resourcequota-{name}-quota.yaml"
    rq = yaml.safe_load(git.branches["main"][path])
    rq["spec"]["hard"]["requests.cpu"] = cpu
    rq["metadata"]["annotations"]["cmapi.net/tier-hash"] = "0123456789ab"
    git.branches["main"][path] = yaml.safe_dump(rq, sort_keys=False)
    git._sha("main")
    live = kube.apply(rq)
    if used_cpu is not None:
        live["status"]["used"]["requests.cpu"] = used_cpu
    ctx.registry.cache("CRC")._list("Namespace")
    ctx.registry.cache("CRC")._list("ResourceQuota")


def start(world, template: str, parameters: dict, who=("opal", OPAL), key: str | None = None):
    client, ctx, git, kube, validator, keys = world
    headers = auth(keys, who[0], **who[1])
    if key:
        headers["Idempotency-Key"] = key
    return client.post(URL, json={"template": template, "parameters": parameters}, headers=headers)


def get(world, op_id: str, who=("opal", OPAL)) -> dict:
    client, ctx, git, kube, validator, keys = world
    r = client.get(f"{URL}/{op_id}", headers=auth(keys, who[0], **who[1]))
    assert r.status_code == 200, r.text
    return r.json()


def polls_due(ctx) -> None:
    """Make the waiting steps' next polls due now, as the 30 seconds of a poll would."""
    with ctx.db.session() as s:
        s.execute(update(JobRow).where(JobRow.kind == "operation_step", JobRow.done_at.is_(None)).values(run_after=utcnow()))


def drive(ctx, rounds: int = 6) -> None:
    for _ in range(rounds):
        polls_due(ctx)
        if not run_jobs(ctx, limit=50):
            break


def rows_of(view: dict, step: str) -> list[dict]:
    return [r for r in view["steps"] if r["step"] == step]


# --------------------------------------------------------------------------- tiers-rerender


def test_tiers_rerender_reports_progress_and_honours_the_approval_rules(world):
    """Two outdated namespaces: one whose re-render raises its quota by 300% (quotaIncreasePct > 100 adds approver-platform),
    one by 33% (a change needs no approval in dev). One current namespace is not selected. The run waits on the first until a
    platform approver approves it; the person who started the run is its requester and is recorded with the step's client."""
    client, ctx, git, kube, validator, keys = world
    for name in ("big-raise", "small-raise", "current"):
        created(world, name)
    outdated(world, "big-raise", "2")
    outdated(world, "small-raise", "6")

    r = start(world, "tiers-rerender", {"tier": "small", "environments": ["dev"]})
    assert r.status_code == 202, r.text
    op = r.json()
    assert op["phase"] == "Running" and op["engine"] == "builtin" and op["startedBy"] == "opal"
    assert op["parameters"] == {"tier": "small", "environments": ["dev"], "batchSize": 20, "maxOpenPerCluster": 5}
    assert [(s["step"], s["phase"]) for s in op["steps"]] == [("select-outdated", "Running")]
    op_id = op["operationId"]

    drive(ctx)
    view = get(world, op_id)
    select_row = rows_of(view, "select-outdated")[0]
    assert select_row["phase"] == "Succeeded" and select_row["outputs"]["count"] == 2, select_row
    items = {r["item"]: r for r in rows_of(view, "rerender-namespace")}
    assert set(items) == {"CRC/big-raise", "CRC/small-raise"}
    # small-raise needed no approval and synced; big-raise waits for approver-platform.
    assert items["CRC/small-raise"]["phase"] == "Succeeded" and items["CRC/small-raise"]["outputs"]["outcome"] == "synced"
    waiting = items["CRC/big-raise"]
    assert waiting["phase"] == "Waiting" and waiting["outputs"]["outcome"] == "pending_approval", waiting
    assert view["phase"] == "Running" and view["progress"]["phases"] == {"Succeeded": 2, "Waiting": 1}

    rid = waiting["outputs"]["requestId"]
    req = client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "amy", **AMY)).json()
    assert req["status"] == "pending_approval" and req["reason"] == "operation:tiers-rerender"
    with ctx.db.session() as s:
        row = s.get(ChangeRequestRow, rid)
        # docs/02, rule 4: the request records the step's client and the person who started the run.
        assert (row.requester_username, row.requester_sub, row.requester_kind, row.requester_client) == \
            ("opal", "sub-opal", "service", "svc-cmapi-workflows")
        assert row.requester["submittedByClient"] == "svc-cmapi-workflows" and row.requester["automated"] is True

    drive(ctx)                         # nothing moves without the approval
    assert rows_of(get(world, op_id), "rerender-namespace")[0]["phase"] == "Waiting"
    r = client.post(f"/api/v1/requests/{rid}:approve", json={"comment": "catalog raise"}, headers=auth(keys, "amy", **AMY))
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    drive(ctx)
    view = get(world, op_id)
    assert view["phase"] == "Succeeded", view
    assert {r["item"]: r["phase"] for r in rows_of(view, "rerender-namespace")} == \
        {"CRC/big-raise": "Succeeded", "CRC/small-raise": "Succeeded"}
    assert view["report"]["steps"][1]["phases"] == {"Succeeded": 2}
    quota = yaml.safe_load(git.branches["main"]["clusters/CRC/namespaces/big-raise/resourcequota-big-raise-quota.yaml"])
    assert quota["spec"]["hard"]["requests.cpu"] == SMALL_CPU
    assert quota["metadata"]["annotations"]["cmapi.net/tier-hash"] != "0123456789ab"


def test_a_decrease_below_current_use_is_skipped_and_listed(world):
    """docs/02: "a decrease below current use is skipped and listed in the operation report"."""
    client, ctx, git, kube, validator, keys = world
    created(world, "busy")
    outdated(world, "busy", "16", used_cpu="12")      # the catalog's 8 is below the 12 cores its pods request
    op_id = start(world, "tiers-rerender", {"tier": "small", "environments": ["dev"]}).json()["operationId"]
    drive(ctx)
    view = get(world, op_id)
    row = rows_of(view, "rerender-namespace")[0]
    assert row["phase"] == "Skipped" and row["outputs"]["outcome"] == "below-use" and row["outputs"]["keys"] == ["requests.cpu"]
    assert view["phase"] == "Succeeded"
    assert view["report"]["steps"][1]["items"][0]["outcome"] == "below-use"
    with ctx.db.session() as s:
        assert s.scalar(select(ChangeRequestRow.request_id).where(ChangeRequestRow.reason == "operation:tiers-rerender")) is None


def test_a_rejected_request_is_reported_and_the_run_goes_on(world):
    client, ctx, git, kube, validator, keys = world
    created(world, "big-raise")
    outdated(world, "big-raise", "2")
    op_id = start(world, "tiers-rerender", {"tier": "small", "environments": ["dev"]}).json()["operationId"]
    drive(ctx)
    rid = rows_of(get(world, op_id), "rerender-namespace")[0]["outputs"]["requestId"]
    r = client.post(f"/api/v1/requests/{rid}:reject", json={"comment": "not now"}, headers=auth(keys, "amy", **AMY))
    assert r.status_code == 200, r.text
    drive(ctx)
    view = get(world, op_id)
    row = rows_of(view, "rerender-namespace")[0]
    assert row["phase"] == "Skipped" and row["outputs"]["outcome"] == "rejected"
    assert view["phase"] == "Succeeded" and view["report"]["steps"][1]["items"][0]["requestId"] == rid


def test_a_step_that_fails_is_retried_with_backoff_and_then_succeeds(world):
    """The template's retry block: the Git host down when the step reads the folder is a 502, retried; the row shows the
    attempt and the error, and the run carries on once the host answers."""
    client, ctx, git, kube, validator, keys = world
    created(world, "small-raise")
    outdated(world, "small-raise", "6")
    op_id = start(world, "tiers-rerender", {"tier": "small", "environments": ["dev"]}).json()["operationId"]
    assert run_jobs(ctx, limit=1) == ["operation_step"]     # select-outdated, which queues the item's step
    git.down = True
    polls_due(ctx)
    run_jobs(ctx)
    row = rows_of(get(world, op_id), "rerender-namespace")[0]
    assert row["phase"] == "Waiting" and row["attempts"] == 1 and "git-unavailable" in row["lastError"], row
    with ctx.db.session() as s:
        job = s.scalars(select(JobRow).where(JobRow.kind == "operation_step", JobRow.done_at.is_(None))).one()
        assert 25 <= (job.run_after - utcnow()).total_seconds() <= 31      # backoff 30s, the first retry
    git.down = False
    drive(ctx)
    view = get(world, op_id)
    assert view["phase"] == "Succeeded" and rows_of(view, "rerender-namespace")[0]["attempts"] == 1


def test_a_step_out_of_retries_fails_the_run(world):
    client, ctx, git, kube, validator, keys = world
    created(world, "small-raise")
    outdated(world, "small-raise", "6")
    op_id = start(world, "tiers-rerender", {"tier": "small", "environments": ["dev"]}).json()["operationId"]
    assert run_jobs(ctx, limit=1) == ["operation_step"]
    git.down = True
    drive(ctx, rounds=8)
    view = get(world, op_id)
    row = rows_of(view, "rerender-namespace")[0]
    # limit 3: "the maximum number of total attempts will be limit + 1" (Argo Workflows, RetryStrategy.Limit)
    assert row["phase"] == "Failed" and row["attempts"] == 4 and row["lastError"].startswith("after 4 attempts"), row
    assert view["phase"] == "Failed" and view["report"]["steps"][1]["items"][0]["phase"] == "Failed"


def test_a_worker_that_dies_mid_step_leaves_the_step_to_the_next_worker_and_one_request_is_opened(world):
    """A worker claims the step's job, opens the request, and dies before its transaction commits. Its lease runs out, another
    worker claims the same job, and the step runs again from what was committed: one request, never two."""
    client, ctx, git, kube, validator, keys = world
    created(world, "small-raise")
    outdated(world, "small-raise", "6")
    op_id = start(world, "tiers-rerender", {"tier": "small", "environments": ["dev"]}).json()["operationId"]
    assert run_jobs(ctx, limit=1) == ["operation_step"]     # select-outdated, which queues the item's step
    with ctx.db.session() as s:
        job = JobRepo(s).claim("worker-that-dies", lease_seconds=300)
        assert job.kind == "operation_step" and job.payload["step"] == "rerender-namespace"
        job_id = job.job_id
    s = ctx.db._sessions()
    try:
        handled = s.get(JobRow, job_id)
        HANDLERS["operation_step"](ctx, s, handled)
        assert s.scalar(select(ChangeRequestRow.request_id).where(ChangeRequestRow.reason == "operation:tiers-rerender"))
    finally:
        s.rollback()                                  # the pod dies: nothing of that transaction is committed
        s.close()
    view = get(world, op_id)
    assert rows_of(view, "rerender-namespace")[0]["phase"] == "Running" and view["phase"] == "Running"
    assert run_jobs(ctx) == []                        # the dead worker's lease still holds the job
    with ctx.db.session() as s:
        s.execute(update(JobRow).where(JobRow.job_id == job_id).values(locked_until=text("now() - interval '1 second'")))
    drive(ctx)
    view = get(world, op_id)
    assert view["phase"] == "Succeeded", view
    with ctx.db.session() as s:
        opened = list(s.scalars(select(ChangeRequestRow).where(ChangeRequestRow.reason == "operation:tiers-rerender")))
        assert len(opened) == 1 and opened[0].status == "synced"
        assert s.get(JobRow, job_id).attempts == 2


def test_batch_size_and_cancel(world):
    """batchSize 1: one request open at a time, the next item Pending. A cancel stops the Pending and Waiting rows at once,
    ends the run Stopped, and leaves the request that a step opened to its own lifecycle."""
    client, ctx, git, kube, validator, keys = world
    for name in ("raise-a", "raise-b"):
        created(world, name)
        outdated(world, name, "2")
    op_id = start(world, "tiers-rerender", {"tier": "small", "environments": ["dev"], "batchSize": 1}).json()["operationId"]
    drive(ctx)
    items = {r["item"]: r for r in rows_of(get(world, op_id), "rerender-namespace")}
    assert items["CRC/raise-a"]["phase"] == "Waiting" and items["CRC/raise-b"]["phase"] == "Pending"
    rid = items["CRC/raise-a"]["outputs"]["requestId"]

    r = client.post(f"{URL}/{op_id}:cancel", headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["phase"] == "Stopped" and view["cancelRequestedBy"] == "opal"
    assert {r["item"]: r["phase"] for r in rows_of(view, "rerender-namespace")} == {"CRC/raise-a": "Stopped",
                                                                                     "CRC/raise-b": "Stopped"}
    assert {i["item"]: i["requestId"] for i in view["report"]["steps"][1]["items"]} == {"CRC/raise-a": rid, "CRC/raise-b": None}
    assert client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "amy", **AMY)).json()["status"] == "pending_approval"
    drive(ctx)
    assert get(world, op_id)["phase"] == "Stopped"
    again = client.post(f"{URL}/{op_id}:cancel", headers=auth(keys, "opal", **OPAL))
    assert again.status_code == 409 and again.json()["code"] == "invalid-transition"


# --------------------------------------------------------------------------- the API


def test_operations_run_is_needed_to_start_read_and_cancel(world):
    client, ctx, git, kube, validator, keys = world
    body = {"template": "tiers-rerender", "parameters": {"tier": "small", "environments": ["dev"]}}
    r = client.post(URL, json=body, headers=auth(keys, "ola", **OLA))      # cmapi-requester holds no operations:run
    assert r.status_code == 403 and r.json()["code"] == "forbidden", r.text
    assert client.get(URL, headers=auth(keys, "vi", **VIEWER)).status_code == 403
    op_id = start(world, "tiers-rerender", {"tier": "small", "environments": ["dev"]}).json()["operationId"]
    assert client.get(f"{URL}/{op_id}", headers=auth(keys, "ola", **OLA)).status_code == 403
    assert client.post(f"{URL}/{op_id}:cancel", headers=auth(keys, "ola", **OLA)).status_code == 403
    listed = client.get(URL, headers=auth(keys, "opal", **OPAL)).json()
    assert "items" in listed, listed
    assert [i["operationId"] for i in listed["items"]] == [op_id] and listed["items"][0]["progress"]["total"] == 1
    assert client.get(f"{URL}/op-nope", headers=auth(keys, "opal", **OPAL)).json()["code"] == "object-not-found"
    # reconcile pauses auto-approval: it also needs approvals:pause, which an operator does not hold
    r = start(world, "reconcile", {})
    assert r.status_code == 403, r.text


def test_an_operator_limited_to_rnd_cannot_run_or_read_a_dev_operation(test_config, fresh_db, keys, monkeypatch, tmp_path):
    config = tmp_path / "config"
    shutil.copytree(test_config, config)
    (config / "authz-roles.yaml").write_text("roles:\n  cmapi-operator-rnd:\n    inherits: [cmapi-operator]\n"
                                             "    environments: [rnd]\n")
    with build_world(config, keys, monkeypatch) as w:
        client, ctx, git, kube, validator, keys = w
        rnd_op = dict(roles=["cmapi-operator-rnd"], groups=[])
        r = start(w, "tiers-rerender", {"tier": "small", "environments": ["dev"]}, who=("rio", rnd_op))
        assert r.status_code == 403 and r.json()["code"] == "environment-forbidden", r.text
        op_id = start(w, "tiers-rerender", {"tier": "small", "environments": ["dev"]}).json()["operationId"]
        assert client.get(f"{URL}/{op_id}", headers=auth(keys, "rio", **rnd_op)).status_code == 403
        assert client.get(URL, headers=auth(keys, "rio", **rnd_op)).json()["items"] == []


def test_refusals_at_start(world):
    client, ctx, git, kube, validator, keys = world
    r = start(world, "tier-rerender", {})
    assert r.status_code == 422 and r.json()["code"] == "operation-template-unknown" and "tiers-rerender" in r.json()["templates"]
    r = start(world, "tiers-rerender", {"tier": "small", "batchSize": 0, "colour": "red"})
    assert r.status_code == 422 and r.json()["code"] == "validation-failed"
    assert {e["field"] for e in r.json()["errors"]} == {"parameters.environments", "parameters.batchSize", "parameters.colour"}
    r = start(world, "tiers-rerender", {"tier": "small", "environments": ["qa"]})
    assert r.status_code == 422 and r.json()["code"] == "environment-not-served"
    r = start(world, "tiers-rerender", {"tier": "huge", "environments": ["dev"]})
    assert r.status_code == 422 and r.json()["code"] == "policy-violation"
    r = start(world, "rebuild-verify", {"cluster-id": "OCP_NOPE"})
    assert r.status_code == 404 and r.json()["code"] == "cluster-not-found"
    r = client.post(URL, json={"template": "reconcile"}, headers={"Authorization": auth(keys, "opal", **OPAL)["Authorization"]})
    assert r.status_code == 400 and r.json()["code"] == "idempotency-key-required"
    with ctx.db.session() as s:
        assert s.scalar(select(OperationRow.operation_id)) is None


def test_the_same_idempotency_key_returns_the_run_it_started(world):
    key = str(uuid.uuid4())
    first = start(world, "rebuild-verify", {"cluster-id": "CRC"}, key=key)
    assert first.status_code == 202, first.text
    again = start(world, "rebuild-verify", {"cluster-id": "CRC"}, key=key)
    assert again.status_code == 202 and again.json()["operationId"] == first.json()["operationId"]
    other = start(world, "rebuild-verify", {"cluster-id": "CRC", "parallelism": 2}, key=key)
    assert other.status_code == 409 and other.json()["code"] == "idempotency-replay"


def test_an_engine_with_no_adapter_is_503_and_reads_still_answer(test_config, fresh_db, keys, monkeypatch, tmp_path):
    """docs/02: "If the configured engine is unreachable at startup, cmapi starts anyway and stays ready. POST
    /api/v1/operations returns 503 operations-engine-unavailable until the engine comes back." This build has no Argo
    Workflows adapter, so that engine is never available."""
    config = tmp_path / "config"
    shutil.copytree(test_config, config)
    (config / "integrations.yaml").write_text((config / "integrations.yaml").read_text()
                                              + "operations:\n  engine: argo-workflows\n")
    with build_world(config, keys, monkeypatch) as w:
        client, ctx, git, kube, validator, keys = w
        assert client.get("/readyz").status_code == 200
        r = start(w, "rebuild-verify", {"cluster-id": "CRC"})
        assert r.status_code == 503 and r.json()["code"] == "operations-engine-unavailable", r.text
        assert client.get(URL, headers=auth(keys, "opal", **OPAL)).status_code == 200


def test_an_engine_that_integrations_cannot_hold_stops_the_start(tmp_path):
    from cmapi.core.operations import OperationsSettings
    with pytest.raises(ValueError, match="operations.engine"):
        OperationsSettings.from_integrations({"operations": {"engine": "airflow"}})
    with pytest.raises(ValueError, match="maxConcurrentSteps"):
        OperationsSettings.from_integrations({"operations": {"builtin": {"maxConcurrentSteps": 0}}})


def test_max_concurrent_steps_holds_the_steps_of_every_run(test_config, fresh_db, keys, monkeypatch, tmp_path):
    """integrations.yaml operations.builtin.maxConcurrentSteps: 1. Two runs started together: the second's first step stays
    Pending until the first run's step ends, so operations never fill the queue ahead of the request jobs."""
    config = tmp_path / "config"
    shutil.copytree(test_config, config)
    (config / "integrations.yaml").write_text((config / "integrations.yaml").read_text()
                                              + "operations:\n  builtin:\n    maxConcurrentSteps: 1\n")
    with build_world(config, keys, monkeypatch) as w:
        client, ctx, git, kube, validator, keys = w
        one = start(w, "rebuild-verify", {"cluster-id": "CRC"}).json()
        two = start(w, "rebuild-verify", {"cluster-id": "CRC"}).json()
        assert one["steps"][0]["phase"] == "Running" and two["steps"][0]["phase"] == "Pending"
        drive(ctx)
        assert get(w, one["operationId"])["phase"] == "Succeeded" and get(w, two["operationId"])["phase"] == "Succeeded"


# --------------------------------------------------------------------------- rebuild-verify, reconcile, cluster-onboard


def test_rebuild_verify_reads_every_folder_against_the_cluster_and_reports_drift(world):
    client, ctx, git, kube, validator, keys = world
    for name in ("kept", "drifted"):
        created(world, name)
    live = kube.objects[("Namespace", "", "drifted")]
    live["metadata"]["labels"] = {**live["metadata"]["labels"], "cmapi.net/team": "someone-else"}
    ctx.registry.cache("CRC")._list("Namespace")
    applied = list(kube.applied)
    op_id = start(world, "rebuild-verify", {"cluster-id": "CRC"}).json()["operationId"]
    drive(ctx)
    view = get(world, op_id)
    assert view["phase"] == "Succeeded", [(r["item"], r["lastError"]) for r in view["steps"]]
    rows = {r["item"]: r for r in rows_of(view, "verify-namespace")}
    assert rows["kept"]["outputs"]["outcome"] == "match"
    assert rows["drifted"]["outputs"]["outcome"] == "drift" and rows["drifted"]["outputs"]["differenceCount"] == 1
    assert rows["drifted"]["outputs"]["differences"][0]["field"] == "label cmapi.net/team"
    assert [i["item"] for i in view["report"]["steps"][1]["items"]] == ["drifted"]
    assert kube.applied == applied                    # read-only


def test_reconcile_pauses_auto_approval_and_reports_a_branch_it_cannot_prove(world):
    """The suite's FakeGit cannot read a commit's author and trailers, as the Gitea stand-in cannot: the branch is reported
    and not rebuilt (#762), the run fails, and auto-approval stays paused. The rebuild itself: test_reconcile_rebuild_762."""
    client, ctx, git, kube, validator, keys = world
    orphan = f"{BRANCH_PREFIX}CRC/req-20990101-0001"
    git.branches[orphan] = dict(git.branches["main"])
    git._sha(orphan)
    op_id = start(world, "reconcile", {}, who=("adam", ADMIN)).json()["operationId"]
    drive(ctx)
    view = get(world, op_id, who=("adam", ADMIN))
    phases = {(r["step"], r["item"]): r["phase"] for r in view["steps"]}
    assert phases == {("pause-auto-approval", ""): "Succeeded", ("find-unrecorded", ""): "Succeeded",
                      ("rebuild-requests", orphan): "Failed"}
    found = rows_of(view, "find-unrecorded")[0]["outputs"]["unrecorded"]
    assert [f["requestId"] for f in found] == ["req-20990101-0001"]
    rebuilt = rows_of(view, "rebuild-requests")[0]["outputs"]
    assert rebuilt["outcome"] == "unreadable" and "not rebuilt" in rebuilt["note"] and view["phase"] == "Failed"
    with ctx.db.session() as s:
        assert s.get(ChangeRequestRow, "req-20990101-0001") is None
    with ctx.db.session() as s:
        assert SwitchRepo(s).value("auto-approval")["paused"] is True
    # an operator, not an admin, cannot read a run of the whole instance only when the grant is limited; opal's is not
    assert client.get(f"{URL}/{op_id}", headers=auth(keys, "opal", **OPAL)).status_code == 200


def test_reconcile_with_nothing_unrecorded_succeeds(world):
    client, ctx, git, kube, validator, keys = world
    op_id = start(world, "reconcile", {}, who=("adam", ADMIN)).json()["operationId"]
    drive(ctx)
    assert get(world, op_id, who=("adam", ADMIN))["phase"] == "Succeeded"


def test_cluster_onboard_with_the_smoke_test_enabled_and_no_metadata_names_each_key(test_config, fresh_db, keys, monkeypatch,
                                                                                    tmp_path):
    """CRC is imported and named by clusters.yaml: wait-import and preflight pass, propose-registry and wait-request are
    skipped. The smoke test is enabled with no labels or annotations, so its create is refused as a person's create without
    the instance's required keys would be, each key named, and nothing is opened (#765); cleanup, the exit step, finds
    nothing to remove. With it off, the default, the step is Skipped (test_cluster_onboard_smoke_765.py). The suite's instance
    reads no usage and delivers by apply, so preflight's retention and root Application checks do not apply, each with its
    reason (#763)."""
    config = tmp_path / "config"
    shutil.copytree(test_config, config)
    raw = yaml.safe_load((config / "integrations.yaml").read_text())
    raw["operations"] = {"engine": "builtin", "smokeTest": {"enabled": True}}
    (config / "integrations.yaml").write_text(yaml.safe_dump(raw))
    with build_world(config, keys, monkeypatch) as world:
        client, ctx, git, kube, validator, keys = world
        op_id = start(world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
        drive(ctx)
        view = get(world, op_id)
        phases = {r["step"]: r["phase"] for r in view["steps"]}
        assert phases == {"wait-import": "Succeeded", "preflight": "Succeeded", "propose-registry": "Skipped",
                          "wait-request": "Skipped", "smoke-test": "Failed", "cleanup": "Skipped"}, view["steps"]
        smoke = rows_of(view, "smoke-test")[0]["outputs"]
        assert smoke["outcome"] == "refused" and "422 policy-violation" in smoke["note"], smoke
        assert "label cmapi.net/team" in smoke["note"] and "annotation cmapi.net/team-dl" in smoke["note"]
        assert "integrations.yaml operations.smokeTest" in smoke["note"] and view["phase"] == "Failed"
        assert rows_of(view, "cleanup")[0]["outputs"]["outcome"] == "nothing"
        assert client.get("/api/v1/requests", headers=auth(keys, "opal", **OPAL)).json()["page"]["total"] == 0
        assert set(rows_of(view, "preflight")[0]["outputs"]["notApplicable"]) == {"thanosRetention", "rootApplication"}


def test_cluster_onboard_waits_for_an_import_that_is_not_there(world):
    """A cluster that no import Secret names yet: an unrestricted operator may start it, and wait-import waits."""
    client, ctx, git, kube, validator, keys = world
    op = start(world, "cluster-onboard", {"cluster-id": "OCP_NEW"})
    assert op.status_code == 202, op.text
    drive(ctx)
    row = rows_of(get(world, op.json()["operationId"]), "wait-import")[0]
    assert row["phase"] == "Waiting" and row["outputs"]["status"] == "not-imported"
    bad = start(world, "cluster-onboard", {"cluster-id": "not a cluster!"})
    assert bad.status_code == 422 and bad.json()["code"] == "validation-failed"


@pytest.mark.parametrize("cid", ["ocp-gf1", "OCP-GF1", "OCP.GF1", "A"])
def test_cluster_onboard_refuses_at_the_start_an_id_that_no_import_can_take(world, cid):
    """#891 (#1030, item 1; review of PR #1031): each is a label value the API server takes, and the registry refuses an import
    labelled with it, so wait-import would wait out its 24 hours. 422 at the start, with the form, and no run is recorded."""
    client, ctx, git, kube, validator, keys = world
    r = start(world, "cluster-onboard", {"cluster-id": cid})
    assert (r.status_code, r.json()["code"]) == (422, "validation-failed"), r.text
    assert r.json()["errors"][0]["field"] == "parameters.cluster-id" and "OCP_GF1" in r.json()["errors"][0]["message"]
    with ctx.db.session() as s:
        assert s.scalar(select(OperationRow.operation_id)) is None


@pytest.mark.parametrize("cid", ["QA_", "OCP_"])
@pytest.mark.parametrize("source", ["hub", "directory"])
def test_cluster_onboard_refuses_an_id_ending_in_underscore_whatever_the_import_source(world, monkeypatch, source, cid):
    """#1030: a label value "must begin and end with an alphanumeric character", so the pattern no longer takes an ID that
    ends in `_`. PR #1031 refused one only on the hub, where no import Secret can carry it. A directory import (YAML, no API
    server) can carry it, but the registry now refuses that import too, so the run would wait 24 hours there as well: 422 at
    the start from either source, with the form of a cluster ID, and no run recorded."""
    from unittest.mock import Mock

    from cmapi.core.registry import CLUSTER_ID_FORM, DirImportSource, HubImportSource

    client, ctx, git, kube, validator, keys = world
    monkeypatch.setattr(ctx.registry, "source", Mock(spec=HubImportSource if source == "hub" else DirImportSource))
    r = start(world, "cluster-onboard", {"cluster-id": cid})
    assert (r.status_code, r.json()["code"]) == (422, "validation-failed"), r.text
    assert r.json()["errors"] == [{"field": "parameters.cluster-id", "code": "invalid_value", "message": CLUSTER_ID_FORM}]
    with ctx.db.session() as s:
        assert s.scalar(select(OperationRow.operation_id)) is None


# --------------------------------------------------------------------------- migration 0013


def test_0013_roundtrip_and_its_constraints(empty_schema):  # noqa: F811
    """0013 makes the two tables with the constraints the engine relies on, and its downgrade drops them, leaving 0012."""
    import psycopg

    def run(*args):
        proc = migrate(empty_schema, *args)
        output = proc.communicate()[0]
        assert proc.returncode == 0, output[-1500:]

    run("0013")
    row = ("INSERT INTO operations (operation_id, template, parameters, engine, run_name, phase, started_by_sub, started_by, "
           "finished_at, idempotency_key, idempotency_fingerprint) VALUES (%s, 't', '{}', 'builtin', %s, %s, 's', '{}', %s, %s, %s)")
    with psycopg.connect(empty_schema, autocommit=True) as conn:
        conn.execute(row, ("op-1", "op-1", "Running", None, "k", "f"))
        for bad in (("op-2", "op-2", "Done", None, None, None),                    # ck_op_phase
                    ("op-3", "op-3", "Succeeded", None, None, None),               # ck_op_finished: a final run has finished_at
                    ("op-4", "op-4", "Running", None, "k", None),                  # ck_op_idempotency
                    ("op-5", "op-5", "Running", None, "k", "g")):                  # uq_op_idempotency: one run per key and caller
            with pytest.raises(psycopg.errors.IntegrityError):
                conn.execute(row, bad)
        step = "INSERT INTO operation_steps (operation_id, step, item, phase, finished_at) VALUES (%s, 'a', %s, %s, %s)"
        conn.execute(step, ("op-1", "", "Waiting", None))
        for bad in (("op-1", "", "Pending", None),                                 # the primary key: one row per step and item
                    ("op-1", "x", "Succeeded", None),                              # ck_opstep_finished
                    ("op-nope", "", "Pending", None)):                              # the run must exist
            with pytest.raises(psycopg.errors.IntegrityError):
                conn.execute(step, bad)
        run("0012", "--downgrade")
        assert conn.execute("SELECT to_regclass('operations'), to_regclass('operation_steps')").fetchone() == (None, None)
        assert conn.execute("SELECT to_regclass('capacity_snapshots')").fetchone() != (None,)
        run("head")
        assert conn.execute("SELECT count(*) FROM operations").fetchone() == (0,)


def test_cancel_during_step_suppresses_its_successor(world, monkeypatch):
    """Two DB sessions. Cancel commits while the worker holds the step row and has already read the run."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from cmapi.core.operations import StepResult
    from cmapi.ops import STEPS

    client, ctx, _, _, _, keys = world
    op_id = start(world, "rebuild-verify", {"cluster-id": "CRC"}).json()["operationId"]
    entered, resume = Event(), Event()

    def hold_first_step(sc):
        entered.set()
        assert resume.wait(10)
        return StepResult.done(items=[])

    monkeypatch.setitem(STEPS, ("rebuild-verify", "list-folders"), hold_first_step)
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(run_jobs, ctx, 1)
        try:
            assert entered.wait(10)
            cancelled = client.post(f"{URL}/{op_id}:cancel", headers=auth(keys, "opal", **OPAL))
            assert cancelled.status_code == 200, cancelled.text
        finally:
            resume.set()
        assert worker.result(timeout=10) == ["operation_step"]
    view = get(world, op_id)
    assert view["phase"] == "Stopped" and [row["step"] for row in view["steps"]] == ["list-folders"]


def test_reconcile_reports_a_branch_whose_name_is_longer_than_a_step_rows_key(world):
    """The review of #762: a fan-out item is part of the step row's key, 253 characters, and the item was the branch's name,
    which is as long as whoever pushed it made it. The INSERT of the row failed ("value too long"), and the engine's pass
    with it. The item of such a branch is its hash, and the row's inputs and outputs still name the branch."""
    client, ctx, git, kube, validator, keys = world
    branch = BRANCH_PREFIX + "CRC/" + "long/" * 60 + "req-20990101-0001"
    assert len(branch) > 253
    git.branches[branch] = dict(git.branches["main"])
    git._sha(branch)
    op_id = start(world, "reconcile", {}, who=("adam", ADMIN)).json()["operationId"]
    drive(ctx)
    view = get(world, op_id, who=("adam", ADMIN))
    [row] = rows_of(view, "rebuild-requests")
    assert row["phase"] == "Failed" and row["item"].startswith("branch:") and len(row["item"]) == 71, row
    assert row["outputs"]["outcome"] == "layout" and row["outputs"]["branch"] == branch
    assert view["phase"] == "Failed"
