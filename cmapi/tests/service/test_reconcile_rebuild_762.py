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
from datetime import timedelta

import pytest
from sqlalchemy import text

from cmapi.core.db.repo import JobRepo, SwitchRepo
from cmapi.core.render.manifests import plan_hash
from cmapi.plugins.expiration.rules import utc_today
from gitserver import GIT, git
from test_flow import AMY, NS, OLA, auth
from test_git_layer import FOLDER, drive, layer  # noqa: F401  (layer is a fixture)

ADMIN = dict(roles=["cmapi-admin"], groups=["/cmapi/app-cmapi-rbac-admin"])
OPS = "/api/v1/operations"
NAMESPACES = "/api/v1/clusters/CRC/namespaces"
ONE = f"{NAMESPACES}/{NS['namespace']}"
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
        stored = s.execute(text("select plan, requirement, requester_sub, requester from change_requests "
                                "where request_id=:r"), {"r": rid}).one()
    # Its requester is the person who started the run, and svc-cmapi-workflows sent it (docs/02, rule 4).
    assert stored.requester_sub == "sub-adam" and stored.requester["submittedByClient"] == "svc-cmapi-workflows"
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


# --------------------------------------------------------------------------- the review of #762


def forge(w, lost: dict, *, files: dict[str, str | None] | None = None, message=None, prepare=None) -> str:
    """A forgery that agrees with itself, by someone who can push to the repository: the bot's name, email and dates, the
    folder changed as `files` says (None removes a path), and the hash of the new files in the commit's Cmapi-Plan-Hash
    trailer and in the PR's body. `message` edits the commit message last, and `prepare` changes the clone before the commit
    (a symlink, a path outside the folder). With `files` alone every check of `verify` passes on it: Git cannot tell it from
    the bot's commit, which is the threat the decision record names."""
    branch = lost["pr"]["branch"]
    bot_name, bot_email = w.ctx.git.workspace.author
    work = w.tmp / f"forge-{time.monotonic_ns()}"
    git("clone", "--quiet", "--branch", branch, f"file://{w.bare}", str(work), cwd=w.tmp, home=w.tmp)
    for path, body in (files or {}).items():
        if body is None:
            (work / path).unlink()
        else:
            (work / path).write_text(body)
    if prepare is not None:
        prepare(work)
    git("add", "--all", cwd=work, home=w.tmp)
    when = git("log", "-1", "--format=%ad", "--date=raw", cwd=work, home=w.tmp)
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(w.tmp), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_COMMITTER_NAME": bot_name, "GIT_COMMITTER_EMAIL": bot_email, "GIT_COMMITTER_DATE": when,
           "GIT_AUTHOR_NAME": bot_name, "GIT_AUTHOR_EMAIL": bot_email, "LANG": "C"}
    subprocess.run([GIT, "commit", "--quiet", "--amend", "--no-edit", "--allow-empty"], cwd=work, env=env, check=True,
                   capture_output=True)
    # The plan's files as verify reads them: the .yaml files of the folder at the head, and None for each path removed.
    held = {f"{FOLDER}/{f.name}": f.read_text() for f in sorted((work / FOLDER).glob("*.yaml"))} if (work / FOLDER).is_dir() else {}
    removed = [line.split("\t", 1)[1] for line in git("diff-tree", "-r", "--no-commit-id", "--no-renames", "--name-status",
                                                      "HEAD~1", "HEAD", cwd=work, home=w.tmp).splitlines()
               if line.startswith("D")]
    stated = plan_hash({**held, **dict.fromkeys(removed)})
    said = git("log", "-1", "--format=%B", cwd=work, home=w.tmp).replace(lost["planHash"], stated) + "\n"
    subprocess.run([GIT, "commit", "--quiet", "--amend", "--allow-empty", "-F", "-"], cwd=work, env=env, check=True,
                   capture_output=True, input=(message(said) if message else said).encode())
    git("push", "--quiet", "--force", "origin", f"HEAD:refs/heads/{branch}", cwd=work, home=w.tmp)
    pr = w.host.prs[lost["pr"]["number"]]
    pr["body"] = pr["body"].replace(lost["planHash"], stated)
    return git("rev-parse", "HEAD", cwd=work, home=w.tmp)


