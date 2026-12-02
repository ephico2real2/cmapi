"""What the platform adapters share (#286): one httpx client, one structured event per host call, and the error contract.

The platform layer is thin: open a PR from the request branch, read its state, merge it pinned to a sha, comment, close. A
provider with a Git layer (GitHub) writes branches and reads trees through it; one without (the Gitea stand-in) through REST.

A Git host failure is GitUnavailable; the worker turns it into a retry with backoff. HeadMoved and NotMergeable say why a
merge did not happen; PlatformRefused is a refusal that a retry cannot fix. Each call logs its op, outcome, HTTP status and,
on a refusal, the host's message (core/git/oplog.py), and counts in cmapi_git_platform_requests_total{platform,op,code}.

The host's message is text the host chose: a host or a proxy in front of it may echo the request, the Authorization header
included. So every text taken from an answer passes through host_text, which removes each form of the bot's credential and
only then cuts (docs/02 "Client rules", #424); every error, request event, log line and API answer built from it is clean.
"""
from __future__ import annotations

import base64
import ssl
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Iterable, Literal, Mapping

import httpx

from cmapi.core.clients.redact import order_forms, redact, redact_cut, sent_forms
from cmapi.core.ports import PrRef, PrStatus

CheckState = Literal["pending", "success", "failure"]


class GitUnavailable(RuntimeError):
    pass


class IncompleteList(GitUnavailable):
    """The host gave a list that it can have cut, so nothing may read it as complete. A caller that does not handle it
    treats the host as unavailable, which is the safe reading."""


class PlatformRefused(GitUnavailable):
    """401, 403, 404, 422 and the like: the host said no, and saying it again will not change that."""

    def __init__(self, message: str, status: int | None = None, host_message: str = ""):
        super().__init__(message)
        self.status, self.host_message = status, host_message


class HeadMoved(PlatformRefused):
    """The PR's head is not the pinned sha: nothing was merged."""


class NotMergeable(GitUnavailable):
    """The host will not merge now. transient: it is still computing, or a required check is pending."""

    def __init__(self, message: str, transient: bool = False):
        super().__init__(message)
        self.transient = transient


# U+FFFD, what a REST host answers for a byte that is not UTF-8 in a name: measured on api.github.com (git/trees and Contents,
# 2026-11-24), and what Gitea's JSON encoder writes (json-iterator, writeStringSlowPathWithHTMLEscaped). It cannot be told from
# a name that holds U+FFFD itself, so no provider carries either (#626).
REPLACEMENT = "\ufffd"


class NotUtf8(Exception):
    """Paths under a folder whose name, or a manifest whose text (part), is not UTF-8, so cmapi cannot carry them (#626).

    Git keeps a name as bytes, and a plan, the API's JSON and the database hold text. Each path is as shown() shows it. Not
    GitUnavailable: Git answered, and a retry reads the same folder."""

    def __init__(self, paths: Iterable[str], part: Literal["name", "text"]):
        self.paths, self.part = sorted(paths), part
        # U+FFFD is valid UTF-8: a REST host's stand-in for a lost byte, or typed on purpose. Either way no plan can carry it.
        self.rule = "is not UTF-8 or holds U+FFFD" if any(REPLACEMENT in p for p in self.paths) else "is not UTF-8"
        super().__init__(f"the {part} of {', '.join(self.paths[:3])}{' and more' if len(self.paths) > 3 else ''} {self.rule}")


def shown(raw: bytes) -> str:
    """A path of NotUtf8, to show: each backslash doubled, as Git's own quoting always escapes one (core.quotePath), and each
    byte that is not UTF-8 as \\xNN (codecs, 'backslashreplace'). So each shown path stands for one name only (#626)."""
    return raw.replace(b"\\", b"\\\\").decode(errors="backslashreplace")


