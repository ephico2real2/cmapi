"""open_pr: the request branch is on the host (push_branch); open its PR, or adopt the one that exists, then queue pr_checks.

One external effect (Fable's design, section 2): the PR. The branch's head must be the one push_branch recorded; if it is not,
push_branch runs again, and its adoption test decides. A job queued before #286, with no head, also starts at push_branch.

open_revert: a :revert on a sync_failed request whose change is on main: a new request that restores the folder as it was
before the plan."""
from __future__ import annotations

from sqlalchemy.orm import Session

from cmapi.core.context import AppContext
from cmapi.core.db.models import JobRow
from cmapi.core.db.repo import JobRepo, RequestRepo
from cmapi.core.errors import Problem
from cmapi.core.git.workspace import request_branch
from cmapi.core.lifecycle import Event as E, State as S
from cmapi.core.naming import is_smoke_name
from cmapi.core.observability import log
from cmapi.core.render.manifests import folder
from cmapi.jobs.delivery import adoption_staleness, body_of, end_adoption, request_context, title_of


def open_pr(ctx: AppContext, s: Session, job: JobRow) -> None:
    repo, jobs = RequestRepo(s), JobRepo(s)
    row = repo.get(job.request_id)
    if row.status != S.APPROVED.value:
        log.info("open_pr_skip", request_id=row.request_id, status=row.status)
        jobs.done(job)
        return
    with request_context(ctx, row, job):
        _open_pr(ctx, repo, jobs, row, job)


def _open_pr(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row, job: JobRow) -> None:
    branch = request_branch(row.cluster_id, row.request_id)
    head, base = (job.payload or {}).get("head"), (job.payload or {}).get("base")
    if not head or ctx.git.branch_head(branch) != head:
        # No recorded push, or the branch is not at it: push_branch adopts, replaces or refuses (Fable 2.2).
        jobs.done(job)
        jobs.enqueue("push_branch", request_id=row.request_id, cluster_id=row.cluster_id)
        return
    found = adoption_staleness(ctx, row)             # D16: an adoption reads again when the bot opens its PR
    if found is not None:
        end_adoption(ctx, repo, jobs, row, found, "cmapi-bot")
        jobs.done(job)
        return
    jobs.fence()
    pr = ctx.git.open_pr(branch, head, title_of(row), body_of(row))
    try:
        repo.move(row, E.PR_OPENED, "cmapi-bot", f"{pr.branch} #{pr.number}")
    except Problem:
        # Cancelled while the host call ran: the state stands, and the PR it no longer owns is closed by git_cleanup.
        repo.event(row, "pr_closed", "worker", f"#{pr.number}: the request became {row.status} while the PR was opening")
        jobs.fence()
        ctx.git.close(pr, f"cmapi: {row.request_id} is {row.status}; this PR will not merge.")
        jobs.done(job)
        jobs.enqueue("git_cleanup", request_id=row.request_id, cluster_id=row.cluster_id)
        return
    row.pr = {"number": pr.number, "url": pr.url, "branch": pr.branch, "head": pr.head_sha, "base": base}
    jobs.done(job)
    jobs.enqueue("pr_checks", request_id=row.request_id, cluster_id=row.cluster_id)


