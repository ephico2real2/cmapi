"""#855 (story #26, criterion 3; follows #797): after a database restore, a new request must never take the ID of a lost
request whose bot branch is already deleted. git_cleanup deletes a merged request's branch, and closes the PR and deletes the
branch of one that ended unmerged, so #797's branch list no longer holds either ID, while main's merge commit (or the closed
PR) still names it.

The submit also counts the head branch of each PR, open or closed, that the host created since the start of the day (less a
margin for the host's clock): what the merge commits on main came from, read in one host call. The decision, the options
weighed and their sources: docs/reviews/2026-12-02-issue-855/README.md.

Only a PR from a branch of the configured repository counts: a fork's PR is in the same list under any branch name its author
chose. On Gitea the branch is read from head.label, since head.ref is refs/pull/<index>/head once the branch is deleted (the
review of PR #860).

The proofs run on real Git (the Git layer over a bare repository) and GitHub's PR paths (gitserver.StubGitHub), as #797's do.
The providers' own lists are read through httpx.MockTransport.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import text

from cmapi.core.db.repo import utcnow
from cmapi.core.git import GitHubProvider
from cmapi.core.git.base import GitUnavailable
from cmapi.core.git.gitea import GiteaProvider
from gitserver import git
from test_flow import NS, OLA, auth
from test_git_layer import API, TOKEN, drive, layer  # noqa: F401  (layer is a fixture)
from test_next_id_797 import number
from test_reconcile_rebuild_762 import in_pr_open, restore_without

SINCE = datetime(2099, 12, 31, tzinfo=timezone.utc)


def stamp(when: datetime) -> str:
    """A time as GitHub writes one: ISO 8601, UTC, to the second."""
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def closed_and_deleted(w, lost: dict) -> None:
    """The lost request's PR closed and its branch deleted, as a rejection or a failure leaves them (git_cleanup)."""
    w.host.prs[lost["pr"]["number"]]["state"] = "closed"
    git("--git-dir", str(w.bare), "update-ref", "-d", f"refs/heads/{lost['pr']['branch']}", cwd=w.bare, home=w.tmp)


# --------------------------------------------------------------------------- the issue's proof


def test_a_merged_request_lost_by_the_restore_never_has_its_id_given_again(layer):  # noqa: F811
    """Reviewer 2's probe of PR #848 as a test: the request reaches synced, git_cleanup deletes its branch, the restore loses
    its row, and main's history still names its ID. The next create the same day gets a higher one."""
    w = layer
    first = w.create()
    assert "git_cleanup" in drive(w.ctx) and w.view(first)["status"] == "synced"
    assert w.ctx.git.list_branches("cmapi/") == {}, "git_cleanup deleted the merged request's branch"
    trailers = git("--git-dir", str(w.bare), "log", "main", "--format=%(trailers:key=Cmapi-Request-Id,valueonly)",
                   cwd=w.bare, home=w.tmp).split()
    assert first in trailers, "main's history names the request"
    restore_without(w, first)

    second = w.create({**NS, "namespace": "payments-b-dev"})
    assert number(second) > number(first), (first, second)


def test_a_request_whose_pr_was_closed_and_whose_branch_is_deleted_never_has_its_id_given_again(layer):  # noqa: F811
    """A closed PR that was not merged names the ID too: a second request under it would leave two PRs from one branch name,
    and the closed one would describe another change."""
    w = layer
    lost = in_pr_open(w)
    closed_and_deleted(w, lost)
    restore_without(w, lost["rid"])

    rid = w.create()
    assert number(rid) > number(lost["rid"]), (rid, lost["rid"])


def test_a_pr_that_the_hosts_clock_dates_just_before_the_day_still_counts(layer):  # noqa: F811
    """The day is cmapi's clock and created_at is the host's. A host clock behind cmapi's by less than PR_CLOCK_MARGIN dates
    today's PR yesterday; it is still read."""
    from cmapi.core.pipeline import PR_CLOCK_MARGIN

    behind = timedelta(minutes=30)              # fixed, not derived from the margin, so a margin of 0 fails here
    assert behind < PR_CLOCK_MARGIN
    w = layer
    lost = in_pr_open(w)
    day = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    w.host.prs[lost["pr"]["number"]]["created_at"] = stamp(day - behind)
    closed_and_deleted(w, lost)
    restore_without(w, lost["rid"])

    rid = w.create()
    assert number(rid) > number(lost["rid"]), (rid, lost["rid"])


