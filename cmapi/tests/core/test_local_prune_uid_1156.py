"""#1156: the local reference app (examples/local) deletes only the namespace its plan read, and says so only once it is gone.

Before the fix it ran `kubectl delete namespace NAME --wait=false --ignore-not-found`. A namespace deleted and made again
between the plan and the prune was deleted, and the request was `synced` while a finalizer still held the namespace. The
service has the same rule since #1051 (jobs/watch_sync.py, prune).

#1183: it deletes no namespace without the label `cmapi.net/managed=true`, and a read of the cluster that fails is never taken
for "there is no namespace". The service checks the label at its prune too (_managed, in the same file).

#1185: the worker applies nothing over a namespace without that label, as the service's apply (same file, watch_sync).

kubectl is a script here, run by the app as it runs the real one. It answers as the API server does: a delete whose
`preconditions.uid` is not the UID of the namespace is a 409 (kubernetes v1.38.0, pkg/registry/core/namespace/storage/
storage.go, Delete), and a namespace with a finalizer stays after its delete. No cluster is reached.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from conftest import person

OPERATOR = person("opal", roles=["cmapi-operator"])
NS = "payments-dev"
NS_YAML = f"apiVersion: v1\nkind: Namespace\nmetadata:\n  name: {NS}\n  labels:\n    cmapi.net/team: payments\n"
NAMESPACE_URL = f"/api/v1/clusters/OCP_LOCAL/namespaces/{NS}"
PLANNED, REPLACEMENT = "uid-planned", "uid-replacement"
MANAGED = {"cmapi.net/managed": "true"}

# The state file: `uid` of the live namespace (null: none), `labels` of it, `finalizer` (a delete leaves it there), `down` (no
# answer), `read_fails` (no answer to a read of one namespace), `before_delete` (the state that a delete finds, changed since
# the read before it), `deletes` (each delete received) and `applies` (how many were received).
FAKE_KUBECTL = '''
import json, pathlib, sys
path = pathlib.Path(__file__).with_name("state.json")
state, args = json.loads(path.read_text()), sys.argv[1:]

def end(message=""):
    path.write_text(json.dumps(state))
    sys.exit(message or 0)

if state.get("down") or (state.get("read_fails") and args[:2] == ["get", "namespace"]):
    end("Unable to connect to the server")
if args[0] == "apply":
    state["applies"] += 1
    end()
if args[0] == "get" and "-l" in args:
    print(json.dumps({"items": []}))
    end()
if args[:2] == ["get", "resourcequota"]:
    print(json.dumps({"spec": {"hard": {"pods": "10"}}}))
    end()
if args[0] == "get":
    if state["uid"]:
        print(json.dumps({"metadata": {"name": args[2], "uid": state["uid"], "labels": state["labels"]}}))
    elif "--ignore-not-found" not in args:
        end("Error from server (NotFound)")
    end()
assert args[0] == "delete", args
state.update(state.pop("before_delete", {}))
by_uid = "--raw" in args
body = json.loads(sys.stdin.read()) if by_uid else None
state["deletes"].append({"path": args[args.index("--raw") + 1], "body": body} if by_uid else {"by_name": args[2]})
if state["uid"] is None:
    end("" if "--ignore-not-found" in args else "Error from server (NotFound)")
if by_uid and body.get("preconditions", {}).get("uid", state["uid"]) != state["uid"]:
    end("Error from server (Conflict): Precondition failed: UID in precondition")
if not state.get("finalizer"):
    state["uid"] = state.pop("made_again", None)
end()
'''


class Cluster:
    """What the fake kubectl sees and changes."""

    def __init__(self, folder: Path):
        self.script, self.file = folder / "kubectl.py", folder / "state.json"
        self.script.write_text(FAKE_KUBECTL)
        self.file.write_text(json.dumps({"uid": PLANNED, "labels": MANAGED, "deletes": [], "applies": 0}))

    def set(self, **changes) -> None:
        self.file.write_text(json.dumps({**json.loads(self.file.read_text()), **changes}))

    def __getitem__(self, key: str):
        return json.loads(self.file.read_text())[key]


@pytest.fixture
def cluster(tmp_path) -> Cluster:
    return Cluster(tmp_path)


@pytest.fixture
def local(ex, monkeypatch, cluster):
    """The local app with its real cluster adapter on the fake kubectl, and its Git replaced."""
    monkeypatch.syspath_prepend(str(ex / "local"))
    import adapters
    git = Mock()
    git.read_folder.return_value = ({f"clusters/OCP_LOCAL/namespaces/{NS}/namespace.yaml": NS_YAML}, "sha")
    monkeypatch.setattr(adapters, "LocalGit", lambda *args: git)
    monkeypatch.setattr(adapters, "PRUNE_WAIT_SECONDS", 0.5, raising=False)
    monkeypatch.setattr(adapters, "PRUNE_POLL_SECONDS", 0.05, raising=False)
    monkeypatch.setenv("CMAPI_KUBECTL", f"{sys.executable} {cluster.script}")
    monkeypatch.delenv("CMAPI_KUBE_CONTEXT", raising=False)
    spec = importlib.util.spec_from_file_location("local_app_1156", ex / "local" / "app.py")
    app = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, app)    # its dataclasses look up their module while it loads
    with monkeypatch.context() as loading:              # no worker in the background: a test runs it when it needs it
        loading.setattr(threading.Thread, "start", lambda self: None)
        spec.loader.exec_module(app)
    monkeypatch.setattr(app, "requester_for", lambda who, on_behalf_of: Mock(
        automated=False, sub=who.sub, person=who, email=who.email, record=lambda: {"requester": {"username": who.username}}))
    monkeypatch.setattr(app, "public_record", lambda record: record)
    app.app.dependency_overrides[app.caller] = lambda: OPERATOR
    return app


def planned_delete(local):
    """A delete planned through the API, and moved past its approval and its merge to the wait for the prune."""
    answer = TestClient(local.app).delete(NAMESPACE_URL)
    assert answer.status_code == 202, answer.text
    request = local.REQS[answer.json()["requestId"]]
    request.state = local.S.AWAITING_PRUNE
    return request


def confirm(local):
    return TestClient(local.app).post("/api/v1/admin/prune:confirm", json={"namespace": NS})


def test_the_prune_deletes_the_planned_namespace_by_its_uid(local, cluster):
    request = planned_delete(local)
    answer = confirm(local)
    assert (answer.status_code, answer.json()["status"]) == (200, "synced"), answer.text
    assert cluster["uid"] is None
    assert cluster["deletes"] == [{"path": f"/api/v1/namespaces/{NS}", "body": {
        "apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": PLANNED}}}]
    assert ("OCP_LOCAL", NS) not in local.LOCKS, request.id


@pytest.mark.parametrize("when", ["before the confirmation", "between the last read and the delete"])
def test_a_replaced_namespace_is_refused_and_stays(local, cluster, when):
    request = planned_delete(local)
    replaced = {"uid": REPLACEMENT}
    cluster.set(**(replaced if when == "before the confirmation" else {"before_delete": replaced}))
    answer = confirm(local)
    assert cluster["uid"] == REPLACEMENT, "the replacement was deleted"
    assert (answer.status_code, answer.json()["code"]) == (412, "precondition-failed"), answer.text
    assert PLANNED in answer.json()["detail"] and REPLACEMENT in answer.json()["detail"]
    assert request.state == local.S.AWAITING_PRUNE
    assert request.events[-1]["note"] == answer.json()["detail"]
    # The way out that the message names: the operator deletes it by hand and confirms again.
    cluster.set(uid=None)
    assert confirm(local).json()["status"] == "synced"


@pytest.mark.parametrize("when", ["before the confirmation", "between the last read and the delete"])
def test_a_namespace_already_gone_is_success(local, cluster, when):
    planned_delete(local)
    cluster.set(**({"uid": None} if when == "before the confirmation" else {"before_delete": {"uid": None}}))
    answer = confirm(local)
    assert (answer.status_code, answer.json()["status"]) == (200, "synced"), answer.text


def test_a_namespace_held_by_a_finalizer_is_not_reported_as_deleted(local, cluster):
    request = planned_delete(local)
    cluster.set(finalizer=True)
    answer = confirm(local)
    assert (answer.status_code, answer.json()["status"]) == (202, "awaiting_prune"), answer.text
    note = answer.json()["events"][-1]["note"]
    assert "still there" in note and PLANNED in note and "confirm the prune again" in note
    assert local.LOCKS[("OCP_LOCAL", NS)] == request.id
    # The finalizer lets go, and the next confirmation sees it.
    cluster.set(finalizer=False)
    answer = confirm(local)
    assert (answer.status_code, answer.json()["status"]) == (200, "synced"), answer.text


def test_a_namespace_made_again_after_the_delete_is_left_alone(local, cluster):
    """The planned one is gone, which is what was asked; the new one under the name is not this request's."""
    planned_delete(local)
    cluster.set(made_again=REPLACEMENT)
    assert confirm(local).json()["status"] == "synced"
    assert cluster["uid"] == REPLACEMENT and len(cluster["deletes"]) == 1