ADMIN_BINDING = """apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: payments-dev-admins
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: cluster-admin}
subjects: [{kind: User, name: someone, apiGroup: rbac.authorization.k8s.io}]
"""


@pytest.mark.parametrize("case", ["another-object", "another-namespace", "invalid-value", "system-key"])
def test_a_forged_branch_that_agrees_with_itself_is_refused_when_no_request_could_write_its_files(layer, case):  # noqa: F811
    """The review's High 2. The hash says only that the trailer names these files, and whoever pushed them computed it. A
    request's body is checked and rendered, so its plan holds the renderer's objects for its namespace and nothing else; a
    branch's files are held to the same, or an approver is asked to pass a plan whose facts describe a part of it."""
    w = layer
    lost = in_pr_open(w)
    rid, ns_file = lost["rid"], f"{FOLDER}/namespace.yaml"
    restore_without(w, rid)
    doc = lost["files"][ns_file]
    change = {"another-object": {f"{FOLDER}/admins.yaml": ADMIN_BINDING},
              "another-namespace": {ns_file: doc.replace("name: payments-dev", "name: payments-prod")},
              "invalid-value": {ns_file: doc.replace("payments-team@ephico2real.com", "not-an-address")},
              "system-key": {ns_file: doc.replace("cmapi.net/managed: 'true'", "cmapi.net/managed: 'false'")}}[case]
    assert all(lost["files"].get(p) != body for p, body in change.items()), "the forgery changes the folder"
    head = forge(w, lost, files=change)

    view = reconcile(w)
    [row] = rebuild_rows(view)
    assert row["phase"] == "Failed" and row["outputs"]["outcome"] == "refused", row
    assert ("policy-violation" if case == "invalid-value" else "validation-failed") in row["outputs"]["note"], row
    assert view["phase"] == "Failed" and not held(w, rid)
    assert w.host.prs[lost["pr"]["number"]]["state"] == "open" and w.host.head(lost["pr"]["branch"]) == head, "reported only"


def test_the_forgery_helper_alone_changes_nothing_a_rebuild_reads(layer):  # noqa: F811
    """The control of the test above: the same forgery with no file changed is the bot's commit again, and it is rebuilt.
    So each refusal above is for the files, and not for something else the helper does."""
    w = layer
    lost = in_pr_open(w)
    restore_without(w, lost["rid"])
    forge(w, lost)
    [row] = rebuild_rows(reconcile(w))
    assert row["phase"] == "Succeeded" and row["outputs"]["outcome"] == "rebuilt", row
    assert w.view(lost["rid"])["planHash"] == lost["planHash"]


@pytest.mark.parametrize("case, code", [("reserved", "reserved-namespace"), ("unmanaged", "namespace-exists-unmanaged")])
def test_a_rebuilt_create_takes_the_name_checks_of_a_create(layer, case, code):  # noqa: F811
    """The review's High 2: _plan_namespace refuses a reserved name and a namespace that the cluster holds unmanaged, and
    the rebuild of a create did not ask either."""
    from cmapi.core.errors import Problem
    from cmapi.core.identity.claims import Identity

    w = layer
    ns = "kube-rebuilt" if case == "reserved" else "payments-dev"
    if case == "unmanaged":
        w.kube.add_unmanaged_namespace(ns)
        w.ctx.registry.cache("CRC")._list("Namespace")
    adam = Identity(sub="sub-adam", username="adam", kind="user", client_id="cmapi-portal", employee_id="1001",
                    roles=frozenset(ADMIN["roles"]))
    with w.ctx.db.session() as s, pytest.raises(Problem) as refused:
        w.ctx.pipeline.plan_rebuild(adam, adam, "CRC", ns, action="create", request_id="req-20990101-0001", files={}, prev={},
                                    base_sha="0" * 40, rebuilt={}, session=s)
    assert refused.value.code == code