def git_name(raw: bytes) -> tuple[str, bool]:
    """A name as `git ls-tree -z` gives it ("the filename is output verbatim", git-ls-tree(1)), as text, and whether cmapi can
    carry it: valid UTF-8 with no U+FFFD. A name it cannot carry comes back as shown() shows it."""
    try:
        name = raw.decode()
    except UnicodeDecodeError:
        return shown(raw), False
    return (name, True) if REPLACEMENT not in name else (shown(raw), False)


def refuse_lost_names(paths: Iterable[str]) -> None:
    """NotUtf8 for each name a REST host gave with U+FFFD: the byte it stands for is lost, so no plan can name the path."""
    lost = [shown(p.encode()) for p in paths if REPLACEMENT in p]
    if lost:
        raise NotUtf8(lost, "name")


def manifest_text(texts: Mapping[str, bytes]) -> dict[str, str]:
    """Each manifest's bytes as text, strict UTF-8 as YAML is read here; NotUtf8 names every one that is not."""
    files, bad = {}, []
    for path, data in texts.items():
        try:
            files[path] = data.decode()
        except UnicodeDecodeError:
            bad.append(shown(path.encode()))
    if bad:
        raise NotUtf8(bad, "text")
    return files


def as_plan(read: Callable[[], bool]) -> bool:
    """A folder read compared with the plan's, by read. A folder that holds a name or text that is not UTF-8 is never the
    plan's, since the plan refuses one (#626), so the comparison is False rather than an error."""
    try:
        return read()
    except NotUtf8:
        return False


@dataclass(frozen=True)
class BranchRequest:
    """What a provider needs to write a request's branch."""
    cluster_id: str
    request_id: str
    folder: str
    plan_hash: str
    message: str
    files: Mapping[str, str | None]              # the plan's files: text, or None for a path the plan removes
    prev: Mapping[str, str]                      # the folder before the plan (plan.prev)
    approved_at: datetime                        # both commit dates: the reproducible commit


@dataclass(frozen=True)
class CommitRecord:
    """A commit as its own bytes describe it (#762). Every field is what the client that made it wrote: Git does not
    authenticate a name ("This name has no effect on authentication", git-commit(1)). The reconcile operation reads it to tell
    the bot's commit from anyone else's; it proves the shape of the commit, never who pushed it."""
    sha: str
    parents: tuple[str, ...]
    author: tuple[str, str]                      # (name, email)
    committer: tuple[str, str]
    author_time: int                             # seconds since the epoch
    committer_time: int
    subject: str
    trailers: Mapping[str, tuple[str, ...]]      # each trailer key of the message's trailer block, with its values in order
    changed: Mapping[str, str]                   # path: git diff-tree's status letter (A, M, D, T) against the one parent


@dataclass(frozen=True)
class PushResult:
    head: str
    base: str
    result: Literal["created", "adopted", "replaced"]


@dataclass(frozen=True)
class MergeCheck:
    """git merge-tree --write-tree <main> <head>, and the folder's two comparisons (Fable 2.3)."""
    main_sha: str
    head_sha: str
    conflicts: tuple[str, ...] = ()
    base_matches: bool = True                    # the folder on main is the plan's prev
    result_matches: bool = True                  # the folder in the merged tree is the plan's files
    tree: str | None = None

    @property
    def ok(self) -> bool:
        return not self.conflicts and self.base_matches and self.result_matches

    def reason(self, branch: str = "main") -> str:
        if self.conflicts:
            return f"conflicts with {branch} at {self.main_sha[:8]} in {', '.join(self.conflicts)}"
        if not self.base_matches:
            return f"the folder on {branch} at {self.main_sha[:8]} is no longer the plan's base"
        if not self.result_matches:
            return f"the merge of {self.head_sha[:8]} into {branch} at {self.main_sha[:8]} would not leave the folder as planned"
        return "clean"


