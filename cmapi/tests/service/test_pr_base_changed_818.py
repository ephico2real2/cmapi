"""#818: a PR whose base a person changes after cmapi opened it is never merged by cmapi, and its request never reaches synced.

A person with write access can change the PR's base ("base: The name of the branch you want your changes pulled into", REST
docs, Update a pull request, fetched 2026-12-01). PUT .../merge names no base (commit_title, commit_message, sha, merge_method),
so the merge lands on whatever base the PR has at that moment, while the merge check, _merged and watch_sync read the default
branch. StubGitHub's merge now lands on the PR's base, as GitHub's does (#827 item 3), over a real bare repository.

Each test fails before the fix: the merge is made into `release`, and the request ends synced (apply mode) or merged (argocd)
while main never holds the change. The decision and its sources: docs/reviews/2026-12-02-issue-818/README.md."""
from __future__ import annotations

import json

import httpx
import pytest

from cmapi.core.git.gitea import GiteaProvider
from cmapi.core.ports import PrRef
from gitserver import git, main_files
from test_git_layer import API, FOLDER, argocd, drive, layer  # noqa: F401  (layer is the real Git layer's fixture)

REPO = "cmapi/cluster-configs-test"


def release(w) -> str:
    """A release branch at main's commit, as a person keeps one."""
    git("--git-dir", str(w.bare), "update-ref", "refs/heads/release", "main", cwd=w.bare, home=w.tmp)
    return w.host.head("release")


def retarget(w, number: int, base: str) -> None:
    """A person changes the PR's base through the API, as GitHub's "Update a pull request" does."""
    r = w.host(httpx.Request("PATCH", f"{API}/repos/{REPO}/pulls/{number}", content=json.dumps({"base": base}).encode()))
    assert r.status_code == 200 and w.host.prs[number]["base"] == base


def notes(w, rid: str) -> list[tuple[str, str]]:
    return [(e["event"], e["note"] or "") for e in w.view(rid)["events"]]


@pytest.mark.parametrize("mode", ["apply", "argocd"])
def test_a_pr_moved_onto_another_base_after_it_opened_is_never_merged_and_the_request_fails(layer, mode):
    w = layer
    if mode == "argocd":
        argocd(w)
    rid = w.create()
    assert drive(w.ctx, limit=2) == ["push_branch", "open_pr"]
    before = release(w)
    retarget(w, 1, "release")
    assert drive(w.ctx, limit=1) == ["pr_checks"], "pr_checks itself refuses it: no later job is needed for what follows"
    v = w.view(rid)
    assert v["status"] == "failed", notes(w, rid)
    assert w.host.merges == [] and w.host.head("release") == before, "nothing merged into release"
    assert main_files(w.bare, FOLDER) == {}, "nor into main"
    assert not w.kube.applied, "nothing applied"
    assert any(e == "pr_retargeted" and "release" in n for e, n in notes(w, rid))
    assert w.host.prs[1]["state"] == "closed" and w.host.prs[1]["base"] == "release", "the PR is closed; its base is left as set"
    assert any(n == 1 and "release" in text for n, text in w.host.comments), "the reason is on the PR"


def test_a_pr_moved_onto_another_base_after_the_apply_is_merge_failed_and_retry_merges_it_once_it_is_back(layer, monkeypatch):
    import importlib

    merge_mod = importlib.import_module("cmapi.jobs.merge")
    w = layer
    rid = w.create()
    before = release(w)
    real, moved = merge_mod._merge, []

    def moved_first(ctx, repo, jobs, row, job):
        if not moved:                           # after the apply, before the first merge
            moved.append(row.status)
            retarget(w, 1, "release")
        return real(ctx, repo, jobs, row, job)

    monkeypatch.setattr(merge_mod, "_merge", moved_first)
    drive(w.ctx)
    v = w.view(rid)
    assert moved == ["applied"] and v["status"] == "merge_failed", notes(w, rid)
    assert w.host.merges == [] and w.host.head("release") == before, "never merged into release"
    assert w.kube.get_object("Namespace", None, "payments-dev") is not None, "the cluster holds the plan"
    assert main_files(w.bare, FOLDER) == {}, "main does not"
    assert w.host.prs[1]["state"] == "open", "the PR is kept for the merge after the apply (F1)"
    assert any(n == 1 and "release" in text and ":retry" in text for n, text in w.host.comments)
    retarget(w, 1, "main")
    assert w.retry(rid).status_code == 200
    drive(w.ctx)
    assert w.view(rid)["status"] == "synced", notes(w, rid)
    assert len(w.host.merges) == 1 and f"{FOLDER}/namespace.yaml" in main_files(w.bare, FOLDER)
    assert w.host.head("release") == before


