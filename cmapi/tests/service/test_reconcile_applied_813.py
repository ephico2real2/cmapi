"""#813 (part of #26, #762): in apply mode a create or a change is applied to the cluster before its PR merges (docs/02, Git
delivery, #286). A request that a database restore loses after its apply, in applied, merge_failed or sync_failed, has its
change on the cluster and not in main. Rebuilt into pending_approval, a rejection would leave the cluster ahead of Git, which
#286 forbids every path out of. The reconcile operation reports it instead (outcome `cluster-ahead`), and a person decides.

Real Git and GitHub's PR paths (test_git_layer's world), the fake cluster, PostgreSQL 16. The decision record, with its sources,
is docs/reviews/2026-12-01-issue-813/README.md.
"""
from __future__ import annotations

from contextlib import closing
from functools import partial
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import text

from cmapi.core.clients.kube import KubeClient
from cmapi.core.db.repo import SwitchRepo
from cmapi.core.rebuild import NotRebuilt, Proven, check_not_applied
from test_flow import AMY, NS, auth
from test_git_layer import FOLDER, argocd, drive, layer, main_files  # noqa: F401  (layer is a fixture)
from test_reconcile_rebuild_762 import held, in_pr_open, rebuild_rows, reconcile, restore_without
from cmapi.core.sync import DeliveryConfig

NAME = NS["namespace"]


def lost_after_the_apply(w, monkeypatch, state: str) -> dict:
    """One create in apply mode, left in `state` with its change on the cluster and not in main: what the restore loses."""
    if state == "applied":
        rid = w.create()
        assert drive(w.ctx, limit=4) == ["push_branch", "open_pr", "pr_checks", "apply"]   # the merge job is next
    elif state == "merge_failed":
        w.host.fail["merge"] = "always"
        rid = w.create()
        drive(w.ctx)
    else:                                                    # sync_failed: the apply wrote two objects, and the third failed
        from cmapi.core.clients.kube import KubeError

        real, calls = w.kube.apply, []

        def third_fails(doc):
            calls.append(doc)
            if len(calls) == 3:
                raise KubeError(422, "/apis", "admission refused the third object")
            return real(doc)

        monkeypatch.setattr(w.kube, "apply", third_fails)
        rid = w.create()
        drive(w.ctx)
        monkeypatch.setattr(w.kube, "apply", real)
    view = w.view(rid)
    assert view["status"] == state, [(e["event"], e["note"]) for e in view["events"]]
    assert "apply_started" in w.events(rid)
    assert w.kube.get_object("Namespace", None, NAME) is not None, "the cluster holds the change"
    assert main_files(w.bare, FOLDER) == {}, "main does not"
    w.host.fail.pop("merge", None)
    with w.ctx.db.session() as s:
        pr = s.execute(text("select pr from change_requests where request_id=:r"), {"r": rid}).scalar()
    return {"rid": rid, "pr": pr}


@pytest.mark.parametrize("state", ["applied", "merge_failed", "sync_failed"])
def test_a_request_lost_after_its_apply_is_reported_and_no_rejection_can_leave_the_cluster_ahead_of_git(layer, monkeypatch,
                                                                                                         state):
    w = layer
    lost = lost_after_the_apply(w, monkeypatch, state)
    rid, pr = lost["rid"], lost["pr"]
    restore_without(w, rid)
    assert not held(w, rid)

    view = reconcile(w)
    # The issue: an eligible approver rejects the rebuilt request, which releases the namespace while the cluster holds the
    # change and main does not. With no request rebuilt there is nothing to reject, cancel or time out.
    r = w.client.post(f"/api/v1/requests/{rid}:reject", json={"comment": "not wanted"}, headers=auth(w.keys, "amy", **AMY))
    assert r.status_code == 404, (r.status_code, r.json().get("status"), "rejected with the cluster ahead of Git")
    [row] = rebuild_rows(view)
    assert row["phase"] == "Failed" and row["outputs"]["outcome"] == "cluster-ahead", row
    note = row["outputs"]["note"]
    assert f"Namespace/{NAME}: main absent, live 'present'" in note and f"PR #{pr['number']}" in note, note
    assert "break-glass" in note and "put the cluster back" in note, note            # the two ways out
    # The run fails, so auto-approval stays paused until a person reads the report (docs/01, "Database recovery").
    assert view["phase"] == "Failed"
    with w.ctx.db.session() as s:
        assert SwitchRepo(s).value("auto-approval")["paused"] is True
    assert not held(w, rid)
    # Reported, not acted on: the PR and the branch are kept for the person who decides, and the cluster is not rolled back.
    assert w.host.prs[pr["number"]]["state"] == "open" and w.host.head(pr["branch"]) == pr["head"]
    assert w.kube.get_object("Namespace", None, NAME) is not None and main_files(w.bare, FOLDER) == {}


