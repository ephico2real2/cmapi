"""#813 (part of #26, #762): in apply mode a create or a change is applied to the cluster before its PR merges (docs/02, Git
delivery, #286). A request that a database restore loses after its apply, in applied, merge_failed or sync_failed, has its
change on the cluster and not in main. Rebuilt into pending_approval, a rejection would leave the cluster ahead of Git, which
#286 forbids every path out of. The reconcile operation reports it instead (outcome `cluster-ahead`), and a person decides.

Real Git and GitHub's PR paths (test_git_layer's world), the fake cluster, PostgreSQL 16. The decision record, with its sources,
is docs/reviews/2026-12-01-issue-813/README.md.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text

from cmapi.core.db.repo import SwitchRepo
from test_flow import AMY, NS, auth
from test_git_layer import FOLDER, argocd, drive, layer, main_files  # noqa: F401  (layer is a fixture)
from test_reconcile_rebuild_762 import held, in_pr_open, rebuild_rows, reconcile, restore_without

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

