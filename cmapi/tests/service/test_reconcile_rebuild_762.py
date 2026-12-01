"""#762 (security; story #26, criterion 3): after a database restore, the reconcile operation rebuilds a request from its bot
branch and pull request (docs/01, "Database recovery"), and reports, without rebuilding, a branch that is not the bot's.

Real Git here (the Git layer over a bare repository) and GitHub's PR paths (gitserver.StubGitHub), as in test_git_layer. A
"restore" is the database as a backup taken before the request: its row, and every row that names it, removed. The decision
record, with its sources, is docs/reviews/2026-12-01-issue-762/README.md.
"""
from __future__ import annotations

import os
import subprocess
import time

from sqlalchemy import text

from cmapi.core.db.repo import JobRepo, SwitchRepo
from gitserver import GIT, git
from test_flow import AMY, auth
from test_git_layer import drive, layer  # noqa: F401  (layer is a fixture)

ADMIN = dict(roles=["cmapi-admin"], groups=["/cmapi/app-cmapi-rbac-admin"])
OPS = "/api/v1/operations"
PENDING_CI = {"ci/kubeconform": None, "ci/kyverno": None}      # the PR's checks never finish: the request stays pr_open


def in_pr_open(w) -> dict:
    """One create, auto-approved in dev, delivered to an open PR whose host CI has not finished: what the restore loses."""
    w.host.workflow = dict(PENDING_CI)
    rid = w.create()
    drive(w.ctx, limit=8)
    view = w.view(rid)
    assert view["status"] == "pr_open", view["status"]
    with w.ctx.db.session() as s:
        row = s.execute(text("select plan_hash, plan, pr from change_requests where request_id=:r"), {"r": rid}).one()
    return {"rid": rid, "planHash": row.plan_hash, "files": row.plan["files"], "pr": row.pr}


def restore_without(w, rid: str) -> None:
    """The database restored from a backup taken before `rid` was submitted: its row and each row that refers to it are gone."""
    with w.ctx.db.session() as s:
        refs = s.execute(text(
            "select kcu.table_name, kcu.column_name from information_schema.referential_constraints rc "
            "join information_schema.key_column_usage kcu on kcu.constraint_name = rc.constraint_name "
            "join information_schema.constraint_column_usage ccu on ccu.constraint_name = rc.unique_constraint_name "
            "where ccu.table_name = 'change_requests'")).all()
        for table, column in refs:
            s.execute(text(f'delete from "{table}" where "{column}" = :r'), {"r": rid})
        s.execute(text("delete from jobs where request_id = :r"), {"r": rid})
        s.execute(text("delete from change_requests where request_id = :r"), {"r": rid})


def reconcile(w) -> dict:
    r = w.client.post(OPS, json={"template": "reconcile", "parameters": {}}, headers=auth(w.keys, "adam", **ADMIN))
    assert r.status_code == 202, r.text
    op_id = r.json()["operationId"]
    drive(w.ctx, limit=40)
    view = w.client.get(f"{OPS}/{op_id}", headers=auth(w.keys, "adam", **ADMIN))
    assert view.status_code == 200, view.text
    return view.json()


def rebuild_rows(view: dict) -> list[dict]:
    return [r for r in view["steps"] if r["step"] == "rebuild-requests"]


def held(w, rid: str) -> bool:
    with w.ctx.db.session() as s:
        return s.execute(text("select 1 from change_requests where request_id=:r"), {"r": rid}).first() is not None


def rewrite_head(w, branch: str, *, name: str, email: str, files: dict[str, str] | None = None, reset_author: bool) -> str:
    """The branch's head made again by someone who can push to the repository: the same message, so the bot's trailers, the
    files changed as `files` says, and `name <email>` as the committer (and as the author with reset_author)."""
    work = w.tmp / f"forge-{time.monotonic_ns()}"
    git("clone", "--quiet", "--branch", branch, f"file://{w.bare}", str(work), cwd=w.tmp, home=w.tmp)
    for path, body in (files or {}).items():
        (work / path).write_text(body)
    git("add", "--all", cwd=work, home=w.tmp)
    when = git("log", "-1", "--format=%ad", "--date=raw", cwd=work, home=w.tmp)
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(w.tmp), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email, "GIT_COMMITTER_DATE": when,
           "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "LANG": "C"}
    args = ["commit", "--quiet", "--amend", "--no-edit", "--allow-empty"] + (["--reset-author"] if reset_author else [])
    subprocess.run([GIT, *args], cwd=work, env=env, check=True, capture_output=True)
    git("push", "--quiet", "--force", "origin", f"HEAD:refs/heads/{branch}", cwd=work, home=w.tmp)
    return git("rev-parse", "HEAD", cwd=work, home=w.tmp)


# --------------------------------------------------------------------------- the issue's proof


