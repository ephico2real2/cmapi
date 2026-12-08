"""#765: cluster-onboard's smoke-test, and the exit step that cleans up after it (Part of #26, criterion 3).

docs/02, "Onboarding becomes shorter", step 5: "smoke-test: an rnd namespace is created, synced and deleted". The issue's proof:
"A service test runs cluster-onboard to Succeeded on a cluster that clusters.yaml names: the smoke-test's create and delete
requests both reach synced, and the run's report names them". Each test drives the API and the worker's jobs, as
test_operations_26.py does, on the suite's fake cluster in apply mode. The design and its sources:
docs/reviews/2026-12-08-issue-765/README.md.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_cluster_onboard_smoke_765.py -q -W ignore
"""
from __future__ import annotations

import copy
import importlib
import json
import shutil
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import yaml
from sqlalchemy import select, update

from cmapi import ops
from cmapi.core import operations as engine
from cmapi.core.approvals import ApprovalRules
from cmapi.core.clients.kube import KubeClient, KubeError
from cmapi.core.db.models import ChangeRequestRow, JobRow
from cmapi.core.db.repo import JobRepo, utcnow
from cmapi.jobs import HANDLERS
from cmapi.core.operations import OperationsSettings, SmokeTest, StepRefused, StepResult, parse_template
from conftest import build_world
from test_flow import AMY, OPAL, auth, run_jobs
from test_operations_26 import ADMIN, created, drive, get, outdated, polls_due, rows_of, start

# What the suite's instance requires of a namespace (examples/cluster-configs/policies/metadata-keys.yaml): its team and its
# team's DL, in the domain emailDomains names.
SMOKE = {"labels": {"cmapi.net/team": "platform"}, "annotations": {"cmapi.net/team-dl": "platform@ephico2real.com"}}


@pytest.fixture
def smoke_world(test_config, fresh_db, keys, monkeypatch, tmp_path):
    """The suite's instance, with integrations.yaml operations.smokeTest set: the path a deployment takes."""
    config = tmp_path / "config"
    shutil.copytree(test_config, config)
    raw = yaml.safe_load((config / "integrations.yaml").read_text())
    raw["operations"] = {"engine": "builtin", "smokeTest": SMOKE}
    (config / "integrations.yaml").write_text(yaml.safe_dump(raw))
    with build_world(config, keys, monkeypatch) as w:
        yield w


def smoke_name(op_id: str) -> str:
    """D3 on the suite's instance, whose metadata-keys.yaml has no namespacePrefix or namespaceSuffix key."""
    return f"cmapi-smoke-{op_id.rsplit('-', 1)[-1]}"


def request(world, rid: str) -> dict:
    client, *_, keys = world
    r = client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text
    return r.json()


def requests_for(ctx, namespace: str) -> list[ChangeRequestRow]:
    with ctx.db.session() as s:
        return list(s.scalars(select(ChangeRequestRow).where(ChangeRequestRow.namespace == namespace)
                              .order_by(ChangeRequestRow.created_at)))


def approve(world, rid: str) -> None:
    client, *_, keys = world
    r = client.post(f"/api/v1/requests/{rid}:approve", json={"comment": "smoke test"}, headers=auth(keys, "amy", **AMY))
    assert r.status_code == 200, r.text


