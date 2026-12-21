"""#1156: the local reference app (examples/local) deletes only the namespace its plan read, and says so only once it is gone.

Before the fix it ran `kubectl delete namespace NAME --wait=false --ignore-not-found`. A namespace deleted and made again
between the plan and the prune was deleted, and the request was `synced` while a finalizer still held the namespace. The
service has the same rule since #1051 (jobs/watch_sync.py, prune).

#1183: it deletes no namespace without the label `cmapi.net/managed=true`, and a read of the cluster that fails is never taken
for "there is no namespace". The service checks the label at its prune too (_managed, in the same file).

#1185: the worker applies nothing over a namespace without that label, as the service's apply (same file, watch_sync).

kubectl is a script here, run by the app as it runs the real one. It answers as kubectl and the API server do (kubernetes
v1.31.4, the version of the app's kind cluster; v1.38.0 has the same text):

- A delete whose `preconditions.uid` or `preconditions.resourceVersion` is not the namespace's is a 409
  (pkg/registry/core/namespace/storage/storage.go:153-170, Delete).
- `kubectl delete --raw` sends a body only with `-f -`. Without it the delete has no precondition and removes whatever has
  the name (kubectl/pkg/cmd/delete/delete.go:323-326, kubectl/pkg/rawhttp/raw.go:54-58).
- A namespace with a finalizer stays after its delete.

No cluster is reached.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import threading
from dataclasses import replace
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

# The state file: `uid` of the live namespace (null: none), `labels` and `rv` (resourceVersion) of it, `finalizer` (a delete
# leaves it there), `down` (no answer), `read_fails` (no answer to a read of one namespace), `before_delete` (the state that a
# delete finds, changed since the read before it), `deletes` (each delete received), `applies` (how many were received) and
# `quota` (the ResourceQuota that an apply wrote). A delete of another kind than a namespace is kept in `deletes` and changes
# nothing.
FAKE_KUBECTL = '''
import json, pathlib, sys
import yaml
path = pathlib.Path(__file__).with_name("state.json")
state, args = json.loads(path.read_text()), sys.argv[1:]
# What kubectl sends: stdin with `-f -`, and nothing without it.
sent = sys.stdin.read() if ("-f", "-") in zip(args, args[1:]) else ""

def end(message=""):
    path.write_text(json.dumps(state))
    sys.exit(message or 0)

if state.get("down") or (state.get("read_fails") and args[:2] == ["get", "namespace"]):
    end("Unable to connect to the server")
if args[0] == "apply":
    state["applies"] += 1
    for doc in yaml.safe_load_all(sent):
        if doc["kind"] == "Namespace":      # made when there is none; one that is there gets the labels, whoever made it
            state.update(uid=state["uid"] or "uid-created", labels=doc["metadata"]["labels"])
        if doc["kind"] == "ResourceQuota":
            state["quota"] = doc
    end()
if args[0] == "get" and "-l" in args:
    print(json.dumps({"items": []}))
    end()
if args[:2] == ["get", "resourcequota"]:
    if "quota" in state:
        print(json.dumps(state["quota"]))
    elif "--ignore-not-found" not in args:
        end("Error from server (NotFound)")
    end()
if args[0] == "get":
    if state["uid"]:
        print(json.dumps({"kind": "Namespace", "metadata": {
            "name": args[2], "uid": state["uid"], "resourceVersion": state.get("rv", "1"), "labels": state["labels"]}}))
    elif "--ignore-not-found" not in args:
        end("Error from server (NotFound)")
    end()
assert args[0] == "delete", args
kind, name = args[args.index("--") + 1:] if "--" in args else args[1:3]
if "--raw" not in args and kind.lower() not in ("namespace", "namespaces", "ns"):
    state["deletes"].append({"object": kind + "/" + name})
    end()
state.update(state.pop("before_delete", {}))
by_uid = "--raw" in args
body = json.loads(sent) if sent else {}
state["deletes"].append({"path": args[args.index("--raw") + 1], "body": body} if by_uid else {"by_name": name})
if state["uid"] is None:
    end("" if "--ignore-not-found" in args else "Error from server (NotFound)")
wanted = body.get("preconditions", {})
if wanted.get("uid", state["uid"]) != state["uid"]:
    end("Error from server (Conflict): Precondition failed: UID in precondition")
if wanted.get("resourceVersion", state.get("rv", "1")) != state.get("rv", "1"):
    end("Error from server (Conflict): Precondition failed: ResourceVersion in precondition")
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


NOT_MANAGED = pytest.mark.parametrize("labels", [{"team": "payments"}, {"cmapi.net/managed": "false"}],
                                      ids=["no label", "the label is false"])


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
        "apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": PLANNED, "resourceVersion": "1"}}}]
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
    assert "only if it is yours" in answer.json()["detail"]
    # The way out that the message names: once no namespace has the name, the next confirmation ends the request.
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
    assert "holds no UID" in answer.json()["detail"]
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


@NOT_MANAGED
def test_a_delete_of_a_namespace_that_cmapi_does_not_manage_is_refused(local, cluster, labels):
    """#1183: someone made their own namespace under the name, and the folder of the old one is still in Git."""
    cluster.set(uid="uid-strangers", labels=labels)
    answer = TestClient(local.app).delete(NAMESPACE_URL)
    assert (answer.status_code, answer.json().get("code")) == (409, "namespace-exists-unmanaged"), answer.text
    assert (local.REQS, local.LOCKS, cluster["deletes"]) == ({}, {}, [])


