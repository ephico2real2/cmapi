"""#834 and #836: a merge that the host made, or that a person made, is adopted, never counted as a failed attempt.

#834. The host performs the merge and its reply is lost (a timeout, or a 5xx after the merge). The merge job counted the attempt
as failed: on its last attempt the request ended merge_failed (apply mode) or failed (argocd) while main held the change. And
when the attempt was the merge of a PR that the job had just opened in place of a closed one, the new PR's number rolled back
with the attempt, so the retry opened a third PR, whose merge check then found main already holding the change: merge_failed.

#836. A person merges cmapi's PR into main by hand while pr_checks or merge runs. The job's next step, the merge check or the
merge itself, refused, and the request ended superseded or failed while main held exactly the approved change.

The fix reads the PR back before an attempt counts as failed and before a refusal stands; a merge the default branch holds is
adopted, as the apply job's _adopt_merged does. A merge into another base is never adopted (#818). The new PR that replaces a
closed one is committed before its merge, which is a job of its own. The tests run the real worker loop on StubGitHub over a
real bare repository, and two of them on FakeGit, the in-memory host. The decision and its sources:
docs/reviews/2026-12-02-issue-834-836/README.md."""
from __future__ import annotations

import json

import httpx
import pytest

from cmapi.core.git import GitHubProvider
from cmapi.core.git.base import GitUnavailable, NotMergeable
from cmapi.core.ports import PrRef
from gitserver import git, main_files
from test_flow import NS, OLA, auth
from test_git_layer import API, FOLDER, TOKEN, argocd, drive, layer  # noqa: F401  (layer is the real Git layer's fixture)

REPO = "cmapi/cluster-configs-test"
PLAN = f"{FOLDER}/namespace.yaml"


def notes(w, rid: str) -> list[tuple[str, str]]:
    return [(e["event"], e["note"] or "") for e in w.view(rid)["events"]]


def release(w) -> str:
    """A release branch at main's commit, as a person keeps one."""
    git("--git-dir", str(w.bare), "update-ref", "refs/heads/release", "main", cwd=w.bare, home=w.tmp)
    return w.host.head("release")


def retarget(w, number: int, base: str) -> None:
    """A person changes the PR's base through the API, as GitHub's "Update a pull request" does."""
    r = w.host(httpx.Request("PATCH", f"{API}/repos/{REPO}/pulls/{number}", content=json.dumps({"base": base}).encode()))
    assert r.status_code == 200 and w.host.prs[number]["base"] == base


def hand_merge(w, rid: str, number: int = 1) -> str:
    """A person merges the PR through the API, into whatever base it has; the request's branch is kept."""
    r = w.host(httpx.Request("PUT", f"{API}/repos/{REPO}/pulls/{number}/merge",
                             content=json.dumps({"sha": w.host.head(f"cmapi/CRC/{rid}")}).encode()))
    assert r.status_code == 200 and w.host.prs[number]["merged"]
    return r.json()["sha"]


def merge_verified(w, rid: str) -> str:
    return next(n for e, n in notes(w, rid) if e == "merge_verified")


def to_applied(w) -> str:
    rid = w.create()
    assert drive(w.ctx, limit=4) == ["push_branch", "open_pr", "pr_checks", "apply"]
    assert w.view(rid)["status"] == "applied"
    return rid


# --------------------------------------------------------------------------- #834: the merge is made and its reply is lost

