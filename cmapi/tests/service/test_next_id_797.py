"""#797 (story #26, criterion 3), with #814 item 1: after a database restore, a new request must never take the ID of a lost
request whose bot branch is still in Git, and the day's next number is the highest one by its value, not by its text.

The issue's proof runs on real Git (the Git layer over a bare repository) and GitHub's PR paths (gitserver.StubGitHub), as in
test_reconcile_rebuild_762, whose "restore" this file reuses. The decision record, with its sources, is
docs/reviews/2026-12-02-issue-797/README.md.
"""
from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import text

from cmapi.core.db.models import ChangeRequestRow
from cmapi.core.db.repo import REQUEST_ID, RequestRepo
from cmapi.core.git import GitHubProvider
from cmapi.core.git.base import GitUnavailable
from cmapi.core.lifecycle import State as S
from gitserver import StubGitHub, bare_repo, git, person_commit
from test_flow import NS, OLA, auth
from test_git_layer import API, TOKEN, drive, layer  # noqa: F401  (layer is a fixture)
from test_reconcile_rebuild_762 import in_pr_open, reconcile, rebuild_rows, restore_without

DAY = datetime(2099, 12, 31, 12, tzinfo=timezone.utc)


def number(request_id: str) -> int:
    return int(REQUEST_ID.fullmatch(request_id)[2])


def row(request_id: str, namespace: str) -> ChangeRequestRow:
    return ChangeRequestRow(request_id=request_id, instance="test", cluster_id="CRC", namespace=namespace, env="dev",
                            plugin="namespace", action="create", status=S.SYNCED.value, plan={}, plan_hash="a" * 64,
                            requester={}, requester_sub="test", requester_kind="user", requester_client="test",
                            requester_username="test")


def pr_of(w, rid: str) -> dict | None:
    with w.ctx.db.session() as s:
        return s.execute(text("select pr from change_requests where request_id=:r"), {"r": rid}).scalar()


# --------------------------------------------------------------------------- #814 item 1: the order is the number's


def test_the_next_number_after_9999_and_10000_is_10001_not_10000_again(fresh_db):
    with fresh_db.session() as s:
        s.add_all([row("req-20991231-9999", "a-dev"), row("req-20991231-10000", "b-dev")])
    with fresh_db.session() as s:
        assert RequestRepo(s).next_id(DAY) == "req-20991231-10001"


def test_the_next_number_counts_past_every_id_of_the_day_that_git_holds(fresh_db):
    with fresh_db.session() as s:
        s.add(row("req-20991231-0003", "a-dev"))
    with fresh_db.session() as s:
        # Another day's ID, and a name that is not a request ID, do not count; the day's highest that Git holds does.
        held = ["req-20991231-0007", "req-20991231-0005", "req-20991230-0099", "not-a-request"]
        assert RequestRepo(s).next_id(DAY, in_git=held) == "req-20991231-0008"
    with fresh_db.session() as s:
        assert RequestRepo(s).next_id(DAY, in_git=["req-20991231-0002"]) == "req-20991231-0004", "the database's is higher"


# --------------------------------------------------------------------------- the issue's proof


def test_a_submit_after_a_restore_never_takes_the_id_of_the_lost_request_whose_branch_is_in_git(layer):  # noqa: F811
    """Submit, remove the row as a restore would while its branch and PR stay, and submit again the same day."""
    w = layer
    lost = in_pr_open(w)
    branch, head, pr = lost["pr"]["branch"], lost["pr"]["head"], lost["pr"]["number"]
    restore_without(w, lost["rid"])

    rid = w.create()
    assert rid != lost["rid"] and number(rid) > number(lost["rid"]), (rid, lost["rid"])
    drive(w.ctx, limit=8)
    assert w.view(rid)["status"] == "pr_open"
    # The new request has its own branch and PR; the lost request's are exactly as they were.
    assert pr_of(w, rid)["number"] != pr and w.host.opened == 2
    assert w.host.head(branch) == head, "the lost request's branch is not replaced"
    assert w.host.prs[pr]["state"] == "open" and f"Plan hash: {lost['planHash']}" in w.host.prs[pr]["body"]
    # And the reconcile operation still finds the lost request's branch: it reports it, since the new request holds the
    # namespace now, and does not skip it as a request the database holds.
    [step] = [r for r in rebuild_rows(reconcile(w)) if r["outputs"].get("requestId") == lost["rid"]]
    assert step["outputs"]["outcome"] == "namespace-held", step