def test_a_branch_whose_files_fail_the_validator_is_refused_as_a_request_is(layer):  # noqa: F811
    """The review's High 3: an error of the validator refuses a plan (_plan_namespace). The rebuild stored it as a warning,
    held the namespace and the capacity for it, and asked an approver to pass files that cmapi's own check fails."""
    from cmapi.core.ports import Finding

    w = layer
    lost = in_pr_open(w)
    restore_without(w, lost["rid"])
    w.validator.findings = [Finding("kubeconform", "schema", f"{FOLDER}/namespace.yaml", "not a Namespace of this version")]
    view = reconcile(w)
    [row] = rebuild_rows(view)
    assert row["phase"] == "Failed" and row["outputs"]["outcome"] == "refused", row
    assert "policy-violation" in row["outputs"]["note"] and view["phase"] == "Failed" and not held(w, lost["rid"])
    # A warning is a finding the approvers read, as on a request: the branch is rebuilt, and the plan carries it.
    w.validator.findings = [Finding("kyverno", "audit-rule", f"{FOLDER}/namespace.yaml", "audited, not refused", "warning")]
    [row] = rebuild_rows(reconcile(w))
    assert row["outputs"]["outcome"] == "rebuilt", row
    with w.ctx.db.session() as s:
        plan = s.execute(text("select plan from change_requests where request_id=:r"), {"r": lost["rid"]}).scalar()
    assert plan["facts"]["warnings"] == ["audited, not refused"]


def _symlink(work):
    os.symlink("namespace.yaml", work / FOLDER / "link.yaml")


def _nested(work):
    (work / FOLDER / "more").mkdir()
    (work / FOLDER / "more" / "admins.yaml").write_text(ADMIN_BINDING)


def _elsewhere(work):
    other = work / "clusters/CRC/namespaces/payments-prod"
    other.mkdir(parents=True)
    (other / "namespace.yaml").write_text((work / FOLDER / "namespace.yaml").read_text())


@pytest.mark.parametrize("prepare", [_symlink, _nested, _elsewhere])
def test_a_commit_that_writes_what_is_no_manifest_of_its_folder_is_not_the_bots(layer, prepare):  # noqa: F811
    """What `verify` already refused, and no test showed (the review rejects reviewer 1's file-mode check on it): a plan
    holds the .yaml files directly in one folder, as regular files. A symlink, a file one level down and a path in another
    namespace's folder are none of them, whatever the hash says."""
    w = layer
    lost = in_pr_open(w)
    restore_without(w, lost["rid"])
    forge(w, lost, prepare=prepare)
    [row] = rebuild_rows(reconcile(w))
    assert row["phase"] == "Failed" and row["outputs"]["outcome"] == "not-the-bot", row
    assert not held(w, lost["rid"])


def test_a_request_id_is_one_the_database_can_hold():
    """REQUEST_ID took any number of digits, and change_requests.request_id holds 40 characters: a longer ID in a branch's
    name passed `layout` and failed at the INSERT. It is a layout error now, with the others."""
    from cmapi.core.db.models import ChangeRequestRow
    from cmapi.core.db.repo import REQUEST_ID

    width = ChangeRequestRow.__table__.c.request_id.type.length
    longest = "req-20990101-" + "9" * (width - len("req-20990101-"))
    assert REQUEST_ID.fullmatch(longest) and not REQUEST_ID.fullmatch(longest + "9")
    assert REQUEST_ID.fullmatch("req-20990101-0001") and REQUEST_ID.fullmatch("req-20990101-10000")


@pytest.mark.parametrize("requesters", [0, 2])
def test_a_commit_that_does_not_name_one_requester_is_not_the_bots(layer, requesters):  # noqa: F811
    """The review's Medium on the requester's name. The bot names one requester in each commit. With none, or with two, the
    rebuild kept no name, and nobody was refused as the request's own requester."""
    w = layer
    lost = in_pr_open(w)
    restore_without(w, lost["rid"])
    line = "Cmapi-Requester: ola\n"

    def edit(message: str) -> str:
        assert message.count(line) == 1, message
        return message.replace(line, line * requesters)

    forge(w, lost, message=edit)
    [row] = rebuild_rows(reconcile(w))
    assert row["phase"] == "Failed" and row["outputs"]["outcome"] == "not-the-bot", row
    assert "Cmapi-Requester" in row["outputs"]["note"] and not held(w, lost["rid"])


