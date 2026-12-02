"""Focused operation regressions of the review of PR #774 (reviewer 1, then reviewer 2). The engine tests exercise the ORM
identity map on SQLite and stub only scheduler I/O; the tests that take `world` or build_world run on PostgreSQL."""
from contextlib import nullcontext
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import JSON, MetaData, create_engine, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from cmapi import ops
from cmapi.core import operations as engine
from cmapi.core.approvals import ApprovalRules
from cmapi.core.authz import RolePolicy
from cmapi.core.db.models import ChangeRequestRow, JobRow, OperationRow, OperationStepRow
from cmapi.core.db.repo import fingerprint, utcnow
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.pipeline import folder_etag
from cmapi.core.ports import CapacityResult
from cmapi.routers import operations as api
from conftest import build_world
from test_flow import NS, OPAL, auth

STARTER = Identity("sub-opal", "opal", "user", "portal", employee_id="123", roles=frozenset(OPAL["roles"]))


@pytest.fixture
def runtime(monkeypatch):
    db = create_engine("sqlite://")
    schema = MetaData()
    for model in (OperationRow, OperationStepRow):
        table = model.__table__.to_metadata(schema)
        for col in table.columns:
            if isinstance(col.type, JSONB):
                col.type = JSON()
    schema.create_all(db)
    monkeypatch.setattr(engine, "lock_engine", lambda session: None)
    ctx = SimpleNamespace(operations=engine.Operations.from_integrations({"operations": {"builtin": {"maxConcurrentSteps": 1}}}),
                          registry=SimpleNamespace(clusters={"CRC": SimpleNamespace(environment="dev")}))
    with Session(db) as session:
        yield session, ctx
    db.dispose()


def run_row(op_id="op-one", template="rebuild-verify"):
    return OperationRow(operation_id=op_id, run_name=op_id, template=template, engine="builtin", phase="Running",
                        environments=["dev"], parameters={"cluster-id": "CRC", "parallelism": 2},
                        started_by_sub=STARTER.sub, started_by=STARTER.record())


def step_row(op_id, step, phase, item=""):
    return OperationStepRow(operation_id=op_id, step=step, phase=phase, item=item, cluster_id="", attempts=0,
                            finished_at=utcnow() if phase == "Succeeded" else None)


def job_for(row):
    return JobRow(kind=engine.STEP_JOB, payload={"operationId": row.operation_id, "step": row.step, "item": row.item})


def test_advance_observes_a_cancel_recorded_after_worker_loaded_run(runtime):
    session, ctx = runtime
    run = run_row()
    session.add_all([run, step_row(run.operation_id, "list-folders", "Succeeded")])
    session.commit()
    session.refresh(run)  # the worker loaded every column before entering its step function
    # Database state of the cancel transaction at the instant the worker acquires the lock.
    session.execute(update(OperationRow).values(cancel_requested_at=utcnow(), cancel_requested_by="opal")
                    .execution_options(synchronize_session=False))
    assert run.cancel_requested_at is None
    engine.advance(session, ctx.operations.builtin)
    assert run.phase == "Stopped"
    assert list(session.scalars(select(OperationStepRow.step))) == ["list-folders"]


def test_worker_holds_cluster_steps_to_recorded_scope(runtime, monkeypatch):
    session, ctx = runtime
    run = run_row()
    row = step_row(run.operation_id, "list-folders", "Running")
    session.add_all([run, row])
    session.flush()
    ctx.registry.clusters["CRC"].environment = "rnd"
    handler = Mock(return_value=engine.StepResult.done(items=[]))
    monkeypatch.setitem(ops.STEPS, (run.template, row.step), handler)
    engine.run_step(ctx, session, job_for(row))
    handler.assert_not_called()
    assert row.phase == "Failed" and run.phase == "Failed"


