"""apply: delivery.mode apply, a create or a change whose PR passed its checks (#286; the Atlantis model, Fable's design 1.3).
Apply the PR head's folder, confirm it by a read, and move to applied; the merge job merges after that, so main records only
what succeeded.

    1. The branch is still at the pinned head, its folder is the plan's files, and the merge check passes. Before any apply a
       failure here ends the PR: failed, or superseded for a merge check. Nothing was applied.
    2. apply_started, in its own transaction under the row lock (jobs/delivery.py): from here the cluster may be ahead of main,
       so this request can only reach applied or sync_failed, never failed or superseded, and :cancel is refused.
    3. Server-side apply with the deliverer identity, and the removal of the objects the plan drops; a namespace that exists and
       is not cmapi-managed is refused before the first write.
    4. confirmed_by_read, the full-plan read (core/sync.py read_plan, #751). Not yet: wait at pollInterval, up to syncTimeout from apply_started. Past it: sync_failed, PR and
       branch kept, the lock held; :retry runs this job again.
    5. applied, row.pr.applied_head, and the merge job.

Also from sync_failed with no merge sha (a :retry of an apply that had not finished). Deletes merge first (the arbitration,
row 4) and never come here.

A person may merge the PR between the checks and this job, and delete its branch: the branch is then gone or behind main, and
the merge check sees main already holding the plan. Each of those refusals reads the PR first, and a merged PR is adopted
through the merge job's post-merge check, never failed (the arbitration, row 16; #448).

The PR is read once more, just before apply_started (#818): a person can also change its base, and merge it into that base
with the branch kept, and then nothing above refuses. Open on another base, or merged into one, the request is failed with
nothing applied; merged into the default branch, it is adopted as above.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from cmapi.core.clients.kube import ClusterUnreachable, KubeError
from cmapi.core.context import AppContext
from cmapi.core.db.models import JobRow
from cmapi.core.db.repo import JobRepo, RequestRepo, utcnow
from cmapi.core.errors import Problem
from cmapi.core.git.oplog import Op
from cmapi.core.lifecycle import Event as E, State as S
from cmapi.core.naming import is_smoke_name
from cmapi.core.observability import MERGE_CONFLICTS
from cmapi.core.ports import PrStatus
from cmapi.core.render.manifests import folder
from cmapi.core.sync import ApplyDelivery, ApplyRefused, PruneRefused, check_plan, check_readable, confirmed_by_read
from cmapi.jobs.delivery import (ADOPTION_STALE, APPLY_STARTED, PR_RETARGETED, SmokeRefused, adoption_stored, adoption_writes,
                                 apply_started, end_adoption, end_merged_elsewhere, end_pr, make_smoke_namespace,
                                 mark_apply_started, merged_elsewhere, mode_of, planned, pr_of, request_context, retargeted)


def apply(ctx: AppContext, s: Session, job: JobRow) -> None:
    repo, jobs = RequestRepo(s), JobRepo(s)
    row = repo.get(job.request_id)
    serves = row.status == S.PR_OPEN.value or (row.status == S.SYNC_FAILED.value and not row.merge_sha)
    if not serves or not row.pr or row.action == "delete" or mode_of(ctx, row.cluster_id) != "apply":
        jobs.done(job)
        return
    with request_context(ctx, row, job):
        _apply(ctx, repo, jobs, row, job)


def _stop(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row, job: JobRow, why: str, started: bool,
          event: E = E.PR_FAILED) -> None:
    """Before an apply started: the PR ends (failed, or superseded). After: sync_failed, the PR and the branch kept (F1)."""
    if started:
        if row.status == S.PR_OPEN.value:
            repo.move(row, E.SYNC_TIMEOUT, "cmapi-deliverer", f"{why}; the cluster may hold part of {row.pr['head'][:8]}"[:240])
        else:
            repo.event(row, "refused", "cmapi-deliverer", why[:300])
    else:
        repo.move(row, event, "cmapi-deliverer", why[:240])
        end_pr(ctx, repo, jobs, row, why)
    jobs.done(job)


def _apply(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row, job: JobRow) -> None:
    from cmapi.jobs.watch_sync import _deliverer, _live, _managed, _NotYet, _reader_cache, _rules

    head = (job.payload or {}).get("head") or row.pr.get("applied_head") or row.pr["head"]
    started = apply_started(repo, row) == head
    where = folder(row.cluster_id, row.namespace)
    files = planned(row)
    previous = row.plan.get("prev") or {}
    current = ctx.git.branch_head(row.pr["branch"])
    if current != head:
        if _adopt_merged(ctx, repo, jobs, row, job, started):
            return
        return _stop(ctx, repo, jobs, row, job, f"the PR head moved from {head[:8]} to {(current or 'nothing')[:8]}", started)
    if ctx.git.tree_files(head, where) != files:
        return _stop(ctx, repo, jobs, row, job, f"the branch's folder at {head[:8]} is not the approved plan", started)
    check = ctx.git.merge_check(head, where, previous, row.plan["files"])
    if not check.ok:
        if _adopt_merged(ctx, repo, jobs, row, job, started):
            return
        MERGE_CONFLICTS.labels("apply").inc()
        why = check.reason(ctx.git.default_branch)
        repo.event(row, "merge_check", "worker", why[:300], {"caller": "apply", "main": check.main_sha, "head": head,
                                                             "conflict_paths": list(check.conflicts)})
        return _stop(ctx, repo, jobs, row, job, why, started, E.BASE_CHANGED)
    try:
        # Each stored file first, so that one the reader refuses (a plan stored before #1048) is a refusal that names it, before
        # adoption_writes reads them.
        check_readable(files, previous)
        client = _deliverer(ctx, row.cluster_id)
        d = ApplyDelivery(client)
        writes = files
        if adoption_stored(row) is not None:
            # D16 before cmapi's own write, and each object sent with the uid and resourceVersion the plan read: the API
            # server refuses an object that changed between this read and the write (adoption_writes).
            found, writes = adoption_writes(ctx, row, files, resuming=started)
            if found is not None:
                if started:
                    return _stop(ctx, repo, jobs, row, job, f"{ADOPTION_STALE}: {found.detail}", started)
                end_adoption(ctx, repo, jobs, row, found, "cmapi-deliverer")
                jobs.done(job)
                return
        else:
            live = d.client.get_object("Namespace", None, row.namespace)
            if live is not None and not _managed(live):
                return _stop(ctx, repo, jobs, row, job, f"{row.namespace} exists on the cluster and cmapi does not manage it; nothing applied",
                             started)
        # A document outside the request's namespace (#756), or a write or a removal of a kind cmapi does not write (#924), is
        # refused before apply_started, so the PR ends with nothing applied.
        # check_plan, then every request of the apply built, none sent (#1048's review): nothing in the plan can stop it midway.
        delivery_writes = writes
        if is_smoke_name(row.namespace):
            check_plan(row.namespace, writes, files, previous)
            # The Namespace is created once by POST; build only its children's PATCHes before that write.
            delivery_writes = {p: t for p, t in writes.items() if not p.endswith("/namespace.yaml")}
        prepared = d.prepare(row.namespace, delivery_writes, files, previous)
        if not started:
            # The PR, read once before the first write (#818): a PR a person moved onto another base would be merged there
            # after this apply, so it ends here with nothing applied. So does one merged into another base, which the checks
            # above pass while its branch is kept; _adopt_merged fails it, and adopts a merge the default branch holds. Only
            # this first attempt reads it: a wait on the cluster makes no host call, and once an apply started the request
            # goes on to applied, where the merge job reads the PR. A PR closed meanwhile is the merge job's too.
            status = ctx.git.pr_status(pr_of(row))
            if _adopt_merged(ctx, repo, jobs, row, job, started, status):
                return
            if status.state == "open" and (why := retargeted(ctx, status)) is not None:
                repo.event(row, PR_RETARGETED, "cmapi-deliverer", why[:300], {"base": status.base})
                return _stop(ctx, repo, jobs, row, job, why, started)
            # The fence comes first, as in the merge job: a worker whose lease was taken over writes no mark for an apply it
            # will never make. The mark commits in its own transaction, so this job's rollback would not undo it.
            jobs.fence()
            if not mark_apply_started(ctx, row.request_id, head):
                jobs.done(job)                   # a :cancel won the row first: nothing applied
                return
            started = True
        jobs.fence()
        with Op("apply", head_sha=head) as op:
            if is_smoke_name(row.namespace):
                make_smoke_namespace(ctx, repo, d.client, row, writes)   # its first write, create-only (#765)
            n, pruned = d.deliver(prepared)
            cache = _reader_cache(ctx, row.cluster_id)
            ok, why = confirmed_by_read(_live(cache.client), row.namespace, files, previous, **_rules(ctx))
            op.set(objects=n, pruned=pruned, confirmed=ok, reason=why)
        if not ok:
            raise _NotYet(why)
    except (ApplyRefused, PruneRefused) as exc:          # nothing written (check_plan): waiting cannot fix it
        return _stop(ctx, repo, jobs, row, job, str(exc), started)
    except SmokeRefused as exc:                          # nothing written over a namespace the smoke create did not make
        return _stop(ctx, repo, jobs, row, job, str(exc), exc.made)
    except KubeError as exc:
        if exc.status == 409 and adoption_stored(row) is not None:   # a precondition of adoption_writes
            return _stop(ctx, repo, jobs, row, job, f"{ADOPTION_STALE}: {str(exc)[:160]}", started)
        if exc.status in (400, 403, 409, 422):           # the cluster refused the objects: waiting cannot fix it
            return _stop(ctx, repo, jobs, row, job, f"the cluster refused the apply: {str(exc)[:160]}", started)
        return _wait(ctx, repo, jobs, row, job, f"{type(exc).__name__}: {exc}", started)
    except (_NotYet, ClusterUnreachable, Problem) as exc:
        return _wait(ctx, repo, jobs, row, job, str(getattr(exc, "detail", None) or exc), started)
    repo.move(row, E.APPLIED, "cmapi-deliverer", f"{n} objects from {row.pr['branch']} at {head[:8]}, before the merge, "
                                                  f"confirmed by a read: {why}"[:300])
    row.pr = {**row.pr, "applied_head": head}
    jobs.done(job)
    jobs.enqueue("merge", request_id=row.request_id, cluster_id=row.cluster_id, payload={"head": head})


def _adopt_merged(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row, job: JobRow, started: bool,
                  state: PrStatus | None = None) -> bool:
    """A person merged the PR: adopted through the merge job's post-merge check (merged, then watch_sync applies from main), and
    True. False while the PR is open or closed unmerged, and the caller's refusal stands. Merged into another base (#818), it
    never reaches main: the request stops with that reason, failed before an apply started and sync_failed after, and True.
    state is the PR's status when the caller has just read it; otherwise it is read here."""
    if state is None:
        state = ctx.git.pr_status(pr_of(row))
    if state.state != "merged":
        return False
    elsewhere = merged_elsewhere(ctx, state.merge_sha or "", state.base)
    if elsewhere is not None:
        repo.event(row, PR_RETARGETED, "cmapi-deliverer", elsewhere[:300], {"base": state.base, "merge_sha": state.merge_sha})
        if started:
            _stop(ctx, repo, jobs, row, job, elsewhere, started)
        else:                                   # a merged PR cannot be closed: failed, with the reason on the PR
            end_merged_elsewhere(ctx, repo, jobs, row, elsewhere, "cmapi-deliverer")
            jobs.done(job)
        return True
    from cmapi.jobs.merge import _merged

    _merged(ctx, repo, jobs, row, job, state.merge_sha or "", adopted=True)
    return True


def _wait(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row, job: JobRow, why: str, started: bool) -> None:
    """Not confirmed yet, or the cluster cannot be read: wait at pollInterval, with the reason on the request once. The clock
    starts at apply_started (or the job, before it); past syncTimeout the request is sync_failed, never failed. A :retry
    restarts it (`since`, routers/requests.py), as for watch_sync: the first apply_started would leave it one read."""
    marks = [e.at for e in repo.events(row.request_id) if e.event == APPLY_STARTED]
    since = marks[-1] if marks and started else job.created_at
    retried = (job.payload or {}).get("since")
    if retried:
        since = max(since, datetime.fromisoformat(retried))
    waited = (utcnow() - since).total_seconds()
    if waited > ctx.delivery.sync_timeout_seconds:
        return _stop(ctx, repo, jobs, row, job, f"not confirmed after {int(waited)} s: {why[:160]}", started)
    if job.last_error != why[:2000]:
        repo.event(row, "sync_wait", "worker", why[:200])
    jobs.retry(job, why, ctx.delivery.poll_seconds)
    job.attempts = 0                                     # waiting is not a failure