@pytest.mark.parametrize("digits", ["0041", "9" * 27], ids=["a higher number", "the last number an ID holds"])
@pytest.mark.parametrize("source", ["someone/cluster-configs-test", None], ids=["a fork", "a deleted fork"])
def test_a_forks_pr_under_the_bot_prefix_names_no_id_of_this_repository(layer, source, digits):  # noqa: F811
    """Anyone who may open a PR chooses its head branch's name. A fork's PR named as a bot branch must not move the day's
    number, and one that names the last number a request ID holds (27 digits) must not stop every submit of the day."""
    w = layer
    today = utcnow().strftime("%Y%m%d")
    w.host.prs[900] = {"ref": f"cmapi/CRC/req-{today}-{digits}", "source": source, "base": "main", "state": "open",
                       "merged": False, "sha": "a" * 40, "title": "a fork's", "body": None, "created_at": stamp(utcnow())}
    r = w.client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(w.keys, "ola", **OLA))
    assert r.status_code == 202, r.text
    assert r.json()["requestId"] == f"req-{today}-0001"


def test_a_submit_is_refused_when_the_host_cannot_list_the_prs(layer):  # noqa: F811
    """Fail closed, as #797 does for the branch list: an ID given without the list could be a merged lost request's."""
    w = layer
    w.host.fail["pr_list"] = "always"
    r = w.client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(w.keys, "ola", **OLA))
    assert r.status_code == 502 and r.json()["code"] == "git-unavailable", r.text
    with w.ctx.db.session() as s:
        assert s.execute(text("select count(*) from change_requests")).scalar() == 0


# --------------------------------------------------------------------------- GitHub's list: List pull requests