def test_a_lost_branch_that_git_shows_only_after_the_id_was_given_is_refused_not_replaced(layer):  # noqa: F811
    """The second line (#797): a worker that was pushing while the database was restored can put the lost request's branch
    on the host after the submit read the list. push_branch then finds a head that names the same request ID and another
    plan hash. A request's plan hash never changes, so that head is not this request's attempt: it is refused and left as
    it is, and its PR is not taken up."""
    w = layer
    lost = in_pr_open(w)
    branch, head, pr = lost["pr"]["branch"], lost["pr"]["head"], lost["pr"]["number"]
    restore_without(w, lost["rid"])
    bare = ["--git-dir", str(w.bare)]
    git(*bare, "update-ref", "-d", f"refs/heads/{branch}", cwd=w.bare, home=w.tmp)       # not on the host when the list is read
    # Nor its PR: the caught worker opens it after the push (#855 counts the day's PRs, so a PR already open would name the ID).
    opened_later = w.host.prs.pop(pr)

    # Another change for the namespace. The same body would give the same files, so the same plan hash: the lost commit would
    # be this change exactly, and adopting it is the adoption test's to decide (Fable 2.2).
    rid = w.create({**NS, "labels": {**NS["labels"], "cmapi.net/cost-center": "cc-5520"}})
    assert rid == lost["rid"], "the list showed no branch, so the ID is given again"
    git(*bare, "update-ref", f"refs/heads/{branch}", head, cwd=w.bare, home=w.tmp)        # the in-flight push lands
    w.host.prs[pr] = opened_later
    drive(w.ctx, limit=8)
    view = w.view(rid)
    assert view["status"] == "failed" and "branch_refused" in [e["event"] for e in view["events"]], view["status"]
    assert w.host.head(branch) == head and w.host.opened == 1 and pr_of(w, rid) is None
    assert f"Plan hash: {lost['planHash']}" in w.host.prs[pr]["body"]


def test_a_submit_is_refused_when_git_cannot_list_the_branches(layer, monkeypatch):  # noqa: F811
    """Fail closed: an ID given without the list could be a lost request's."""
    w = layer

    def down(prefix):
        raise GitUnavailable("the host did not answer the branch list")

    monkeypatch.setattr(w.ctx.git, "list_branches", down)
    r = w.client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(w.keys, "ola", **OLA))
    assert r.status_code == 502 and r.json()["code"] == "git-unavailable", r.text
    with w.ctx.db.session() as s:
        assert s.execute(text("select count(*) from change_requests")).scalar() == 0


# --------------------------------------------------------------------------- the API process: GitHub's REST list


def test_the_api_process_lists_the_bot_branches_through_rest(tmp_path):
    """The API process has no Git layer (core/git/github.py), so the submit's list is GitHub's List matching references."""
    bare = bare_repo(tmp_path)
    head = person_commit(bare, {"README.md": "x\n"}, "x", tmp_path)
    for name in ("cmapi/CRC/req-20991231-0007", "cmapi/OTHER/payments-dev/req-20991231-0002", "feature/cmapi/CRC/req-1"):
        git("--git-dir", str(bare), "update-ref", f"refs/heads/{name}", head, cwd=bare, home=tmp_path)
    host = StubGitHub(bare, "o/r")
    gh = GitHubProvider(API, "o/r", TOKEN)
    gh._client = httpx.Client(base_url=API, transport=httpx.MockTransport(host), headers=gh._client.headers)
    assert gh.workspace is None
    assert gh.list_branches("cmapi/") == {"cmapi/CRC/req-20991231-0007": head,
                                          "cmapi/OTHER/payments-dev/req-20991231-0002": head}
    assert gh.list_branches("cmapi/CRC/") == {"cmapi/CRC/req-20991231-0007": head}
    assert ("GET", "/repos/o/r/git/matching-refs/heads/cmapi/") in host.requests
    host.fail["matching_refs"] = "once"
    with pytest.raises(GitUnavailable):
        gh.list_branches("cmapi/")


# --------------------------------------------------------------------------- the review: what cleanup does after the refusal


def run_job(w, kind: str, request_id: str | None = None) -> None:
    """One run of git_reconcile, with no grace period, or of git_cleanup for a request, as the worker runs it."""
    import importlib

    from cmapi.core.db.repo import JobRepo

    handler = importlib.import_module(f"cmapi.jobs.{kind}")
    grace = getattr(handler, "GRACE_SECONDS", None)
    if grace is not None:
        handler.GRACE_SECONDS = -1
    try:
        with w.ctx.db.session() as s:
            getattr(handler, kind)(w.ctx, s, JobRepo(s).enqueue(kind, request_id=request_id, cluster_id="CRC" if request_id else None))
    finally:
        if grace is not None:
            handler.GRACE_SECONDS = grace


@pytest.mark.parametrize("kind", ["git_reconcile", "git_cleanup"])
def test_the_lost_branch_that_push_branch_refused_is_still_there_after_cleanup(layer, kind):  # noqa: F811
    """The second line again, one step later. The request that was given the lost request's ID fails at push_branch, so its
    row is final, has no PR, and names the ID that the lost branch's trailer names. git_reconcile closed the lost PR and
    deleted the lost branch as that row's leftovers on its next pass, and git_cleanup deleted the branch: "cmapi's for this
    request" was the request ID alone. It is the request ID and the plan hash, as in push_branch."""
    w = layer
    lost = in_pr_open(w)
    branch, head, pr = lost["pr"]["branch"], lost["pr"]["head"], lost["pr"]["number"]
    restore_without(w, lost["rid"])
    bare = ["--git-dir", str(w.bare)]
    git(*bare, "update-ref", "-d", f"refs/heads/{branch}", cwd=w.bare, home=w.tmp)
    opened_later = w.host.prs.pop(pr)                     # as above: the PR too is opened after the list is read (#855)
    rid = w.create({**NS, "labels": {**NS["labels"], "cmapi.net/cost-center": "cc-5520"}})
    assert rid == lost["rid"]
    git(*bare, "update-ref", f"refs/heads/{branch}", head, cwd=w.bare, home=w.tmp)
    w.host.prs[pr] = opened_later
    drive(w.ctx, limit=8)
    assert w.view(rid)["status"] == "failed" and pr_of(w, rid) is None

    run_job(w, kind, rid if kind == "git_cleanup" else None)
    assert w.host.head(branch) == head, "the lost request's branch is deleted"
    assert w.host.prs[pr]["state"] == "open", "the lost request's PR is closed"