def confirm_prune(world, namespace: str) -> None:
    client, *_, keys = world
    r = client.post("/api/v1/admin/prune:confirm", json={"namespace": namespace, "clusterId": "CRC"},
                    headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text


def to_the_prune(world) -> tuple[str, dict]:
    """A run of cluster-onboard on CRC, driven until its smoke delete waits for the operator's prune confirmation."""
    client, ctx, git, kube, validator, keys = world
    op_id = start(world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    drive(ctx)
    smoke = rows_of(get(world, op_id), "smoke-test")[0]
    assert smoke["phase"] == "Waiting", smoke
    # The create of a small dev namespace is auto-approved for opal's own request, so for the run's (decided twice, D5).
    assert request(world, smoke["outputs"]["createRequestId"])["status"] == "synced"
    delete_id = smoke["outputs"]["deleteRequestId"]
    assert request(world, delete_id)["status"] == "pending_approval"      # dev deletes take one approver-platform approval
    approve(world, delete_id)
    drive(ctx)
    return op_id, rows_of(get(world, op_id), "smoke-test")[0]


# --------------------------------------------------------------------------- the issue's proof


def test_cluster_onboard_runs_to_succeeded_and_its_report_names_both_smoke_requests(smoke_world):
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, smoke = to_the_prune(smoke_world)
    name = smoke_name(op_id)
    assert smoke["outputs"]["namespace"] == name
    # D6: the prune is an operator's, and the note says how to confirm it in this cluster's mode (apply).
    assert smoke["phase"] == "Waiting" and smoke["outputs"]["outcome"] == "awaiting_prune", smoke
    assert "POST /api/v1/admin/prune:confirm" in smoke["outputs"]["note"] and name in smoke["outputs"]["note"]
    assert kube.get_object("Namespace", None, name) is not None
    assert not any(p.startswith(f"clusters/CRC/namespaces/{name}/") for p in git.branches["main"])

    confirm_prune(smoke_world, name)
    drive(ctx)
    view = get(smoke_world, op_id)
    assert view["phase"] == "Succeeded", [(r["step"], r["phase"], r["outputs"], r["lastError"]) for r in view["steps"]]
    assert {r["step"]: r["phase"] for r in view["steps"]} == {
        "wait-import": "Succeeded", "preflight": "Succeeded", "propose-registry": "Skipped", "wait-request": "Skipped",
        "smoke-test": "Succeeded", "cleanup": "Skipped"}
    smoke = rows_of(view, "smoke-test")[0]["outputs"]
    create_id, delete_id = smoke["createRequestId"], smoke["deleteRequestId"]
    assert request(smoke_world, create_id)["status"] == request(smoke_world, delete_id)["status"] == "synced"
    report = {s["step"]: s for s in view["report"]["steps"]}
    assert report["smoke-test"]["requests"] == {"create": create_id, "delete": delete_id}
    assert [s["step"] for s in view["report"]["steps"]][-1] == "cleanup"
    assert rows_of(view, "cleanup")[0]["outputs"]["outcome"] == "removed"
    assert kube.get_object("Namespace", None, name) is None
    # docs/02, rule 4: both requests record the person who started the run and the step's client (D5).
    for row in requests_for(ctx, name):
        assert (row.requester_username, row.requester_kind, row.requester_client, row.reason) == \
            ("opal", "service", "svc-cmapi-workflows", "operation:cluster-onboard"), row.request_id
        assert row.requester["submittedByClient"] == "svc-cmapi-workflows" and row.requester["automated"] is True
        assert row.plan["facts"]["starterApprovalFacts"] == {"automated": False, "requesterClient": None, "reason": None}
    assert [r.action for r in requests_for(ctx, name)] == ["create", "delete"]


# --------------------------------------------------------------------------- each failure path


def test_a_smoke_create_that_fails_its_sync_waits_for_a_retry_and_the_run_goes_on(smoke_world, monkeypatch):
    """The sync timeout (delivery.syncTimeout): the create ends sync_failed, the open state a person ends by :retry or
    :revert (D7). The step waits and says so; a :retry after the cause is fixed resumes the smoke test in the same run."""
    client, ctx, git, kube, validator, keys = smoke_world
    apply_mod = importlib.import_module("cmapi.jobs.apply")
    monkeypatch.setattr(apply_mod, "confirmed_by_read", lambda *a, **k: (False, "the reader has not seen the apply yet"))
    kept = ctx.delivery
    monkeypatch.setattr(ctx, "delivery", replace(kept, sync_timeout_seconds=0))
    op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    drive(ctx)
    smoke = rows_of(get(smoke_world, op_id), "smoke-test")[0]
    create_id = smoke["outputs"]["createRequestId"]
    assert smoke["phase"] == "Waiting" and smoke["outputs"]["outcome"] == "sync_failed", smoke
    assert f"POST /api/v1/requests/{create_id}:retry" in smoke["outputs"]["note"], smoke
    assert "not confirmed after" in smoke["outputs"]["note"] and ":revert" in smoke["outputs"]["note"]
    assert "deleteRequestId" not in smoke["outputs"]

    monkeypatch.undo()                                   # the cause is fixed
    r = client.post(f"/api/v1/requests/{create_id}:retry", headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text
    drive(ctx)
    smoke = rows_of(get(smoke_world, op_id), "smoke-test")[0]
    assert request(smoke_world, create_id)["status"] == "synced"
    assert request(smoke_world, smoke["outputs"]["deleteRequestId"])["status"] == "pending_approval", smoke


def test_a_rejected_smoke_delete_fails_the_run_and_names_what_remains(smoke_world):
    """D7: a smoke request that ends on the approval path fails the step, unlike a re-render's, which is Skipped: a smoke test
    that did not run proved nothing. cleanup does not ask again what a person refused; it fails, naming what remains."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    drive(ctx)
    delete_id = rows_of(get(smoke_world, op_id), "smoke-test")[0]["outputs"]["deleteRequestId"]
    r = client.post(f"/api/v1/requests/{delete_id}:reject", json={"comment": "not now"}, headers=auth(keys, "amy", **AMY))
    assert r.status_code == 200, r.text
    drive(ctx)
    view = get(smoke_world, op_id)
    name = smoke_name(op_id)
    smoke, tidy = rows_of(view, "smoke-test")[0], rows_of(view, "cleanup")[0]
    assert view["phase"] == "Failed" and smoke["phase"] == tidy["phase"] == "Failed", view["steps"]
    for row in (smoke, tidy):
        assert row["outputs"]["outcome"] == "rejected" and f"{name} remains on CRC" in row["outputs"]["note"], row
        assert f"DELETE /api/v1/clusters/CRC/namespaces/{name}" in row["outputs"]["note"]
    assert [r.action for r in requests_for(ctx, name)] == ["create", "delete"]          # no delete asked for again
    assert kube.get_object("Namespace", None, name) is not None
    # D8: the run's report itself names what remains, not only the steps' outputs (the #1047 review's Medium 3).
    report = {s["step"]: s for s in view["report"]["steps"]}
    for step in ("smoke-test", "cleanup"):
        assert report[step]["namespace"] == name and report[step]["outcome"] == "rejected", report[step]
        assert f"{name} remains on CRC" in report[step]["note"]


def test_cancel_while_the_delete_waits_for_its_prune_leaves_the_cleanup_to_finish_it(smoke_world):
    """The exit step runs after a cancel and is not stopped by it (Argo's `stop`: "still run exit handlers"). It waits on the
    smoke test's own delete, opens no other, and the run ends Stopped once the prune is confirmed and the namespace is gone."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, smoke = to_the_prune(smoke_world)
    name, delete_id = smoke_name(op_id), smoke["outputs"]["deleteRequestId"]
    r = client.post(f"/api/v1/operations/{op_id}:cancel", headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text
    assert {s["step"]: s["phase"] for s in r.json()["steps"]}["smoke-test"] == "Stopped"
    assert r.json()["phase"] == "Running" and rows_of(r.json(), "cleanup")[0]["phase"] == "Running"
    drive(ctx)
    tidy = rows_of(get(smoke_world, op_id), "cleanup")[0]
    assert tidy["phase"] == "Waiting" and tidy["outputs"]["deleteRequestId"] == delete_id, tidy
    assert "POST /api/v1/admin/prune:confirm" in tidy["outputs"]["note"]
    assert get(smoke_world, op_id)["phase"] == "Running"
    confirm_prune(smoke_world, name)
    drive(ctx)
    view = get(smoke_world, op_id)
    assert view["phase"] == "Stopped" and rows_of(view, "cleanup")[0]["phase"] == "Succeeded", view["steps"]
    assert request(smoke_world, delete_id)["status"] == "synced" and kube.get_object("Namespace", None, name) is None
    assert [r.action for r in requests_for(ctx, name)] == ["create", "delete"]


def test_cancel_before_the_delete_leaves_the_cleanup_to_open_it(smoke_world):
    """A run cancelled while its smoke create is still open: cleanup waits for the create (it does not cancel it: a run's
    end does not decide a request, design.md of #26, D6), then opens the delete itself and sees it through."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    for _ in range(4):
        run_jobs(ctx, limit=1)                       # wait-import, preflight, propose-registry, wait-request
    polls_due(ctx)
    assert run_jobs(ctx, limit=1) == ["operation_step"]          # smoke-test opens the create, which is approved
    smoke = rows_of(get(smoke_world, op_id), "smoke-test")[0]
    create_id = smoke["outputs"]["createRequestId"]
    assert request(smoke_world, create_id)["status"] == "approved", smoke
    r = client.post(f"/api/v1/operations/{op_id}:cancel", headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text
    drive(ctx)
    name = smoke_name(op_id)
    view = get(smoke_world, op_id)
    tidy = rows_of(view, "cleanup")[0]
    assert rows_of(view, "smoke-test")[0]["phase"] == "Stopped" and request(smoke_world, create_id)["status"] == "synced"
    delete_id = tidy["outputs"]["deleteRequestId"]
    assert tidy["phase"] == "Waiting" and request(smoke_world, delete_id)["status"] == "pending_approval", tidy
    approve(smoke_world, delete_id)
    drive(ctx)
    confirm_prune(smoke_world, name)
    drive(ctx)
    view = get(smoke_world, op_id)
    assert view["phase"] == "Stopped" and rows_of(view, "cleanup")[0]["phase"] == "Succeeded", view["steps"]
    assert kube.get_object("Namespace", None, name) is None
    with ctx.db.session() as s:
        row = s.get(ChangeRequestRow, delete_id)
        assert row.justification.endswith("cluster-onboard's cleanup of CRC") and row.requester_client == "svc-cmapi-workflows"


# --------------------------------------------------------------------------- it never touches what it did not create (D8)


def test_a_smoke_name_that_the_cluster_holds_already_is_refused_and_nothing_is_opened(smoke_world):
    """A managed namespace on the cluster that Git lacks passes a create's own plan; the smoke test refuses it first."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    name = smoke_name(op_id)
    theirs = {"kind": "Namespace", "metadata": {"name": name, "labels": {"cmapi.net/managed": "true", "team": "theirs"}}}
    kube.objects[("Namespace", "", name)] = dict(theirs)
    drive(ctx)
    view = get(smoke_world, op_id)
    smoke = rows_of(view, "smoke-test")[0]
    assert smoke["phase"] == "Failed" and f"{name} exists on CRC already" in smoke["lastError"], smoke
    assert rows_of(view, "cleanup")[0]["outputs"]["outcome"] == "nothing" and view["phase"] == "Failed"
    assert requests_for(ctx, name) == [] and kube.objects[("Namespace", "", name)] == theirs


def test_a_smoke_namespace_that_another_request_changed_is_left_as_it_is(smoke_world):
    """After the create synced and before the delete opened, a person's change writes the namespace. Neither smoke-test nor
    cleanup deletes it: the report names the request that wrote it."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    name = smoke_name(op_id)
    run_jobs(ctx, limit=50)                          # every step up to the smoke create, synced; its next poll is not due
    h = auth(keys, "opal", **OPAL)
    etag = client.get(f"/api/v1/clusters/CRC/namespaces/{name}", headers=h).json()["etag"]
    r = client.patch(f"/api/v1/clusters/CRC/namespaces/{name}", json={"labels": {"cmapi.net/cost-center": "cc-1234"}},
                     headers={**h, "If-Match": etag})
    assert r.status_code == 202, r.text
    change = r.json()["requestId"]
    run_jobs(ctx)
    assert request(smoke_world, change)["status"] == "synced"
    drive(ctx)
    view = get(smoke_world, op_id)
    assert view["phase"] == "Failed", view["steps"]
    for row in (rows_of(view, "smoke-test")[0], rows_of(view, "cleanup")[0]):
        assert row["phase"] == "Failed" and row["outputs"]["outcome"] == "changed", row
        assert f"{change} wrote {name}" in row["outputs"]["note"]
    assert [r.action for r in requests_for(ctx, name)] == ["create", "update"]
    assert kube.get_object("Namespace", None, name) is not None


# The #1047 review: the smoke test deletes what its own create wrote, identified by that request and the object's UID, never
# by the name alone (Codex's High 1 and High 2, the owner's rule: never delete what you did not create).

def theirs(name: str, **annotations: str) -> dict:
    """A managed namespace that someone made under the smoke name, outside the smoke test."""
    return {"kind": "Namespace", "metadata": {"name": name, "uid": "made-by-someone-else", "annotations": dict(annotations),
                                              "labels": {"cmapi.net/managed": "true", "team": "theirs"}}}


def opened_create(world) -> tuple[str, str, str]:
    """A run driven until its smoke create is opened and auto-approved, before anything of it reached the cluster."""
    client, ctx, *_ = world
    op_id = start(world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    for _ in range(4):
        run_jobs(ctx, limit=1)                       # wait-import, preflight, propose-registry, wait-request
    polls_due(ctx)
    assert run_jobs(ctx, limit=1) == ["operation_step"]
    create_id = rows_of(get(world, op_id), "smoke-test")[0]["outputs"]["createRequestId"]
    assert request(world, create_id)["status"] == "approved"
    return op_id, smoke_name(op_id), create_id


def notes(ctx, rid: str) -> str:
    """Every note on the request's timeline, one per line."""
    from cmapi.core.db.repo import RequestRepo

    with ctx.db.session() as s:
        return "\n".join(e.note for e in RequestRepo(s).events(rid) if e.note)


def test_a_namespace_made_under_the_name_before_the_create_is_applied_is_not_taken_over(smoke_world):
    """The step reads the cluster when it opens the create, and the create is applied later: hours later on a prod approval
    path. A managed namespace made under the name in between would be taken over by server-side apply with force, and then
    deleted as the smoke test's. The create's plan holds freshNamespace, so its apply writes nothing over it: the create
    fails with nothing applied, cleanup has nothing to remove, and the other namespace is as it was."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, name, create_id = opened_create(smoke_world)
    other = theirs(name)
    kube.objects[("Namespace", "", name)] = copy.deepcopy(other)
    drive(ctx)
    view = get(smoke_world, op_id)
    assert request(smoke_world, create_id)["status"] == "failed", view["steps"]
    assert "is not this request's write" in notes(ctx, create_id)
    smoke, tidy = rows_of(view, "smoke-test")[0], rows_of(view, "cleanup")[0]
    assert view["phase"] == "Failed" and smoke["phase"] == "Failed" and tidy["outputs"]["outcome"] == "nothing", view["steps"]
    assert kube.objects[("Namespace", "", name)] == other and [r.action for r in requests_for(ctx, name)] == ["create"]


def test_a_namespace_made_under_the_name_before_a_hand_merge_is_applied_is_not_taken_over(smoke_world):
    """A person merges the smoke create's PR on the host before cmapi applies it: watch_sync then applies the folder from
    main (apply mode), the other path to the cluster. A namespace made under the name meanwhile is not the create's write,
    so watch_sync applies nothing over it and the create waits for a person (sync_failed)."""
    from cmapi.core.ports import PrRef

    client, ctx, git, kube, validator, keys = smoke_world
    op_id, name, create_id = opened_create(smoke_world)
    for _ in range(10):
        if request(smoke_world, create_id)["status"] == "pr_open":
            break
        run_jobs(ctx, limit=1)                       # push_branch, open_pr
    with ctx.db.session() as s:
        pr = dict(s.get(ChangeRequestRow, create_id).pr)
    head = git.heads[pr["branch"]]
    git.statuses[head] = {c: "success" for c in ("ci/kubeconform", "ci/kyverno", "cmapi/check")}
    git.merge(PrRef(pr["number"], pr["url"], pr["branch"], head), head)        # a person merges it on the host
    other = theirs(name)
    kube.objects[("Namespace", "", name)] = copy.deepcopy(other)
    drive(ctx)
    assert request(smoke_world, create_id)["status"] == "sync_failed", notes(ctx, create_id)
    assert "is not this request's write" in notes(ctx, create_id)
    assert rows_of(get(smoke_world, op_id), "smoke-test")[0]["phase"] == "Waiting"
    assert kube.objects[("Namespace", "", name)] == other and [r.action for r in requests_for(ctx, name)] == ["create"]


def test_a_live_namespace_that_is_not_the_creates_write_is_left_as_it_is(smoke_world):
    """After the create synced, the namespace on the cluster was replaced by one that another write made (another request ID,
    or none). Git still holds the smoke create's folder, but the live object is not the one it made: no delete is opened."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    name = smoke_name(op_id)
    run_jobs(ctx, limit=50)                          # every step up to the smoke create, synced; its next poll is not due
    assert [r.status for r in requests_for(ctx, name)] == ["synced"]
    other = theirs(name, **{"cmapi.net/request-id": "req-20261208-9999"})
    kube.objects[("Namespace", "", name)] = copy.deepcopy(other)
    drive(ctx)
    view = get(smoke_world, op_id)
    for row in (rows_of(view, "smoke-test")[0], rows_of(view, "cleanup")[0]):
        assert row["phase"] == "Failed" and row["outputs"]["outcome"] == "changed", row
        assert "carries cmapi.net/request-id req-20261208-9999" in row["outputs"]["note"]
    assert kube.objects[("Namespace", "", name)] == other and [r.action for r in requests_for(ctx, name)] == ["create"]


def test_the_prune_deletes_only_the_namespace_the_delete_was_opened_for(smoke_world):
    """The delete waits for the operator's prune confirmation, for hours if need be. A namespace made under the name in that
    time, even one that copies the smoke namespace's labels and annotations, is another object: the delete is bound to the
    UID it read, so the prune deletes nothing and the delete waits for a person."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, smoke = to_the_prune(smoke_world)
    name, delete_id = smoke_name(op_id), smoke["outputs"]["deleteRequestId"]
    with ctx.db.session() as s:
        bound = s.get(ChangeRequestRow, delete_id).plan["facts"]["liveNamespace"]
    assert bound["uid"] == kube.objects[("Namespace", "", name)]["metadata"]["uid"], bound
    copied = copy.deepcopy(kube.objects[("Namespace", "", name)])
    copied["metadata"]["uid"] = "made-since"
    kube.objects[("Namespace", "", name)] = copy.deepcopy(copied)
    confirm_prune(smoke_world, name)
    drive(ctx)
    assert kube.objects[("Namespace", "", name)] == copied
    assert request(smoke_world, delete_id)["status"] == "sync_failed"
    assert "not the namespace this delete was opened for" in notes(ctx, delete_id)


def test_the_prune_deletes_nothing_when_a_pod_was_put_in_the_namespace_since_the_delete_opened(smoke_world):
    """The namespace's delete takes all it holds. A pod put in it while the delete waited for the operator is someone's
    work: the prune deletes nothing and the delete waits for a person."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, smoke = to_the_prune(smoke_world)
    name, delete_id = smoke_name(op_id), smoke["outputs"]["deleteRequestId"]
    kube.objects[("Pod", name, "their-app")] = {"kind": "Pod", "metadata": {"name": "their-app", "namespace": name}}
    confirm_prune(smoke_world, name)
    drive(ctx)
    assert ("Namespace", "", name) in kube.objects and ("Pod", name, "their-app") in kube.objects
    assert request(smoke_world, delete_id)["status"] == "sync_failed"
    assert f"{name} holds 1 pod(s) and 0 PVC(s) made since this delete was opened" in notes(ctx, delete_id)


def test_the_prune_sends_the_uid_it_read_as_the_deletes_precondition(smoke_world, monkeypatch):
    """The window between the deliverer's read and its delete: the namespace read is the smoke one, and the one there when
    the delete arrives is not. The UID goes with the delete as DeleteOptions.preconditions, so the API server answers 409 and
    nothing is deleted."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, smoke = to_the_prune(smoke_world)
    name, delete_id = smoke_name(op_id), smoke["outputs"]["deleteRequestId"]
    read = copy.deepcopy(kube.objects[("Namespace", "", name)])
    copied = copy.deepcopy(read)
    copied["metadata"]["uid"] = "made-since"
    kube.objects[("Namespace", "", name)] = copied
    real = kube.get_object
    monkeypatch.setattr(kube, "get_object", lambda kind, ns, n: copy.deepcopy(read) if (kind, n) == ("Namespace", name)
                        else real(kind, ns, n))
    confirm_prune(smoke_world, name)
    with pytest.raises(KubeError) as refused:
        drive(ctx)
    assert refused.value.status == 409 and kube.objects[("Namespace", "", name)] == copied
    assert request(smoke_world, delete_id)["status"] == "awaiting_prune"


@pytest.mark.parametrize("when", ["before-create", "after-create"])
def test_a_file_in_the_folder_that_the_create_did_not_write_is_never_deleted(smoke_world, when):
    """A delete removes every file of the folder at any depth (#616), while a plan reads only the manifests directly in it. A
    file someone else put there, before the create or after it, is refused: before, as a folder Git holds already; after, as
    a path the smoke create did not write."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    name = smoke_name(op_id)
    path = f"clusters/CRC/namespaces/{name}/notes/owner.txt"
    if when == "after-create":
        run_jobs(ctx, limit=50)
        assert [r.status for r in requests_for(ctx, name)] == ["synced"]
    git.tamper("main", path, "owned by another team")
    drive(ctx)
    view = get(smoke_world, op_id)
    assert view["phase"] == "Failed", view["steps"]
    assert git.branches["main"][path] == "owned by another team"
    assert [r.action for r in requests_for(ctx, name)] == ([] if when == "before-create" else ["create"])
    if when == "after-create":
        smoke = rows_of(view, "smoke-test")[0]
        assert smoke["outputs"]["outcome"] == "changed" and f"{path} is in the folder" in smoke["outputs"]["note"], smoke


def test_a_quota_that_another_request_rewrote_is_never_deleted(smoke_world):
    """Codex's High 2, second case, as it reproduces: a tiers-rerender of the smoke namespace's tier writes its quota and
    keeps namespace.yaml and its request ID as they were (the renderer keeps the ID of an object that did not change), so
    the Namespace document still names the smoke create. Codex's own example refutes: a quota change through .../quota moves
    the namespace's cmapi.net/tier label, so namespace.yaml takes the change's ID and the writer check refuses it. The
    delete's whole folder is compared with what the create wrote, and the quota file is not: no delete is opened."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    name = smoke_name(op_id)
    run_jobs(ctx, limit=50)                          # the smoke create synced; the step's next poll is not due
    create_id, = [r.request_id for r in requests_for(ctx, name)]
    outdated(smoke_world, name, "6")                 # the catalog moved since: a 33% raise needs no approval in dev
    rerender = start(smoke_world, "tiers-rerender", {"tier": "small", "environments": ["dev"]}).json()["operationId"]
    for _ in range(6):
        with ctx.db.session() as s:                  # the re-render's polls only: the smoke test waits meanwhile
            s.execute(update(JobRow).where(JobRow.kind == "operation_step", JobRow.done_at.is_(None),
                                           JobRow.payload["operationId"].astext == rerender).values(run_after=utcnow()))
        if not run_jobs(ctx, limit=50):
            break
    assert get(smoke_world, rerender)["phase"] == "Succeeded"
    create, change = requests_for(ctx, name)
    assert change.reason == "operation:tiers-rerender" and change.status == "synced"
    folder = f"clusters/CRC/namespaces/{name}/"
    ids = {p.rsplit("/", 1)[1]: yaml.safe_load(t)["metadata"]["annotations"]["cmapi.net/request-id"]
           for p, t in git.branches["main"].items() if p.startswith(folder) and p.endswith(("namespace.yaml", "-quota.yaml"))}
    assert ids == {"namespace.yaml": create_id, f"resourcequota-{name}-quota.yaml": change.request_id}    # the premise
    drive(ctx)
    view = get(smoke_world, op_id)
    smoke = rows_of(view, "smoke-test")[0]
    assert view["phase"] == "Failed" and smoke["outputs"]["outcome"] == "changed", view["steps"]
    assert f"resourcequota-{name}-quota.yaml is not as the smoke create {create_id} wrote it" in smoke["outputs"]["note"], smoke
    assert [r.action for r in requests_for(ctx, name)] == ["create", "update"]


def test_a_namespace_that_holds_a_pod_the_smoke_test_did_not_make_is_never_deleted(smoke_world):
    """A namespace's delete takes everything in it. The smoke test makes no pod and no PVC, so one in its namespace is
    someone's work: no delete is opened (a gap the #1047 review found beside Codex's findings)."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    name = smoke_name(op_id)
    run_jobs(ctx, limit=50)
    assert [r.status for r in requests_for(ctx, name)] == ["synced"]
    kube.objects[("Pod", name, "their-app")] = {"kind": "Pod", "metadata": {"name": "their-app", "namespace": name}}
    drive(ctx)
    view = get(smoke_world, op_id)
    smoke = rows_of(view, "smoke-test")[0]
    assert view["phase"] == "Failed" and smoke["outputs"]["outcome"] == "changed", view["steps"]
    assert f"{name} holds 1 pod(s) and 0 PVC(s)" in smoke["outputs"]["note"], smoke
    assert [r.action for r in requests_for(ctx, name)] == ["create"] and ("Pod", name, "their-app") in kube.objects


def test_a_namespace_that_another_open_request_holds_is_left_as_it_is(smoke_world, monkeypatch):
    """The holder check on its own: another request on the namespace waits for an approval, so it has written nothing yet
    and the folder is still the create's. The smoke test opens no delete and names the request that holds it."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    name = smoke_name(op_id)
    run_jobs(ctx, limit=50)
    assert [r.status for r in requests_for(ctx, name)] == ["synced"]
    monkeypatch.setattr(ctx.cfg, "approvals", ApprovalRules({"environments": {"dev": {"required": 1, "delete": 1}}}))
    h = auth(keys, "opal", **OPAL)
    etag = client.get(f"/api/v1/clusters/CRC/namespaces/{name}", headers=h).json()["etag"]
    r = client.patch(f"/api/v1/clusters/CRC/namespaces/{name}", json={"labels": {"cmapi.net/cost-center": "cc-1234"}},
                     headers={**h, "If-Match": etag})
    assert r.status_code == 202 and r.json()["status"] == "pending_approval", r.text
    drive(ctx)
    view = get(smoke_world, op_id)
    for row in (rows_of(view, "smoke-test")[0], rows_of(view, "cleanup")[0]):
        assert row["phase"] == "Failed" and row["outputs"]["outcome"] == "changed", row
        assert f"{r.json()['requestId']} holds {name}" in row["outputs"]["note"]
    assert [x.action for x in requests_for(ctx, name)] == ["create", "update"]


def test_a_cleanup_delete_lost_with_its_transaction_is_opened_again_under_the_same_key(smoke_world):
    """Codex's mutation test of the cleanup's own delete: a worker dies after cleanup inserted its delete and before the
    commit. Nothing of it stays, and the next run of the job opens one delete under the same Idempotency-Key."""
    client, ctx, *_, keys = smoke_world
    op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    run_jobs(ctx, limit=50)
    made = rows_of(get(smoke_world, op_id), "smoke-test")[0]["outputs"]
    name = made["namespace"]
    assert request(smoke_world, made["createRequestId"])["status"] == "synced"
    assert client.post(f"/api/v1/operations/{op_id}:cancel", headers=auth(keys, "opal", **OPAL)).status_code == 200
    with ctx.db.session() as s:
        job = JobRepo(s).claim("worker-before-crash")
        assert job.kind == "operation_step" and job.payload["step"] == "cleanup", (job.kind, job.payload)
        jid = job.job_id
    s = ctx.db._sessions()
    try:
        HANDLERS["operation_step"](ctx, s, s.get(JobRow, jid))
        lost = s.scalars(select(ChangeRequestRow).where(ChangeRequestRow.namespace == name,
                                                        ChangeRequestRow.action == "delete")).one()
        assert lost.idempotency_key == f"{op_id}/cleanup/#delete"
    finally:
        s.rollback()                                 # the worker died before its commit
        s.close()
    assert [r.action for r in requests_for(ctx, name)] == ["create"]
    with ctx.db.session() as s:
        s.execute(update(JobRow).where(JobRow.job_id == jid).values(locked_until=utcnow()))
    drive(ctx)
    create, delete = requests_for(ctx, name)
    assert (create.idempotency_key, delete.idempotency_key) == (f"{op_id}/smoke-test/#create", f"{op_id}/cleanup/#delete")
    assert rows_of(get(smoke_world, op_id), "cleanup")[0]["outputs"]["deleteRequestId"] == delete.request_id
    approve(smoke_world, delete.request_id)
    drive(ctx)
    confirm_prune(smoke_world, name)
    drive(ctx)
    assert get(smoke_world, op_id)["phase"] == "Stopped"
    assert [r.action for r in requests_for(ctx, name)] == ["create", "delete"]


def test_a_delete_with_a_uid_sends_it_as_the_api_servers_precondition():
    """KubeClient.delete: DeleteOptions.preconditions.uid in the body (k8s.io/apimachinery meta/v1 types.go), and the 409
    the API server answers when another object holds the name is an error, never a delete done."""
    sent: list[httpx.Request] = []

    def handle(req: httpx.Request) -> httpx.Response:
        sent.append(req)
        return httpx.Response(409 if b"other" in req.content else 200, json={"kind": "Status"})

    client = KubeClient("C", "http://127.0.0.1", "example-marker")
    client._client = httpx.Client(base_url="http://127.0.0.1", transport=httpx.MockTransport(handle))
    try:
        client.delete("Namespace", None, "ns-a", uid="u-1")
        client.delete("Namespace", None, "ns-b")
        with pytest.raises(KubeError) as refused:
            client.delete("Namespace", None, "ns-c", uid="other")
    finally:
        client.close()
    assert refused.value.status == 409
    assert [(r.method, r.url.path) for r in sent] == [("DELETE", f"/api/v1/namespaces/ns-{x}") for x in "abc"]
    assert json.loads(sent[0].content) == {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": "u-1"}}
    assert sent[1].content == b""


# --------------------------------------------------------------------------- the delete, delegated (D5)


def test_a_delegated_delete_needs_what_the_starters_own_delete_needs(world, monkeypatch):
    """plan_delete's submitted_by. No auto-approval policy covers a delete that is not an expiry's (ApprovalRules._auto), so
    the rule that tells the two decisions apart is one that only a person's own delete meets: as svc-cmapi-workflows sends
    it, the delete needs one approver; as the starter's own, two; decided twice, it needs two."""
    client, ctx, git, kube, validator, keys = world
    created(world, "smoke-delegated")
    starter = engine.starter_identity({"sub": "sub-opal", "username": "opal", "employeeId": "123", "roles": OPAL["roles"]})
    actor = replace(starter, sub=engine.WORKFLOWS_CLIENT, username=engine.WORKFLOWS_CLIENT, kind="service",
                    client_id=engine.WORKFLOWS_CLIENT)
    rules = {"environments": {"dev": {"required": 0, "delete": 1}},
             "thresholds": [{"when": "automated == False", "add": 1}]}
    monkeypatch.setattr(ctx.cfg, "approvals", ApprovalRules(rules))
    etag = client.get("/api/v1/clusters/CRC/namespaces/smoke-delegated", headers=auth(keys, "opal", **OPAL)).json()["etag"]
    plan = ctx.pipeline.plan_delete(starter, "CRC", "smoke-delegated", if_match=etag, reason=ops.SMOKE_REASON,
                                    submitted_by=actor)
    sent = {k: v for k, v in plan.facts.items() if k != "starterApprovalFacts"}
    assert ctx.cfg.approvals.decide(sent).total == 1                          # as sent alone
    assert plan.requirement.total == 2 and plan.facts["starterApprovalFacts"] == \
        {"automated": False, "requesterClient": None, "reason": None}
    assert plan.facts["requesterClient"] == engine.WORKFLOWS_CLIENT and plan.facts["automated"] is True
    assert plan.requester.sub == "sub-opal" and plan.requester.record()["submittedByClient"] == engine.WORKFLOWS_CLIENT
    own = ctx.pipeline.plan_delete(starter, "CRC", "smoke-delegated", if_match=etag)
    assert "starterApprovalFacts" not in own.facts and own.facts["requesterClient"] is None   # a person's delete is as before
    assert own.requirement.total == 2 and own.requester.record().get("submittedByClient") is None


# --------------------------------------------------------------------------- the exit step in the engine (D9)

EXIT_TEMPLATE = {"name": "exit-test", "description": "test", "scope": "instance", "parameters": [],
                 "retry": {"limit": 0, "backoff": "1s", "factor": 1}, "steps": [{"name": "work"}], "onExit": "tidy"}


@pytest.fixture
def exit_template(world, monkeypatch):
    """A template of one step and an exit step, whose results each test sets: {step: [result, ...]}, one per call."""
    client, ctx, *_ = world
    results: dict[str, list] = {"work": [], "tidy": []}
    calls: list[str] = []

    def run(name):
        def fn(sc):
            calls.append(name)
            result = results[name].pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        return fn

    for name in results:
        monkeypatch.setitem(ops.STEPS, ("exit-test", name), run(name))
    monkeypatch.setitem(ctx.operations.templates, "exit-test", parse_template(EXIT_TEMPLATE, ops.STEPS))
    return results, calls


def test_an_exit_step_that_fails_fails_a_run_that_succeeded(world, exit_template):
    results, calls = exit_template
    results["work"].append(StepResult.done())
    results["tidy"].append(StepResult.failed("something remains"))
    op_id = start(world, "exit-test", {}, who=("adam", ADMIN)).json()["operationId"]
    drive(world[1])
    view = get(world, op_id, who=("adam", ADMIN))
    assert calls == ["work", "tidy"] and view["phase"] == "Failed", view["steps"]
    assert [s["step"] for s in view["report"]["steps"]] == ["work", "tidy"]


def test_the_exit_step_runs_after_a_step_failed_and_the_run_keeps_its_phase(world, exit_template):
    results, calls = exit_template
    results["work"].append(StepRefused("cannot"))
    results["tidy"].append(StepResult.done())
    op_id = start(world, "exit-test", {}, who=("adam", ADMIN)).json()["operationId"]
    drive(world[1])
    view = get(world, op_id, who=("adam", ADMIN))
    assert calls == ["work", "tidy"] and view["phase"] == "Failed"
    assert {s["step"]: s["phase"] for s in view["steps"]} == {"work": "Failed", "tidy": "Succeeded"}


def test_a_cancel_does_not_stop_the_exit_step(world, exit_template):
    client, ctx, *_, keys = world
    results, calls = exit_template
    results["work"].append(StepResult.wait("waiting"))
    results["tidy"].extend([StepResult.wait("tidying"), StepResult.done()])
    op_id = start(world, "exit-test", {}, who=("adam", ADMIN)).json()["operationId"]
    drive(ctx, rounds=1)
    r = client.post(f"/api/v1/operations/{op_id}:cancel", headers=auth(keys, "adam", **ADMIN))
    assert r.status_code == 200 and r.json()["phase"] == "Running", r.text
    assert {s["step"]: s["phase"] for s in r.json()["steps"]} == {"work": "Stopped", "tidy": "Running"}
    drive(ctx)
    view = get(world, op_id, who=("adam", ADMIN))
    assert calls == ["work", "tidy", "tidy"] and view["phase"] == "Stopped"
    assert {s["step"]: s["phase"] for s in view["steps"]} == {"work": "Stopped", "tidy": "Succeeded"}


def test_on_exit_names_a_function_under_a_name_no_step_has():
    steps = {("exit-test", "work"): lambda sc: None, ("exit-test", "tidy"): lambda sc: None}
    assert parse_template(EXIT_TEMPLATE, steps).on_exit.name == "tidy"
    with pytest.raises(ValueError, match="onExit tidy: no function"):
        parse_template(EXIT_TEMPLATE, {("exit-test", "work"): lambda sc: None})
    with pytest.raises(ValueError, match="no step of the template has"):
        parse_template({**EXIT_TEMPLATE, "onExit": "work"}, steps)


# --------------------------------------------------------------------------- integrations.yaml operations.smokeTest


def test_operations_smoke_test_is_read_and_checked():
    read = OperationsSettings.from_integrations({"operations": {"smokeTest": {**SMOKE, "tier": "small"}}}).smoke_test
    assert read == SmokeTest(labels=SMOKE["labels"], annotations=SMOKE["annotations"], tier="small")
    assert OperationsSettings.from_integrations({}).smoke_test == SmokeTest()
    for bad, words in (({"labels": ["a"]}, "labels is a mapping"), ({"annotations": {"a": 1}}, "annotations is a mapping"),
                       ({"tier": ""}, "tier is a tier's name"), ({"name": "x"}, "takes labels, annotations and tier"),
                       ("x", "must be a mapping")):
        with pytest.raises(ValueError, match=words):
            OperationsSettings.from_integrations({"operations": {"smokeTest": bad}})


def test_the_smoke_name_takes_the_instances_name_ends(world, monkeypatch):
    """D3 on CRC's company keys (deploy/manifests/environments/crc/20-config.yaml): the mnemonic starts every name and the
    environment ends it, so the smoke namespace is `<mnemonic>-cmapi-smoke-<hex>-<environment>`. CRC's smokeTest block is the
    one this test reads, so the deployed values make a name, and a create, that CRC's rules take."""
    client, ctx, *_ = world
    from cmapi.core.metadata import MetadataKeys

    config = next(d for d in yaml.safe_load_all((ROOT / "deploy/manifests/environments/crc/20-config.yaml").read_text())
                  if d and d.get("kind") == "ConfigMap" and d["metadata"]["name"] == "cmapi-config")["data"]
    monkeypatch.setattr(ctx.cfg, "metadata", MetadataKeys(yaml.safe_load(config["metadata-keys.yaml"])))
    settings = OperationsSettings.from_integrations(yaml.safe_load(config["integrations.yaml"]))
    monkeypatch.setattr(ctx.operations, "settings", settings)
    name = ops.smoke_name(ctx, "op-20261208-3f9a1c2e", "CRC")
    assert name == "abc-cmapi-smoke-3f9a1c2e-dev"
    # The create's own metadata check (Pipeline._metadata_refusal, as a person's create takes it) refuses nothing.
    smoke = settings.smoke_test
    sources = {"namespace": name, "environment": "dev", "cluster": "CRC", "instance": ctx.cfg.name}
    def refusal(labels):
        return ctx.pipeline._metadata_refusal(labels, dict(smoke.annotations), operator=False, current_labels={},
                                              current_annotations={}, sources=sources, existing=False, create=True)

    assert refusal(dict(smoke.labels)) is None
    assert refusal({k: v for k, v in smoke.labels.items() if k != "company.net/cl"}) is not None   # the check can refuse


ROOT = Path(__file__).resolve().parents[3]