def test_a_plan_without_a_uid_is_refused(local, cluster):
    """There was no namespace when the delete was planned, so nothing says whose the one there now is."""
    cluster.set(uid=None)
    request = planned_delete(local)
    cluster.set(uid=REPLACEMENT)
    answer = confirm(local)
    assert (cluster["uid"], cluster["deletes"]) == (REPLACEMENT, []), "deleted by name"
    assert (answer.status_code, answer.json()["code"]) == (412, "precondition-failed"), answer.text
    assert "holds no UID" in answer.json()["detail"] and "plan the delete again" in answer.json()["detail"]
    assert request.state == local.S.AWAITING_PRUNE


def test_a_cluster_that_does_not_answer_is_never_read_as_gone(local, cluster):
    cluster.set(down=True)
    answer = TestClient(local.app).delete(NAMESPACE_URL)
    assert (answer.status_code, answer.json()["code"]) == (503, "cluster-unreachable"), answer.text
    assert not local.REQS
    cluster.set(down=False)
    request = planned_delete(local)
    cluster.set(down=True)
    answer = confirm(local)
    assert (answer.status_code, answer.json()["code"]) == (503, "cluster-unreachable"), answer.text
    assert request.state == local.S.AWAITING_PRUNE


def test_a_delete_of_a_namespace_that_cmapi_does_not_manage_is_refused(local, cluster):
    """#1183: someone made their own namespace under the name, and the folder of the old one is still in Git."""
    cluster.set(uid="uid-strangers", labels={})
    answer = TestClient(local.app).delete(NAMESPACE_URL)
    assert (answer.status_code, answer.json().get("code")) == (409, "namespace-exists-unmanaged"), answer.text
    assert (local.REQS, local.LOCKS, cluster["deletes"]) == ({}, {}, [])