def test_a_change_and_a_delete_are_rebuilt_as_the_create_is(layer):  # noqa: F811
    """What the PR left untested: a change (a tier move) and a delete, each lost in pr_open, rebuilt, approved again and
    back on its own PR. The checks added in the review render the files again, so this also shows that they pass the
    bot's own commits of each action."""
    w = layer
    h = auth(w.keys, "ola", **OLA)
    w.create()
    drive(w.ctx)
    for action in ("update", "delete"):
        etag = w.client.get(ONE, headers=h).json()["etag"]
        w.host.workflow = dict(PENDING_CI)
        send = {**auth(w.keys, "ola", **OLA), "If-Match": etag}
        if action == "update":
            rid = w.client.patch(ONE, json={"tier": "medium"}, headers=send).json()["requestId"]
        else:
            rid = w.client.delete(ONE, headers=send).json()["requestId"]
            r = w.client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(w.keys, "amy", **AMY))
            assert r.status_code == 200, r.text
        drive(w.ctx, limit=8)
        assert w.view(rid)["status"] == "pr_open", (action, w.view(rid)["status"])
        with w.ctx.db.session() as s:
            lost = s.execute(text("select plan_hash, plan, pr from change_requests where request_id=:r"), {"r": rid}).one()
        restore_without(w, rid)

        [row] = [r for r in rebuild_rows(reconcile(w)) if r["outputs"].get("requestId") == rid]
        assert row["phase"] == "Succeeded" and row["outputs"]["outcome"] == "rebuilt", (action, row)
        back = w.view(rid)
        assert (back["status"], back["action"], back["planHash"]) == ("pending_approval", action, lost.plan_hash)
        with w.ctx.db.session() as s:
            plan = s.execute(text("select plan from change_requests where request_id=:r"), {"r": rid}).scalar()
        assert plan["files"] == lost.plan["files"] and plan["prev"] == lost.plan["prev"]
        r = w.client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(w.keys, "amy", **AMY))
        assert r.status_code == 200 and r.json()["status"] == "approved", r.text
        drive(w.ctx, limit=8)
        with w.ctx.db.session() as s:
            now = s.execute(text("select status, pr from change_requests where request_id=:r"), {"r": rid}).one()
        assert now.status == "pr_open" and now.pr["number"] == lost.pr["number"] and now.pr["head"] == lost.pr["head"]
        # The host's CI passes, and the request ends as it would have without the restore.
        for job in PENDING_CI:
            w.host.finish(lost.pr["head"], job, "success")
        drive(w.ctx)
        assert w.view(rid)["status"] == ("synced" if action == "update" else "awaiting_prune"), (action, w.view(rid)["status"])


CUSTOM = {"tier": "custom", "quota": {"requests.cpu": "4", "requests.memory": "8Gi", "pods": "20"}}


def lost_in_pr_open(w, body: dict) -> dict:
    """One create that people approve (as many of approver-platform as its rule asks), delivered to an open PR whose host CI
    has not finished, and then lost by a restore. The row as it was, with its plan."""
    w.host.workflow = dict(PENDING_CI)
    r = w.client.post(NAMESPACES, json=body, headers=auth(w.keys, "ola", **OLA))
    assert r.status_code == 202, r.text
    rid = r.json()["requestId"]
    for approver in ("amy", "pat", "pia"):
        if w.view(rid)["status"] != "pending_approval":
            break
        r = w.client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(w.keys, approver, **AMY))
        assert r.status_code == 200, r.text
    drive(w.ctx, limit=8)
    assert w.view(rid)["status"] == "pr_open", w.view(rid)["status"]
    with w.ctx.db.session() as s:
        row = s.execute(text("select plan_hash, plan, pr from change_requests where request_id=:r"), {"r": rid}).one()
    restore_without(w, rid)
    return {"rid": rid, "planHash": row.plan_hash, "files": row.plan["files"], "pr": row.pr, "plan": row.plan}