@pytest.mark.parametrize("mode", ["apply", "argocd"])
def test_a_reply_lost_on_the_last_attempt_is_read_back_and_the_merge_adopted(layer, monkeypatch, mode):
    """Four attempts fail before the host merges anything; the fifth merges and its reply is lost (a 502 after the merge). The
    worker's failure handling would end the request on that attempt, so only a read in the same attempt can see the merge."""
    w = layer
    if mode == "argocd":
        argocd(w)
    rid = w.create()
    real, calls = w.ctx.git.merge, []

    def merge(pr, pinned):
        calls.append(pr.number)
        if len(calls) < 5:
            raise GitUnavailable("merge: the Git host answered 502: stub")
        w.host.fail["merge"] = "after"                  # the host merges, then its reply is lost
        return real(pr, pinned)

    monkeypatch.setattr(w.ctx.git, "merge", merge)
    drive(w.ctx, limit=12)
    v = w.view(rid)
    assert calls == [1] * 5 and len(w.host.merges) == 1, "five attempts, one merge"
    assert v["status"] == ("synced" if mode == "apply" else "merged"), notes(w, rid)
    assert v["mergeSha"] and w.host.merges[0].startswith(v["mergeSha"]), "the host's merge is the one recorded"
    assert "adopted" in merge_verified(w, rid), "the merge was read back from the host"
    assert PLAN in main_files(w.bare, FOLDER) and len(w.host.prs) == 1


def test_a_reply_lost_on_the_new_pr_that_replaces_a_closed_one_ends_synced_on_that_pr(layer):
    """Reviewer 2's probe f2_closed_after_apply_reply_lost: before the fix, merge_failed on PR 3 with three PRs."""
    w = layer
    rid = to_applied(w)
    w.host.prs[1]["state"] = "closed"                   # a person closes the PR after the apply
    w.host.fail["merge"] = "after"
    drive(w.ctx)
    v = w.view(rid)
    assert v["status"] == "synced", notes(w, rid)
    assert v["pr"]["number"] == 2 and len(w.host.prs) == 2 and len(w.host.merges) == 1, "one new PR, one merge"
    assert w.host.prs[2]["merged"] and PLAN in main_files(w.bare, FOLDER)


def test_a_reply_lost_on_the_new_pr_of_a_pr_merged_into_another_base_ends_synced_on_that_pr(layer):
    """Reviewer 2's probe f2_merged_elsewhere_reply_lost: PR 1 is merged into release by a person, so main never gets it; PR 2
    opens into main and its merge reply is lost. #818 holds: the merge into release is never adopted."""
    w = layer
    rid = to_applied(w)
    release(w)
    retarget(w, 1, "release")
    hand_merge(w, rid)
    w.host.fail["merge"] = "after"
    drive(w.ctx)
    v = w.view(rid)
    assert v["status"] == "synced", notes(w, rid)
    assert v["pr"]["number"] == 2 and len(w.host.prs) == 2 and w.host.prs[2]["base"] == "main"
    # PR 2's merge is the one recorded. Its commit can equal the merge into release, byte for byte: same tree, same parents
    # (release was at main's commit), same message, and the same second (measured in CI, run 46827887053).
    assert v["mergeSha"] and w.host.prs[2]["merge_sha"].startswith(v["mergeSha"])
    assert w.ctx.git.contains(w.host.head("main"), w.host.prs[2]["merge_sha"]) and PLAN in main_files(w.bare, FOLDER)
    assert any(e == "pr_retargeted" and "release" in n for e, n in notes(w, rid))


def test_the_new_pr_survives_an_attempt_whose_merge_and_read_back_both_fail(layer):
    """The read back can fail too. The new PR's number was committed before its merge, so the retry reads PR 2 and adopts its
    merge, and no third PR opens. Before the fix the number rolled back with the attempt."""
    w = layer
    rid = to_applied(w)
    w.host.prs[1]["state"] = "closed"
    w.host.fail["merge"] = "after"
    w.host.merge_hook = lambda n: w.host.fail.update(pr_state="once")      # the next PR read, the read back, fails once
    drive(w.ctx)
    v = w.view(rid)
    assert v["status"] == "synced", notes(w, rid)
    assert v["pr"]["number"] == 2 and len(w.host.prs) == 2 and len(w.host.merges) == 1
    assert "pr_state" not in w.host.fail, "the read back did fail"


# --------------------------------------------------------------------------- #836: a person merges into main while a job runs