@NOT_MANAGED
def test_a_namespace_whose_managed_label_was_removed_since_the_plan_is_left_alone(local, cluster, labels):
    """#1183: the same namespace, and cmapi manages it no more. The service refuses it at its prune too."""
    request = planned_delete(local)
    cluster.set(labels=labels)
    answer = confirm(local)
    assert (cluster["uid"], cluster["deletes"]) == (PLANNED, [])
    assert (answer.status_code, answer.json()["code"]) == (412, "precondition-failed"), answer.text
    assert "cmapi.net/managed=true" in answer.json()["detail"]
    assert request.state == local.S.AWAITING_PRUNE and request.events[-1]["note"] == answer.json()["detail"]


def test_a_refusal_does_not_say_that_a_namespace_already_being_deleted_was_left_alone(local, cluster):
    """Second review, finding 3: a delete was accepted, a finalizer holds the namespace, and then its label goes."""
    planned_delete(local)
    cluster.set(finalizer=True)
    assert confirm(local).status_code == 202
    cluster.set(labels={})
    answer = confirm(local)
    assert answer.status_code == 412, answer.text
    assert "left alone" not in answer.json()["detail"]
    assert "If a delete was already sent, it may still remove the namespace" in answer.json()["detail"]


def test_a_label_removed_between_the_last_read_and_the_delete_keeps_the_namespace(local, cluster):
    """Review F1: the read saw the label, and it went before the delete arrived. The UID is the same, so only the
    resourceVersion of that read can refuse the delete."""
    request = planned_delete(local)
    cluster.set(before_delete={"labels": {}, "rv": "2"})
    answer = confirm(local)
    assert cluster["uid"] == PLANNED, "a namespace that cmapi no longer manages was deleted"
    assert (answer.status_code, answer.json()["code"]) == (412, "precondition-failed"), answer.text
    assert "cmapi.net/managed=true" in answer.json()["detail"]
    assert request.state == local.S.AWAITING_PRUNE


def test_a_namespace_that_changed_between_the_last_read_and_the_delete_is_deleted_by_the_next_confirmation(local, cluster):
    """Review F1: any change moves the resourceVersion, a status update too. The delete is refused, the namespace is still
    the planned and managed one, and the next confirmation reads it again."""
    request = planned_delete(local)
    cluster.set(before_delete={"rv": "2"})
    answer = confirm(local)
    assert (answer.status_code, answer.json()["code"]) == (503, "cluster-unreachable"), answer.text
    assert "ResourceVersion" in answer.json()["detail"] and "Confirm the prune again" in answer.json()["detail"]
    assert (cluster["uid"], request.state) == (PLANNED, local.S.AWAITING_PRUNE)
    answer = confirm(local)
    assert (answer.status_code, answer.json()["status"]) == (200, "synced"), answer.text
    assert cluster["deletes"][-1]["body"]["preconditions"] == {"uid": PLANNED, "resourceVersion": "2"}


