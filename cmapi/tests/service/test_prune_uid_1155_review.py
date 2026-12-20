"""PR #1155's review: regressions for #1051 and #1052 found by reviewer 1 (Codex) and checked by reviewer 2.

The service fakes and the real state machine, without PostgreSQL: the planner's reads (a namespace replaced while its delete
is planned), the prune's UID checks (a terminating replacement, malformed UIDs, which read disagreed) and the 409's note
(both UIDs, from the API server's own message)."""
from __future__ import annotations

import importlib
import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from cmapi.core.clients.kube import KubeClient, KubeError
from cmapi.core.config import load_instance
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.lifecycle import State, transition
from cmapi.core.operations import WORKFLOWS_CLIENT
from cmapi.core.pipeline import Pipeline, folder_etag
from cmapi.core.render.manifests import folder
from cmapi.ops import SMOKE_REASON, _smoke_wait
from conftest import FakeGit, FakeKube, FakeValidator

watch = importlib.import_module("cmapi.jobs.watch_sync")
NAME = "payments-dev"
OLD = "11111111-1111-4111-a111-111111111111"
NEW = "22222222-2222-4222-a222-222222222222"
OPAL = Identity("sub-opal", "opal", "user", "cmapi-portal", employee_id="123",
                roles=frozenset({"cmapi-operator"}))


def namespace(name, uid):
    return {"apiVersion": "v1", "kind": "Namespace",
            "metadata": {"name": name, "uid": uid, "labels": {"cmapi.net/managed": "true"},
                         "annotations": {"argocd.argoproj.io/sync-options": "Prune=confirm",
                                         "cmapi.net/expires-at": "2026-01-01"}}}


@pytest.fixture
def planner(test_config):
    cfg = load_instance(test_config, test_config / "metadata-keys.yaml")
    git, kube = FakeGit(), FakeKube()
    path = folder("CRC", NAME) + "namespace.yaml"
    git.branches["main"][path] = json.dumps(namespace(NAME, OLD))
    git._sha("main")
    cached = kube.apply(namespace(NAME, OLD))
    cache = SimpleNamespace(namespace=lambda name: cached, client=kube)
    state = SimpleNamespace(cluster_id="CRC", policy=SimpleNamespace(environment="dev", labels={}))
    registry = SimpleNamespace(cache=lambda cid: cache, writable=lambda cid: state)
    pipeline = Pipeline(cfg, registry, git, FakeValidator(), None, None, [])
    tag = folder_etag({path: git.branches["main"][path]})
    return pipeline, kube, f'"{tag}"'


def test_replacement_during_workload_count_cannot_inherit_the_empty_namespaces_approval(planner, monkeypatch):
    pipeline, kube, tag = planner
    original = kube.list

    def list_then_replace(kind, **kw):
        answer = original(kind, **kw)
        if kind == "PersistentVolumeClaim":
            kube.delete("Namespace", None, NAME)
            kube.apply(namespace(NAME, NEW))
            for n in range(11):
                kube.apply({"kind": kind, "metadata": {"name": f"data-{n}", "namespace": NAME}})
        return answer

    monkeypatch.setattr(kube, "list", list_then_replace)
    with pytest.raises(Problem) as refused:
        pipeline.plan_delete(OPAL, "CRC", NAME, if_match=tag)
    assert refused.value.status == 412
    assert kube.get_object("Namespace", None, NAME)["metadata"]["uid"] == NEW


def test_expiry_checks_prune_confirm_on_the_live_object(planner):
    pipeline, kube, _ = planner
    replacement = namespace(NAME, NEW)
    replacement["metadata"]["annotations"].pop("argocd.argoproj.io/sync-options")
    kube.delete("Namespace", None, NAME)
    kube.apply(replacement)
    with pytest.raises(Problem) as refused:
        pipeline.plan_expiry_delete("CRC", NAME, expires_at=date(2026, 1, 1), facts={})
    assert refused.value.code == "prune-confirmation-missing"


@pytest.mark.parametrize("meta", [["unexpected"], {"name": NAME}, {"name": NAME, "uid": ""}])
def test_malformed_success_is_an_unreadable_namespace_not_a_plan(planner, meta):
    pipeline, kube, tag = planner
    kube.objects["Namespace", "", NAME] = {"metadata": meta}
    with pytest.raises(Problem) as refused:
        pipeline.plan_delete(OPAL, "CRC", NAME, if_match=tag)
    assert (refused.value.status, refused.value.code) == (503, "cluster-unreachable")