def test_a_restored_database_gets_its_open_request_back_from_the_bot_pr_and_people_approve_it_again(layer):  # noqa: F811
    w = layer
    lost = in_pr_open(w)
    rid, pr = lost["rid"], lost["pr"]
    restore_without(w, rid)
    assert not held(w, rid)

    view = reconcile(w)
    assert view["phase"] == "Succeeded", view
    [row] = rebuild_rows(view)
    assert row["phase"] == "Succeeded" and row["outputs"]["outcome"] == "rebuilt", row
    rebuilt = w.view(rid)
    # The request is back with its ID and plan hash, and the plan's files are the ones Git holds.
    assert rebuilt["status"] == "pending_approval" and rebuilt["planHash"] == lost["planHash"]
    with w.ctx.db.session() as s:
        stored = s.execute(text("select plan, requirement, requester_sub from change_requests where request_id=:r"),
                           {"r": rid}).one()
    assert stored.plan["files"] == lost["files"]
    assert stored.plan["rebuilt"]["head"] == pr["head"] and stored.plan["rebuilt"]["pr"]["number"] == pr["number"]
    assert stored.plan["rebuilt"]["requester"] == "ola"
    # The approval was lost with the database and Git carries no authority: no approval is minted, and dev's auto-approval
    # of a create does not apply. Self-approval, which dev allows, does not either.
    assert stored.requirement["auto"] is None and stored.requirement["selfApproval"] is False
    with w.ctx.db.session() as s:
        assert s.execute(text("select count(*) from approvals where request_id=:r"), {"r": rid}).scalar() == 0
        assert SwitchRepo(s).value("auto-approval")["paused"] is True
    # The requester the commit names, and the person who started the run, cannot approve it, even holding the approver role
    # and group that it needs.
    for user, roles in (("ola", ["cmapi-requester", "cmapi-approver"]), ("adam", ["cmapi-admin", "cmapi-approver"])):
        r = w.client.post(f"/api/v1/requests/{rid}:approve", json={},
                          headers=auth(w.keys, user, roles=roles, groups=AMY["groups"]))
        assert r.status_code == 409 and r.json()["code"] == "self-approval", (user, r.text)
    # An eligible approver approves it, and the delivery takes up the same branch and the same PR: nothing new is opened.
    r = w.client.post(f"/api/v1/requests/{rid}:approve", json={"comment": "rebuilt after the restore"},
                      headers=auth(w.keys, "amy", **AMY))
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    drive(w.ctx, limit=8)
    again = w.view(rid)
    assert again["status"] == "pr_open", again["status"]
    with w.ctx.db.session() as s:
        now = s.execute(text("select pr from change_requests where request_id=:r"), {"r": rid}).scalar()
    assert now["number"] == pr["number"] and now["head"] == pr["head"] and w.host.opened == 1
    assert w.host.head(pr["branch"]) == pr["head"], "the bot's commit was adopted, not replaced"


def test_a_branch_pushed_by_someone_else_is_reported_and_not_rebuilt(layer):  # noqa: F811
    w = layer
    lost = in_pr_open(w)
    rid, branch = lost["rid"], lost["pr"]["branch"]
    restore_without(w, rid)
    # Someone with push access commits on the bot's branch as themselves, keeping the bot's message and trailers.
    rewrite_head(w, branch, name="A Person", email="person@example.test", reset_author=True)

    view = reconcile(w)
    [row] = rebuild_rows(view)
    assert row["phase"] == "Failed" and row["outputs"]["outcome"] == "not-the-bot", row
    assert "A Person <person@example.test>" in row["outputs"]["note"], row
    assert view["phase"] == "Failed" and not held(w, rid)
    assert w.host.prs[lost["pr"]["number"]]["state"] == "open", "reported, not acted on"


def test_a_bot_commit_whose_files_do_not_hash_to_its_plan_hash_is_reported_and_not_rebuilt(layer):  # noqa: F811
    w = layer
    lost = in_pr_open(w)
    rid, branch = lost["rid"], lost["pr"]["branch"]
    restore_without(w, rid)
    bot_name, bot_email = w.ctx.git.workspace.author
    path = next(p for p, t in lost["files"].items() if t is not None and p.endswith(".yaml"))
    rewrite_head(w, branch, name=bot_name, email=bot_email, reset_author=False,
                 files={path: lost["files"][path] + "# changed after the plan\n"})

    view = reconcile(w)
    [row] = rebuild_rows(view)
    assert row["phase"] == "Failed" and row["outputs"]["outcome"] == "hash-mismatch", row
    assert lost["planHash"][:12] in row["outputs"]["note"], row
    assert not held(w, rid)


def test_git_reconcile_leaves_the_branch_and_pr_of_a_request_the_database_lacks(layer):  # noqa: F811
    """#796: the periodic git_reconcile closed and deleted them as orphans, so the evidence the rebuild reads was gone within
    one pass after a restore (its grace is the head's commit time, which is the approval's)."""
    import importlib

    w = layer
    lost = in_pr_open(w)
    restore_without(w, lost["rid"])
    rec = importlib.import_module("cmapi.jobs.git_reconcile")
    rec_grace, rec.GRACE_SECONDS = rec.GRACE_SECONDS, -1
    try:
        with w.ctx.db.session() as s:
            rec.git_reconcile(w.ctx, s, JobRepo(s).enqueue("git_reconcile"))
    finally:
        rec.GRACE_SECONDS = rec_grace
    assert w.host.prs[lost["pr"]["number"]]["state"] == "open"
    assert w.host.head(lost["pr"]["branch"]) == lost["pr"]["head"]
