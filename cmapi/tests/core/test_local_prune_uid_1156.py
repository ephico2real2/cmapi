"""#1156: the local reference app (examples/local) deletes only the namespace its plan read, and says so only once it is gone.

Before the fix it ran `kubectl delete namespace NAME --wait=false --ignore-not-found`. A namespace deleted and made again
between the plan and the prune was deleted, and the request was `synced` while a finalizer still held the namespace. The
service has the same rule since #1051 (jobs/watch_sync.py, prune).

kubectl is a script here, run by the app as it runs the real one. It answers as the API server does: a delete whose
`preconditions.uid` is not the UID of the namespace is a 409 (kubernetes v1.38.0, pkg/registry/core/namespace/storage/
storage.go, Delete), and a namespace with a finalizer stays after its delete. No cluster is reached.
"""
from __future__ import annotations

import importlib.util
import json
import sys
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

# The state file: `uid` of the live namespace (null: none), `finalizer` (a delete leaves it there), `down` (no answer),
# `before_delete` (the state that a delete finds, changed since the read before it) and `deletes` (each delete received).
FAKE_KUBECTL = '''
import json, pathlib, sys
path = pathlib.Path(__file__).with_name("state.json")
state, args = json.loads(path.read_text()), sys.argv[1:]

def end(message=""):
    path.write_text(json.dumps(state))
    sys.exit(message or 0)

if state.get("down"):
    end("Unable to connect to the server")
if args[0] == "get":
    if state["uid"]:
        print(json.dumps({"metadata": {"name": args[2], "uid": state["uid"]}}))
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
        self.file.write_text(json.dumps({"uid": PLANNED, "deletes": []}))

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
    spec.loader.exec_module(app)
    monkeypatch.setattr(app, "requester_for", lambda who, on_behalf_of: Mock(
        automated=False, sub=who.sub, record=lambda: {"requester": {"username": who.username}}))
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