def test_cancel_report_preserves_template_order_for_unstarted_items(runtime):
    session, ctx = runtime
    run = run_row()
    first = step_row(run.operation_id, "list-folders", "Succeeded")
    pending = step_row(run.operation_id, "verify-namespace", "Pending", "example")
    run.started_at = utcnow() - timedelta(minutes=2)
    first.started_at = run.started_at + timedelta(seconds=1)
    run.cancel_requested_at, run.cancel_requested_by = utcnow(), "opal"
    session.add_all([run, first, pending])
    engine.advance(session, ctx.operations.builtin)
    assert [entry["step"] for entry in run.report["steps"]] == ["list-folders", "verify-namespace"]


def test_step_keys_fit_the_request_column_and_preserve_existing_short_keys():
    op = run_row("op-20261201-01234567")
    row = step_row(op.operation_id, "rerender-namespace", "Pending", "CRC/example")
    sc = engine.StepContext(None, None, op, None, row)
    assert sc.key == f"{op.operation_id}/{row.step}/{row.item}"
    row.item = "c" * 63 + "/" + "n" * 63
    original = sc.key
    assert len(original) <= ChangeRequestRow.idempotency_key.type.length
    assert original == sc.key
    row.item = row.item[:-1] + "x"
    assert sc.key != original


def replay_context(held, monkeypatch):
    session = Mock()
    ctx = SimpleNamespace(db=SimpleNamespace(session=lambda: nullcontext(session)),
                          operations=engine.Operations.from_integrations({}), cfg=SimpleNamespace(roles=RolePolicy()),
                          registry=SimpleNamespace(clusters={"CRC": SimpleNamespace(environment="dev")}, get=Mock()))
    monkeypatch.setattr(api, "_full", lambda c, s, row: row)
    session.scalars.return_value.first.return_value = held
    return session, ctx


def replay_input():
    body = api.OperationStart(template="rebuild-verify", parameters={"cluster-id": "CRC"})
    held = run_row()
    held.idempotency_fingerprint = fingerprint(body.model_dump())
    return body, held


def test_start_reads_the_key_after_acquiring_the_scheduler_lock(monkeypatch):
    body, held = replay_input()
    session, ctx = replay_context(held, monkeypatch)
    locked = Mock()
    monkeypatch.setattr(api, "lock_engine", locked)

    def lookup(query):
        locked.assert_called_once_with(session)
        return SimpleNamespace(first=lambda: held)
    session.scalars.side_effect = lookup
    assert api.start(body, key="key", who=STARTER, c=ctx) is held


def test_replay_uses_the_stored_visibility_scope(monkeypatch):
    body, held = replay_input()
    held.environments = None
    _, ctx = replay_context(held, monkeypatch)
    monkeypatch.setattr(api, "lock_engine", lambda session: None)
    ctx.cfg.roles = RolePolicy({"roles": {"cmapi-operator": {"environments": ["dev"]}}})
    with pytest.raises(Problem) as denied:
        api.start(body, key="key", who=STARTER, c=ctx)
    assert denied.value.status == 403


def test_start_checks_permission_before_the_key(test_config, keys, monkeypatch):
    with build_world(test_config, keys, monkeypatch) as (client, *_):
        response = client.post("/api/v1/operations", json={"template": "reconcile"},
                               headers={"Authorization": "Bearer " + keys.token("viewer", roles=["cmapi-viewer"])})
        assert response.status_code == 403