@pytest.fixture
def pruning(monkeypatch):
    """A confirmed delete. Only storage, the lease and the cluster are doubles."""
    def make(smoke=False, name=None):
        name = name or ("cmapi-smoke-0123456789abcdef-dev" if smoke else NAME)
        kube = FakeKube()
        live = kube.apply(namespace(name, OLD))
        facts = {"namespaceUid": OLD}
        if smoke:
            facts["smokeCreate"] = "create"
        row = SimpleNamespace(request_id="delete", cluster_id="CRC", action="delete", namespace=name,
                              status="awaiting_prune", plan={"facts": facts})
        events = [SimpleNamespace(event="prune_confirm", note="confirmed")]
        birth = SimpleNamespace(event="namespace_created", detail={"uid": OLD})
        repo, jobs = Mock(), Mock()
        repo.s.get.return_value = SimpleNamespace(request_id="create", cluster_id="CRC", namespace=name, action="create",
                                                 reason=SMOKE_REASON, requester_client=WORKFLOWS_CLIENT)
        repo.events.side_effect = lambda rid: [birth] if rid == "create" else events
        repo.get.return_value = row

        def move(request, event, by, note):
            request.status = transition(State(request.status), event).after.value
            events.append(SimpleNamespace(event=event.value, note=note))

        repo.move.side_effect = move
        repo.event.side_effect = lambda request, event, by, note: events.append(SimpleNamespace(event=event, note=note))
        monkeypatch.setattr(watch, "RequestRepo", lambda s: repo)
        monkeypatch.setattr(watch, "JobRepo", lambda s: jobs)
        deliverer = Mock(wraps=kube)
        cache = SimpleNamespace(client=kube)
        ctx = SimpleNamespace(registry=SimpleNamespace(cache=lambda cid: cache, get=lambda cid: SimpleNamespace(policy=None)),
                              delivery=SimpleNamespace(mode_for=lambda policy: "apply", poll_seconds=1, sync_timeout_seconds=30),
                              deliverer_factory=lambda cid: deliverer, git=FakeGit(),
                              pipeline=SimpleNamespace(workload_counts=lambda *a, **kw: (0, 0)))
        job = SimpleNamespace(job_id=1, request_id="delete", payload={}, attempts=1, last_error=None)
        return SimpleNamespace(ctx=ctx, repo=repo, jobs=jobs, job=job, row=row, kube=kube, name=name,
                               events=events, live=live, deliverer=deliverer, run=lambda: watch.prune(ctx, None, job))

    return make


@pytest.mark.parametrize("smoke", [False, True])
def test_real_409_preserves_the_conflicting_uid_even_if_the_name_changes_again(pruning, smoke):
    case = pruning(smoke)
    sent = []

    def handle(request):
        if request.method == "GET":
            if sent:
                return httpx.Response(404, json={"kind": "Status", "reason": "NotFound",
                                                 "details": {"kind": "namespaces", "name": case.name}})
            return httpx.Response(200, json=case.live)
        sent.append(json.loads(request.content))
        message = (f'Operation cannot be fulfilled on namespaces "{case.name}": Precondition failed: '
                   f'UID in precondition: {OLD}, UID in object meta: {NEW}')
        return httpx.Response(409, json={"kind": "Status", "apiVersion": "v1", "metadata": {},
                                         "status": "Failure", "message": message, "reason": "Conflict", "code": 409})

    client = KubeClient("CRC", "https://test.invalid", "test-marker")
    client.close()
    client._client = httpx.Client(base_url=client.api_url, transport=httpx.MockTransport(handle))
    case.ctx.deliverer_factory = lambda cid: client
    try:
        case.run()
    finally:
        client.close()
    assert sent == [{"apiVersion": "v1", "kind": "DeleteOptions",
                     "preconditions": {"uid": OLD, "resourceVersion": case.live["metadata"]["resourceVersion"]}}]
    case.jobs.done.assert_called_once_with(case.job)
    assert case.row.status == "sync_failed"
    note = case.events[-1].note
    if smoke:
        note = _smoke_wait(None, case.repo, case.row, "delete", {"namespace": case.name}).note
    for part in (OLD, NEW, "409", "nothing deleted"):
        assert part in note, note


@pytest.mark.parametrize("uid", [NEW, ["invalid"]])
def test_a_terminating_replacement_or_an_invalid_uid_is_refused(pruning, uid):
    case = pruning()
    case.live["metadata"]["uid"] = uid
    if uid == NEW:
        case.live["status"]["phase"] = "Terminating"
    case.run()
    case.deliverer.delete.assert_not_called()
    assert case.row.status == "sync_failed"
    case.jobs.done.assert_called_once_with(case.job)