def is_commit_id(ref: str, lengths: tuple[int, ...] = (40,)) -> bool:
    """Whether an explicit ref has the spelling of a full lowercase object ID of one of these lengths (SHA-1 has 40)."""
    return len(ref) in lengths and all(c in "0123456789abcdef" for c in ref)


def heads_created_since(prs: Iterable[Any], prefix: str, since: datetime, operation: str, *, repository: str,
                        branch_field: str = "ref") -> set[str]:
    """The head branch under prefix of each PR from a branch of `repository` in a host's list, newest first by created_at, down
    to the first PR created before since: the iteration stops there, so a lazy list asks for no page past it (#855). The stop is
    sound only on a list that is newest first, so a PR newer than the one before it is GitUnavailable, as is an entry that is
    not a PR with a head branch, a head repository (or null) and a time: a submit numbers past what this returns, and a short
    list read as complete could give a lost request's ID again.

    `branch_field` is the field of a PR's head that keeps the branch's name once the branch is deleted, which is when this list
    is the ID's only record: "ref" on GitHub, "label" on Gitea (GiteaProvider.pr_branches).

    A fork's PR is in the base repository's list under the branch name its author chose, so it names no ID of this repository
    and is not counted: anyone who may open a PR could otherwise move the day's number, or name one past the 27 digits a
    request ID holds and stop every submit of the day (RequestRepo.next_id). head.repo is the fork, and null once the fork is
    deleted; names are compared without case, as _is_branch_pr compares them (#812)."""
    heads: set[str] = set()
    previous: datetime | None = None
    for entry in prs:
        try:
            created = datetime.fromisoformat(entry["created_at"])
            head = entry["head"]
            branch, source = head[branch_field], head["repo"]
            origin = None if source is None else source["full_name"]
        except (KeyError, TypeError, ValueError) as exc:
            raise GitUnavailable(f"{operation}: an entry of the list is not a PR ({type(exc).__name__})") from None
        if not isinstance(branch, str) or created.tzinfo is None or not (origin is None or isinstance(origin, str)):
            raise GitUnavailable(f"{operation}: an entry of the list is not a PR (a head branch, its repository and a time with its zone)")
        if previous is not None and created > previous:
            raise GitUnavailable(f"{operation}: the list is not newest first ({created.isoformat()} after {previous.isoformat()})")
        if created < since:
            break
        previous = created
        if origin is not None and origin.lower() == repository.lower() and branch.startswith(prefix):
            heads.add(branch)
    return heads