@pytest.mark.parametrize("employee, expected", [(None, "identity-incomplete"), ("123", "approval")])
def test_delegated_plan_preserves_starter_checks(employee, expected, test_config, keys, monkeypatch):
    from dataclasses import replace
    import yaml

    with build_world(test_config, keys, monkeypatch) as (_, ctx, git, *_):
        monkeypatch.setattr(ctx.pipeline, "auto_paused", lambda session: False)
        monkeypatch.setattr(ctx.pipeline.capacity, "check", lambda *args, **kwargs: CapacityResult("fits", True, None, {}))
        files = ctx.pipeline.plan_namespace(STARTER, "CRC", NS, action="create").files
        path = next(p for p in files if yaml.safe_load(files[p])["kind"] == "ResourceQuota")
        quota = yaml.safe_load(files[path])
        quota["spec"]["hard"]["requests.cpu"] = "6"
        files[path] = yaml.safe_dump(quota)
        git.branches["main"].update(files)
        raw = {"environments": {"dev": {"required": 1}}, "autoApproval": {"enabled": True, "policies": [
            {"name": "client-policy", "requester": {"clients": [engine.WORKFLOWS_CLIENT]}}]}}
        monkeypatch.setattr(ctx.cfg, "approvals", ApprovalRules(raw))
        run = run_row(template="tiers-rerender")
        run.started_by = {**replace(STARTER, employee_id=employee).record(), "roles": list(STARTER.roles)}
        run.parameters = {"tier": "small", "environments": ["dev"]}
        row = step_row(run.operation_id, "rerender-namespace", "Running", "CRC/payments-dev")
        row.inputs = {"clusterId": "CRC", "namespace": NS["namespace"]}
        sc = engine.StepContext(ctx, Mock(), run, None, row)
        repo = Mock()
        repo.open_for.return_value = repo.by_idempotency.return_value = None
        monkeypatch.setattr(ops, "RequestRepo", lambda session: repo)
        submit = Mock(return_value=SimpleNamespace(request_id="req-example", status="pending_approval"))
        monkeypatch.setattr(ctx.pipeline, "submit", submit)
        if expected == "identity-incomplete":
            with pytest.raises(Problem) as refused:
                ops.rerender_namespace(sc)
            assert refused.value.code == expected
            submit.assert_not_called()
        else:
            ops.rerender_namespace(sc)
            actor, plan = submit.call_args.args[:2]
            assert actor.client_id == engine.WORKFLOWS_CLIENT and plan.requester.sub == STARTER.sub
            assert plan.requester.record()["submittedByClient"] == actor.client_id
            for decision in (plan.requirement, ctx.pipeline._decide(plan.facts, team_auto_today=1)):
                assert decision.auto is None and decision.total == 1


def test_cancel_takes_the_engine_lock_before_locking_the_run(runtime, monkeypatch):
    session, ctx = runtime
    ctx.db = SimpleNamespace(session=lambda: nullcontext(session))
    ctx.cfg = SimpleNamespace(roles=RolePolicy())
    run = run_row()
    session.add_all([run, step_row(run.operation_id, "list-folders", "Running")])
    session.flush()
    locks = []
    monkeypatch.setattr(api, "lock_engine", lambda s: locks.append("engine"))
    get_row = api._get

    def observe_get(s, operation_id, *, lock=False):
        if lock:
            locks.append("row")
        return get_row(s, operation_id, lock=lock)
    monkeypatch.setattr(api, "_get", observe_get)
    monkeypatch.setattr(api, "AuditRepo", Mock())
    view = api.cancel(run.operation_id, who=STARTER, c=ctx)
    assert view["cancelRequestedBy"] == STARTER.username
    assert locks == ["engine", "row"]


def test_unavailable_engine_and_unknown_template_remain_distinct(monkeypatch):
    _, ctx = replay_context(None, monkeypatch)
    monkeypatch.setattr(api, "lock_engine", lambda s: None)
    body = api.OperationStart(template="missing")
    for backend, status, code in (("builtin", 422, "operation-template-unknown"),
                                  ("tekton", 503, "operations-engine-unavailable")):
        ctx.operations = engine.Operations.from_integrations({"operations": {"engine": backend}})
        with pytest.raises(Problem) as refused:
            api.start(body, key="unused", who=STARTER, c=ctx)
        assert (refused.value.status, refused.value.code) == (status, code)