def namespace_json(kind="Namespace", **metadata) -> str:
    return json.dumps({"kind": kind, "metadata": {"name": NS, "uid": PLANNED, "resourceVersion": "1", **metadata}})


@pytest.mark.parametrize("answer", [
    "not JSON", " \n", "null", "[]", "{}", namespace_json(uid=None), namespace_json(uid=""),
    namespace_json(resourceVersion=None), namespace_json(kind="Pod"), namespace_json(name="another"),
    namespace_json(labels=None), namespace_json(labels=[])])
def test_an_answer_that_is_not_the_namespace_is_a_failed_read(local, monkeypatch, answer):
    """Review F2: none of these is "there is no namespace", and none says which namespace has the name."""
    monkeypatch.setattr(local.CLUSTER, "kubectl", lambda *args, **kwargs: answer)
    with pytest.raises(local.KubectlFailed):
        local.CLUSTER.namespace(NS)


def test_a_namespace_without_labels_is_read(local, monkeypatch):
    """The API server leaves `labels` out when there are none, and cmapi does not manage that namespace."""
    monkeypatch.setattr(local.CLUSTER, "kubectl", lambda *args, **kwargs: namespace_json())
    assert local.CLUSTER.namespace(NS)["metadata"]["uid"] == PLANNED
    assert TestClient(local.app).delete(NAMESPACE_URL).json()["code"] == "namespace-exists-unmanaged"


@pytest.mark.parametrize("answer", [namespace_json(kind="Pod", uid=REPLACEMENT), " \n"],
                         ids=["another object", "a blank line"])
def test_an_answer_that_is_not_the_namespace_does_not_end_the_wait_of_a_prune(local, monkeypatch, answer):
    """Second review, finding 1: after the delete, each of these was read as "the planned namespace is gone"."""
    request = planned_delete(local)
    monkeypatch.setattr(local.CLUSTER, "kubectl", Mock(side_effect=[
        namespace_json(labels=MANAGED), "", answer]))       # the read before the delete, the delete, the read after it
    reply = confirm(local)
    assert (reply.status_code, reply.json().get("code")) == (503, "cluster-unreachable"), reply.text
    assert request.state == local.S.AWAITING_PRUNE


def test_no_answer_means_that_there_is_no_namespace(local, monkeypatch):
    """What `kubectl get --ignore-not-found` prints for a namespace that is not there, with exit code 0."""
    monkeypatch.setattr(local.CLUSTER, "kubectl", lambda *args, **kwargs: "")
    assert local.CLUSTER.namespace(NS) is None


def test_a_kubectl_that_cannot_be_run_is_a_failed_read(local):
    """Review F2: no such program is an OSError, which the 503 handler did not take."""
    local.CLUSTER.cmd = ["/no/such/kubectl"]
    answer = TestClient(local.app).delete(NAMESPACE_URL)
    assert (answer.status_code, answer.json()["code"]) == (503, "cluster-unreachable"), answer.text
    assert (local.REQS, local.LOCKS) == ({}, {})


def test_kubectl_output_that_is_not_text_is_a_failed_read(local, tmp_path):
    """Second review, finding 1: bytes that do not decode are a UnicodeError, which the 503 handler did not take."""
    script = tmp_path / "bytes.py"
    script.write_text("import sys\nsys.stdout.buffer.write(bytes([255]))\n")
    local.CLUSTER.cmd = [sys.executable, str(script)]
    with pytest.raises(local.KubectlFailed):
        local.CLUSTER.namespace(NS)