def test_with_the_cluster_put_back_to_main_the_branch_is_rebuilt_and_approved_on_its_own_pr(layer, monkeypatch):  # noqa: F811
    """The report's second way out: a person puts the cluster back to what main holds, and reconcile runs again. The read now
    finds nothing of the change, so the request is rebuilt for people to approve, and its delivery applies it and merges it
    on the same PR."""
    w = layer
    lost = lost_after_the_apply(w, monkeypatch, "merge_failed")
    rid, pr = lost["rid"], lost["pr"]
    restore_without(w, rid)
    assert rebuild_rows(reconcile(w))[0]["outputs"]["outcome"] == "cluster-ahead"
    w.kube.delete("Namespace", None, NAME)
    w.ctx.registry.cache("CRC")._list("Namespace")

    [row] = rebuild_rows(reconcile(w))
    assert row["phase"] == "Succeeded" and row["outputs"]["outcome"] == "rebuilt", row
    assert w.view(rid)["status"] == "pending_approval"
    r = w.client.post(f"/api/v1/requests/{rid}:approve", json={"comment": "rebuilt after the restore"},
                      headers=auth(w.keys, "amy", **AMY))
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    drive(w.ctx)
    assert w.view(rid)["status"] == "synced", [(e["event"], e["note"]) for e in w.view(rid)["events"]]
    merged = w.host.prs[pr["number"]]
    assert merged["merged"] and merged["merge_sha"] in w.host.merges and w.host.opened == 1, "merged on the same PR"
    assert f"{FOLDER}/namespace.yaml" in main_files(w.bare, FOLDER)


def test_in_argocd_mode_nothing_is_applied_before_the_merge_and_the_cluster_is_not_read(layer, monkeypatch):  # noqa: F811
    """Argo CD mode merges first (docs/02, #286), so its unmerged branch was never delivered: the rebuild reads nothing, as
    before #813. A read would raise here, which the operations engine reports as the step's error, not `rebuilt`."""
    w = layer
    argocd(w)
    lost = in_pr_open(w)
    restore_without(w, lost["rid"])
    import cmapi.core.plan_read as plan_read

    def unread(*a, **k):
        raise AssertionError("the cluster was read in argocd mode")

    monkeypatch.setattr(plan_read, "read_unapplied", unread, raising=False)
    [row] = rebuild_rows(reconcile(w))
    assert row["phase"] == "Succeeded" and row["outputs"]["outcome"] == "rebuilt", row


# ---- PR #822 review: the branch's files reach the cluster's reader before Pipeline.check_rebuilt has held them to the
# renderer's, so check_not_applied refuses a document that no request writes before it reads anything.

def read_through_the_real_client(monkeypatch, files: dict):
    """check_not_applied for a create in apply mode on a real KubeClient, whose transport records each path and answers
    that nothing is there: a named NotFound for an object, an empty list for a collection. Returns the refusal, or None,
    and the paths."""
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path.decode())
        *_, plural, name = request.url.path.split("/")
        if name in ("serviceaccounts", "rolebindings"):
            return httpx.Response(200, json={"kind": "List", "metadata": {}, "items": []})
        return httpx.Response(404, json={"kind": "Status", "reason": "NotFound", "details": {"name": name, "kind": plural}})

    monkeypatch.setattr(httpx, "Client", partial(httpx.Client, transport=httpx.MockTransport(answer)))
    with closing(KubeClient("CRC", "https://cluster.invalid", "test")) as reader:
        ctx = SimpleNamespace(
            registry=SimpleNamespace(get=lambda cid: SimpleNamespace(policy=None),
                                     cache=lambda cid: SimpleNamespace(client=reader)),
            cfg=SimpleNamespace(metadata=SimpleNamespace(live_only=()), adoption=SimpleNamespace(skip_prefixes=())),
            delivery=DeliveryConfig(mode="apply"), git=SimpleNamespace(default_branch="main"))
        proven = Proven(NAME, "create", files, {}, "b" * 40, "a" * 40, "hash", "amy", None)
        try:
            check_not_applied(ctx, "CRC", proven, request_id="req-1", pr=None)
        except NotRebuilt as exc:
            return exc, seen
    return None, seen