def _race(w, monkeypatch, at: str, merge_by_hand) -> None:
    """The next call of ctx.git.<at>, and only that one, comes after a person's merge."""
    real, fired = getattr(w.ctx.git, at), []

    def racing(*a, **k):
        if not fired:
            fired.append(merge_by_hand())
        return real(*a, **k)

    monkeypatch.setattr(w.ctx.git, at, racing)


@pytest.mark.parametrize("mode", ["apply", "argocd"])
@pytest.mark.parametrize("stage, at", [("pr_checks", "merge_check"), ("merge", "merge_check"), ("merge", "merge")])
def test_a_hand_merge_into_main_that_races_a_job_is_adopted(layer, monkeypatch, mode, stage, at):
    """Reviewer 2's probes f7_*: before the fix superseded, superseded and failed (merge_failed after an apply). The merge check
    finds main already holding the plan, and the host refuses to merge a merged PR (405)."""
    w = layer
    if mode == "argocd":
        argocd(w)
    rid = w.create()
    before = {"pr_checks": 2, "merge": 3 if mode == "argocd" else 4}[stage]
    drive(w.ctx, limit=before)
    assert w.view(rid)["status"] == ("applied" if stage == "merge" and mode == "apply" else "pr_open")
    merged = []
    _race(w, monkeypatch, at, lambda: merged.append(hand_merge(w, rid)))
    assert drive(w.ctx, limit=1) == [stage]
    v = w.view(rid)
    assert merged, "the person's merge happened during the job"
    assert v["status"] in ("merged", "synced"), notes(w, rid)
    assert v["mergeSha"] and merged[0].startswith(v["mergeSha"]), "the person's merge is the one recorded"
    assert "adopted" in merge_verified(w, rid)
    assert "superseded" not in [e for e, _ in notes(w, rid)] and len(w.host.merges) == 1 and len(w.host.prs) == 1
    assert PLAN in main_files(w.bare, FOLDER)
    if mode == "apply":                                 # argocd waits on Argo CD, which this world does not run
        drive(w.ctx)
        assert w.view(rid)["status"] == "synced", notes(w, rid)


@pytest.mark.parametrize("mode", ["apply", "argocd"])
def test_a_hand_merge_into_another_base_that_races_the_merge_is_never_adopted(layer, monkeypatch, mode):
    """#818 holds through the read back: a person moves the PR onto release and merges it there between the merge job's read
    and its merge. Before an apply the request fails with nothing in main; after one, a new PR into main carries the change."""
    w = layer
    if mode == "argocd":
        argocd(w)
    rid = w.create()
    drive(w.ctx, limit=3 if mode == "argocd" else 4)
    before = release(w)

    def elsewhere():
        retarget(w, 1, "release")
        return hand_merge(w, rid)

    _race(w, monkeypatch, "merge", elsewhere)
    assert drive(w.ctx, limit=1) == ["merge"]
    assert w.host.head("release") != before and w.host.prs[1]["base"] == "release", "the person's merge went into release"
    if mode == "argocd":
        assert w.view(rid)["status"] == "failed", notes(w, rid)
        assert main_files(w.bare, FOLDER) == {} and len(w.host.prs) == 1 and not w.kube.applied
        assert any(n == 1 and "release" in text for n, text in w.host.comments), "the reason is on the PR"
    else:
        assert w.view(rid)["status"] == "applied" and len(w.host.prs) == 2, "a new PR into main, merged by its own job"
        drive(w.ctx)
        v = w.view(rid)
        assert v["status"] == "synced" and v["pr"]["number"] == 2, notes(w, rid)
        assert PLAN in main_files(w.bare, FOLDER)
    assert any(e == "pr_retargeted" and "release" in n for e, n in notes(w, rid))


# --------------------------------------------------------------------------- the same on FakeGit, the in-memory host

def _fake_request(world) -> str:
    client, ctx, keys = world[0], world[1], world[5]
    r = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA))
    assert r.status_code in (200, 201, 202), r.text
    rid = r.json()["requestId"]
    assert drive(ctx, limit=4) == ["push_branch", "open_pr", "pr_checks", "apply"]
    return rid


def _fake_view(world, rid: str) -> dict:
    client, keys = world[0], world[5]
    return client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "ola", **OLA)).json()