def test_smoke_mismatch_names_the_uid_the_deliverer_saw(pruning):
    case = pruning(smoke=True)
    case.deliverer.get_object.return_value = namespace(case.name, NEW)
    case.run()
    case.deliverer.delete.assert_not_called()
    note = case.events[-1].note
    assert case.row.status == "sync_failed" and OLD in note and NEW in note


def test_controls_for_matching_termination_and_a_legacy_retry(pruning):
    case = pruning()
    case.live["status"]["phase"] = "Terminating"
    case.run()
    assert case.row.status == "awaiting_prune"
    case.deliverer.delete.assert_not_called()
    case.live["status"]["phase"] = "Active"
    del case.row.plan["facts"]["namespaceUid"]
    case.run()
    assert case.row.status == "sync_failed"
    case.deliverer.delete.assert_not_called()
    case.kube.delete("Namespace", None, case.name)
    case.run()
    assert case.row.status == "synced"
    case.deliverer.delete.assert_not_called()


def test_stable_delete_stores_the_uid_and_keeps_it_out_of_the_view_and_rules(planner):
    from cmapi.core.expression import Expression, ExpressionError

    pipeline, kube, tag = planner
    plan = pipeline.plan_delete(OPAL, "CRC", NAME, if_match=tag, extra_facts={"namespaceUid": NEW})
    assert plan.stored()["facts"]["namespaceUid"] == OLD
    assert "namespaceUid" not in json.dumps(plan.view())
    with pytest.raises(ExpressionError):
        Expression("namespaceUid == 'other'")


@pytest.mark.parametrize("smoke", [False, True])
def test_confirmed_matching_delete_passes_the_uid_to_the_client(pruning, smoke):
    case = pruning(smoke)
    case.run()
    case.deliverer.delete.assert_called_once_with("Namespace", None, case.name, uid=OLD,
                                                  resource_version=case.live["metadata"]["resourceVersion"])
    assert case.row.status == "synced"


def test_missing_birth_never_falls_back_to_the_smoke_plan(pruning):
    case = pruning(smoke=True)
    case.repo.s.get.return_value = None
    case.run()
    case.deliverer.delete.assert_not_called()
    assert case.row.status == "sync_failed"


def test_expiry_cannot_apply_the_previous_objects_scan_to_a_copy(planner, monkeypatch):
    from contextlib import nullcontext

    expiry = importlib.import_module("cmapi.jobs.expire_check")
    pipeline, kube, _ = planner
    scanned = kube.get_object("Namespace", None, NAME)
    kube.delete("Namespace", None, NAME)
    kube.apply(namespace(NAME, NEW))
    ctx = SimpleNamespace(pipeline=pipeline, cfg=pipeline.cfg, db=SimpleNamespace(session=lambda: nullcontext(Mock())))
    monkeypatch.setattr(expiry, "_recorded_thresholds", lambda *a: {(NAME, "2026-01-01"): {7, 1}})
    monkeypatch.setattr(expiry, "_last_extensions", lambda *a: {})
    monkeypatch.setattr(expiry.RequestRepo, "open_namespaces", lambda *a: {})
    monkeypatch.setattr(expiry, "_fence", lambda *a: None)
    monkeypatch.setattr(expiry, "_lock_namespace", lambda *a: None)
    monkeypatch.setattr(expiry, "_is_recorded", lambda *a: False)
    submit = Mock(return_value=SimpleNamespace(request_id="expiry", status="approved", requirement={}))
    monkeypatch.setattr(pipeline, "submit", submit)
    plan = Mock(wraps=pipeline.plan_expiry_delete)
    monkeypatch.setattr(pipeline, "plan_expiry_delete", plan)
    assert expiry._check_cluster(ctx, None, None, "CRC", "dev", [scanned], date(2026, 1, 10))
    plan.assert_called_once()
    submit.assert_not_called()


def test_rebuilt_delete_uses_the_live_uid(planner):
    pipeline, kube, _ = planner
    prev, base = pipeline.git.read_folder(folder("CRC", NAME))
    actor = Identity("workflow", "bot", "service", WORKFLOWS_CLIENT)
    plan = pipeline.plan_rebuild(OPAL, actor, "CRC", NAME, action="delete", request_id="rebuild",
                                 files={path: None for path in prev}, prev=prev, base_sha=base, rebuilt={}, session=None)
    assert plan.stored()["facts"]["namespaceUid"] == OLD


