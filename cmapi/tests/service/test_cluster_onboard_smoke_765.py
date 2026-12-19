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
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import yaml
from sqlalchemy import select, text, update

from cmapi import ops
from cmapi.core import operations as engine
from cmapi.core.approvals import ApprovalRules
from cmapi.core.clients.kube import KubeClient, KubeError
from cmapi.core.db.models import ChangeRequestRow, JobRow
from cmapi.core.db.repo import JobRepo, utcnow
from cmapi.core.operations import OperationsSettings, SmokeTest, StepRefused, StepResult, parse_template
from cmapi.jobs import HANDLERS
from conftest import build_world
from test_flow import AMY, OPAL, auth, run_jobs
from test_operations_26 import ADMIN, created, drive, get, outdated, polls_due, rows_of, start

# What the suite's instance requires of a namespace (examples/cluster-configs/policies/metadata-keys.yaml): its team and its
# team's DL, in the domain emailDomains names.
SMOKE = {"labels": {"cmapi.net/team": "platform"}, "annotations": {"cmapi.net/team-dl": "platform@ephico2real.com"}}


@pytest.fixture
def smoke_world(test_config, fresh_db, keys, monkeypatch, tmp_path):
    """The suite's instance, with integrations.yaml operations.smokeTest set and enabled: the path a deployment takes."""
    config = tmp_path / "config"
    shutil.copytree(test_config, config)
    raw = yaml.safe_load((config / "integrations.yaml").read_text())
    raw["operations"] = {"engine": "builtin", "smokeTest": {**SMOKE, "enabled": True}}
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
    """The sync timeout (delivery.syncTimeout): the create ends sync_failed, the open state a person ends by :retry, a smoke
    request being never reverted (D7, D14). The step waits and says so; a :retry after the cause is fixed resumes the smoke
    test in the same run."""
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
    assert "not confirmed after" in smoke["outputs"]["note"] and ":revert" not in smoke["outputs"]["note"]     # D14
    assert "deleteRequestId" not in smoke["outputs"]

    monkeypatch.undo()                                   # the cause is fixed
    r = client.post(f"/api/v1/requests/{create_id}:retry", headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text
    drive(ctx)
    smoke = rows_of(get(smoke_world, op_id), "smoke-test")[0]
    assert request(smoke_world, create_id)["status"] == "synced"
    assert request(smoke_world, smoke["outputs"]["deleteRequestId"])["status"] == "pending_approval", smoke


def test_a_retried_smoke_create_goes_on_only_on_the_namespace_it_made(smoke_world, monkeypatch):
    """H1 of the second #1047 review, on a resumed delivery: the create made its namespace and recorded its UID, then ended
    sync_failed. Before the :retry, a copy of the namespace with another UID took its place. The retry writes nothing over
    the copy: the create is sync_failed again, naming the UID it made."""
    client, ctx, git, kube, validator, keys = smoke_world
    apply_mod = importlib.import_module("cmapi.jobs.apply")
    monkeypatch.setattr(apply_mod, "confirmed_by_read", lambda *a, **k: (False, "the reader has not seen the apply yet"))
    monkeypatch.setattr(ctx, "delivery", replace(ctx.delivery, sync_timeout_seconds=0))
    op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    drive(ctx)
    create_id = rows_of(get(smoke_world, op_id), "smoke-test")[0]["outputs"]["createRequestId"]
    assert request(smoke_world, create_id)["status"] == "sync_failed"
    name = smoke_name(op_id)
    copied = copy.deepcopy(kube.objects[("Namespace", "", name)])
    copied["metadata"]["uid"] = "made-since"
    kube.objects[("Namespace", "", name)] = copy.deepcopy(copied)
    monkeypatch.undo()
    assert client.post(f"/api/v1/requests/{create_id}:retry", headers=auth(keys, "opal", **OPAL)).status_code == 200
    drive(ctx)
    assert request(smoke_world, create_id)["status"] == "sync_failed", notes(ctx, create_id)
    assert "is not the namespace this request made" in notes(ctx, create_id)
    assert kube.objects[("Namespace", "", name)] == copied and [r.action for r in requests_for(ctx, name)] == ["create"]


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
        assert "an operator removes it by hand" in row["outputs"]["note"]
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
# The #1047 reviews: the smoke test deletes what its own create made, identified by that create's recorded UID and files,
# never by the name alone; and a smoke name is taken by no other request (D13). The owner's rule: never delete what cmapi
# did not create.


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


def synced_create(world) -> tuple[str, str, str]:
    """A run driven until its smoke create is synced; the step's next poll, which opens the delete, is not due yet."""
    client, ctx, *_ = world
    op_id = start(world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    run_jobs(ctx, limit=50)
    name = smoke_name(op_id)
    create, = requests_for(ctx, name)
    assert create.status == "synced"
    return op_id, name, create.request_id


def notes(ctx, rid: str) -> str:
    """Every note on the request's timeline, one per line."""
    from cmapi.core.db.repo import RequestRepo

    with ctx.db.session() as s:
        return "\n".join(e.note for e in RequestRepo(s).events(rid) if e.note)


class RecordingDeliverer:
    """The world's cluster as the deliverer sees it, with each delete recorded and, when `absent` is set, the Namespace read
    answered as gone, as a deliverer whose read and the reader's disagree."""

    def __init__(self, kube, absent: str | None = None):
        self.kube, self.absent, self.deletes = kube, absent, []

    def __getattr__(self, name):
        return getattr(self.kube, name)

    def get_object(self, kind, namespace, name):
        return None if (kind, name) == ("Namespace", self.absent) else self.kube.get_object(kind, namespace, name)

    def delete(self, kind, namespace, name, **kw):
        self.deletes.append((kind, name, kw))
        return self.kube.delete(kind, namespace, name, **kw)


def test_no_request_but_the_smoke_tests_takes_a_smoke_name(smoke_world):
    """D13: a name of cluster-onboard's smoke test (cmapi-smoke-..., between the instance's name ends) is refused for every
    other request, a person's create, change, delete and adoption included (422 reserved-namespace), so only the smoke test
    makes such a namespace, and its run alone changes or deletes it."""
    client, ctx, git, kube, validator, keys = smoke_world
    h = auth(keys, "opal", **OPAL)
    body = {"namespace": "cmapi-smoke-0123abcd", "tier": "small", **SMOKE}
    r = client.post("/api/v1/clusters/CRC/namespaces", json=body, headers=h)
    assert (r.status_code, r.json().get("code")) == (422, "reserved-namespace"), r.text
    kube.add_unmanaged_namespace("abc-cmapi-smoke-0123abcd-dev")
    r = client.post("/api/v1/clusters/CRC/namespaces/abc-cmapi-smoke-0123abcd-dev:adopt?dryRun=true",
                    json={"justification": "take it"}, headers=h)
    assert (r.status_code, r.json().get("code")) == (422, "reserved-namespace"), r.text
    op_id, name, create_id = synced_create(smoke_world)
    etag = client.get(f"/api/v1/clusters/CRC/namespaces/{name}", headers=h).json()["etag"]
    r = client.patch(f"/api/v1/clusters/CRC/namespaces/{name}", json={"labels": {"cmapi.net/cost-center": "cc-1234"}},
                     headers={**h, "If-Match": etag})
    assert (r.status_code, r.json().get("code")) == (422, "reserved-namespace"), r.text
    r = client.delete(f"/api/v1/clusters/CRC/namespaces/{name}", headers={**h, "If-Match": etag})
    assert (r.status_code, r.json().get("code")) == (422, "reserved-namespace"), r.text
    assert [x.request_id for x in requests_for(ctx, name)] == [create_id]


@pytest.mark.parametrize("when", ["before-the-step", "before-the-apply", "at-the-write"])
def test_the_smoke_create_makes_its_namespace_or_writes_nothing(smoke_world, monkeypatch, when):
    """H1 of the second #1047 review: a managed namespace made under the name before the create's first write would be taken
    over by server-side apply and later deleted as the smoke test's. The first write is a create-only POST, which the API
    server refuses (409) for a name it holds, at whatever moment the other namespace appeared, even after any read: the create
    fails with nothing applied, cleanup has nothing to remove, and the other namespace is as it was."""
    client, ctx, git, kube, validator, keys = smoke_world
    key = None
    if when == "before-the-step":
        op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
        name = smoke_name(op_id)
        kube.objects[("Namespace", "", name)] = theirs(name)
    else:
        op_id, name, create_id = opened_create(smoke_world)
        key = ("Namespace", "", name)
        if when == "before-the-apply":
            kube.objects[key] = theirs(name)
        else:
            for method in ("apply", "create"):          # the other namespace appears after every read, as the write arrives
                real = getattr(kube, method)

                def arrives(doc, *a, _real=real, **k):
                    if (doc["kind"], doc["metadata"]["name"]) == ("Namespace", name) and key not in kube.objects:
                        kube.objects[key] = theirs(name)
                    return _real(doc, *a, **k)
                monkeypatch.setattr(kube, method, arrives)
    drive(ctx)
    view = get(smoke_world, op_id)
    made = requests_for(ctx, name)
    assert [(r.action, r.status) for r in made] == [("create", "failed")], (view["steps"], notes(ctx, made[0].request_id))
    create_id = made[0].request_id
    assert "exists on the cluster: this request makes its namespace with a create-only write" in notes(ctx, create_id)
    smoke, tidy = rows_of(view, "smoke-test")[0], rows_of(view, "cleanup")[0]
    assert view["phase"] == "Failed" and smoke["phase"] == "Failed" and tidy["outputs"]["outcome"] == "nothing", view["steps"]
    assert kube.objects[("Namespace", "", name)] == theirs(name)


def test_after_a_hand_merge_the_create_makes_its_namespace_and_is_never_reverted(smoke_world):
    """A person merges the smoke create's PR on the host before cmapi applies it: watch_sync then applies the folder from
    main, the other path to the cluster, with the same create-only first write. A namespace made under the name meanwhile is
    left as it was, and the create waits for a person (sync_failed). H4: its :revert, an ordinary delete of the folder that
    the prune would carry out on the other namespace, is refused (D14)."""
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
    kube.objects[("Namespace", "", name)] = theirs(name)
    drive(ctx)
    assert request(smoke_world, create_id)["status"] == "sync_failed", notes(ctx, create_id)
    assert "exists on the cluster: this request makes its namespace with a create-only write" in notes(ctx, create_id)
    assert rows_of(get(smoke_world, op_id), "smoke-test")[0]["phase"] == "Waiting"
    r = client.post(f"/api/v1/requests/{create_id}:revert", headers=auth(keys, "opal", **OPAL))
    assert (r.status_code, r.json().get("code")) == (409, "invalid-transition") and "never reverted" in r.json()["detail"], r.text
    with ctx.db.session() as s:                      # a revert queued before the refusal, as a job of an older build is
        JobRepo(s).enqueue("open_revert", request_id=create_id, cluster_id="CRC", payload={"by": "opal"})
    drive(ctx)
    assert request(smoke_world, create_id)["status"] == "sync_failed"
    assert kube.objects[("Namespace", "", name)] == theirs(name) and [x.action for x in requests_for(ctx, name)] == ["create"]


@pytest.mark.parametrize("change", ["copied", "gone", "uidless"])
def test_the_smoke_delete_needs_the_namespace_its_create_made(smoke_world, change):
    """H1 and H2 of the second #1047 review, at the delete's opening: the namespace on the cluster is a copy of the smoke one
    with its labels and annotations and another UID, or none is there, or one with no UID. Each is not the object whose UID
    the create recorded when it made it, so no delete is opened and Git is left as it is."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, name, create_id = synced_create(smoke_world)
    key = ("Namespace", "", name)
    obj = copy.deepcopy(kube.objects.pop(key))
    if change != "gone":
        obj["metadata"].pop("uid")
        if change == "copied":
            obj["metadata"]["uid"] = "replacement"
        kube.objects[key] = obj
    folder = {p: t for p, t in git.branches["main"].items() if p.startswith(f"clusters/CRC/namespaces/{name}/")}
    drive(ctx)
    view = get(smoke_world, op_id)
    smoke = rows_of(view, "smoke-test")[0]
    assert smoke["phase"] == "Failed" and smoke["outputs"]["outcome"] == "changed", view["steps"]
    assert f"is not the namespace that the smoke create {create_id} made" in smoke["outputs"]["note"], smoke
    assert [x.action for x in requests_for(ctx, name)] == ["create"]
    assert {p: t for p, t in git.branches["main"].items() if p.startswith(f"clusters/CRC/namespaces/{name}/")} == folder


def test_the_prune_deletes_only_the_namespace_its_create_made(smoke_world):
    """The delete waits for the operator's prune confirmation, for hours if need be. A namespace made under the name in that
    time, even one that copies the smoke namespace's labels and annotations, is another object: the prune deletes the UID
    the create recorded and no other, so it deletes nothing and the delete waits for a person."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, smoke = to_the_prune(smoke_world)
    name, delete_id = smoke_name(op_id), smoke["outputs"]["deleteRequestId"]
    assert f"made {name} with a create-only write (UID {kube.objects[('Namespace', '', name)]['metadata']['uid']})" in \
        notes(ctx, smoke["outputs"]["createRequestId"])
    copied = copy.deepcopy(kube.objects[("Namespace", "", name)])
    copied["metadata"]["uid"] = "made-since"
    kube.objects[("Namespace", "", name)] = copy.deepcopy(copied)
    confirm_prune(smoke_world, name)
    drive(ctx)
    assert kube.objects[("Namespace", "", name)] == copied
    assert request(smoke_world, delete_id)["status"] == "sync_failed"
    assert "is not the namespace its smoke create made" in notes(ctx, delete_id)


def test_a_smoke_prune_with_no_record_of_its_namespace_deletes_nothing(smoke_world):
    """H2: a smoke delete whose create left no record of the namespace it made (a row from before the record, or one lost) is
    never pruned by its name: the managed namespace there now is left as it is, and no delete is sent."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, smoke = to_the_prune(smoke_world)
    name, delete_id, create_id = smoke_name(op_id), smoke["outputs"]["deleteRequestId"], smoke["outputs"]["createRequestId"]
    with ctx.db.session() as s:                      # the record is gone, as on a row written before it existed
        s.execute(text("delete from request_events where request_id = :r and event = 'namespace_created'"), {"r": create_id})
        row = s.get(ChangeRequestRow, delete_id)
        row.plan = {**row.plan, "facts": {k: v for k, v in row.plan["facts"].items() if k != "liveNamespace"}}
    replacement = theirs(name)
    kube.objects[("Namespace", "", name)] = copy.deepcopy(replacement)
    deliverer = RecordingDeliverer(kube)
    ctx.deliverer_factory = lambda cid: deliverer
    confirm_prune(smoke_world, name)
    drive(ctx)
    assert deliverer.deletes == [] and kube.objects[("Namespace", "", name)] == replacement
    assert request(smoke_world, delete_id)["status"] == "sync_failed"


def test_a_smoke_prune_whose_deliverer_finds_no_namespace_sends_no_delete(smoke_world):
    """H2: the reader sees the namespace and the deliverer's own read finds none. A smoke prune never sends a delete for a
    namespace it did not see: nothing is deleted, and the request waits."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, smoke = to_the_prune(smoke_world)
    name, delete_id = smoke_name(op_id), smoke["outputs"]["deleteRequestId"]
    deliverer = RecordingDeliverer(kube, absent=name)
    ctx.deliverer_factory = lambda cid: deliverer
    confirm_prune(smoke_world, name)
    drive(ctx)
    assert deliverer.deletes == [] and ("Namespace", "", name) in kube.objects
    assert request(smoke_world, delete_id)["status"] == "awaiting_prune"


def test_the_prune_deletes_nothing_when_a_pod_was_put_in_the_namespace(smoke_world):
    """The namespace's delete takes all it holds (Kubernetes: "This deletes everything under the namespace"). A pod put in it
    while the delete waited for the operator is someone's work: read just before the delete, it stops the prune. A pod made
    after that read is the residual window (D16): Kubernetes has no delete-if-empty."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, smoke = to_the_prune(smoke_world)
    name, delete_id = smoke_name(op_id), smoke["outputs"]["deleteRequestId"]
    kube.objects[("Pod", name, "their-app")] = {"kind": "Pod", "metadata": {"name": "their-app", "namespace": name}}
    confirm_prune(smoke_world, name)
    drive(ctx)
    assert ("Namespace", "", name) in kube.objects and ("Pod", name, "their-app") in kube.objects
    assert request(smoke_world, delete_id)["status"] == "sync_failed"
    assert f"{name} holds 1 pod(s) and 0 PVC(s), which the smoke test does not make" in notes(ctx, delete_id)


def test_a_workload_list_that_keeps_failing_ends_the_prune_at_its_timeout(smoke_world, monkeypatch):
    """M2 of the second #1047 review: the Namespace read succeeds on every pass and the Pod list fails. The list has its own
    clock, so delivery.syncTimeout ends the wait (sync_failed) as it ends any unreadable cluster's, with nothing deleted."""
    watch = importlib.import_module("cmapi.jobs.watch_sync")      # the package's name `watch_sync` is the job function
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, smoke = to_the_prune(smoke_world)
    name, delete_id = smoke_name(op_id), smoke["outputs"]["deleteRequestId"]
    monkeypatch.setattr(ctx, "delivery", replace(ctx.delivery, sync_timeout_seconds=60))
    clock = [datetime.now(timezone.utc)]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]
    monkeypatch.setattr(watch, "datetime", Clock)
    kube.forbidden_kinds.add("Pod")
    confirm_prune(smoke_world, name)
    run_jobs(ctx)
    assert request(smoke_world, delete_id)["status"] == "awaiting_prune"
    clock[0] += timedelta(seconds=120)
    with ctx.db.session() as s:
        s.execute(update(JobRow).where(JobRow.kind == "prune", JobRow.done_at.is_(None)).values(run_after=utcnow()))
    run_jobs(ctx)
    assert request(smoke_world, delete_id)["status"] == "sync_failed", notes(ctx, delete_id)
    assert ("Namespace", "", name) in kube.objects


def test_the_prune_sends_the_uid_it_read_as_the_deletes_precondition(smoke_world, monkeypatch):
    """The window between the deliverer's read and its delete: the namespace read is the smoke one, and the one there when
    the delete arrives is not. The UID goes with the delete as DeleteOptions.preconditions, so the API server answers 409 and
    nothing is deleted. The request says so and ends sync_failed, as every refused prune (#1051, #1052)."""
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
    send, conflicts = kube.delete, []

    def record_delete(kind, namespace, target, *, uid=None):
        # The DELETE is sent and the cluster answers it: the 409 is the API server's, not one the test supplies.
        try:
            return send(kind, namespace, target, uid=uid)
        except KubeError as exc:
            conflicts.append((kind, namespace, target, uid, exc.status))
            raise

    monkeypatch.setattr(kube, "delete", record_delete)
    confirm_prune(smoke_world, name)
    drive(ctx)
    assert conflicts == [("Namespace", None, name, read["metadata"]["uid"], 409)]
    assert kube.objects[("Namespace", "", name)] == copied
    refused = request(smoke_world, delete_id)
    assert refused["status"] == "sync_failed", refused["status"]
    expected = ("409", "nothing deleted", read["metadata"]["uid"], copied["metadata"]["uid"])
    assert any(all(part in (e["note"] or "") for part in expected) for e in refused["events"]), refused["events"]


@pytest.mark.parametrize("when", ["before-create", "after-create"])
def test_a_file_in_the_folder_that_the_create_did_not_write_is_never_deleted(smoke_world, when):
    """A delete removes every file of the folder at any depth (#616), while a plan reads only the manifests directly in it. A
    file someone put there outside cmapi, before the create or after it, is refused: before, by the create's plan, as a
    folder Git holds already; after, as a path the smoke create did not write."""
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


def test_a_manifest_put_in_the_folder_while_the_create_is_planned_is_never_taken(smoke_world, monkeypatch):
    """H5 of the second #1047 review: the folder must be empty at the commit the create's plan reads, not at an earlier one.
    A manifest lands in the folder just after the plan's own read. The create is planned on the commit without it, so its
    delivery finds the folder moved (superseded) and writes nothing; the other file is never part of the smoke test's."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    name = smoke_name(op_id)
    path = f"clusters/CRC/namespaces/{name}/resourcequota-theirs.yaml"
    text_of_theirs = yaml.safe_dump({"apiVersion": "v1", "kind": "ResourceQuota",
                                     "metadata": {"name": "theirs", "namespace": name}, "spec": {"hard": {"pods": "3"}}})
    real = ctx.pipeline.removable_folder
    landed = []

    def lands(cluster_id, ns, ref):
        found = real(cluster_id, ns, ref)
        if ns == name and not landed:
            landed.append(path)
            git.tamper("main", path, text_of_theirs)
        return found
    monkeypatch.setattr(ctx.pipeline, "removable_folder", lands)
    drive(ctx)
    view = get(smoke_world, op_id)
    assert landed and view["phase"] == "Failed", view["steps"]
    assert git.branches["main"][path] == text_of_theirs and kube.get_object("Namespace", None, name) is None
    assert [(r.action, r.status) for r in requests_for(ctx, name)] in ([], [("create", "superseded")])


def test_a_tiers_rerender_leaves_a_smoke_namespace_to_its_run(smoke_world):
    """D13: a tiers-rerender selects no smoke namespace, so no request of another changes it (the first #1047 review
    reproduced a re-rendered quota that kept namespace.yaml's ID and was then deleted). Its catalog's change of the quota,
    made here in Git outside cmapi, is a file not as the create wrote it: the smoke test opens no delete."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, name, create_id = synced_create(smoke_world)
    outdated(smoke_world, name, "6")                 # Git and the cluster hold the quota as an older catalog rendered it
    rerender = start(smoke_world, "tiers-rerender", {"tier": "small", "environments": ["dev"]}).json()["operationId"]
    for _ in range(6):
        with ctx.db.session() as s:                  # the re-render's polls only: the smoke test waits meanwhile
            s.execute(update(JobRow).where(JobRow.kind == "operation_step", JobRow.done_at.is_(None),
                                           JobRow.payload["operationId"].astext == rerender).values(run_after=utcnow()))
        if not run_jobs(ctx, limit=50):
            break
    assert rows_of(get(smoke_world, rerender), "select-outdated")[0]["outputs"]["count"] == 0
    assert [r.action for r in requests_for(ctx, name)] == ["create"]
    drive(ctx)
    smoke = rows_of(get(smoke_world, op_id), "smoke-test")[0]
    assert smoke["outputs"]["outcome"] == "changed", smoke
    assert f"resourcequota-{name}-quota.yaml is not as the smoke create {create_id} wrote it" in smoke["outputs"]["note"], smoke
    assert [r.action for r in requests_for(ctx, name)] == ["create"]


def test_reconcile_rebuilds_no_smoke_request(smoke_world):
    """H6 of the second #1047 review: after a database restore, reconcile rebuilds a request from its bot branch, and Git
    does not say that a branch is the smoke test's. A smoke name is refused (D13), so the branch is reported, never rebuilt
    as an ordinary delete or create that would lose the smoke test's checks."""
    from cmapi.core.errors import Problem

    client, ctx, git, kube, validator, keys = smoke_world
    op_id, name, create_id = synced_create(smoke_world)
    starter = engine.starter_identity({"sub": "sub-opal", "username": "opal", "employeeId": "123", "roles": OPAL["roles"]})
    actor = replace(starter, sub=engine.WORKFLOWS_CLIENT, username=engine.WORKFLOWS_CLIENT, kind="service",
                    client_id=engine.WORKFLOWS_CLIENT)
    prev = {p: t for p, t in git.branches["main"].items() if p.startswith(f"clusters/CRC/namespaces/{name}/")}
    with ctx.db.session() as s:
        with pytest.raises(Problem) as refused:
            ctx.pipeline.plan_rebuild(starter, actor, "CRC", name, action="delete", request_id="req-20261208-0999",
                                      files=dict.fromkeys(prev), prev=prev, base_sha=git.heads["main"],
                                      rebuilt={"branch": "cmapi/CRC/req-20261208-0999"}, session=s)
    assert (refused.value.status, refused.value.code) == (422, "reserved-namespace")


@pytest.mark.parametrize("mode", ["argocd", "gitops"])
def test_the_smoke_test_runs_only_where_cmapi_delivers(smoke_world, monkeypatch, mode):
    """M1 of the second #1047 review, D15: in argocd and gitops modes another deliverer applies and prunes, and it reads
    neither the create-only write nor the recorded UID. The step refuses before it opens anything."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    for _ in range(4):
        run_jobs(ctx, limit=1)                       # the steps before it, in apply mode
    monkeypatch.setattr(ctx, "delivery", replace(ctx.delivery, mode=mode))
    polls_due(ctx)
    assert run_jobs(ctx, limit=1) == ["operation_step"]          # the smoke step, once
    assert requests_for(ctx, smoke_name(op_id)) == []
    drive(ctx)
    view = get(smoke_world, op_id)
    smoke = rows_of(view, "smoke-test")[0]
    assert smoke["phase"] == "Failed" and f"delivered in {mode} mode" in smoke["lastError"], view["steps"]
    assert requests_for(ctx, smoke_name(op_id)) == [] and view["phase"] == "Failed"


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


def test_kube_client_create_is_a_post_and_delete_sends_the_uid_precondition():
    """KubeClient.create is a POST, which the API server answers with 409 for a name it holds (the API conventions,
    Idempotency); KubeClient.delete sends DeleteOptions.preconditions.uid (k8s.io/apimachinery meta/v1 types.go) and takes the
    409 for another object as an error, never a delete done."""
    sent: list[httpx.Request] = []

    def handle(req: httpx.Request) -> httpx.Response:
        sent.append(req)
        if req.method == "POST":
            held = json.loads(req.content)["metadata"]["name"] == "held"
            return httpx.Response(409, json={"reason": "AlreadyExists"}) if held else \
                httpx.Response(201, json={**json.loads(req.content), "metadata": {"name": "ns-new", "uid": "u-new"}})
        return httpx.Response(409 if b"other" in req.content else 200, json={"kind": "Status"})

    client = KubeClient("C", "http://127.0.0.1", "example-marker")
    client._client = httpx.Client(base_url="http://127.0.0.1", transport=httpx.MockTransport(handle))
    try:
        made = client.create({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "ns-new"}})
        with pytest.raises(KubeError) as held:
            client.create({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "held"}})
        client.delete("Namespace", None, "ns-a", uid="u-1")
        client.delete("Namespace", None, "ns-b")
        with pytest.raises(KubeError) as refused:
            client.delete("Namespace", None, "ns-c", uid="other")
    finally:
        client.close()
    assert made["metadata"]["uid"] == "u-new" and held.value.status == 409 and refused.value.status == 409
    assert [(r.method, r.url.path) for r in sent] == [("POST", "/api/v1/namespaces"), ("POST", "/api/v1/namespaces"),
                                                     *[("DELETE", f"/api/v1/namespaces/ns-{x}") for x in "abc"]]
    assert json.loads(sent[2].content) == {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": "u-1"}}
    assert sent[3].content == b""


# --------------------------------------------------------------------------- the third #1047 review (owner decision 37)


def test_the_smoke_namespace_is_written_once_by_its_create_only_post(smoke_world):
    """High 1: after the POST, the folder's server-side apply sent the Namespace again by its name, which a replacement made
    since would take. The Namespace is written once, by the POST; the apply writes the other objects only."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, name, create_id = synced_create(smoke_world)
    assert kube.applied.count(f"Namespace//{name}") == 1, kube.applied
    assert any(a.startswith(f"ResourceQuota/{name}/") for a in kube.applied)


def test_a_second_smoke_run_under_the_same_name_needs_its_own_birth(smoke_world, monkeypatch):
    """High 2: the name keeps only the operation ID's last eight hex, so two runs can share it. The second run's create reads
    its own record, never the first's: after the first run's namespace is gone, it makes a namespace of its own (a new UID)."""
    client, ctx, git, kube, validator, keys = smoke_world
    first, smoke = to_the_prune(smoke_world)
    name = smoke_name(first)
    uid_a = kube.objects[("Namespace", "", name)]["metadata"]["uid"]
    confirm_prune(smoke_world, name)
    drive(ctx)
    assert get(smoke_world, first)["phase"] == "Succeeded"
    monkeypatch.setattr(ops, "smoke_name", lambda *args: name)
    second = start(smoke_world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    drive(ctx)
    create_b = rows_of(get(smoke_world, second), "smoke-test")[0]["outputs"]["createRequestId"]
    assert create_b != smoke["outputs"]["createRequestId"] and request(smoke_world, create_b)["status"] == "synced", \
        notes(ctx, create_b)
    uid_b = kube.objects[("Namespace", "", name)]["metadata"]["uid"]
    assert uid_b != uid_a and f"(UID {uid_b})" in notes(ctx, create_b)


def test_a_create_of_a_smoke_name_that_is_not_the_smoke_tests_is_never_delivered(smoke_world):
    """High 2: a create of a now-reserved name that an older build planned and approved, before D13, reaches the delivery
    without a planner. It is not the smoke step's (its reason and its sending client are cmapi's to set), so nothing is made
    and no record of a birth is written."""
    from cmapi.core.db.repo import RequestRepo

    client, ctx, git, kube, validator, keys = smoke_world
    person = engine.starter_identity({"sub": "sub-opal", "username": "opal", "employeeId": "123", "roles": OPAL["roles"]})
    name = "cmapi-smoke-0badc0de"
    with ctx.db.session() as s:                      # planned as an older build planned it, before the name was reserved
        plan = ctx.pipeline.plan_namespace(person, "CRC", {"namespace": name, "tier": "small", **SMOKE}, action="create",
                                           smoke=True)
        rid = ctx.pipeline.submit(person, plan, RequestRepo(s), JobRepo(s), idempotency_key=None, body_fingerprint="x",
                                  justification="approved before the upgrade").request_id
    run_jobs(ctx, limit=50)
    events = client.get(f"/api/v1/requests/{rid}/events", headers=auth(keys, "opal", **OPAL)).json()["events"]
    assert kube.get_object("Namespace", None, name) is None and "namespace_created" not in [e["event"] for e in events]
    assert request(smoke_world, rid)["status"] == "failed" and "is not cluster-onboard's smoke test's" in notes(ctx, rid)


def test_an_answer_without_a_uid_stops_the_smoke_create(smoke_world, monkeypatch):
    """High 2: the POST's answer must name the namespace's UID. Without one, what was made is not known: no record is
    written and nothing more is applied, and an operator checks it."""
    client, ctx, git, kube, validator, keys = smoke_world
    real = kube.create

    def no_uid(doc):
        made = copy.deepcopy(real(doc))
        made["metadata"].pop("uid", None)
        return made
    monkeypatch.setattr(kube, "create", no_uid)
    op_id, name, create_id = opened_create(smoke_world)
    drive(ctx)
    assert not any(k[0] == "ResourceQuota" and k[1] == name for k in kube.objects), kube.objects.keys()
    assert "(UID " not in notes(ctx, create_id) and "names no UID" in notes(ctx, create_id)
    assert request(smoke_world, create_id)["status"] == "sync_failed"


@pytest.mark.parametrize("kind", ["Pod", "PersistentVolumeClaim", "reader-absent"])
def test_the_prune_counts_and_confirms_on_the_cluster_it_deletes_on(smoke_world, kind):
    """High 3: the workload lists and the absence came from the registry's reader, the delete from the deliverer. A reader
    that reads another cluster (an import re-pointed) saw an empty namespace, or none, while the deliverer's namespace held
    a workload. The reader must see the same object (the recorded UID) and count on it; absence is the deliverer's."""
    from conftest import FakeKube

    client, ctx, git, reader, validator, keys = smoke_world
    op_id, smoke = to_the_prune(smoke_world)
    name, delete_id = smoke_name(op_id), smoke["outputs"]["deleteRequestId"]
    target = FakeKube()
    target.objects = copy.deepcopy(reader.objects)
    workload = ("Pod" if kind == "reader-absent" else kind, name, "already-here")
    target.objects[workload] = {"kind": workload[0], "metadata": {"namespace": name, "name": "already-here"}}
    if kind == "reader-absent":
        reader.objects.pop(("Namespace", "", name))
    else:
        reader.objects[("Namespace", "", name)] = theirs(name)
    deliverer = RecordingDeliverer(target)
    ctx.deliverer_factory = lambda cid: deliverer
    confirm_prune(smoke_world, name)
    drive(ctx)
    assert deliverer.deletes == [] and workload in target.objects
    assert request(smoke_world, delete_id)["status"] != "synced"


@pytest.mark.parametrize("when", ["before-the-delete", "before-the-merge"])
def test_a_delivery_mode_changed_during_the_run_stops_the_smoke_test(smoke_world, monkeypatch, when):
    """Medium 1: apply mode was checked only when the create was opened. A mode changed later would open the delete, or merge
    the create, for another deliverer that reads neither the create-only write nor the recorded UID."""
    client, ctx, git, kube, validator, keys = smoke_world
    if when == "before-the-delete":
        op_id, name, create_id = synced_create(smoke_world)
    else:
        op_id, name, create_id = opened_create(smoke_world)
    before = dict(git.branches["main"])
    monkeypatch.setattr(ctx, "delivery", replace(ctx.delivery, mode="gitops"))
    drive(ctx)
    assert [r.request_id for r in requests_for(ctx, name)] == [create_id]
    assert git.branches["main"] == before and request(smoke_world, create_id)["status"] in ("synced", "failed")
    smoke = rows_of(get(smoke_world, op_id), "smoke-test")[0]
    assert smoke["phase"] == "Failed", smoke


def test_a_nested_file_after_a_clean_plan_supersedes_the_smoke_create(smoke_world):
    """Medium 2: the plan found the folder empty, and a nested file landed before the branch was pushed. push_branch read
    only the manifests directly in the folder, so the create went on into an occupied folder. It is superseded, with
    nothing written to the cluster and the file left as it was."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, name, create_id = opened_create(smoke_world)
    path = f"clusters/CRC/namespaces/{name}/notes/owner.txt"
    git.tamper("main", path, "retain me")
    drive(ctx)
    assert request(smoke_world, create_id)["status"] == "superseded"
    assert kube.get_object("Namespace", None, name) is None and git.branches["main"][path] == "retain me"


def test_a_failed_smoke_create_is_not_retried_after_its_run_ended(smoke_world):
    """Medium 3: a smoke create that failed ended its step and the run's cleanup with it. A :retry once the cause is gone
    would make a namespace that no run waits to delete; it is refused, and a new run of cluster-onboard tries again."""
    client, ctx, git, kube, validator, keys = smoke_world
    op_id, name, create_id = opened_create(smoke_world)
    kube.objects[("Namespace", "", name)] = theirs(name)
    drive(ctx)
    assert request(smoke_world, create_id)["status"] == "failed" and get(smoke_world, op_id)["phase"] == "Failed"
    kube.objects.pop(("Namespace", "", name))
    r = client.post(f"/api/v1/requests/{create_id}:retry", headers=auth(keys, "opal", **OPAL))
    assert (r.status_code, r.json().get("code")) == (409, "invalid-transition"), r.text
    drive(ctx)
    assert kube.get_object("Namespace", None, name) is None
    assert [x.status for x in requests_for(ctx, name)] == ["failed"]


def test_the_smoke_test_is_off_unless_enabled(world):
    """Owner decision 37: integrations.yaml operations.smokeTest.enabled is false unless set (the suite's instance sets
    none). The step is Skipped with the reason, opens nothing, and the run still succeeds: Skipped is not a pass."""
    client, ctx, git, kube, validator, keys = world
    assert OperationsSettings.from_integrations({}).smoke_test.enabled is False
    op_id = start(world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    drive(ctx)
    view = get(world, op_id)
    smoke = rows_of(view, "smoke-test")[0]
    assert smoke["phase"] == "Skipped" and smoke["outputs"]["outcome"] == "not-enabled", smoke
    assert "operations.smokeTest.enabled is false" in smoke["outputs"]["note"] and view["phase"] == "Succeeded"
    assert client.get("/api/v1/requests", headers=auth(keys, "opal", **OPAL)).json()["page"]["total"] == 0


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
    raw = {**SMOKE, "tier": "small", "enabled": True}
    read = OperationsSettings.from_integrations({"operations": {"smokeTest": raw}}).smoke_test
    assert read == SmokeTest(enabled=True, labels=SMOKE["labels"], annotations=SMOKE["annotations"], tier="small")
    assert OperationsSettings.from_integrations({}).smoke_test == SmokeTest() and SmokeTest().enabled is False
    for bad, words in (({"labels": ["a"]}, "labels is a mapping"), ({"annotations": {"a": 1}}, "annotations is a mapping"),
                       ({"tier": ""}, "tier is a tier's name"), ({"name": "x"}, "takes enabled, labels, annotations and tier"),
                       ({"enabled": "yes"}, "enabled is true or false"), ("x", "must be a mapping")):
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
