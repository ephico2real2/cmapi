"""merge: the PR's merge through the host API, pinned to a sha (#286; Fable's design 1.2, 1.3, 2.3, 2.4).

    argocd mode, and a delete in apply mode    pr_open        pinned to the head the checks passed on
    apply mode, a create or a change           applied,       pinned to the applied head (row.pr.applied_head)
                                               merge_failed

Steps: read the PR first. Merged already (a person, or an earlier attempt that stopped after the host merged): adopted, after
the post-merge check. Closed: before an apply the request is failed; after one, a new PR opens from the same branch, which
the reproducible commit re-creates bit for bit if it is gone, and the request never becomes failed. The new PR's number
commits with this job and its merge is the next merge job (#834). Then the merge check on a fresh main, the merge, and the
post-merge check: the folder at the merge sha must be the plan's.

A merge made meanwhile is never a failure (#834, #836): when the merge check refuses, or the merge is refused or fails, the
PR is read back first. The host may have merged and lost its reply, or a person may have merged the PR since the first read;
a merge the default branch holds is then adopted as above, and the refusal or the error stands only for a PR not merged.

The PR's base (#818): the merge names no base, so it lands on whatever base the PR has. An open PR whose base a person changed
is never merged: before an apply the request is failed and the PR closed; after one it is merge_failed, the PR kept, and
:retry merges it once the base is the default branch again. A merge the default branch does not hold, by a person into
another base or by this job when the base changed between the read and the merge, is treated as a PR closed unmerged: failed
before an apply, a new PR into the default branch after one.

A refusal after an apply is merge_failed (F1): the PR and the branch are kept, the reason goes on the PR as a comment and on
the timeline, and the alert fires. A host or network error is retried with the worker's backoff; after five attempts applied
becomes merge_failed (worker.py). From merge_failed only :retry runs this job again. Never a rollback, never a close.

Before an apply, merge_started is committed before the merge PUT (#858). A merge whose answer is lost, with every read of the
PR failing after it, leaves cmapi not knowing whether main holds the change; so from merge_started on the request is never
cancelled, and when the five attempts run out it stays pr_open, its lock, PR and branch kept, and merge_recheck reads the PR
after RECHECK_SECONDS (worker.py). Only that read ends the request: a merge is adopted, and a closed PR fails it. A PR still
open is closed and read once more, so the request fails only on a read made after the PR could no longer merge.
docs/reviews/2026-12-02-issue-858/README.md."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from cmapi.core.context import AppContext
from cmapi.core.db.models import JobRow
from cmapi.core.db.repo import JobRepo, RequestRepo
from cmapi.core.git.base import GitUnavailable, NotMergeable, NotUtf8, PlatformRefused
from cmapi.core.lifecycle import Event as E, State as S
from cmapi.core.git.workspace import BranchRefused
from cmapi.core.observability import GIT_ORPHANS, LEAD_TIME, MERGE_CONFLICTS
from cmapi.core.ports import PrRef, PrStatus
from cmapi.core.render.manifests import folder
from cmapi.jobs.delivery import (PR_RETARGETED, body_of, branch_request, end_merged_elsewhere, end_pr, mark_merge_started,
                                 merged_elsewhere, merged_meanwhile, mode_of, planned, pr_of, request_context, retargeted,
                                 title_of)

AFTER_APPLY = (S.APPLIED.value, S.MERGE_FAILED.value)


def merge(ctx: AppContext, s: Session, job: JobRow) -> None:
    repo, jobs = RequestRepo(s), JobRepo(s)
    row = repo.get(job.request_id)
    merge_first = row.status == S.PR_OPEN.value and (mode_of(ctx, row.cluster_id) != "apply" or row.action == "delete")
    if not row.pr or not (merge_first or row.status in AFTER_APPLY):
        jobs.done(job)
        return
    with request_context(ctx, row, job):
        _merge(ctx, repo, jobs, row, job)


def merge_recheck(ctx: AppContext, s: Session, job: JobRow) -> None:
    """#858: the read that ends a merge's doubt. The merge job ran out of attempts after merge_started, before any apply, with
    no read of the PR to say whether the host merged. This job makes no merge: it reads the PR. A read that fails raises, and
    the worker's backoff retries it; out of attempts, the worker queues the next merge_recheck, so the request waits in pr_open,
    its lock and branch kept, for as long as the host cannot be read. Merged or closed: as the merge job ends it (_finished).

    Open: nothing merged so far, which is not yet "nothing will": a merge the host still runs ("Merge already in progress",
    #838), or a person's, can land after this read. So the PR is closed first, and a read made after the close decides:
    merged, the merge won and is adopted as above; closed, the request fails. Only that read counts, never the close's own
    answer: GitHub's REST docs do not say what a close of a merged PR answers, and Gitea refuses it with 412, which the
    adapter does not raise (docs/reviews/2026-12-02-issue-858/README.md)."""
    repo, jobs = RequestRepo(s), JobRepo(s)
    row = repo.get(job.request_id)
    if row.status != S.PR_OPEN.value or not row.pr:
        jobs.done(job)
        return
    pinned = (job.payload or {}).get("head") or row.pr["head"]
    pr = pr_of(row)
    with request_context(ctx, row, job):
        state = ctx.git.pr_status(pr)
        if state.state == "open":
            why = "the merge job ran out of attempts, and the PR read since is open: nothing merged"
            jobs.fence()
            ctx.git.close(pr, f"cmapi: the merge of {row.request_id} was not confirmed, and this PR is still open: cmapi closes "
                              "it. If the Git host merged it first, the merge stands and cmapi records it.")
            state = ctx.git.pr_status(pr)
            if state.state == "open":
                raise GitUnavailable(f"the Git host reports #{pr.number} open after closing it")
            if state.state == "closed":
                repo.move(row, E.PR_FAILED, "worker", why)
                repo.event(row, "pr_closed", "worker", f"#{pr.number}: {why}"[:300], {"number": pr.number})
                jobs.done(job)
                jobs.enqueue("git_cleanup", request_id=row.request_id, cluster_id=row.cluster_id)
                return
        return _finished(ctx, repo, jobs, row, job, state, pinned)


def merge_failed(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row, why: str, detail: dict | None = None) -> None:
    """F1: the cluster holds the change and main does not. The lock, the PR and the branch stay; the reason is on the PR."""
    repo.event(row, "merge_failed", "worker", why[:300], detail or {})
    if row.status == S.APPLIED.value:
        repo.move(row, E.MERGE_FAILED, "worker", why[:240])
    jobs.fence()
    ctx.git.comment(pr_of(row), f"cmapi: {row.request_id} is applied on the cluster and its merge did not happen: {why}. "
                                "The PR stays open; :retry merges it.")


def _merge(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row, job: JobRow) -> None:
    after_apply = row.status in AFTER_APPLY
    pinned = row.pr.get("applied_head") if after_apply else ((job.payload or {}).get("head") or row.pr["head"])
    pr = pr_of(row)
    state = ctx.git.pr_status(pr)
    if state.state != "open":
        return _finished(ctx, repo, jobs, row, job, state, pinned)
    if (why := retargeted(ctx, state)) is not None:
        repo.event(row, PR_RETARGETED, "worker", why[:300], {"base": state.base})
        if after_apply:
            merge_failed(ctx, repo, jobs, row, f"{why}; set its base back to {ctx.git.default_branch}", {"base": state.base})
        else:
            repo.move(row, E.PR_FAILED, "worker", why[:240])
            end_pr(ctx, repo, jobs, row, why)
        jobs.done(job)
        return
    check = ctx.git.merge_check(pinned, folder(row.cluster_id, row.namespace), row.plan.get("prev") or {}, row.plan["files"],
                                whole_folder=row.action == "delete")
    if not check.ok:
        # A person may have merged the PR since the read above: main then holds the plan, and the check refuses it (#836).
        if (merged := merged_meanwhile(ctx, pr)) is not None:
            return _finished(ctx, repo, jobs, row, job, merged, pinned)
        MERGE_CONFLICTS.labels("merge").inc()
        why = check.reason(ctx.git.default_branch)
        detail = {"caller": "merge", "main": check.main_sha, "head": pinned, "conflict_paths": list(check.conflicts)}
        repo.event(row, "merge_check", "worker", why[:300], detail)
        if after_apply:
            merge_failed(ctx, repo, jobs, row, why, detail)
        else:
            repo.move(row, E.BASE_CHANGED, "worker", why[:240])
            end_pr(ctx, repo, jobs, row, why)
        jobs.done(job)
        return
    # Before an apply, merge_started commits first, in its own transaction (#858): an attempt whose answer is lost rolls back,
    # and the mark must outlive it. A :cancel that came first is seen there, and nothing merges. The fence comes first, so a
    # worker whose lease was taken over writes no mark for a merge it will never send.
    before = row.status
    jobs.fence()
    if not after_apply and not mark_merge_started(ctx, row.request_id, pinned):
        jobs.done(job)
        return
    # The request row, locked until this job commits (Fable's design, 2): a :cancel takes the same lock, so it waits for the
    # merge and is then refused.
    repo.s.refresh(row, attribute_names=["status"], with_for_update=True)
    if row.status != before:
        jobs.done(job)
        return
    jobs.fence()
    try:
        sha = ctx.git.merge(pr, pinned)
    except GitUnavailable as exc:
        # The merge's answer alone never decides (#834, #836). A reply lost after the host merged, and a person's merge since
        # the read above, both end here while the PR is merged; on the last attempt the worker would end the request. So the
        # PR is read back first, and a merge the host reports is recorded as any merged PR is.
        if (merged := merged_meanwhile(ctx, pr)) is not None:
            return _finished(ctx, repo, jobs, row, job, merged, pinned)
        if isinstance(exc, PlatformRefused):                # HeadMoved too
            why = f"the host refused the merge: {exc}"
            if after_apply:
                merge_failed(ctx, repo, jobs, row, why, {"http_status": exc.status})
            else:
                repo.move(row, E.PR_FAILED, "worker", why[:240])
                end_pr(ctx, repo, jobs, row, why)
        elif isinstance(exc, NotMergeable) and not exc.transient:
            if after_apply:
                merge_failed(ctx, repo, jobs, row, f"the host will not merge it: {exc}")
            else:
                repo.move(row, E.PR_FAILED, "worker", f"the host will not merge it: {exc}"[:240])
                end_pr(ctx, repo, jobs, row, str(exc))
        else:
            raise                               # down, or still computing: the worker's backoff (worker.py, #858)
        jobs.done(job)
        return
    # The base read above was the default branch, but the merge pins only the head: a base changed since then took the merge.
    # So this returns None, or raises GitUnavailable, and the retry reads the PR again and finds where it merged (#818).
    merged_elsewhere(ctx, sha, state.base)
    _merged(ctx, repo, jobs, row, job, sha, adopted=False)


def _finished(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row, job: JobRow, state: PrStatus, pinned: str) -> None:
    """The PR is merged or closed, as the host reports it now. A merge the default branch holds is adopted, after the
    post-merge check. Before an apply, a merge into another base (#818) or a close fails the request. After one, a new PR
    opens into the default branch from the same branch, and its merge is a job of its own."""
    after_apply = row.status in AFTER_APPLY
    gone = "was closed"
    if state.state == "merged":
        elsewhere = merged_elsewhere(ctx, state.merge_sha or "", state.base)
        if elsewhere is None:
            return _merged(ctx, repo, jobs, row, job, state.merge_sha or "", adopted=True)
        repo.event(row, PR_RETARGETED, "worker", elsewhere[:300], {"base": state.base, "merge_sha": state.merge_sha})
        if not after_apply:
            end_merged_elsewhere(ctx, repo, jobs, row, elsewhere, "worker")
            jobs.done(job)
            return
        gone = f"was merged into {state.base or 'another branch'}"       # main never got it: as a closed PR, a new one opens
    if not after_apply:
        repo.move(row, E.PR_FAILED, "worker", "the PR was closed")
        jobs.done(job)
        jobs.enqueue("git_cleanup", request_id=row.request_id, cluster_id=row.cluster_id)
        return
    try:
        _reopen(ctx, repo, jobs, row, pinned, gone)
    except BranchRefused as exc:
        GIT_ORPHANS.labels("foreign_branch", "refused").inc()
        merge_failed(ctx, repo, jobs, row, f"the PR {gone} and it cannot open again: {exc}", {"branch": row.pr["branch"]})
        jobs.done(job)
        return
    # The new PR's number commits with this job, before any merge of it (#834): an attempt that fails rolls back what it
    # wrote, so a merge whose reply is lost would leave the row naming the old PR, and the retry would open yet another.
    jobs.done(job)
    jobs.enqueue("merge", request_id=row.request_id, cluster_id=row.cluster_id, payload={"head": pinned})


def _reopen(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row, pinned: str, gone: str = "was closed") -> PrRef:
    """A person closed the PR after the apply, or merged it into another base (#818): a new PR from the same branch into the
    default branch, never failed (Fable 1.3)."""
    branch = row.pr["branch"]
    jobs.fence()                                # both the push of a re-created branch and the new PR are external effects
    if ctx.git.branch_head(branch) != pinned:
        ctx.git.recreate_branch(branch_request(ctx, row), row.pr.get("base") or "", pinned)
    new = ctx.git.open_pr(branch, pinned, title_of(row), body_of(row))
    if new.number == row.pr["number"]:
        # The host lists as open the PR it has just reported closed or merged. Each new PR gets a merge job of its own (#834),
        # so taking this one would queue job after job with no backoff: this attempt fails instead, and the worker's five bound it.
        raise GitUnavailable(f"the Git host lists #{new.number} as open and reports that it {gone}")
    repo.event(row, "pr_reopened", "cmapi-bot", f"#{row.pr['number']} {gone}; #{new.number} opened from the same branch",
               {"old": row.pr["number"], "new": new.number})
    row.pr = {**row.pr, "number": new.number, "url": new.url, "head": new.head_sha}
    return new


def _merged(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row, job: JobRow, sha: str, adopted: bool) -> None:
    """Fable 2.4, a gate on every path that records a merge (this job, a hand merge pr_checks or apply finds): the folder at
    the merge sha must be the plan's. Then merged; after an apply also synced, since the read already confirmed it; otherwise
    watch_sync. A merge whose folder is not the plan's, or with no sha to read, is merged and then sync_failed, with the lock
    held for an operator: nothing is applied from it and a delete never waits for a prune of it (#449). Each caller first asks
    merged_elsewhere whether the default branch holds the merge (#818): the folder at a merge into another base can be the
    plan's while the default branch never gets it."""
    after_apply = row.status in AFTER_APPLY
    unreadable: NotUtf8 | None = None
    try:
        on_main = ctx.git.tree_files(sha, folder(row.cluster_id, row.namespace)) if sha else None
        fulfilled = on_main == planned(row)
        if fulfilled and row.action == "delete":
            # A delete's folder is empty at the merge: no file of any kind, at any depth, is left of it (#616).
            fulfilled = not ctx.git.list_folder(folder(row.cluster_id, row.namespace), sha)[0]
    except NotUtf8 as exc:
        # The merge happened: a folder no plan can hold (#626) is not the plan's. Never retried into failed or merge_failed.
        fulfilled, unreadable = False, exc
    row.merge_sha = sha or None
    how = "adopted: merged on the host" if adopted else "merged"
    repo.event(row, "merge_verified", "worker", f"{how} {sha[:8]}; the folder at it {'is' if fulfilled else 'is not'} the plan's",
               {"merge_sha": sha, "adopted": adopted})
    repo.move(row, E.MERGED, "cmapi-bot", f"{how} {sha[:8]}")
    if not fulfilled:
        why = f"the folder at the merge {sha[:8]} is not the approved plan" if sha else "the host gave no merge sha to check"
        repo.move(row, E.SYNC_TIMEOUT, "worker", f"{why}: {unreadable}"[:240] if unreadable else why)
    elif after_apply:
        repo.move(row, E.SYNCED, "cmapi-deliverer", "applied and confirmed by a read before the merge")
        approval = "auto" if (row.requirement or {}).get("auto") else "human"
        LEAD_TIME.labels(row.plugin, row.action, approval).observe((datetime.now(timezone.utc) - row.created_at).total_seconds())
    else:
        jobs.enqueue("watch_sync", request_id=row.request_id, cluster_id=row.cluster_id)
    ctx.git.cleanup(row.cluster_id, row.request_id)
    jobs.done(job)
    jobs.enqueue("git_cleanup", request_id=row.request_id, cluster_id=row.cluster_id)