@pytest.mark.parametrize("original", ["create", "delete"])
def test_revert_plans_the_inverse_without_deleting_the_live_namespace(planner, monkeypatch, original):
    worker = importlib.import_module("cmapi.jobs.open_pr")
    pipeline, kube, _ = planner
    prev, sha = pipeline.git.read_folder(folder("CRC", NAME))
    if original == "delete":
        pipeline.git.branches["main"].clear()
        pipeline.git._sha("main")
        # Capacity and access are separate checks. Exercise the action decision and real delete planner.
        monkeypatch.setattr(pipeline, "restore_facts", lambda *a, **kw: (None, {"keyClasses": [], "sensitiveKeyChanged": False},
                                                                        None, {}, None))
        monkeypatch.setattr("cmapi.core.access_plan.restored_access_facts",
                            lambda *a: {"keyClasses": [], "sensitiveKeyChanged": False})
    row = SimpleNamespace(status="sync_failed", plugin="namespaces", namespace=NAME, cluster_id="CRC", env="dev",
                          request_id="original", requester_sub=OPAL.sub, requester_username=OPAL.username, team="payments",
                          base_sha=sha, action=original, plan={"prev": prev if original == "delete" else {}, "files": prev})
    repo = Mock()
    repo.get_for_update.return_value = row
    monkeypatch.setattr(worker, "RequestRepo", lambda s: repo)
    monkeypatch.setattr(worker, "JobRepo", lambda s: Mock())
    submit = Mock(return_value=SimpleNamespace(request_id="inverse"))
    monkeypatch.setattr(pipeline, "submit", submit)
    ctx = SimpleNamespace(pipeline=pipeline, cfg=pipeline.cfg, git=pipeline.git)
    worker.open_revert(ctx, None, SimpleNamespace(payload={"by": "opal"}, request_id=row.request_id))
    plan = submit.call_args.args[1]
    if original == "create":
        assert plan.action == "delete" and plan.facts["namespaceUid"] == OLD
    else:
        assert plan.action == "create" and "namespaceUid" not in plan.facts and plan.files == prev
    assert kube.get_object("Namespace", None, NAME)["metadata"]["uid"] == OLD


def test_a_409_and_a_second_read_that_both_name_no_uid_say_unknown(pruning):
    """Kubernetes names the UID it found in its 409; a refusal without it says "unknown" and invents none."""
    case = pruning()
    case.deliverer.delete.side_effect = KubeError(409, "namespaces", "conflict")
    case.deliverer.get_object.side_effect = [case.live, {"metadata": {"name": case.name}}]
    case.run()
    assert case.row.status == "sync_failed"
    note = case.events[-1].note
    assert note.startswith("409, nothing deleted") and OLD in note and "UID unknown" in note, note
    assert case.deliverer.get_object.call_count == 2
    case.jobs.done.assert_called_once_with(case.job)


def test_a_terminating_namespace_with_no_uid_on_record_is_still_waited_for(pruning):
    """F5 refuses only a terminating namespace whose UID is known to differ: a delete planned before #1051 waits for a
    namespace that someone else is deleting, as it did, and confirms once it is gone."""
    case = pruning()
    case.live["status"]["phase"] = "Terminating"
    del case.row.plan["facts"]["namespaceUid"]
    case.run()
    assert case.row.status == "awaiting_prune"
    case.deliverer.delete.assert_not_called()
    case.kube.delete("Namespace", None, case.name)
    case.run()
    assert case.row.status == "synced"


def test_a_replacement_before_the_workload_count_is_refused_too(planner, monkeypatch):
    """The first read sees the old namespace, the counts and the second read the new one."""
    pipeline, kube, tag = planner
    original = kube.list

    def replace_then_list(kind, **kw):
        if kind == "Pod" and kube.get_object("Namespace", None, NAME)["metadata"]["uid"] == OLD:
            kube.delete("Namespace", None, NAME)
            kube.apply(namespace(NAME, NEW))
        return original(kind, **kw)

    monkeypatch.setattr(kube, "list", replace_then_list)
    with pytest.raises(Problem) as refused:
        pipeline.plan_delete(OPAL, "CRC", NAME, if_match=tag)
    assert (refused.value.status, refused.value.code) == (412, "precondition-failed")


def test_a_409_note_keeps_both_uids_in_a_smoke_steps_quote_whatever_the_name(pruning):
    """A smoke step quotes the first 200 characters of the note (ops._smoke_wait), and a name can be 63 characters long: both
    UIDs come before the name."""
    case = pruning(smoke=True, name="cmapi-smoke-0123456789abcdef-" + "x" * 34)
    case.deliverer.get_object.side_effect = [case.live, namespace(case.name, NEW)]
    case.deliverer.delete.side_effect = KubeError(409, "namespaces", f"Precondition failed: UID in precondition: {OLD}, "
                                                                     f"UID in object meta: {NEW}")
    case.run()
    quote = case.events[-1].note[:200]
    assert len(case.name) == 63 and OLD in quote and NEW in quote and "nothing deleted" in quote, quote