@pytest.mark.parametrize("mode, final", [("apply", "synced"), ("argocd", "failed")])
def test_a_base_changed_between_the_read_and_the_merge_is_found_after_it(layer, mode, final):
    """The merge pins only the head (sha). A base changed after merge read it took the merge: the default branch does not hold
    it, so the job retries, reads the PR again and finds it merged into release. After an apply the cluster holds the change, so
    a new PR into main records it (as for a PR closed after the apply); before one the request fails."""
    w = layer
    if mode == "argocd":
        argocd(w)
    rid = w.create()
    release(w)

    def person_moves_it(number):
        if not w.host.merges:
            w.host.prs[number]["base"] = "release"
    w.host.merge_hook = person_moves_it
    drive(w.ctx)
    v = w.view(rid)
    assert v["status"] == final, notes(w, rid)
    events = [e for e, _ in notes(w, rid)]
    assert "pr_retargeted" in events
    assert any(e == "error" and "main does not hold it yet" in n for e, n in notes(w, rid)), "the job retried after the merge"
    assert w.host.prs[1]["merged"] and w.host.prs[1]["base"] == "release", "the host made the first merge into release"
    if final == "synced":
        assert "pr_reopened" in events and w.host.prs[2]["base"] == "main" and w.host.prs[2]["merged"]
        assert f"{FOLDER}/namespace.yaml" in main_files(w.bare, FOLDER), "main holds the change"
    else:
        assert "merged" not in events and main_files(w.bare, FOLDER) == {} and not w.kube.applied
        assert len(w.host.prs) == 1, "no second PR before an apply"


def test_a_person_who_merges_the_pr_into_another_base_by_hand_fails_the_request(layer):
    w = layer
    rid = w.create()
    drive(w.ctx, limit=2)
    release(w)
    retarget(w, 1, "release")
    w.host(httpx.Request("PUT", f"{API}/repos/{REPO}/pulls/1/merge",
                         content=json.dumps({"sha": w.host.head(f"cmapi/CRC/{rid}")}).encode()))
    assert w.host.prs[1]["merged"]
    drive(w.ctx)
    assert w.view(rid)["status"] == "failed", notes(w, rid)
    assert main_files(w.bare, FOLDER) == {} and not w.kube.applied
    assert any(n == 1 and "merged into release" in text for n, text in w.host.comments)


def hand_merge(w, rid: str) -> str:
    """A person merges PR 1 through the API; the request's branch is kept, as GitHub keeps it unless the repository deletes
    head branches."""
    r = w.host(httpx.Request("PUT", f"{API}/repos/{REPO}/pulls/1/merge",
                             content=json.dumps({"sha": w.host.head(f"cmapi/CRC/{rid}")}).encode()))
    assert r.status_code == 200 and w.host.prs[1]["merged"]
    return r.json()["sha"]


@pytest.mark.parametrize("state", ["open", "merged"])
def test_a_base_changed_after_the_checks_ends_the_request_before_the_first_write(layer, state):
    """Review of #830. The checks passed on a PR into main; then a person changes its base and, in the merged case, merges it
    there and keeps the branch. The branch is still at the approved head and main is untouched, so only the read just before
    apply_started can stop the apply. Before the review's fix the merged case was applied, and a second PR then merged it into
    main."""
    w = layer
    rid = w.create()
    assert drive(w.ctx, limit=3) == ["push_branch", "open_pr", "pr_checks"] and w.view(rid)["status"] == "pr_open"
    before = release(w)
    retarget(w, 1, "release")
    merged = hand_merge(w, rid) if state == "merged" else None
    assert drive(w.ctx, limit=1) == ["apply"]
    assert w.view(rid)["status"] == "failed", notes(w, rid)
    assert "apply_started" not in w.events(rid) and not w.kube.applied, "nothing applied"
    assert any(e == "pr_retargeted" and "release" in n for e, n in notes(w, rid))
    assert any(n == 1 and "release" in text for n, text in w.host.comments), "the reason is on the PR"
    drive(w.ctx)
    assert w.view(rid)["status"] == "failed" and not w.kube.applied
    assert len(w.host.prs) == 1 and main_files(w.bare, FOLDER) == {}, "no second PR, and nothing reaches main"
    assert w.host.head("release") == (merged or before), "cmapi merged nothing into release"