NAMESPACE_FILE = {f"{FOLDER}/namespace.yaml": f"kind: Namespace\nmetadata: {{name: {NAME}}}\n"}


@pytest.mark.parametrize("forged", [
    "kind: Secret\nmetadata: {name: example}\n",
    "kind: ResourceQuota\nmetadata: {name: a/../../../../namespaces/kube-system}\n",
    "kind: LimitRange\nmetadata: {name: 'a?resourceVersion=0'}\n",
    "kind: ResourceQuota\nmetadata: {name: quota, namespace: kube-system}\n",
    "kind: ResourceQuota\nmetadata: quota\n",
], ids=["another-kind", "dot-segments", "query", "another-namespace", "no-metadata"])
def test_a_branch_document_that_no_request_writes_is_refused_before_the_cluster_is_read(monkeypatch, forged):
    """Whoever can push the branch wrote its files (#762). Before the fix the reader was sent for whatever they named: to
    /api/v1/namespaces/kube-system for the dot segments, and with resourceVersion=0 (the watch cache, which #753 B4 rules
    out) for the query. An object it could not read, or one in another namespace, was reported as `cluster-ahead`, whose
    note says to merge the PR by the break-glass path."""
    refusal, seen = read_through_the_real_client(monkeypatch, {**NAMESPACE_FILE, f"{FOLDER}/forged.yaml": forged})
    assert refusal is not None and refusal.outcome == "refused", (seen, refusal and (refusal.outcome, refusal.reason))
    assert "validation-failed" in refusal.reason and "break-glass" not in refusal.reason, refusal.reason
    assert seen == [], f"the reader was sent to {seen}"


def test_the_objects_a_request_writes_are_read_as_before(monkeypatch):
    """The control: each kind the renderer writes. Nothing is refused, and the reader is sent only for these objects, in
    the request's namespace. The RoleBinding's name holds characters that Kubernetes allows in one (ValidateRBACName) and
    that a URL would not carry as written: it is found in a list of the namespace, so it reaches no path."""
    files = {**NAMESPACE_FILE,
             f"{FOLDER}/resourcequota-{NAME}-quota.yaml": f"kind: ResourceQuota\nmetadata: {{name: {NAME}-quota, namespace: {NAME}}}\n",
             f"{FOLDER}/limitrange-{NAME}-limits-cpu.yaml": f"kind: LimitRange\nmetadata: {{name: {NAME}-limits-cpu}}\n",
             f"{FOLDER}/serviceaccounts.yaml": f"kind: ServiceAccount\nmetadata: {{name: builder, namespace: {NAME}}}\n",
             f"{FOLDER}/rolebindings.yaml": "kind: RoleBinding\nmetadata: {name: 'builder-scc-anyuid+v2@team'}\n"}
    refusal, seen = read_through_the_real_client(monkeypatch, files)
    assert refusal is None, (refusal.outcome, refusal.reason)
    assert sorted(seen) == sorted([f"/api/v1/namespaces/{NAME}",
                                   f"/api/v1/namespaces/{NAME}/resourcequotas/{NAME}-quota",
                                   f"/api/v1/namespaces/{NAME}/limitranges/{NAME}-limits-cpu",
                                   f"/api/v1/namespaces/{NAME}/serviceaccounts",
                                   f"/apis/rbac.authorization.k8s.io/v1/namespaces/{NAME}/rolebindings"])


@pytest.mark.parametrize(("mode", "action"), [("gitops", "create"), ("argocd", "update"), ("apply", "delete")])
def test_a_branch_that_merges_first_is_not_read(mode, action):
    """Argo CD and gitops modes, and every delete, merge before anything is delivered: no reader is asked for."""
    def unread(cluster_id):
        raise AssertionError(f"the cluster was read for a {action} in {mode} mode")

    ctx = SimpleNamespace(registry=SimpleNamespace(get=lambda cid: SimpleNamespace(policy=None), cache=unread),
                          delivery=DeliveryConfig(mode=mode))
    proven = Proven(NAME, action, {}, {}, "b" * 40, "a" * 40, "hash", "amy", None)
    assert check_not_applied(ctx, "CRC", proven, request_id="req-1", pr=None) is None