def open_revert(ctx: AppContext, s: Session, job: JobRow) -> None:
    """A :revert on a sync_failed request: a new request that restores the folder as it was before the plan."""
    from cmapi.core.identity.checks import Requester, initiator_facts, with_initiator
    from cmapi.core.identity.claims import Identity
    from cmapi.core.pipeline import Plan, CapacityResult, metadata_of, namespace_doc, refuse_unread_quota
    from cmapi.core.access_plan import ACCESS_PLUGINS, restored_access_facts

    repo, jobs = RequestRepo(s), JobRepo(s)
    # Locked, as watch_sync locks it: a retry's watch that holds it is writing the cluster, and the state is read once it is done.
    row = repo.get_for_update(job.request_id)
    if row.status != S.SYNC_FAILED.value or row.plugin == "adoption" or is_smoke_name(row.namespace):
        jobs.done(job)                    # an adoption (D11 step 4) and a smoke request (#765, D14) are never reverted
        return
    prev = row.plan.get("prev") or {}
    now_files, base_sha = ctx.git.read_folder(folder(row.cluster_id, row.namespace))
    if prev:  # Reverting a create only deletes the folder and sizes no quota.
        refuse_unread_quota(now_files, row.namespace, current=True)
    # A revert of a create is a delete, and a delete removes every file of the folder, at any depth (#616). A submodule cannot
    # be removed inside the folder: push_branch then finds the folder is not the plan's, and the revert ends superseded.
    listed = {} if prev else ctx.git.list_folder(folder(row.cluster_id, row.namespace), base_sha)[0]
    # Only after Git answered, and in the transaction that records the new request: an outage leaves the
    # request sync_failed, ready to be reverted again, never reverted with nothing behind it.
    by = job.payload.get("by", "worker") if job.payload else "worker"
    repo.move(row, E.REVERT, by, "revert requested")
    files: dict[str, str | None] = {p: t for p, t in prev.items()}
    for p in now_files:
        if p not in prev:
            files[p] = None
    changes = {p: ("removed" if t is None else "changed") for p, t in files.items() if now_files.get(p) != t}
    if not prev:
        removed = {p: None for p, kind in listed.items() if kind == "blob"}
        files.update(removed)
        changes = {p: "removed" for p in removed}
    if not changes:
        repo.event(row, "revert_noop", "worker", "the folder already matches the state before the plan")
        jobs.done(job)
        return
    # Reverting a create removes the folder, so it is a delete: an update would drop the quota and leave the
    # namespace on the cluster with no folder and no way to prune it.
    action = "update" if prev else "delete"
    if prev and namespace_doc(now_files) is None:
        # The revert of a delete writes the Namespace back into a folder that Git no longer holds: a create, as the rules
        # count it (approval-rules.yaml, environments.<env>.create), never a change of nothing.
        action = "create"
    # The namespace that the revert leaves in Git is the one the rules judge, as a plan's facts are its target's: its team and
    # tier (the restored Namespace, or for a delete the one Git holds), and the cluster's labels.
    labels = metadata_of(namespace_doc(prev if prev else now_files))["label"]
    # The cluster as a plan reads it (Pipeline._plan_namespace): writable, offering namespaces, and still in the environment
    # that :revert was authorized for (requests:retry on row.env). A cluster moved to another environment since is judged
    # by that environment's rules, which no role was checked against: refused, and the request stays sync_failed.
    policy = ctx.pipeline.registry.writable(row.cluster_id).policy
    if policy.environment != row.env:
        raise Problem.conflict("invalid-transition", f"{row.cluster_id} is in {policy.environment} now, not {row.env} as when "
                                                     f"{row.request_id} was planned: plan the change again")
    # A revert of a ServiceAccount request is that plugin's (story #23), offered there. Every other revert is a namespace's.
    plugin = row.plugin if row.plugin in ACCESS_PLUGINS else "namespaces"
    ctx.pipeline.check_plugin_offered(plugin, row.env)
    facts = {"plugin": plugin, "action": action, "environment": row.env, "namespace": row.namespace,
             "clusterId": row.cluster_id, "team": ctx.cfg.metadata.team_of(labels) or row.team,
             "clusterLabels": dict(policy.labels), "automated": True, "reason": "revert",
             "capacity": "fits", "capacityFresh": True, "warnings": []}
    # As sent, the worker's facts. The caller of :revert as on its own revert: its automated and its client (#815). The rules
    # decide both and the request satisfies both (ApprovalRules.decide), so a rule about a person who starts a change, or
    # about a named client, adds its approvers. Stored with the plan, so the decision that submit takes again is the same.
    starter = initiator_facts(job.payload or {})
    if starter is not None:
        facts["starterApprovalFacts"] = starter
    cap, usage, beyond, hold = CapacityResult("fits", True, None, {"source": "revert"}), None, {}, None
    findings = []
    if action != "delete":
        # What it writes back is a change of what Git holds now, sized and reviewed as any (#710). capacity-exceeded fails the
        # job as a Git outage does: the transaction is rolled back and the request stays sync_failed.
        try:
            cap, restore_facts, usage, beyond, hold = ctx.pipeline.restore_facts(row.cluster_id, row.env, row.namespace,
                                                                                 now_files, prev, session=s)
        except Problem as exc:
            if row.action == "delete" and exc.code == "validation-failed":
                # The folder to restore holds a quantity that cmapi cannot read (refuse_unread_quota). The other action that
                # a sync_failed delete offers is :retry, which queues the prune again (routers/requests.py): the recorded
                # error says so first, since the event keeps the start of it.
                raise Problem.unprocessable(exc.code, "Revert refused. :retry resumes the delete. To keep the namespace, "
                                                      "seek operator review. " + exc.detail) from exc
            raise
        facts.update(restore_facts, tier=labels.get("cmapi.net/tier"))
        # Whatever the plugin, the grants it gives back are judged as new ones, and the ServiceAccounts' keys it writes as a
        # change of them (restored_access_facts). The revert of a namespace's delete gives back every grant of the folder.
        access = restored_access_facts(ctx.pipeline, row.cluster_id, row.env, row.namespace, now_files, prev)
        facts.update(access, keyClasses=sorted({*facts["keyClasses"], *access["keyClasses"]}),
                     sensitiveKeyChanged=facts["sensitiveKeyChanged"] or access["sensitiveKeyChanged"])
        # Its findings go to the approvers, as a plan's do ("when the plan has warnings", docs/01), since the PR check passes
        # an audit finding as one the approvers saw (pr_checks). An outage of the validator fails the job as a Git outage does.
        findings = ctx.pipeline.validator.validate(prev, row.cluster_id, row.env, previous=now_files)
        facts["warnings"] = [f.message for f in findings]
    else:
        # The delete of what a create wrote, judged as Pipeline._plan_delete judges one: Git's protection labels (a protected
        # namespace is refused), and the live namespace's age, workloads and UID.
        facts.update(ctx.pipeline.delete_facts(row.cluster_id, row.namespace)[1],
                     protected=ctx.cfg.approvals.is_protected(labels))
    # In this job's transaction, which holds the request's row lock (repo.move): a second pooled session would need a spare
    # connection while it holds that lock (#696).
    requirement = ctx.pipeline._decide(facts, session=s)
    who = Identity(sub=row.requester_sub, username=by, kind="user", client_id="cmapi-worker")
    # For the original requester, sent by the worker. No identity check runs here: :revert checked its caller (#816), and the
    # person is the one the reverted request names. The record keeps the shape it had (employeeId "revert", #823).
    person = Identity(sub=row.requester_sub, username=row.requester_username, kind="user", client_id="cmapi-worker",
                      employee_id="revert")
    requester = Requester(person=person, caller=person, automated=True)
    # Submitted by whoever called :revert, with its client's owners as they were then (#807); a job from before has `by` only.
    requester = with_initiator(requester, job.payload or {})
    plan = Plan(row.cluster_id, row.namespace, row.env, action, plugin, None, files, now_files, changes, requirement,
                cap, facts, requester, findings, base_sha, reason="revert", usage=usage, warnings=facts["warnings"],
                beyond_tier=ctx.pipeline.beyond_view(facts, beyond), hold=hold)
    new = ctx.pipeline.submit(who, plan, repo, jobs, idempotency_key=None, body_fingerprint="revert:" + row.request_id,
                              justification=f"Revert of {row.request_id}")
    repo.event(row, "revert_opened", "worker", new.request_id)
    if row.action == "delete":
        # The plan's prev holds cmapi's manifests, the only text a revert can write. Every other path that the delete removed
        # (#616) is named here with the commit that still holds it, never dropped in silence.
        unrestored = sorted(set(row.plan["files"]) - set(prev))
        if unrestored:
            repo.event(row, "revert_partial", "worker",
                       f"{new.request_id} restores the manifests; {len(unrestored)} paths the delete removed are not restored, "
                       f"they are in Git at {row.base_sha[:8]}: {', '.join(unrestored)}"[:300],
                       {"paths": unrestored, "base_sha": row.base_sha})
    jobs.done(job)
