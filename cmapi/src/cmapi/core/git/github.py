"""GitHub: the Git layer for every branch, commit and read in the worker (core/git/workspace.py), and REST for the PR (#286).

The worker writes the request branch with git, pushes it with a lease, and deletes it with a lease. GitHub's REST API opens the
PR, reads its state, merges it pinned to a sha, comments and closes.

Host CI is on by default (instance.git.hostChecks, #60): the config repository's GitHub Actions run kubeconform and Kyverno, and
pr_status reads their outcome as the workflow jobs ci/kubeconform and ci/kyverno of the PR head, through the Actions API: the
runs of one workflow file (instance.git.ciWorkflow, ci.yml unless set) for the pull_request event, never a job of that name
in another workflow or in a push run. Not the commit statuses: an Actions job reports a check run, never a commit status
(measured on cmapi-cluster-configs, 2026-12-01), and a status can be posted by any token that holds Commit statuses write, the
bot's included. Not the Checks API either: a fine-grained token has no Checks permission (BUG-69, #279), while "Actions" read
covers the runs and jobs endpoints (GitHub, "Permissions required for fine-grained personal access tokens", fetched
2026-12-01). The worker posts one commit status, cmapi/check, and never a ci/* context on GitHub. With hostChecks false it
reads no CI and posts nothing unless instance.git.postStatus is on (the arbitration of #286, row 11).

The API process has no Git layer: the bot's SSH key is mounted in the worker alone (F2), so plan-time reads of a folder, the
branch head and the log go through the contents, branches and commits endpoints with the bot's token, as before #286 (the
arbitration, row 12: for PR-A).

The bot account's token: Contents read and write (git fetch and push over HTTPS, and the reads above), Pull requests read and
write, Metadata read; with host CI on (the default), Actions read and Commit statuses read and write; Commit statuses read and
write alone with postStatus. Endpoints as documented by GitHub (2026-11, 2026-12):

    GET  /repos/{o}/{r}/pulls?head=&base=&state=open POST /repos/{o}/{r}/pulls         GET /repos/{o}/{r}/pulls/{n}
    PUT  /repos/{o}/{r}/pulls/{n}/merge {sha}       PATCH /repos/{o}/{r}/pulls/{n}     POST /repos/{o}/{r}/issues/{n}/comments
    GET  /repos/{o}/{r}/actions/workflows/{file}/runs?head_sha=&event=pull_request
    GET  /repos/{o}/{r}/actions/runs/{id}/jobs?filter=latest         GET /repos/{o}/{r}/actions/runs/{id}
    POST /repos/{o}/{r}/statuses/{sha}              GET /repos/{o}/{r}/pulls?state=open (list)
    GET  /repos/{o}/{r}/pulls?state=all&sort=created&direction=desc   the day's PRs, for the next request ID (#855)
    The API process, reads only: GET /repos/{o}/{r}/branches/{b}, /contents/{path}?ref= (the folder's tree sha), /commits?sha=,
    /git/commits/{sha}, /git/trees/{sha}[?recursive=1] (the folder read_folder reads, and the one a delete lists, #616),
    /git/blobs/{sha} (a manifest)
"""
from __future__ import annotations

import base64
from datetime import datetime
from typing import Any, Iterable, Mapping
from urllib.parse import quote

from cmapi.core.git.base import (BranchRequest, CheckState, CommitRecord, GitUnavailable, HeadMoved, HostGitProvider, IncompleteList, MergeCheck,
                                 NotMergeable, PlatformRefused, PushResult, heads_created_since, manifest_text,
                                 refuse_lost_names)
from cmapi.core.ports import PrRef, PrStatus


def _worse(a: CheckState | None, b: CheckState) -> CheckState:
    """One context reported twice reads as the worse report: a pass from one source never hides the other's failure."""
    return max(a or b, b, key=("success", "pending", "failure").index)