@pytest.mark.parametrize("case", ["custom-tier", "expiry"])
def test_a_create_with_custom_sizes_or_an_expiry_is_rebuilt_from_what_its_files_state(layer, case):  # noqa: F811
    """The checks of the review read the tier, the custom sizes and the expiry back from the files and render them again.
    This shows that they give the bot's own files for a custom tier and for an expiry, so such a request is rebuilt."""
    w = layer
    body = CUSTOM if case == "custom-tier" else {"expiresAt": (utc_today() + timedelta(days=30)).isoformat()}
    lost = lost_in_pr_open(w, {**NS, **body})
    assert ("cmapi.net/expires-at" in lost["files"][f"{FOLDER}/namespace.yaml"]) == (case == "expiry")
    [row] = rebuild_rows(reconcile(w))
    assert row["phase"] == "Succeeded" and row["outputs"]["outcome"] == "rebuilt", row
    back = w.view(lost["rid"])
    assert back["status"] == "pending_approval" and back["planHash"] == lost["planHash"]


def test_a_forged_custom_size_outside_the_bounds_is_refused(layer):  # noqa: F811
    """The review's High 2, for a value: a custom quota below the environment's minimum, in the file that the renderer
    would write for it were it allowed (the tier hash is the tier's, not the sizes'), with the plan hash that goes with it.
    A body that asks it is refused (quota_for, custom-out-of-bounds), and so are the files that state it."""
    w = layer
    lost = lost_in_pr_open(w, {**NS, **CUSTOM})
    quota_file = f"{FOLDER}/resourcequota-payments-dev-quota.yaml"
    forged = lost["files"][quota_file].replace("requests.cpu: '4'", "requests.cpu: '1'")
    assert forged != lost["files"][quota_file] and w.ctx.cfg.tiers.bounds("dev").min["requests.cpu"] == "2"
    forge(w, lost, files={quota_file: forged})

    view = reconcile(w)
    [row] = rebuild_rows(view)
    assert row["phase"] == "Failed" and row["outputs"]["outcome"] == "refused", row
    assert "outside dev's bounds" in row["outputs"]["note"] and not held(w, lost["rid"])


def test_a_forged_expiry_that_no_create_may_ask_for_is_refused(layer):  # noqa: F811
    """The review's High 2, for a date: a create whose Namespace states an expiry in the past, with the hash that goes with
    it. A body that asks it is refused (plan_create, expiration-in-past). The rules of a restored date do not refuse it
    (plan_restore: "the date is not the request's"), and here the date is whatever the branch says."""
    w = layer
    asked = (utc_today() + timedelta(days=30)).isoformat()
    lost = lost_in_pr_open(w, {**NS, "expiresAt": asked})
    ns_file = f"{FOLDER}/namespace.yaml"
    assert lost["files"][ns_file].count(asked) == 1
    forge(w, lost, files={ns_file: lost["files"][ns_file].replace(asked, "2020-01-01")})

    view = reconcile(w)
    [row] = rebuild_rows(view)
    assert row["phase"] == "Failed" and row["outputs"]["outcome"] == "refused", row
    assert "expiration-in-past" in row["outputs"]["note"] and not held(w, lost["rid"])


def test_git_reconcile_keeps_a_pr_whose_head_is_not_in_main_whatever_the_branch_list_says(layer, monkeypatch):  # noqa: F811
    """The review's Medium on #796. git_reconcile lists the PRs and then the branches, and judged a no-row branch by one of
    the two heads. A push between the two lists shows a branch head that main holds beside a PR head that it does not: the
    PR was closed. Each head is asked now."""
    import importlib
    from dataclasses import replace

    w = layer
    rec = importlib.import_module("cmapi.jobs.git_reconcile")
    lost = in_pr_open(w)
    restore_without(w, lost["rid"])
    pr = w.ctx.git.find_pr(lost["pr"]["branch"])
    main = w.ctx.git.branch_head("main")
    monkeypatch.setattr(w.ctx.git, "list_branches", lambda prefix: {pr.branch: main})
    monkeypatch.setattr(w.ctx.git, "list_open", lambda prefix: [replace(pr, head_sha=lost["pr"]["head"])])
    monkeypatch.setattr(rec, "GRACE_SECONDS", -1)
    kept = rec.GIT_ORPHANS.labels("unrecorded", "kept")._value.get()
    with w.ctx.db.session() as s:
        rec.git_reconcile(w.ctx, s, JobRepo(s).enqueue("git_reconcile"))
    assert w.host.prs[pr.number]["state"] == "open"
    assert rec.GIT_ORPHANS.labels("unrecorded", "kept")._value.get() == kept + 1