def test_reconcile_reads_later_gitea_result_pages(monkeypatch):
    import httpx
    from cmapi.core.git.gitea import GiteaProvider

    git = GiteaProvider("https://example.test", "org/repo", "")
    name = "cmapi/CRC/req-later"

    def page(operation, method, path, *, params):
        number = params.get("page", 1)
        branch = "main" if number == 1 else name
        row = ({"name": branch, "commit": {"id": "sha"}} if path.endswith("/branches") else
               {"number": 5, "head": {"ref": branch, "label": branch, "sha": "sha"}})
        return httpx.Response(200, headers={"Link": '</more>; rel="next"'} if number == 1 else {}, json=[row])

    monkeypatch.setattr(git, "_call", page)
    try:
        assert git.list_branches("cmapi/CRC/") == {name: "sha"}
        assert [pr.branch for pr in git.list_open("cmapi/CRC/")] == [name]
    finally:
        git._client.close()


# --------------------------------------------------------------------------- reviewer 2


def test_two_starts_with_one_key_at_once_start_one_run(world):
    """Finding 7 on PostgreSQL. This connection holds the engine's lock while both POSTs arrive, so neither has read the key
    when the other writes it. Released, one starts the run and the other answers with it; before, the second insert broke
    uq_op_idempotency and the caller got a 500."""
    import time
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy import text

    client, ctx, *_, keys = world
    headers = {**auth(keys, "opal", **OPAL), "Idempotency-Key": "one-key-twice"}
    body = {"template": "rebuild-verify", "parameters": {"cluster-id": "CRC"}}
    with ctx.db.engine.connect() as holder, ThreadPoolExecutor(max_workers=2) as pool:
        holder.execute(text("SELECT pg_advisory_lock(:k)"), {"k": engine._ENGINE_LOCK})
        try:
            posts = [pool.submit(client.post, "/api/v1/operations", json=body, headers=headers) for _ in range(2)]
            time.sleep(1.5)                           # both are waiting: on the lock, or (before) one on the other's insert
        finally:
            holder.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": engine._ENGINE_LOCK})
        answers = [post.result(timeout=30) for post in posts]
    assert [a.status_code for a in answers] == [202, 202], [a.text for a in answers]
    assert answers[0].json()["operationId"] == answers[1].json()["operationId"]
    with ctx.db.session() as session:
        assert len(list(session.scalars(select(OperationRow)))) == 1


WORKFLOW_FACTS = {"plugin": "namespaces", "action": "update", "environment": "dev", "namespace": "payments-dev",
                  "tier": "small", "capacity": "fits", "capacityFresh": True, "automated": True,
                  "requesterClient": engine.WORKFLOWS_CLIENT, "reason": ops.RERENDER_REASON,
                  "starterApprovalFacts": {"automated": False, "requesterClient": None, "reason": None}}
SENT_BY_WORKFLOWS = f'requesterClient == "{engine.WORKFLOWS_CLIENT}"'