def test_fakegit_a_reply_lost_on_the_last_attempt_is_read_back(world, monkeypatch):
    ctx, host = world[1], world[2]
    rid = _fake_request(world)
    assert _fake_view(world, rid)["status"] == "applied"
    real, calls = host.merge, []

    def merge(pr, pinned):
        calls.append(pr.number)
        if len(calls) < 5:
            raise GitUnavailable("fake git is down")
        real(pr, pinned)
        raise GitUnavailable("the reply was lost after the merge")

    monkeypatch.setattr(host, "merge", merge)
    drive(ctx)
    v = _fake_view(world, rid)
    assert len(calls) == 5 and v["status"] == "synced", [(e["event"], e["note"]) for e in v["events"]]
    assert host.prs[1]["state"] == "merged" and v["mergeSha"] and host.prs[1]["merge_sha"].startswith(v["mergeSha"])


def test_fakegit_a_hand_merge_between_the_merge_check_and_the_merge_is_adopted(world, monkeypatch):
    ctx, host = world[1], world[2]
    rid = _fake_request(world)
    real, people = host.merge, []

    def person_first(pr, pinned):
        if not people:
            people.append(real(pr, pinned))             # a person's merge through the host, just before cmapi's
        return real(pr, pinned)                         # FakeGit refuses a merged PR, as both hosts answer 405

    monkeypatch.setattr(host, "merge", person_first)
    assert drive(ctx, limit=1) == ["merge"]
    v = _fake_view(world, rid)
    assert people and v["status"] == "synced", [(e["event"], e["note"]) for e in v["events"]]
    assert people[0].startswith(v["mergeSha"])
    assert "adopted" in next(e["note"] for e in v["events"] if e["event"] == "merge_verified")


# --------------------------------------------------------------------------- the adapter: a merge still running is waited for

@pytest.mark.parametrize("message, transient", [("Merge already in progress", True), ("Pull Request is not mergeable", False),
                                                ("Required status check \"ci/kyverno\" is expected.", True)])
def test_a_405_for_a_merge_already_in_progress_is_transient(message, transient):
    """A retry after a lost reply can reach GitHub while the first merge still runs: 405 "Merge already in progress" (Trunk,
    "GitHub API failures"). It is waited for with the worker's backoff, never a refusal that closes the PR."""
    gh = GitHubProvider(API, REPO, TOKEN)
    refuse = httpx.MockTransport(lambda request: httpx.Response(405, json={"message": message}))
    gh._client = httpx.Client(base_url=API, transport=refuse, headers=gh._client.headers)
    with pytest.raises(NotMergeable) as refused:
        gh.merge(PrRef(number=1, url="u", branch="cmapi/CRC/r1", head_sha="a" * 40), "a" * 40)
    assert refused.value.transient is transient


# --------------------------------------------------------------------------- the review of #844 (reviewer 2)

@pytest.mark.parametrize("body", [b'{"sha":', b"{}", b'{"sha": null, "merged": true}', b"[]", b"<html>merged</html>"])
def test_a_200_without_the_merges_sha_is_a_lost_reply_not_a_crash(body):
    """200 is "if merge was successful" (REST docs, Merge a pull request). A 200 whose body does not name the merge says the
    host merged and cmapi cannot read which commit: GitUnavailable, the error the merge job reads the PR back for, never a
    JSONDecodeError or a KeyError, which no read back follows."""
    gh = GitHubProvider(API, REPO, TOKEN)
    merged = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    gh._client = httpx.Client(base_url=API, transport=merged, headers=gh._client.headers)
    with pytest.raises(GitUnavailable) as lost:
        gh.merge(PrRef(number=1, url="u", branch="cmapi/CRC/r1", head_sha="a" * 40), "a" * 40)
    assert type(lost.value) is GitUnavailable, "not a refusal: the job retries it, after the read back"