def test_a_namespace_whose_managed_label_was_removed_since_the_plan_is_left_alone(local, cluster):
    """#1183: the same namespace, and cmapi manages it no more. The service refuses it at its prune too."""
    request = planned_delete(local)
    cluster.set(labels={"team": "payments"})
    answer = confirm(local)
    assert (cluster["uid"], cluster["deletes"]) == (PLANNED, [])
    assert (answer.status_code, answer.json()["code"]) == (412, "precondition-failed"), answer.text
    assert "cmapi.net/managed=true" in answer.json()["detail"]
    assert request.state == local.S.AWAITING_PRUNE and request.events[-1]["note"] == answer.json()["detail"]


def test_a_create_is_refused_while_the_cluster_cannot_be_read(local, cluster, monkeypatch):
    """#1183: a read that failed counted as "no namespace", so the check for an unmanaged one passed."""
    cluster.set(read_fails=True, labels={})
    local.GIT.read_folder.return_value = ({}, "sha")
    monkeypatch.setattr(local.VALIDATOR, "validate", lambda *args: [])      # kubeconform and the Kyverno CLI
    body = {"namespace": NS, "tier": "small", "labels": {"cmapi.net/team": "payments", "cmapi.net/cost-center": "cc-4410"},
            "annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"}}
    answer = TestClient(local.app).post("/api/v1/clusters/OCP_LOCAL/namespaces", json=body)
    assert (answer.status_code, answer.json().get("code")) == (503, "cluster-unreachable"), answer.text
    assert (local.REQS, local.LOCKS) == ({}, {})


def merged_create(local):
    """A create that was approved and merged: the worker's next step applies it."""
    quota = f"clusters/OCP_LOCAL/namespaces/{NS}/resourcequota.yaml"
    request = local.Req(id="req-1", cluster_id="OCP_LOCAL", namespace=NS, env="dev", action="create", plugin="namespaces",
                        state=local.S.MERGED, spec=None, files={quota: 'spec: {hard: {pods: "10"}}'}, hash="h",
                        requirement=None, ledger=None, requester={}, team=None)
    local.REQS[request.id], local.GIT_PREV[request.id] = request, {}
    local.LOCKS[("OCP_LOCAL", NS)] = request.id
    return request


def test_the_worker_keeps_a_request_whose_namespace_it_cannot_read(local, cluster, monkeypatch):
    """#1183: a read that fails raises. The request stays `merged` with the reason, and the next round ends it."""
    request = merged_create(local)
    cluster.set(read_fails=True)
    rounds = []

    class Stop(Exception):
        pass

    def next_round(_seconds):
        rounds.append((request.state, [e["event"] for e in request.events], len(local.LOCKS)))
        if len(rounds) == 2:
            cluster.set(read_fails=False)
        if len(rounds) == 3:
            raise Stop

    monkeypatch.setattr(local, "time", Mock(sleep=next_round))
    with pytest.raises(Stop):
        local.worker()
    assert rounds == [(local.S.MERGED, [], 1), (local.S.MERGED, ["error"], 1), (local.S.SYNCED, ["error", "synced"], 0)]
    assert "Unable to connect" in request.events[0]["note"] and cluster["applies"] == 1


def test_the_worker_does_not_apply_over_a_namespace_that_cmapi_does_not_manage(local, cluster):
    """#1185: someone made the namespace by hand after the plan's check. The apply would have taken it over."""
    request = merged_create(local)
    cluster.set(uid="uid-strangers", labels={})
    local.step(request)
    assert cluster["applies"] == 0
    assert request.state == local.S.SYNC_FAILED
    why = request.events[-1]["note"]
    assert NS in why and "nothing applied" in why and "cmapi.net/managed=true" in why


@pytest.mark.parametrize("uid", [PLANNED, None], ids=["managed", "none yet"])
def test_the_worker_applies_to_a_managed_namespace_or_to_none(local, cluster, uid):
    request = merged_create(local)
    cluster.set(uid=uid)
    local.step(request)
    assert cluster["applies"] == 1 and request.state != local.S.SYNC_FAILED