def credential_values(token: str | None, basic_auth: tuple[str, str] | None) -> tuple[str, ...]:
    """Each value of the bot's credential that a host could echo: the token, and with Basic auth the password and the header's
    value as httpx sends it, base64 of user:password in UTF-8 (RFC 7617)."""
    values = [token or ""]
    if basic_auth:
        user, password = basic_auth
        values += [password, base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")]
    return tuple(v for v in values if v)


class HostGitProvider:
    """The contract. Subclasses fill in the host's endpoints."""

    name = "host"
    BOT_NAME = "cmapi-git-bot"
    BOT_EMAIL = "cmapi-git-bot@noreply.invalid"
    # Whether the host's own CI reports ci/kubeconform and ci/kyverno (GitHub: the config repository's Actions jobs, #60). The
    # worker then waits for them there and never posts them. The Gitea stand-in has no runner, so it keeps False.
    external_ci = False
    # Whether the worker posts its checks as commit statuses. The Gitea stand-in protects main with all three
    # (tools/git_bootstrap.py); GitHub posts cmapi/check alone, with host CI or git.postStatus on (the arbitration of #286, row 11).
    post_statuses = True
    # Whether the worker may post ci/kubeconform and ci/kyverno from its own validators when the host runs no CI. Only on the
    # Gitea stand-in, whose protection can name a context but not who sets it. On GitHub never: a ci/* the bot's token posted is
    # the worker vouching for itself (#60).
    posts_ci = True

    def __init__(self, api_url: str, repository: str, token: str, *, default_branch: str = "main",
                 verify: ssl.SSLContext | str | bool = True, web_url: str | None = None, timeout: float = 20.0,
                 basic_auth: tuple[str, str] | None = None):
        self.api_url, self.repository, self.default_branch = api_url.rstrip("/"), repository, default_branch
        self.web_url = (web_url or self.api_url).rstrip("/")
        self._client = httpx.Client(base_url=self.api_url, verify=verify, timeout=timeout,
                                    headers=self._headers(token) if token else {"Accept": "application/json"},
                                    auth=basic_auth)
        from cmapi.core.git.oplog import register_secret

        credentials = credential_values(token, basic_auth)
        for value in credentials:
            register_secret(value)
        self._forms = order_forms({form for value in credentials for form in sent_forms(value)})

    def _headers(self, token: str) -> dict[str, str]:
        return {"Authorization": f"token {token}", "Accept": "application/json"}

    def redact(self, text: str) -> str:
        """`text` without the bot's credential in any form (core/clients/redact.py): the whole text, before any cut."""
        return redact(text, self._forms)

    def host_text(self, r: httpx.Response, limit: int = 300) -> str:
        """The host's answer as error text: redacted, then cut to `limit` characters (#424)."""
        return redact_cut(r.text, self._forms, limit)

    def commit_lines(self, commits: Iterable[Mapping[str, Any]]) -> list[str]:
        """`<short sha> <subject>` of each commit of the host's list. The subject is text the host returns, and GET
        /api/v1/admin/git-log serves it to every reports:read caller, so it is redacted; the sha is left as it is (#424)."""
        return [f"{c['sha'][:8]} {self.redact(c['commit']['message'].splitlines()[0])}" for c in commits]

    def _call(self, operation: str, method: str, path: str, *, ok: tuple[int, ...] = (200, 201, 204),
              log_fields: Mapping[str, Any] | None = None, **kw: Any) -> httpx.Response:
        from cmapi.core.git.oplog import Op
        from cmapi.core.observability import PLATFORM_REQUESTS

        with Op(operation, method=method, path=path, platform=self.name, **(log_fields or {})) as op:
            try:
                r = self._client.request(method, path, **kw)
            except httpx.HTTPError as exc:
                PLATFORM_REQUESTS.labels(self.name, operation, "error").inc()
                op.outcome = "retry"
                # An HTTP library's error can show the header it refused ("illegal header value b'...'"). Not chained: the
                # worker logs traceback.format_exc(), which prints the cause's own, unredacted text (#444).
                raise GitUnavailable(self.redact(f"{operation}: {type(exc).__name__}: {exc}")) from None
            PLATFORM_REQUESTS.labels(self.name, operation, f"{r.status_code // 100}xx").inc()
            op.set(http_status=r.status_code, host_request_id=r.headers.get("x-github-request-id") or r.headers.get("x-request-id"))
            if r.status_code >= 500 or r.status_code == 429:
                op.set(message=self.host_text(r))
                op.outcome = "retry"
                raise GitUnavailable(f"{operation}: the Git host answered {r.status_code}: {self.host_text(r, 200)}")
            if r.status_code not in ok:
                op.outcome = "refused"
                op.set(message=self.host_text(r))
            return r

    # ---- the Git side: a Git layer, or the host's REST API
    # How long a full object ID is on this host: 40 hex characters (SHA-1). A host with SHA-256 repositories adds 64.
    object_id_lengths: tuple[int, ...] = (40,)

    def _folder_head(self, ref: str | None) -> str:
        """An omitted ref selects the configured branch. An explicit object ID pins the read."""
        if ref and is_commit_id(ref, self.object_id_lengths):
            return ref
        branch = ref or self.default_branch
        head = self.branch_head(branch)
        if head is None:
            raise GitUnavailable(f"branch {branch} does not exist")
        return head

    def read_folder(self, path: str, ref: str | None = None) -> tuple[dict[str, str], str]:
        """Files under path at ref (default branch head), keyed by repository path, and the commit sha."""
        raise NotImplementedError

    def tree_files(self, ref: str, folder: str) -> dict[str, str]:
        files, _ = self.read_folder(folder, ref)
        return files

    def list_folder(self, path: str, ref: str | None = None) -> tuple[dict[str, str], str]:
        """Every entry under path at ref, at any depth, that is not a folder, and the commit sha: {repository path: Git object
        type}, "blob" for a file, an executable or a symlink and "commit" for a submodule. read_folder reads cmapi's manifests
        (the .yaml files directly in the folder); this lists what a delete removes, whatever made it (#616). IncompleteList
        when the host cannot give each entry."""
        raise NotImplementedError

    def branch_head(self, branch: str) -> str | None:
        raise NotImplementedError

    def contains(self, revision: str, sha: str) -> bool:
        """Whether sha is revision or one of its ancestors."""
        raise NotImplementedError

    def changed_paths(self, head: str) -> set[str]:
        """Every path any commit on head touches since it left the default branch. IncompleteList when the host cannot
        give each one."""
        raise NotImplementedError

    def log(self, n: int = 20) -> list[str]:
        raise NotImplementedError

    def push_request_branch(self, req: BranchRequest) -> PushResult:
        """The request's branch, one commit of the plan on the default branch's head."""
        raise NotImplementedError

    def recreate_branch(self, req: BranchRequest, base: str, expected: str) -> str:
        """The branch again from its recorded base, the same sha (the reproducible commit)."""
        raise NotImplementedError

    def merge_check(self, head: str, folder: str, prev: Mapping[str, str], files: Mapping[str, str | None], *,
                    whole_folder: bool = False) -> MergeCheck:
        """Before an apply and a merge. With no Git layer (the Gitea stand-in): the folder on the default branch compared with the
        plan's base; the host's own merge refuses a conflict. A provider with the Git layer runs git merge-tree.

        whole_folder, a delete (#616): the folder must leave Git whole, so main's full listing is the plan's removals, each a
        file, and the head's folder is empty. A path main gained after the push is refused here, before the merge, not found
        after it (_merged)."""
        from cmapi.core.git.oplog import Op

        with Op("merge_check", head_sha=head) as op:
            try:
                on_main, main = self.read_folder(folder)
                base_ok = on_main == dict(prev)
            except NotUtf8:                      # a name the plan cannot hold: main is not its base (#626)
                main, base_ok = self._folder_head(None), False
            result_ok = True
            if whole_folder:
                base_ok = base_ok and as_plan(lambda: self.list_folder(folder, main)[0] == dict.fromkeys(files, "blob"))
                result_ok = as_plan(lambda: not self.list_folder(folder, head)[0])
            check = MergeCheck(main, head, (), base_ok, result_ok)
            op.set(main_sha=main, base_matches=check.base_matches, result_matches=check.result_matches)
            if not check.ok:
                op.outcome = "refused"
            return check

    def delete_branch(self, branch: str, expected: str) -> bool:
        """Delete the host's branch only when it is at expected. Missing is success."""
        raise NotImplementedError

    def list_branches(self, prefix: str) -> dict[str, str]:
        """{branch: sha} of the host's branches under prefix, for git_reconcile."""
        raise NotImplementedError

    def pr_branches(self, prefix: str, since: datetime) -> set[str]:
        """The head branch under prefix of each PR from a branch of this repository, open, closed or merged, that the host created
        at or after since; a fork's PR is not counted. The host's list is read newest first and stops at the first older PR
        (heads_created_since), so a day of less than a page of PRs costs one call. A merged request's branch is deleted after
        the merge, and its PR is then what names its ID besides main's merge commit (Pipeline.ids_in_git, #855). GitUnavailable
        when the host cannot give the list."""
        raise NotImplementedError

    def request_of(self, sha: str) -> str | None:
        """The Cmapi-Request-Id trailer of a commit: whose branch head this is. None: not cmapi's, or not known."""
        return None

    def attempt_of(self, sha: str) -> tuple[str, str] | None:
        """(Cmapi-Request-Id, Cmapi-Plan-Hash) of a commit whose trailers state each once: the attempt it is. None: not
        cmapi's, or not known."""
        return None

    def of_another_plan(self, sha: str, request_id: str, plan_hash: str) -> bool:
        """Whether a commit is an attempt under this request ID with another plan hash. A request's plan hash never changes, so
        that commit is a lost request's, whose ID was given again after a database restore, and the only record of that
        change (#797; GitWorkspace._own_attempt). push_branch refuses it, and no cleanup closes its PR or deletes it."""
        attempt = self.attempt_of(sha)
        return attempt is not None and attempt[0] == request_id and attempt[1] != plan_hash

    def branch_time(self, sha: str) -> int:
        """The commit time of a branch head, for git_reconcile's grace period."""
        raise NotImplementedError

    def commit_record(self, sha: str) -> CommitRecord:
        """The commit's parents, author, committer, subject, trailers and changed paths, for the reconcile operation (#762).
        NotImplementedError on a provider that cannot read them: the operation then reports the branch, never rebuilds it."""
        raise NotImplementedError(f"the {self.name} adapter does not read a commit's author, trailers and changed paths")

    def bot_author(self) -> tuple[str, str]:
        """The name and email the bot writes as author and committer of its commits."""
        raise NotImplementedError(f"the {self.name} adapter does not write its commits through the Git layer")

    # ---- the PR: the host's API
    def _is_branch_pr(self, pr: Mapping[str, Any], branch: str, *, branch_field: str = "ref") -> bool:
        """Whether a PR as GitHub and Gitea list it is from this repository's branch into the default branch (#812). A fork's
        PR from a branch of the same name is not: its head.repo is the fork. Names are compared without case, as GitHub's and
        Gitea's owner and repository names are."""
        head = pr.get("head") or {}
        source = (head.get("repo") or {}).get("full_name")
        return (head.get(branch_field) == branch and (pr.get("base") or {}).get("ref") == self.default_branch
                and isinstance(source, str) and source.lower() == self.repository.lower())

    def find_pr(self, branch: str) -> PrRef | None:
        """The open PR from the branch into the default branch. A PR from the branch into another base is never returned (#812)."""
        raise NotImplementedError

    def open_pr(self, branch: str, head: str, title: str, body: str) -> PrRef:
        """Open it into the default branch, or return the one find_pr finds. Its head must be head."""
        raise NotImplementedError

    def pr_status(self, pr: PrRef) -> PrStatus:
        raise NotImplementedError

    def merge(self, pr: PrRef, expected_head: str) -> str:
        """Merge only if the PR head is expected_head: the merge sha. HeadMoved, NotMergeable, PlatformRefused, GitUnavailable."""
        raise NotImplementedError

    def comment(self, pr: PrRef, text: str) -> None:
        raise NotImplementedError

    def close(self, pr: PrRef, comment: str) -> None:
        raise NotImplementedError

    def list_open(self, prefix: str) -> list[PrRef]:
        """Every open PR whose source branch starts with prefix, all pages, or it raises."""
        raise NotImplementedError

    def set_check(self, sha: str, context: str, state: CheckState, description: str, target_url: str | None = None) -> None:
        raise NotImplementedError

    # ---- this pod's working storage
    def cleanup(self, cluster_id: str, request_id: str) -> None:
        """The request's worktree on this pod. A provider with no Git layer keeps none."""

    def sweep(self, open_requests: Iterable[tuple[str, str]]):
        """The sweeper's pass, in the worker loop between jobs. A provider with no Git layer has nothing to sweep."""
        return None

    def dispose(self) -> None:
        """Release what the provider holds at shutdown. Not close(), which closes a PR."""
