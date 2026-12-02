"""#812: open_pr takes up an open PR from the request's branch only when its base is the configured default branch.

cmapi's merge check and its sync read the default branch (merge_check, _merged, watch_sync), and the merge endpoint names no
base: PUT .../merge takes commit_title, commit_message, sha and merge_method (REST docs, Merge a pull request, fetched
2026-12-01). So the base of the PR that open_pr returns is where the change lands. An open PR from cmapi/<cluster>/<rid> into
another base, opened by a person, is never adopted: open_pr opens the request's own PR into the default branch, or, if the host
refuses that, raises. The decision and its sources: docs/reviews/2026-12-01-issue-812/README.md."""
from __future__ import annotations

import httpx
import pytest

from cmapi.core.git.base import PlatformRefused
from cmapi.core.git.gitea import GiteaProvider
from cmapi.core.git.github import GitHubProvider
from gitserver import StubGitHub, bare_repo, git, person_commit

API = "https://github.test"
BRANCH = "cmapi/CRC/req-20261201-0001"
TOKEN = "github_pat_TestOnly812NeverReal"


@pytest.fixture
def github(tmp_path):
    """The adapter on StubGitHub, with the request branch one commit ahead of main, as push_branch leaves it."""
    bare = bare_repo(tmp_path)
    host = StubGitHub(bare, "o/r")
    gh = GitHubProvider(API, "o/r", TOKEN)
    gh._client = httpx.Client(base_url=API, transport=httpx.MockTransport(host), headers=gh._client.headers)
    person_commit(bare, {"README.md": "the plan\n"}, "the plan", tmp_path)
    head = git("--git-dir", str(bare), "rev-parse", "main", cwd=bare, home=tmp_path)
    git("--git-dir", str(bare), "update-ref", f"refs/heads/{BRANCH}", head, cwd=bare, home=tmp_path)
    git("--git-dir", str(bare), "update-ref", "refs/heads/main", f"{head}~1", cwd=bare, home=tmp_path)
    git("--git-dir", str(bare), "update-ref", "refs/heads/release", f"{head}~1", cwd=bare, home=tmp_path)
    return gh, host, head


def test_an_open_pr_into_another_base_is_never_adopted_a_new_one_opens_into_main(github):
    gh, host, head = github
    theirs = host.seed_pr(BRANCH, "release")
    assert gh.find_pr(BRANCH) is None, "the request's PR is the one into the default branch"
    pr = gh.open_pr(BRANCH, head, "t", "b")
    assert pr.number != theirs, f"open_pr adopted #{theirs}, a PR into release"
    assert host.opened == 1 and host.prs[pr.number]["base"] == "main"
    assert host.prs[theirs]["state"] == "open" and host.prs[theirs]["base"] == "release", "the person's PR is left as it was"
    assert gh.open_pr(BRANCH, head, "t", "b") == pr and host.opened == 1, "open twice returns the same PR into main"
    assert gh.find_pr(BRANCH) == pr


def test_a_host_that_refuses_a_second_pr_for_the_branch_gets_a_refusal_never_the_other_base(github):
    gh, host, head = github
    host.one_pr_per_head = True
    theirs = host.seed_pr(BRANCH, "release")
    with pytest.raises(PlatformRefused) as refused:
        gh.open_pr(BRANCH, head, "t", "b")
    assert refused.value.status == 422 and host.opened == 0
    assert host.prs[theirs]["state"] == "open"


def test_one_pr_into_main_and_one_into_another_base_finds_the_one_into_main(github):
    gh, host, head = github
    ours = gh.open_pr(BRANCH, head, "t", "b")
    host.seed_pr(BRANCH, "release")
    assert gh.find_pr(BRANCH) == ours, "the PR into another base is not a second PR of the request"
    assert gh.open_pr(BRANCH, head, "t", "b") == ours and host.opened == 1


def test_github_asks_the_host_for_the_default_branch_as_base(github):
    gh, host, _ = github
    seen: list[httpx.Request] = []
    gh._client = httpx.Client(base_url=API, transport=httpx.MockTransport(lambda r: seen.append(r) or host(r)),
                              headers=gh._client.headers)
    gh.default_branch = "release"
    assert gh.find_pr(BRANCH) is None
    assert seen[0].url.params.get("base") == "release" and seen[0].url.params.get("head") == f"o:{BRANCH}"


# --------------------------------------------------------------------------- Gitea: the same rule, read from each PR's base

SHA = "c" * 40


def _gitea_pr(n: int, ref: str, base: str) -> dict:
    return {"number": n, "html_url": f"https://gitea.test/o/r/pulls/{n}", "head": {"ref": ref, "sha": SHA}, "base": {"ref": base}}


def _gitea(pages: list[list[dict]], opened: list[dict]) -> GiteaProvider:
    """GiteaProvider over a stub: GET pulls answers `pages` with a Link to the next page, POST pulls records its body in opened."""
    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/repos/o/r/pulls":
            body = __import__("json").loads(request.content)
            opened.append(body)
            return httpx.Response(201, json=_gitea_pr(100 + len(opened), body["head"], body["base"]))
        if request.method == "GET" and request.url.path == "/api/v1/repos/o/r/pulls":
            assert request.url.params.get("state") == "open"
            page = int(request.url.params.get("page", "1"))
            headers = {"Link": f'<{request.url.copy_set_param("page", str(page + 1))}>; rel="next"'} if page < len(pages) else {}
            return httpx.Response(200, json=pages[page - 1], headers=headers)
        raise AssertionError(f"unexpected {request.method} {request.url}")

    gitea = GiteaProvider("https://gitea.test/api/v1", "o/r", TOKEN)
    gitea._client = httpx.Client(base_url="https://gitea.test/api/v1", transport=httpx.MockTransport(handle),
                                 headers=gitea._client.headers)
    return gitea


def test_gitea_never_adopts_a_pr_into_another_base():
    opened: list[dict] = []
    gitea = _gitea([[_gitea_pr(7, BRANCH, "release")]], opened)
    assert gitea.find_pr(BRANCH) is None
    pr = gitea.open_pr(BRANCH, SHA, "t", "b")
    assert pr.number != 7 and opened == [{"head": BRANCH, "base": "main", "title": "t", "body": "b"}]


def test_gitea_finds_the_pr_into_main_on_a_later_page():
    others = [_gitea_pr(n, f"cmapi/CRC/req-20261130-{n:04d}", "main") for n in range(1, 51)]
    opened: list[dict] = []
    gitea = _gitea([others, [_gitea_pr(60, BRANCH, "release"), _gitea_pr(61, BRANCH, "main")]], opened)
    assert gitea.find_pr(BRANCH).number == 61
    assert gitea.open_pr(BRANCH, SHA, "t", "b").number == 61 and opened == []