def test_a_second_confirmation_waits_for_the_first(local, monkeypatch):
    """Review F6: the wait runs without the app's lock. A second confirmation ran beside the first, saw the namespace gone
    and ended the request; the first one then wrote its `prune_waiting` on a request that was `synced`, and answered 202."""
    request = planned_delete(local)
    answers, second_deleted = {}, threading.Event()
    second = threading.Thread(target=lambda: answers.update(second=confirm(local)))
    calls = []

    def delete(name, uid):
        calls.append(name)
        if len(calls) > 1:              # the second confirmation finds the namespace gone
            second_deleted.set()
            return
        second.start()                  # the first one is still waiting when the second arrives
        second_deleted.wait(0.5)
        raise TimeoutError("still there")

    monkeypatch.setattr(local.CLUSTER, "delete_namespace", delete)
    first = confirm(local)
    second.join(5)
    assert (first.status_code, first.json()["status"]) == (202, "awaiting_prune"), first.text
    assert (answers["second"].status_code, answers["second"].json()["status"]) == (200, "synced")
    assert [(e["event"], e["status"]) for e in request.events[-2:]] == [("prune_waiting", "awaiting_prune"),
                                                                         ("prune_confirmed", "synced")]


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
    """A create that was approved and merged, with the files that the app's renderer writes: the worker's next step applies
    them. Review F4: the worker looked for resourcequota.yaml, a name that the renderer has not written since #253."""
    spec = local.NamespaceSpec(namespace=NS, cluster_id="OCP_LOCAL", instance=local.CFG.name, env="dev", tier="small",
                               request_id="req-1", requested_by_user="opal", requested_by_email="opal@ephico2real.com")
    files = local.RENDER.render(spec)
    request = local.Req(id="req-1", cluster_id="OCP_LOCAL", namespace=NS, env="dev", action="create", plugin="namespaces",
                        state=local.S.MERGED, spec=spec, files=files, hash=local.plan_hash(files),
                        requirement=None, ledger=None, requester={}, team=None)
    local.REQS[request.id], local.GIT_PREV[request.id] = request, {}
    local.LOCKS[("OCP_LOCAL", NS)] = request.id
    return request


@pytest.mark.parametrize("uid", [PLANNED, None], ids=["over a managed namespace", "with no namespace yet"])
def test_the_worker_ends_a_create_that_the_renderer_wrote(local, cluster, uid):
    """Review F4: an ordinary create reaches `synced` in one round, and lets go of the name."""
    request = merged_create(local)
    assert f"clusters/OCP_LOCAL/namespaces/{NS}/resourcequota-{NS}-quota.yaml" in request.files
    cluster.set(uid=uid)
    local.step(request)
    assert (request.state, cluster["applies"], local.LOCKS) == (local.S.SYNCED, 1, {})
    assert cluster["labels"]["cmapi.net/managed"] == "true"


def test_the_worker_ends_a_tier_change_that_the_renderer_wrote(local, cluster):
    """Second review: an ordinary change reaches `synced` with the new tier's quota on the cluster."""
    created = merged_create(local)
    local.step(created)
    small = cluster["quota"]["spec"]["hard"]
    spec = replace(created.spec, tier="medium", request_id="req-2")
    files = local.RENDER.render(spec, previous=created.files)
    change = replace(created, id="req-2", state=local.S.MERGED, action="update", spec=spec, files=files, events=[])
    local.REQS[change.id], local.GIT_PREV[change.id] = change, created.files
    local.LOCKS[("OCP_LOCAL", NS)] = change.id
    local.step(change)
    assert (change.state, cluster["applies"], local.LOCKS) == (local.S.SYNCED, 2, {})
    assert cluster["quota"]["spec"]["hard"] != small


def test_a_quota_read_that_fails_is_not_taken_for_no_quota(local, cluster):
    """The worker's confirming read: a failure raises, so the request shows it, as a failed read of the namespace does."""
    cluster.set(down=True)
    with pytest.raises(local.KubectlFailed):
        local.CLUSTER.quota("OCP_LOCAL", NS)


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


@NOT_MANAGED
def test_the_worker_does_not_apply_over_a_namespace_that_cmapi_does_not_manage(local, cluster, labels):
    """#1185: someone made the namespace by hand after the plan's check. The apply would have taken it over."""
    request = merged_create(local)
    cluster.set(uid="uid-strangers", labels=labels)
    local.step(request)
    assert (cluster["applies"], cluster["labels"]) == (0, labels)
    assert request.state == local.S.SYNC_FAILED
    why = request.events[-1]["note"]
    assert NS in why and "this round applied nothing" in why and "cmapi.net/managed=true" in why


@pytest.mark.parametrize("kind", ["namespace", "Namespaces", "ns"])
def test_the_prune_of_a_removed_file_deletes_no_namespace(local, cluster, kind):
    """Review F5: a change deletes the objects of the files it removes, each by `kubectl delete KIND NAME`. Only the kind
    "Namespace", spelled so, was left out, and kubectl takes the other spellings for the same resource: a folder edited by
    hand deleted a namespace by its name, with no UID and no label check."""
    previous = {"old.yaml": f"apiVersion: v1\nkind: {kind}\nmetadata:\n  name: {NS}\n"}
    local.CLUSTER.prune_objects(NS, ["old.yaml"], previous)
    assert (cluster["uid"], cluster["deletes"]) == (PLANNED, [])