@pytest.mark.parametrize("rules, auto, slots", [
    # A policy for the workflow client alone: the starter's own request needs one approver, so the delegated one does.
    ({"autoApproval": {"enabled": True, "policies": [{"name": "workflows", "requester": {"clients": [engine.WORKFLOWS_CLIENT]}}]}},
     None, {"approver-platform": 1}),
    # A policy that reads the operation's reason, which a person's request never has: the same.
    ({"autoApproval": {"enabled": True, "policies": [{"name": "rerenders", "match": {"reason": ops.RERENDER_REASON}}]}},
     None, {"approver-platform": 1}),
    # A policy that covers the starter's own request covers the delegated one.
    ({"autoApproval": {"enabled": True, "policies": [{"name": "dev-changes", "match": {"actions": ["update"]}}]}},
     "auto:dev-changes", {}),
    # A rule about the workflow client still adds its approvers: the larger count of a group both name.
    ({"thresholds": [{"when": SENT_BY_WORKFLOWS, "add": 1}]}, None, {"approver-platform": 2}),
    # A rule that only the starter's own request meets is kept, with the other group's slot beside it.
    ({"thresholds": [{"when": "automated == False", "add": 2, "group": "approver-dev"},
                     {"when": SENT_BY_WORKFLOWS, "add": 1}]}, None, {"approver-platform": 2, "approver-dev": 2}),
    # The starter's policy does not cover the sender when a rule adds approvers for the sender.
    ({"thresholds": [{"when": SENT_BY_WORKFLOWS, "add": 1}],
      "autoApproval": {"enabled": True, "policies": [{"name": "dev-changes", "match": {"actions": ["update"]}}]}},
     None, {"approver-platform": 2}),
])
def test_a_delegated_request_needs_what_the_starter_and_the_sender_each_need(rules, auto, slots):
    """Finding 2's rule, on the rules alone: never fewer approvers than the starter's own request, and never fewer than the
    request as the workflow client sends it."""
    decision = ApprovalRules({"environments": {"dev": {"required": 1}}, **rules}).decide(WORKFLOW_FACTS)
    assert (decision.auto, {slot.group: slot.count for slot in decision.slots}) == (auto, slots)


def test_a_delegated_change_carries_the_held_key_warning_of_the_starters_own_change(test_config, keys, monkeypatch):
    """Reviewer 2, finding 1. Git holds a namespace without a required key. The starter's own PATCH carries the
    missing_required_key warning, and a warning keeps auto-approval from applying. The same change sent by an operation has
    a reason, and a plan with a reason got no such finding: the policy that could not approve the PATCH approved it."""
    import yaml

    with build_world(test_config, keys, monkeypatch) as (_, ctx, git, *_):
        monkeypatch.setattr(ctx.pipeline, "auto_paused", lambda session: False)
        monkeypatch.setattr(ctx.pipeline.capacity, "check", lambda *args, **kwargs: CapacityResult("fits", True, None, {}))
        files = ctx.pipeline.plan_namespace(STARTER, "CRC", NS, action="create").files
        for path in list(files):
            doc = yaml.safe_load(files[path])
            if doc["kind"] == "ResourceQuota":
                doc["spec"]["hard"]["requests.cpu"] = "6"          # an older catalog's value: the re-render changes it
            if doc["kind"] == "Namespace":
                del doc["metadata"]["annotations"]["cmapi.net/team-dl"]
            files[path] = yaml.safe_dump(doc)
        git.branches["main"].update(files)
        raw = {"environments": {"dev": {"required": 1}}, "autoApproval": {"enabled": True, "policies": [
            {"name": "dev-changes", "match": {"plugin": "namespaces", "actions": ["update"]}}]}}
        monkeypatch.setattr(ctx.cfg, "approvals", ApprovalRules(raw))
        etag = f'"{folder_etag(ctx.pipeline.read_folder("CRC", NS["namespace"])[0])}"'
        body = {"namespace": NS["namespace"]}
        own = ctx.pipeline.plan_namespace(STARTER, "CRC", body, action="update", if_match=etag)
        assert any("cmapi.net/team-dl" in warning for warning in own.facts["warnings"]), own.facts["warnings"]
        assert (own.requirement.auto, own.requirement.auto_fallback, own.requirement.total) == (None, "warnings", 1)
        actor = Identity(engine.WORKFLOWS_CLIENT, engine.WORKFLOWS_CLIENT, "service", engine.WORKFLOWS_CLIENT,
                         roles=STARTER.roles)
        sent = ctx.pipeline.plan_namespace(STARTER, "CRC", body, action="update", if_match=etag, reason=ops.RERENDER_REASON,
                                           submitted_by=actor)
        assert (sent.requirement.auto, sent.requirement.auto_fallback, sent.requirement.total) == (None, "warnings", 1)
        assert sent.facts["warnings"] == own.facts["warnings"]