class Pulls:
    """GET /repos/o/r/pulls as GitHub serves it: every PR (state=all), newest first by created_at, `per_page` to a page and a
    Link header while a page follows. Records the query of each request."""

    def __init__(self, prs: list[dict], *, prefix: str = "/repos/o/r", size: str = "per_page"):
        self.prs, self.prefix, self.size = prs, prefix, size
        self.queries: list[dict[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.path == f"{self.prefix}/pulls", request.url
        query = dict(request.url.params)
        self.queries.append(query)
        page, size = int(query["page"]), int(query[self.size])
        headers = {"Link": f'<{request.url.copy_set_param("page", str(page + 1))}>; rel="next"'} if page * size < len(self.prs) else {}
        return httpx.Response(200, json=self.prs[(page - 1) * size:page * size], headers=headers)


def pr(ref: str, created: datetime, state: str = "closed", source: str | None = "o/r") -> dict:
    """A PR as GitHub lists it: head.ref is the branch's name, deleted or not, head.label is "<owner>:<branch>", and head.repo
    is the repository the branch is in, null once a fork is deleted."""
    return {"number": 1, "state": state, "created_at": stamp(created),
            "head": {"ref": ref, "label": f"o:{ref}", "sha": "a" * 40, "repo": None if source is None else {"full_name": source}}}


def gitea_pr(branch: str, created: datetime, *, index: int = 1, deleted: bool = True, source: str | None = "o/r") -> dict:
    """A PR as Gitea 1.25 lists it (services/convert/pull.go, ToAPIPullRequests): head.label is the branch's name, and head.ref
    is the branch's name only while the branch is there, refs/pull/<index>/head after."""
    return {"number": index, "state": "closed" if deleted else "open", "created_at": stamp(created),
            "head": {"label": branch, "ref": f"refs/pull/{index}/head" if deleted else branch, "sha": "a" * 40,
                     "repo_id": -1 if source is None else 7, "repo": None if source is None else {"full_name": source}}}


def github(transport) -> GitHubProvider:
    gh = GitHubProvider(API, "o/r", TOKEN)
    gh._client.close()
    gh._client = httpx.Client(base_url=API, transport=httpx.MockTransport(transport), headers=gh._client.headers)
    assert gh.workspace is None, "as the API process: no Git layer"
    return gh


def window(new: int, old: int) -> list[dict]:
    """`new` PRs of the window, newest first, then `old` from before it."""
    return ([pr(f"cmapi/CRC/req-20991231-{n:04d}", SINCE + timedelta(minutes=new - n), state=("open", "closed")[n % 2])
             for n in range(new)] + [pr(f"cmapi/CRC/req-20991230-{n:04d}", SINCE - timedelta(minutes=1 + n)) for n in range(old)])


def test_github_lists_the_head_branch_of_each_pr_of_the_window_and_stops_at_the_first_older_one():
    """Open, closed and merged alike (state=all); another prefix is not cmapi's. The pages after the first older PR are never
    asked for: 120 PRs of the window and 130 older ones cost two pages of 100, not three."""
    prs = window(120, 130)
    prs.insert(5, pr("feature/someone", SINCE + timedelta(seconds=30)))      # same order: between the window's PRs
    prs.sort(key=lambda p: p["created_at"], reverse=True)
    host = Pulls(prs)
    found = github(host).pr_branches("cmapi/", SINCE)
    assert found == {f"cmapi/CRC/req-20991231-{n:04d}" for n in range(120)}
    assert [q["page"] for q in host.queries] == ["1", "2"]
    assert all(q["state"] == "all" and q["sort"] == "created" and q["direction"] == "desc" and q["per_page"] == "100"
               for q in host.queries), host.queries


def test_a_pr_created_exactly_at_since_is_read():
    host = Pulls([pr("cmapi/CRC/req-20991231-0001", SINCE), pr("cmapi/CRC/req-20991230-0009", SINCE - timedelta(seconds=1))])
    assert github(host).pr_branches("cmapi/", SINCE) == {"cmapi/CRC/req-20991231-0001"}


def test_a_list_that_is_not_newest_first_is_git_unavailable():
    """The read stops at the first PR older than since, so it is sound only on a list sorted newest first. A host that ignores
    the sort is refused, never read as a short list."""
    prs = [pr("cmapi/CRC/req-20991231-0001", SINCE + timedelta(minutes=1)), pr("cmapi/CRC/req-20991231-0002", SINCE + timedelta(minutes=2))]
    with pytest.raises(GitUnavailable, match="not newest first"):
        github(Pulls(prs)).pr_branches("cmapi/", SINCE)


@pytest.mark.parametrize("body", [b"{}", b"not json", b"[{}]", b'[{"created_at": "2099-12-31T00:00:00Z"}]',
                                  b'[{"created_at": "yesterday", "head": {"ref": "cmapi/CRC/req-20991231-0001"}}]',
                                  b'[{"created_at": "2099-12-31T00:00:00Z", "head": {"ref": 7, "repo": null}}]', b'["cmapi/CRC/req-1"]',
                                  # the head's repository: no such field, not an object, an object with no name, a name that is not text
                                  b'[{"created_at": "2099-12-31T00:00:00Z", "head": {"ref": "cmapi/CRC/req-20991231-0001"}}]',
                                  b'[{"created_at": "2099-12-31T00:00:00Z", "head": {"ref": "cmapi/CRC/req-20991231-0001", "repo": "o/r"}}]',
                                  b'[{"created_at": "2099-12-31T00:00:00Z", "head": {"ref": "cmapi/CRC/req-20991231-0001", "repo": {}}}]',
                                  b'[{"created_at": "2099-12-31T00:00:00Z", "head": {"ref": "cmapi/CRC/req-20991231-0001", "repo": {"full_name": 7}}}]'])
def test_a_200_that_is_not_the_list_of_prs_is_git_unavailable_never_an_empty_list(body):
    """#797's rule for the branch list: a submit numbers from what this returns, so anything but GitHub's list is the host's
    failure."""
    with pytest.raises(GitUnavailable):
        github(lambda request: httpx.Response(200, content=body)).pr_branches("cmapi/", SINCE)


def test_a_host_error_on_the_pr_list_is_git_unavailable():
    with pytest.raises(GitUnavailable):
        github(lambda request: httpx.Response(502, json={"message": "down"})).pr_branches("cmapi/", SINCE)


# --------------------------------------------------------------------------- the Gitea stand-in


def gitea(transport) -> GiteaProvider:
    g = GiteaProvider("https://g.test/api/v1", "o/r", "test-token-0123456789")
    g._client.close()
    g._client = httpx.Client(base_url="https://g.test/api/v1", transport=httpx.MockTransport(transport))
    return g


def test_gitea_lists_the_head_branch_of_each_pr_of_the_window_newest_first_by_its_default_sort():
    """Gitea 1.25 offers no "newest" value for sort; with none given, its query orders by created_unix, newest first
    (models/issues/issue_search.go, applySorts, the default case). So the stand-in sends state=all and no sort. Every second
    PR has ended and its branch is deleted, as git_cleanup leaves a request that merged or ended unmerged."""
    prs = ([gitea_pr(f"cmapi/CRC/req-20991231-{n:04d}", SINCE + timedelta(minutes=60 - n), index=n + 1, deleted=bool(n % 2))
            for n in range(60)]
           + [gitea_pr(f"cmapi/CRC/req-20991230-{n:04d}", SINCE - timedelta(minutes=1 + n), index=n + 61) for n in range(60)])
    host = Pulls(prs, prefix="/api/v1/repos/o/r", size="limit")
    found = gitea(host).pr_branches("cmapi/", SINCE)
    assert found == {f"cmapi/CRC/req-20991231-{n:04d}" for n in range(60)}
    assert [q["page"] for q in host.queries] == ["1", "2", "1"]
    assert all(q["state"] == "all" and "sort" not in q for q in host.queries), host.queries
    with pytest.raises(GitUnavailable):
        gitea(lambda request: httpx.Response(200, json={"message": "not a list"})).pr_branches("cmapi/", SINCE)


def test_gitea_names_a_pr_by_its_branch_after_the_branch_is_deleted():
    """The case #855 is about, on Gitea: the request ended and git_cleanup deleted its branch, so the list's head.ref is
    refs/pull/<index>/head and only head.label still holds the branch's name. An AGit PR has no branch: its label is empty."""
    ended = gitea_pr("cmapi/CRC/req-20991231-0002", SINCE + timedelta(minutes=2), index=2)
    assert ended["head"]["ref"] == "refs/pull/2/head"
    agit = gitea_pr("", SINCE + timedelta(minutes=1), index=3)
    host = Pulls([ended, agit], prefix="/api/v1/repos/o/r", size="limit")
    assert gitea(host).pr_branches("cmapi/", SINCE) == {"cmapi/CRC/req-20991231-0002"}


@pytest.mark.parametrize("provider, entry", [(github, pr), (gitea, gitea_pr)], ids=["github", "gitea"])
def test_a_pr_from_another_repository_names_no_id(provider, entry):
    """The list of a repository holds its forks' PRs too. Only a branch of this repository is a bot branch: its name is compared
    without case, as the hosts compare owner and repository names (#812), and a deleted fork's head.repo is null."""
    ours = entry("cmapi/CRC/req-20991231-0001", SINCE + timedelta(minutes=3), source="O/R")
    forks = entry("cmapi/CRC/req-20991231-0002", SINCE + timedelta(minutes=2), source="someone/r")
    deleted_forks = entry("cmapi/CRC/req-20991231-0003", SINCE + timedelta(minutes=1), source=None)
    for number, pull in enumerate([ours, forks, deleted_forks], 1):
        pull["number"] = number
    adapter = provider(lambda request: httpx.Response(200, json=[ours, forks, deleted_forks]))
    assert adapter.pr_branches("cmapi/", SINCE) == {"cmapi/CRC/req-20991231-0001"}


@pytest.mark.parametrize("entry", [{}, None, {"name": "cmapi/test", "commit": {}},
                                   {"name": "unrelated", "commit": None}, {"name": "cmapi/test", "commit": {"id": None}}])
def test_gitea_rejects_a_malformed_branch_entry(entry):
    adapter = gitea(lambda request: httpx.Response(200, json=[entry]))
    with pytest.raises(GitUnavailable):
        adapter.list_branches("cmapi/")


def test_gitea_lists_and_finds_an_open_pr_whose_head_branch_was_deleted():
    branch = "cmapi/CRC/req-1"
    entry = dict(gitea_pr(branch, SINCE), state="open", base={"ref": "main"})
    adapter = gitea(lambda request: httpx.Response(200, json=[entry]))
    [listed] = adapter.list_open("cmapi/")
    assert listed.branch == branch
    assert adapter.find_pr(branch) == listed


def test_gitea_counts_the_pr_that_moves_across_a_page_boundary():
    prs = [gitea_pr(f"cmapi/{n}", SINCE, index=n) for n in range(1, 115)]
    host = Pulls(prs, prefix="/api/v1/repos/o/r", size="limit")

    def delete_between_pages(request):
        if len(host.queries) == 1:
            assert request.url.params["page"] == "2"
            assert prs.pop(49)["number"] == 50
        return host(request)

    found = gitea(delete_between_pages).pr_branches("cmapi/", SINCE)
    assert found == {f"cmapi/{n}" for n in range(1, 115)}


def test_a_submit_reports_502_for_a_gitea_branch_without_a_commit(world, monkeypatch):
    client, ctx, git, kube, validator, keys = world
    adapter = gitea(lambda request: httpx.Response(200, json=[{"name": "cmapi/CRC/req-1"}]))
    monkeypatch.setattr(git, "list_branches", adapter.list_branches)
    response = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA))
    assert response.status_code == 502 and response.json()["code"] == "git-unavailable"


def test_gitea_refuses_request_numbering_if_the_second_scan_also_shifts():
    prs = [gitea_pr(f"cmapi/{n}", SINCE, index=n) for n in range(1, 105)]
    host = Pulls(prs, prefix="/api/v1/repos/o/r", size="limit")

    def moving_list(request):
        if request.url.params["page"] == "2":
            del prs[49]
        return host(request)

    with pytest.raises(GitUnavailable, match="changed repeatedly"):
        gitea(moving_list).pr_branches("cmapi/", SINCE)