@pytest.mark.parametrize("status, recorded_pr", [(S.SYNCED.value, None), (S.PR_OPEN.value, {"number": 99, "head": "b" * 40})])
def test_git_reconcile_leaves_the_lost_branch_whose_id_a_request_on_another_cluster_holds(layer, status, recorded_pr):  # noqa: F811
    """The same late push, with the next submit for another cluster: its branch is cmapi/<other>/<id>, so push_branch never
    meets the lost branch and never refuses. git_reconcile finds a row by the request ID alone: it closed the lost PR as a
    duplicate of the row's PR, and once the row was final it closed the PR and deleted the branch."""
    w = layer
    lost = in_pr_open(w)
    branch, head, pr = lost["pr"]["branch"], lost["pr"]["head"], lost["pr"]["number"]
    with w.ctx.db.session() as s:
        # The row that holds the ID now is another request's: another cluster, so another plan, and its own PR or none.
        taken = s.get(ChangeRequestRow, lost["rid"])
        taken.cluster_id, taken.plan_hash, taken.pr, taken.status = "OTHER", "a" * 64, recorded_pr, status

    run_job(w, "git_reconcile")
    assert w.host.prs[pr]["state"] == "open", "the lost request's PR is closed"
    assert w.host.head(branch) == head, "the lost request's branch is deleted"


def test_git_cleanup_still_deletes_the_branch_of_this_requests_own_attempt(layer):  # noqa: F811
    """Control: a request that failed after its branch was pushed, with no PR recorded. The head's trailers name this request
    and this plan, so the branch is still deleted."""
    w = layer
    lost = in_pr_open(w)
    with w.ctx.db.session() as s:
        row = s.get(ChangeRequestRow, lost["rid"])
        row.pr, row.status = None, S.FAILED.value
    run_job(w, "git_cleanup", lost["rid"])
    assert w.host.head(lost["pr"]["branch"]) is None


# --------------------------------------------------------------------------- the review: a 200 that is not the list


@pytest.mark.parametrize("body", [b"{}", b'{"message": "Moved"}', b"[{}]", b'["refs/heads/cmapi/CRC/req-1"]', b"not json"])
def test_a_200_that_is_not_the_list_of_references_is_git_unavailable_never_an_empty_list(body):
    """An object read as a list has no entries, and a submit would number from "no branches"."""
    gh = GitHubProvider(API, "o/r", TOKEN)
    gh._client.close()
    with httpx.Client(base_url=API, transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))) as gh._client:
        with pytest.raises(GitUnavailable):
            gh.list_branches("cmapi/")


def test_a_submit_is_refused_when_the_branch_list_is_a_200_that_is_not_a_list(layer, monkeypatch):  # noqa: F811
    w = layer
    rest = GitHubProvider(API, "o/r", TOKEN)                    # as the API process: no Git layer, so the REST list
    rest._client.close()
    with httpx.Client(base_url=API, transport=httpx.MockTransport(lambda request: httpx.Response(200, json={}))) as rest._client:
        monkeypatch.setattr(w.ctx.git, "list_branches", rest.list_branches)
        r = w.client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(w.keys, "ola", **OLA))
    assert r.status_code == 502 and r.json()["code"] == "git-unavailable", r.text
    with w.ctx.db.session() as s:
        assert s.execute(text("select count(*) from change_requests")).scalar() == 0


# --------------------------------------------------------------------------- the review: controls that pass before and after


def test_no_request_id_is_given_past_the_27_digits(fresh_db):
    with fresh_db.session() as s:
        with pytest.raises(RuntimeError, match="no request ID is left"):
            RequestRepo(s).next_id(DAY, in_git=["req-20991231-" + "9" * 27])


def test_the_worker_counts_a_branch_of_an_unregistered_cluster_and_of_the_older_layout(layer):  # noqa: F811
    """Through ls-remote, whose `*` also matches a `/`: cmapi/<cluster>/<namespace>/<requestId>, the layout before #286."""
    from cmapi.core.db.repo import utcnow

    w = layer
    day = utcnow().strftime("%Y%m%d")
    git("--git-dir", str(w.bare), "update-ref", f"refs/heads/cmapi/unregistered/old-namespace/req-{day}-0042", "refs/heads/main",
        cwd=w.bare, home=w.tmp)
    assert number(w.create()) == 43