@pytest.mark.parametrize("mode", ["apply", "argocd"])
def test_a_200_that_cannot_be_read_on_the_last_attempt_is_read_back_and_the_merge_adopted(layer, monkeypatch, mode):
    """Four attempts fail before the host merges anything; the fifth merges and answers 200 with a body cut short. The worker
    would end the request on that attempt, as for a reply lost (#834), so the merge job must read the PR back for it too."""
    w = layer
    if mode == "argocd":
        argocd(w)
    rid = w.create()
    drive(w.ctx, limit=3 if mode == "argocd" else 4)
    real, puts = w.ctx.git._client.request, []

    def request(method, path, **kwargs):
        if method == "PUT" and path.endswith("/merge"):
            puts.append(path)
            if len(puts) < 5:
                return httpx.Response(502, json={"message": "stub: busy"})
            assert real(method, path, **kwargs).status_code == 200, "the host merged"
            return httpx.Response(200, content=b'{"sha":')
        return real(method, path, **kwargs)

    monkeypatch.setattr(w.ctx.git._client, "request", request)
    drive(w.ctx, limit=6)
    v = w.view(rid)
    assert len(puts) == 5 and len(w.host.merges) == 1, "five attempts, one merge"
    assert v["status"] == ("synced" if mode == "apply" else "merged"), notes(w, rid)
    assert v["mergeSha"] and w.host.merges[0].startswith(v["mergeSha"]) and "adopted" in merge_verified(w, rid)


@pytest.mark.parametrize("mode, final", [("apply", "merge_failed"), ("argocd", "failed")])
def test_a_merge_in_progress_that_never_ends_stops_after_five_attempts(layer, monkeypatch, mode, final):
    """#838's bound, through the worker: "Merge already in progress" is waited for with the worker's backoff, which gives one
    merge job five attempts and no sixth PUT. The PR read back is open each time, so nothing is adopted."""
    w = layer
    if mode == "argocd":
        argocd(w)
    rid = w.create()
    drive(w.ctx, limit=3 if mode == "argocd" else 4)
    real, puts = w.ctx.git._client.request, []

    def in_progress(method, path, **kwargs):
        if method == "PUT" and path.endswith("/merge"):
            puts.append(path)
            return httpx.Response(405, json={"message": "Merge already in progress"})
        return real(method, path, **kwargs)

    monkeypatch.setattr(w.ctx.git._client, "request", in_progress)
    assert drive(w.ctx, limit=8).count("merge") == 5
    assert len(puts) == 5 and not w.host.merges
    assert w.view(rid)["status"] == final, notes(w, rid)


def test_a_host_that_lists_the_closed_pr_as_open_does_not_queue_merge_jobs_without_end(layer, monkeypatch):
    """The new PR that replaces a closed one gets a merge job of its own, with its own five attempts (#834). If the host's
    list of open PRs still holds the PR that its own read reports closed, open_pr hands that PR back: taking it would end the
    job, queue the next, and that one would do the same, with no backoff and one pr_reopened event each time. The attempt
    fails instead, so the worker's five attempts bound it, and :retry opens the new PR once the list is right."""
    w = layer
    rid = to_applied(w)
    w.host.prs[1]["state"] = "closed"
    branch = f"cmapi/CRC/{rid}"
    real, stale = w.ctx.git.find_pr, PrRef(number=1, url="u", branch=branch, head_sha=w.host.head(branch))
    monkeypatch.setattr(w.ctx.git, "find_pr", lambda b: stale)
    assert drive(w.ctx, limit=12) == ["merge"] * 5, "one job, five attempts"
    v = w.view(rid)
    assert v["status"] == "merge_failed" and v["pr"]["number"] == 1, notes(w, rid)
    assert "pr_reopened" not in [e for e, _ in notes(w, rid)] and len(w.host.prs) == 1
    monkeypatch.setattr(w.ctx.git, "find_pr", real)
    assert w.retry(rid).status_code == 200
    drive(w.ctx)
    v = w.view(rid)
    assert v["status"] == "synced" and v["pr"]["number"] == 2 and len(w.host.merges) == 1, notes(w, rid)