@pytest.mark.parametrize("mode", ["apply", "argocd"])
def test_an_open_pr_whose_base_the_host_does_not_report_is_refused(layer, mode):
    """Review of #830 (reviewer 1's test): retargeted refuses a base it cannot read, at the apply and at the merge."""
    w = layer
    if mode == "argocd":
        argocd(w)
    rid = w.create()
    assert drive(w.ctx, limit=3)[-1] == "pr_checks"
    w.host.prs[1]["base"] = None
    assert drive(w.ctx, limit=1) == ["apply" if mode == "apply" else "merge"]
    assert w.view(rid)["status"] == "failed", notes(w, rid)
    assert "pr_retargeted" in w.events(rid) and not w.host.merges and not w.kube.applied


def test_a_merge_into_main_that_main_never_shows_is_retried_five_times_and_never_read_as_elsewhere(layer, monkeypatch):
    """Review of #830 (reviewer 1's test): the bound of merged_elsewhere's retry. The host reports the merge into main and the
    read of main stays behind it: five attempts, then merge_failed with the PR kept (worker.py), never pr_retargeted, never a
    second PR, and never a wait without an end."""
    w = layer
    rid = w.create()
    assert drive(w.ctx, limit=4)[-1] == "apply" and w.view(rid)["status"] == "applied"
    stale = w.host.head("main")
    hand_merge(w, rid)
    real = w.ctx.git.branch_head
    monkeypatch.setattr(w.ctx.git, "branch_head", lambda branch: stale if branch == "main" else real(branch))
    assert drive(w.ctx) == ["merge"] * 5
    assert w.view(rid)["status"] == "merge_failed", notes(w, rid)
    assert "pr_retargeted" not in w.events(rid) and len(w.host.prs) == 1


# --------------------------------------------------------------------------- the Gitea stand-in reads the base the same way

MERGED, RELEASE_TIP, MAIN_TIP = "d" * 40, "e" * 40, "f" * 40


@pytest.mark.parametrize("merge_sha, want", [(MERGED, MERGED), (None, RELEASE_TIP)])
def test_gitea_reports_the_base_and_a_merge_with_no_sha_reads_the_base_it_merged_into(merge_sha, want):
    def host(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/repos/o/r")
        if request.method == "GET" and path == "/pulls/3":
            return httpx.Response(200, json={"number": 3, "state": "closed", "merged": True, "merge_commit_sha": merge_sha,
                                             "head": {"ref": "cmapi/CRC/r", "sha": "c" * 40}, "base": {"ref": "release"}})
        if request.method == "GET" and path.startswith("/commits/"):
            return httpx.Response(404, json={})
        if request.method == "POST" and path == "/pulls/3/merge":
            return httpx.Response(200, json={})
        if request.method == "GET" and path == "/branches/release":
            return httpx.Response(200, json={"commit": {"id": RELEASE_TIP}})
        if request.method == "GET" and path == "/branches/main":
            return httpx.Response(200, json={"commit": {"id": MAIN_TIP}})
        raise AssertionError(f"unexpected {request.method} {path}")

    g = GiteaProvider("https://g.test/api/v1", "o/r", "test-token-0123456789")
    g._client.close()
    g._client = httpx.Client(base_url="https://g.test/api/v1", transport=httpx.MockTransport(host))
    pr = PrRef(3, "", "cmapi/CRC/r", "c" * 40)
    assert g.pr_status(pr).base == "release"
    assert g.merge(pr, "c" * 40) == want, "never main's head for a merge into release"
