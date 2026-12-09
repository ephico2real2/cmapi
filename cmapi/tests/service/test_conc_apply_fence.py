"""The concurrency review of 2026-12-04, finding 3: every delivery job fences before a write that its rollback cannot undo
(jobs/delivery.py; test_review_288_f4.py). The merge job fences before merge_started, "so a worker whose lease was taken over
writes no mark for a merge it will never send" (jobs/merge.py). The apply job wrote apply_started, committed in its own
transaction, before its fence: a worker whose lease another had claimed left the mark of an apply it never made, and from
that mark on the request is never cancelled or failed (routers/requests.py, worker.py)."""
from __future__ import annotations

import importlib
from types import SimpleNamespace

import pytest

from cmapi.core.db.repo import LeaseLost
from cmapi.core.ports import PrStatus


def test_apply_fences_before_it_marks_apply_started(monkeypatch):
    apply_mod = importlib.import_module("cmapi.jobs.apply")
    watch = importlib.import_module("cmapi.jobs.watch_sync")
    head, calls = "a" * 40, []
    files = {"clusters/CRC/namespaces/payments-dev/namespace.yaml": "kind: Namespace\n"}

    class Git:
        default_branch = "main"

        def branch_head(self, branch):
            return head

        def tree_files(self, sha, where):
            return dict(files)

        def merge_check(self, *a, **k):
            return SimpleNamespace(ok=True)

        def pr_status(self, pr):
            return PrStatus(state="open", checks={}, base="main")

    class Cluster:
        def get_object(self, kind, namespace, name):
            return None                                 # the namespace is not on the cluster yet: nothing refuses the apply

    class StaleJobs:
        def fence(self):
            calls.append("fence")
            raise LeaseLost("job 1: lease generation 1 of w was superseded by 2 (w2)")

    def mark(ctx, request_id, sha):
        calls.append("apply_started")
        return True

    monkeypatch.setattr(watch, "_deliverer", lambda ctx, cluster_id: Cluster())
    monkeypatch.setattr(apply_mod.ApplyDelivery, "prepare", lambda self, *a, **k: None)     # check_plan and the requests
    monkeypatch.setattr(apply_mod, "apply_started", lambda repo, row: None)
    monkeypatch.setattr(apply_mod, "mark_apply_started", mark)
    row = SimpleNamespace(request_id="req-20261204-0001", cluster_id="CRC", namespace="payments-dev", plugin="namespaces",
                          plan={"files": files, "prev": {}},
                          pr={"number": 1, "url": "u", "branch": "cmapi/CRC/req-20261204-0001", "head": head})
    with pytest.raises(LeaseLost):
        apply_mod._apply(SimpleNamespace(git=Git()), None, StaleJobs(), row, SimpleNamespace(payload={"head": head}))
    assert calls == ["fence"], f"a worker whose lease was claimed ran {calls}"