def test_the_prune_of_a_removed_file_deletes_the_object_that_cmapi_wrote(local, cluster):
    previous = {"limitrange.yaml": f"apiVersion: v1\nkind: LimitRange\nmetadata:\n  name: {NS}-limits\n  namespace: {NS}\n"}
    local.CLUSTER.prune_objects(NS, ["limitrange.yaml"], previous)
    assert (cluster["uid"], cluster["deletes"]) == (PLANNED, [{"object": f"limitrange/{NS}-limits"}])


@pytest.mark.parametrize("name", [f"--raw=/api/v1/namespaces/{NS}", "--all"])
def test_the_name_of_a_removed_object_is_never_an_option_of_kubectl(local, monkeypatch, name):
    """Second review, finding 2: `kubectl delete rolebinding --raw=/api/v1/namespaces/NAME` deletes that namespace with no
    precondition (read with kubectl v1.37.1). After `--`, kubectl takes every argument as a kind or a name."""
    command = Mock()
    monkeypatch.setattr(local.CLUSTER, "kubectl", command)
    local.CLUSTER.prune_objects(NS, ["old.yaml"], {"old.yaml": f"kind: RoleBinding\nmetadata:\n  name: {name}\n"})
    command.assert_called_once_with("delete", "-n", NS, "--ignore-not-found", "--", "rolebinding", name)


# ---- third review pass (Codex): recovery advice that can come true, identity fields that must be strings, a late replacement

@pytest.mark.parametrize("initial", [None, PLANNED])
def test_the_label_cannot_end_a_uid_refusal(local, cluster, initial):
    """A plan with no UID, or a namespace made again: only a free name lets the prune end, so the advice names only that."""
    cluster.set(uid=initial)
    request = planned_delete(local)
    cluster.set(uid=REPLACEMENT, labels=MANAGED)
    answer = confirm(local)
    assert answer.status_code == 412
    detail = answer.json()["detail"]
    assert "when no namespace has the name" in detail
    assert "cmapi.net/managed" not in detail
    assert request.events[-1]["note"] == detail
    assert cluster["deletes"] == []
    cluster.set(uid=None)
    assert confirm(local).status_code == 200


@pytest.mark.parametrize("field", ["uid", "resourceVersion"])
@pytest.mark.parametrize("value", [None, "", 17])
def test_the_identity_fields_must_be_non_empty_strings(local, monkeypatch, field, value):
    monkeypatch.setattr(local.CLUSTER, "kubectl", Mock(return_value=namespace_json(**{field: value})))
    with pytest.raises(local.KubectlFailed, match=rf"metadata\.{field} must be a non-empty string"):
        local.CLUSTER.namespace(NS)


@pytest.mark.parametrize("field", ["uid", "resourceVersion"])
def test_a_missing_identity_field_is_a_failed_read(local, monkeypatch, field):
    data = json.loads(namespace_json())
    del data["metadata"][field]
    monkeypatch.setattr(local.CLUSTER, "kubectl", Mock(return_value=json.dumps(data)))
    with pytest.raises(local.KubectlFailed):
        local.CLUSTER.namespace(NS)


def test_a_replacement_met_by_the_next_confirmation_is_refused(local, cluster):
    request = planned_delete(local)
    cluster.set(finalizer=True)
    assert confirm(local).status_code == 202
    cluster.set(uid=REPLACEMENT, finalizer=False)
    assert confirm(local).status_code == 412
    assert request.state == local.S.AWAITING_PRUNE
    assert cluster["uid"] == REPLACEMENT and len(cluster["deletes"]) == 1


def test_a_quota_list_whose_kubectl_fails_is_503(local, monkeypatch):
    monkeypatch.setattr(local.CLUSTER, "kubectl", Mock(side_effect=local.KubectlFailed("offline")))
    answer = TestClient(local.app).get("/api/v1/quotas")
    assert (answer.status_code, answer.json()["code"]) == (503, "cluster-unreachable")