def _job_state(job: Mapping[str, Any]) -> CheckState:
    """What one workflow job says about a required check (the rule of #87, e6300b8c, on the job that reports the check run).
    Unfinished is pending, whatever else the job carries; a null conclusion has not reported an outcome yet, even when status
    already says completed. Finished is a pass only on success. GitHub's branch protection also passes skipped and neutral, but
    here ci/* is the evidence that the validation ran and passed, and a skipped job validated nothing, so they fail."""
    conclusion = job.get("conclusion")
    if job.get("status") != "completed" or conclusion is None:
        return "pending"
    return "success" if conclusion == "success" else "failure"


class GitHubProvider(HostGitProvider):
    name = "github"
    posts_ci = False         # ci/* come from the repository's Actions or from nobody; the worker posts cmapi/check alone (#60)
    MAX_PAGES = 100      # 10,000 entries: past this a host is not answering a list, and a partial list must not read as complete
    # "This endpoint will return up to 1,000 results for each search when using the following parameters: ... head_sha" (REST
    # docs, Workflow runs, fetched 2026-12-01): that many runs on one commit may be a list GitHub cut.
    MAX_RUNS_PER_SHA = 1000
    # The file name, under .github/workflows/, of the config repository's workflow whose jobs are the CI: "You can replace
    # workflow_id with the workflow file name. For example, you could use main.yaml" (REST docs, List workflow runs for a
    # workflow, fetched 2026-12-01). The template's name (examples/cluster-configs/.github/workflows/ci.yml).
    CI_WORKFLOW = "ci.yml"

    def __init__(self, api_url: str, repository: str, token: str, *, workspace=None, host_checks: bool = True,
                 post_status: bool = False, ci_workflow: str | None = None, **kw: Any):
        super().__init__(api_url, repository, token, **kw)
        self.workspace = workspace
        self.ci_workflow = ci_workflow or self.CI_WORKFLOW
        self.external_ci = bool(host_checks)
        self.post_statuses = bool(host_checks or post_status)

    def _headers(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28"}

    def _repo(self) -> str:
        return f"/repos/{self.repository}"

    def _git(self):
        if self.workspace is None:
            raise GitUnavailable("this process has no Git layer: only the worker writes branches (core/context.py)")
        return self.workspace

    # ---- the Git side: the Git layer in the worker; REST reads in the API process
    def branch_head(self, branch: str) -> str | None:
        if self.workspace is not None:
            return self.workspace.branch_head(branch)
        # One path parameter: GitHub asks for a "/" in it as %2F, and "#", "?" and "%" are escaped as data (#638).
        r = self._call("branch_head", "GET", f"{self._repo()}/branches/{quote(branch, safe='')}", ok=(200, 404))
        return r.json()["commit"]["sha"] if r.status_code == 200 else None

    def read_folder(self, path: str, ref: str | None = None) -> tuple[dict[str, str], str]:
        """The regular .yaml files directly in path at ref, read from the folder's tree as workspace._folder reads them (#625,
        #632). Not from the Contents listing: version 2022-11-28 lists a submodule and a symlink to a file as "file", reads
        that symlink as its target's text, lists at most 1,000 entries, and gives no content for a file past 1 MB. A tree
        types each entry by its mode, and a blob read holds up to 100 MB. Contents still finds the folder in one request: its
        object form carries the folder's tree sha (REST docs, Repository contents and Git blobs, fetched 2026-11-23)."""
        if self.workspace is not None:
            return self.workspace.read_folder(path, ref)
        head = self._folder_head(ref)
        directory = path.strip("/")
        # A path is data in the URL: "#" or "?" would end it (RFC 3986, section 3.3), and "%41" would read as "A".
        r = self._call("read_folder", "GET", f"{self._repo()}/contents/{quote(directory)}", params={"ref": head},
                       headers={"Accept": "application/vnd.github.object+json"}, ok=(200, 404))
        if r.status_code == 404:
            return {}, head
        if r.status_code != 200:                 # 403 is a refusal or a rate limit (REST docs), never a missing folder
            raise GitUnavailable(f"read folder {directory} at {head[:8]}: HTTP {r.status_code}")
        found = r.json()
        if found["type"] != "dir":               # a file, symlink or submodule: git ls-tree of "<path>/" lists nothing either
            return {}, head
        prefix = f"{directory}/" if directory else ""
        manifests = {prefix + e["path"]: e["sha"] for e in self._tree(found["sha"])
                     if e["type"] == "blob" and e["mode"] in ("100644", "100755") and e["path"].endswith(".yaml")}
        refuse_lost_names(manifests)             # a byte that is not UTF-8 came as U+FFFD: no plan can name the file (#626)
        return manifest_text({p: self._blob_bytes(sha) for p, sha in manifests.items()}), head

    def _blob_bytes(self, sha: str) -> bytes:
        """GET git/blobs/{sha}: "The content in the response will always be Base64 encoded", for blobs up to 100 MB (REST docs,
        Git blobs, fetched 2026-11-23). manifest_text reads it as strict UTF-8, as the worker reads a manifest."""
        b = self._call("read_file", "GET", f"{self._repo()}/git/blobs/{sha}")
        if b.status_code != 200:
            raise GitUnavailable(f"read blob {sha[:8]}: HTTP {b.status_code}")
        return base64.b64decode(b.json()["content"])

    def _tree(self, oid: str, *, recursive: bool = False) -> list[dict[str, Any]]:
        """GET git/trees/{oid}: the entries of one tree, or of every tree under it. "If truncated is true in the response then
        the number of items in the tree array exceeded our maximum limit" (100,000 entries or 7 MB recursive; REST docs,
        2026-11): IncompleteList, never a short list read as complete."""
        r = self._call("list_folder", "GET", f"{self._repo()}/git/trees/{oid}", params={"recursive": "1"} if recursive else None)
        if r.status_code != 200:
            raise GitUnavailable(f"read tree {oid[:8]}: HTTP {r.status_code}")
        body = r.json()
        if body.get("truncated"):
            raise IncompleteList(f"the tree {oid[:8]} is truncated: past GitHub's limit for a tree")
        return body["tree"]

    def list_folder(self, path: str, ref: str | None = None) -> tuple[dict[str, str], str]:
        """The Git Trees API, not Contents: a tree gives each entry's Git type and mode, and Contents stops at 1,000 entries.
        From the commit's root tree (GET git/commits/{sha}), the walk to the folder reads one tree per part, then the folder's
        tree with recursive=1."""
        if self.workspace is not None:
            return self.workspace.list_folder(path, ref)
        head = self._folder_head(ref)
        c = self._call("list_folder", "GET", f"{self._repo()}/git/commits/{head}")
        if c.status_code != 200:
            raise GitUnavailable(f"read commit {head[:8]}: HTTP {c.status_code}")
        directory = path.strip("/")
        tree = c.json()["tree"]["sha"]
        for part in filter(None, directory.split("/")):
            entry = next((e for e in self._tree(tree) if e["path"] == part), None)
            if entry is None or entry["type"] != "tree":
                return {}, head
            tree = entry["sha"]
        prefix = f"{directory}/" if directory else ""
        listed = {prefix + e["path"]: e["type"] for e in self._tree(tree, recursive=True) if e["type"] in ("blob", "commit")}
        refuse_lost_names(listed)                # a delete removes each path, so it must name each one (#626)
        return listed, head

    def log(self, n: int = 20) -> list[str]:
        if self.workspace is not None:
            # The Git layer's token is in oplog's registry, not in this provider's forms (#424).
            from cmapi.core.git.oplog import redact as redact_registered

            return [redact_registered(line) for line in self.workspace.log(n)]
        r = self._call("log", "GET", f"{self._repo()}/commits", params={"sha": self.default_branch, "per_page": n})
        return self.commit_lines(r.json())

    def contains(self, revision: str, sha: str) -> bool:
        return self._git().contains(revision, sha)

    def changed_paths(self, head: str) -> set[str]:
        return self._git().changed_paths(head)

    def push_request_branch(self, req: BranchRequest) -> PushResult:
        return self._git().push_branch(req)

    def recreate_branch(self, req: BranchRequest, base: str, expected: str) -> str:
        return self._git().recreate(req, base, expected)

    def merge_check(self, head: str, folder: str, prev: Mapping[str, str], files: Mapping[str, str | None], *,
                    whole_folder: bool = False) -> MergeCheck:
        return self._git().merge_check(head, folder, prev, files, whole_folder=whole_folder)

    def delete_branch(self, branch: str, expected: str) -> bool:
        return self._git().delete_branch(branch, expected)

    def list_branches(self, prefix: str) -> dict[str, str]:
        """{branch: sha} under prefix. The worker asks Git (ls-remote). The API process, which has no Git layer, needs it for
        every submit (Pipeline.ids_in_git, #797), and asks REST: List matching references, "an array of references from your
        Git database that match the supplied name", where "The :ref in the URL must be formatted as heads/<branch name> for
        branches", under the Contents read permission (REST docs, Git references, and Permissions required for fine-grained
        personal access tokens, fetched 2026-12-02). The documentation names no pagination, and the Link header is followed if
        GitHub sends one."""
        if self.workspace is not None:
            return self.workspace.ls_remote(f"{prefix}*")
        refs = self._pages("branch_list", f"{self._repo()}/git/matching-refs/heads/{quote(prefix)}", None)
        heads = "refs/heads/"
        try:
            return {r["ref"][len(heads):]: r["object"]["sha"] for r in refs if r["ref"].startswith(heads + prefix)}
        except (KeyError, TypeError, AttributeError) as exc:
            # An entry that is not a reference: the list is not GitHub's, and a submit must not number from it (#797).
            raise GitUnavailable(f"branch_list: an entry of the list is not a reference ({type(exc).__name__})") from exc

    def pr_branches(self, prefix: str, since: datetime) -> set[str]:
        """List pull requests, every state ("Either open, closed, or all to filter by state"), sorted by "created", "desc" (REST
        docs, List pull requests, fetched 2026-12-02), read page by page until the first PR created before since. REST in both
        processes, as every PR call here is. head.ref still holds the branch's name after the branch is deleted, and head.repo
        is null for a fork that was deleted (measured on api.github.com, 2026-12-02: cli/cli #15206 and go-gitea/gitea #40558;
        docs/reviews/2026-12-02-issue-855/README.md)."""
        pages = self._page_batches("pr_list", f"{self._repo()}/pulls", None, state="all", sort="created", direction="desc")
        return heads_created_since((pr for page in pages for pr in page), prefix, since, "pr_list", repository=self.repository)

    def branch_time(self, sha: str) -> int:
        return self._git().commit_time(sha)

    def commit_record(self, sha: str) -> CommitRecord:
        return self._git().commit_record(sha)

    def bot_author(self) -> tuple[str, str]:
        return self._git().author

    def request_of(self, sha: str) -> str | None:
        ws = self._git()
        with ws._lock:
            ws._need(sha)
            ids = ws.trailers(sha)["Cmapi-Request-Id"]
        return ids[0] if len(ids) == 1 else None

    def attempt_of(self, sha: str) -> tuple[str, str] | None:
        ws = self._git()
        with ws._lock:
            ws._need(sha)
            trailers = ws.trailers(sha)
        ids, hashes = trailers["Cmapi-Request-Id"], trailers["Cmapi-Plan-Hash"]
        return (ids[0], hashes[0]) if len(ids) == 1 and len(hashes) == 1 else None

    def cleanup(self, cluster_id: str, request_id: str) -> None:
        if self.workspace is not None:
            self.workspace.remove(cluster_id, request_id)

    def sweep(self, open_requests: Iterable[tuple[str, str]]):
        return self.workspace.sweep(open_requests) if self.workspace is not None else None

    def dispose(self) -> None:
        if self.workspace is not None:
            self.workspace.dispose()

    # ---- the PR: REST
    def _pr_ref(self, p: Mapping[str, Any]) -> PrRef:
        return PrRef(number=p["number"], url=p["html_url"], branch=p["head"]["ref"], head_sha=p["head"]["sha"], body=p.get("body"))

    def find_pr(self, branch: str) -> PrRef | None:
        """The open PR from branch into the default branch (#812). The merge names no base (PUT .../merge takes the title, the
        message, sha and merge_method), so a PR into another base would merge there while the merge check and the sync read
        the default branch. A PR from the branch into another base is not the request's: the query asks for the default
        branch ("base: Filter pulls by base branch name", REST docs, List pull requests, fetched 2026-12-01), and each answer
        is checked again, so a host that ignores the filter still never hands one back. The head filter names an owner, not a
        repository ("user:ref-name or organization:ref-name"), and an organization can fork a repository into itself, so each
        answer must also come from this repository (_is_branch_pr)."""
        owner = self.repository.split("/")[0]
        r = self._call("pr_find", "GET", f"{self._repo()}/pulls", ok=(200,),
                       params={"state": "open", "head": f"{owner}:{branch}", "base": self.default_branch})
        if r.status_code != 200:
            text = self.host_text(r)
            raise PlatformRefused(f"find the PR of {branch}: {r.status_code} {text[:200]}", r.status_code, text)
        prs = [p for p in r.json() if self._is_branch_pr(p, branch)]
        if len(prs) > 1:
            raise PlatformRefused(f"{len(prs)} open PRs from {branch}: one is expected")
        return self._pr_ref(prs[0]) if prs else None

    def open_pr(self, branch: str, head: str, title: str, body: str) -> PrRef:
        existing = self.find_pr(branch)
        if existing is None:
            r = self._call("pr_open", "POST", f"{self._repo()}/pulls",
                           json={"head": branch, "base": self.default_branch, "title": title, "body": body}, ok=(201,))
            if r.status_code != 201:
                # "A pull request already exists": the one into the default branch is taken up. A 422 that a PR into another
                # base caused finds none here, and is the refusal below (#812).
                existing = self.find_pr(branch) if r.status_code == 422 else None
                if existing is None:
                    text = self.host_text(r)
                    raise PlatformRefused(f"open PR from {branch}: {r.status_code} {text}", r.status_code, text)
            else:
                existing = self._pr_ref(r.json())
        if existing.head_sha != head:
            raise HeadMoved(f"PR #{existing.number} is on {existing.head_sha[:8]}, not on the pushed head {head[:8]}")
        return existing

    def _pages(self, operation: str, path: str, key: str | None, **params: Any) -> list[Mapping[str, Any]]:
        """Every entry of a paginated list, or GitUnavailable: an unread page could hold the answer."""
        return [entry for batch in self._page_batches(operation, path, key, **params) for entry in batch]

    def _page_batches(self, operation: str, path: str, key: str | None, **params: Any) -> Iterable[list[Mapping[str, Any]]]:
        """The same list, one page at a time, for a caller that must know how many pages it read. The Link header says only
        whether there is a next page. Its URL is not called, because this client sends the token with every request."""
        for page in range(1, self.MAX_PAGES + 1):
            r = self._call(operation, "GET", path, params={**params, "per_page": 100, "page": page}, ok=(200,))
            if r.status_code != 200:
                raise GitUnavailable(f"{operation}: GET {path} page {page}: {r.status_code} {self.host_text(r, 200)}")
            # A 200 whose body is not the list: an object read as a list has no entries, and "no branches" is an answer a
            # submit numbers from (#797). Any other body than the list is the host's failure.
            try:
                body = r.json()
                batch = (body.get(key) or []) if key else body
            except (ValueError, AttributeError) as exc:
                raise GitUnavailable(f"{operation}: GET {path} page {page}: the body is not the list ({type(exc).__name__})") from exc
            if not isinstance(batch, list):
                raise GitUnavailable(f"{operation}: GET {path} page {page}: the body is not a list")
            yield batch
            if "next" not in r.links:
                return
        raise GitUnavailable(f"{operation}: GET {path} has more than {self.MAX_PAGES} pages")

    def list_open(self, prefix: str) -> list[PrRef]:
        return [self._pr_ref(p) for p in self._pages("pr_list", f"{self._repo()}/pulls", None, state="open")
                if p["head"]["ref"].startswith(prefix)]

    def pr_status(self, pr: PrRef) -> PrStatus:
        r = self._call("pr_state", "GET", f"{self._repo()}/pulls/{pr.number}", ok=(200,))
        if r.status_code != 200:
            text = self.host_text(r)
            raise PlatformRefused(f"PR {pr.number}: {r.status_code} {text[:200]}", r.status_code, text)
        p = r.json()
        head = (p.get("head") or {}).get("sha")
        # base.ref is a required field of a pull request (REST docs, Get a pull request, fetched 2026-12-01). It can change while
        # the PR is open ("base: The name of the branch you want your changes pulled into", Update a pull request), and it is
        # where a merge lands (#818).
        base = (p.get("base") or {}).get("ref")
        if p["state"] != "open":      # nothing reads a finished PR's checks, and a refused read must not hold back recording its end
            merged = bool(p.get("merged"))
            return PrStatus(state="merged" if merged else "closed", checks={}, merge_sha=p.get("merge_commit_sha") if merged else None,
                            head_sha=head, base=base)
        # CI counts only for the head this request approved (pr.head_sha, the head the PR was opened on). A PR the host reports
        # on another head, or on none, gives no CI: the worker fails its cmapi check on the head_sha returned here.
        checks = self._actions_checks(pr) if self.external_ci and head and head == pr.head_sha else {}
        return PrStatus(state="open", checks=checks, head_sha=head, base=base)

    def _actions_checks(self, pr: PrRef) -> dict[str, CheckState]:
        """The jobs of the CI workflow's pull_request runs on the approved head, by job name: a job named ci/kyverno is the
        check run ci/kyverno that branch protection requires (measured: the job and its check run share their name and id).
        The workflow is asked for by its file name, so a job of that name in another workflow says nothing, and by its event,
        so a push run does not either. A run is this PR's when it is on the PR's commit and branch in this repository:
        head_sha, head_branch and head_repository.full_name are required fields of a run (github/rest-api-description,
        workflow-run, fetched 2026-12-01), and a fork's PR on the same commit and branch name carries the fork as its
        head_repository. Not pull_requests: it holds only "Pull requests that are open with a head_sha or head_branch that
        matches the workflow run", "do not necessarily indicate pull requests that triggered the run" (the same schema), and
        was empty on every pull_request run of cmapi-cluster-configs measured 2026-12-01, so requiring it could leave every
        request waiting. Two jobs of one name read as the worse. filter=latest reads a re-run's newest attempt. Commit
        statuses are not read: the worker's own token can post those."""
        head = pr.head_sha
        workflow = f"{self._repo()}/actions/workflows/{quote(self.ci_workflow, safe='')}"
        runs = self._pages("ci_runs", f"{workflow}/runs", "workflow_runs", head_sha=head, event="pull_request")
        if len(runs) >= self.MAX_RUNS_PER_SHA:
            raise IncompleteList(f"{len(runs)} workflow runs on {head[:8]}: GitHub lists at most {self.MAX_RUNS_PER_SHA}")
        checks: dict[str, CheckState] = {}
        for run in runs:
            # The filters are GitHub's; a run of another commit or event says nothing about this PR.
            if run.get("head_sha") != head or run.get("event") != "pull_request":
                continue
            # A fork's PR, or another branch at the same commit, is not this PR. GitHub's names do not tell case apart.
            source = ((run.get("head_repository") or {}).get("full_name") or "").lower()
            if run.get("head_branch") != pr.branch or source != self.repository.lower():
                continue
            path = f"{self._repo()}/actions/runs/{run['id']}"
            pages = 0
            for jobs in self._page_batches("ci_jobs", f"{path}/jobs", "jobs", filter="latest"):
                pages += 1
                for job in jobs:
                    checks[job["name"]] = _worse(checks.get(job["name"]), _job_state(job))
            if pages > 1:
                # Each page asked for the latest attempt on its own, so a re-run that started between two pages mixes two
                # attempts. run_attempt is "1 for first attempt and higher if the workflow was re-run" (github/rest-api-
                # description, workflow-run, fetched 2026-12-01). One page is one answer and needs no second read.
                latest = self._call("ci_runs", "GET", path, ok=(200,))
                if latest.status_code != 200:
                    raise GitUnavailable(f"ci_runs: GET {path}: {latest.status_code} {self.host_text(latest, 200)}")
                if latest.json().get("run_attempt") != run.get("run_attempt"):
                    return {}           # nothing is known this poll: each context reads as pending, and the next poll reads again
        return checks

    def set_check(self, sha: str, context: str, state: CheckState, description: str, target_url: str | None = None) -> None:
        body: dict[str, Any] = {"context": context, "state": state, "description": description[:140]}
        if target_url:
            body["target_url"] = target_url
        r = self._call("status_write", "POST", f"{self._repo()}/statuses/{sha}", json=body, ok=(201,))
        if r.status_code != 201:
            raise GitUnavailable(f"status {context} on {sha[:8]}: {r.status_code} {self.host_text(r, 200)}")

    def merge(self, pr: PrRef, expected_head: str) -> str:
        """PUT .../merge with sha: GitHub merges only if the head is that sha. 409 is HeadMoved, 405 NotMergeable. The branch is
        not deleted here: git_cleanup deletes it with a lease. The body names no base, so the merge lands on the PR's base at that
        moment: the merge job reads the base first and checks after that the default branch holds the merge (#818). A PR merged
        already "cannot be performed" (405, REST docs) and a reply lost after the merge is GitUnavailable: neither says nothing
        merged, so the merge job reads the PR back before either counts (#834, #836)."""
        r = self._call("merge", "PUT", f"{self._repo()}/pulls/{pr.number}/merge", ok=(200,), log_fields={"pinned_sha": expected_head,
                       "pr_number": pr.number, "merge_method": "merge"},
                       json={"sha": expected_head, "merge_method": "merge", "commit_title": f"Merge {pr.branch}"})
        if r.status_code == 200:
            try:
                sha = r.json()["sha"]
            except (ValueError, KeyError, TypeError):   # not JSON, no sha, or not an object
                sha = None
            if not isinstance(sha, str) or not sha:
                # 200 is "if merge was successful" (REST docs), and this body does not name the merge: the same as a reply
                # lost after the merge, so the merge job reads the PR back for it (#834). The body is not quoted.
                raise GitUnavailable(f"merge PR {pr.number}: the host answered 200 without the merge's sha")
            return sha
        message = self.host_text(r)
        if r.status_code == 409:
            raise HeadMoved(f"merge PR {pr.number}: the head is not {expected_head[:8]}: {message}", 409, message)
        if r.status_code == 405:
            said = r.text[:300].lower()            # the decision reads the host's own words; only the message is redacted
            # "Merge already in progress": an earlier attempt's merge still running, as after a lost reply. Not in GitHub's
            # docs; reported by Trunk (docs.trunk.io, "GitHub API failures", read 2026-12-02). Waited for, not refused (#838).
            raise NotMergeable(f"merge PR {pr.number}: {message}",
                               transient=any(words in said for words in ("pending", "expected", "in progress")))
        raise PlatformRefused(f"merge PR {pr.number}: {r.status_code} {message}", r.status_code, message)

    def comment(self, pr: PrRef, text: str) -> None:
        """At most once per text: a retry after a lost answer finds the comment the host kept, and posts nothing (#451). A read
        before the write, not a host idempotency key: two writers at the same moment could still both post."""
        if any(c.get("body") == text for c in self._pages("pr_comments", f"{self._repo()}/issues/{pr.number}/comments", None)):
            return
        r = self._call("pr_comment", "POST", f"{self._repo()}/issues/{pr.number}/comments", json={"body": text}, ok=(201,))
        if r.status_code != 201:
            raise PlatformRefused(f"comment on PR {pr.number}: {r.status_code}", r.status_code, self.host_text(r))

    def close(self, pr: PrRef, comment: str) -> None:
        self.comment(pr, comment)
        r = self._call("pr_close", "PATCH", f"{self._repo()}/pulls/{pr.number}", json={"state": "closed"}, ok=(200,))
        if r.status_code != 200:
            raise PlatformRefused(f"close PR {pr.number}: {r.status_code}", r.status_code, self.host_text(r))
