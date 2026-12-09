"""What the delivery jobs share (#286): the request's branch request, its PR, the job's log context, the apply marker, and the
end of a PR. The jobs, one external effect each (Fable's design, section 2; the arbitration, row 2):

    push_branch   approved        the request branch on the host                          jobs/push_branch.py
    open_pr       approved        the PR                                                   jobs/open_pr.py
    pr_checks     pr_open         the checks, then apply (apply mode) or merge             jobs/pr_checks.py
    apply         pr_open         apply mode: the branch's folder on the cluster, read     jobs/apply.py
    merge         pr_open,        the merge, pinned to a sha                               jobs/merge.py
                  applied, merge_failed
    merge_recheck pr_open         a read of the PR, after a merge whose outcome no read    jobs/merge.py
                                  confirmed in the merge job's attempts (#858)
    git_cleanup   a final state   close a PR, delete the branch with a lease               jobs/git_cleanup.py
    git_reconcile periodic        PRs and branches a crashed worker left                   jobs/git_reconcile.py
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Any, Iterator

from cmapi.core import kube_yaml
from cmapi.core.adoption import ADOPT_LABEL, AdoptionSettings, Staleness, cleaned, snapshot_hash, stale
from cmapi.core.clients.kube import KubeError
from cmapi.core.context import AppContext
from cmapi.core.db.models import ChangeRequestRow, JobRow, RequestEventRow
from cmapi.core.db.repo import JobRepo, RequestRepo, utcnow
from cmapi.core.git.base import BranchRequest, GitUnavailable
from cmapi.core.git.oplog import git_context
from cmapi.core.git.workspace import TRAILER_PLAN_HASH, TRAILER_REQUEST, request_branch
from cmapi.core.lifecycle import Event, State as S
from cmapi.core.ports import PrRef, PrStatus
from cmapi.core.render.manifests import NamespaceSpec, folder, plan_hash

APPLY_STARTED = "apply_started"
# Before an apply, the merge job records this before its merge PUT (#858): from then on the host may have merged, so the request
# is never failed or cancelled until a read of the PR says what happened.
MERGE_STARTED = "merge_started"
# The timeline's note when the PR's base, or the branch it merged into, is not the default branch (#818).
PR_RETARGETED = "pr_retargeted"


def spec_from(d: dict[str, Any]) -> NamespaceSpec:
    d = dict(d)
    d["expires_at"] = date.fromisoformat(d["expires_at"]) if d.get("expires_at") else None
    # A spec stored before story #23 lists the folder's ServiceAccounts and grants. The renderer keeps those files as Git
    # holds them now (core/access.py), so the lists are not read; a plan whose folder held such a file renders other text,
    # and the hash check of `rendered` refuses it rather than write a stale grant.
    for legacy in ("service_accounts", "grants", "scc_grants"):
        d.pop(legacy, None)
    return NamespaceSpec(**d)


def _line(value: Any) -> str:
    """A trailer value: one line, whatever a field holds."""
    return " ".join(str(value).split())


def title_of(row: Any) -> str:
    return f"{row.action} {row.namespace} ({row.request_id})"


def body_of(row: Any) -> str:
    req = row.requirement or {}
    return (f"Request: {row.request_id}\nPlan hash: {row.plan_hash}\nApproval: {req.get('auto') or 'approved in cmapi'}\n"
            f"Requester: {row.requester_username}\nInstance: {row.instance}")


def commit_message(row: Any) -> str:
    """The subject, the body, and the trailers that a retry, the reconciler and the history read back (Fable 2.1)."""
    req = row.requirement or {}
    return (f"{title_of(row)}\n\ncmapi request {row.request_id} on cluster {row.cluster_id}.\n\n"
            f"{TRAILER_REQUEST}: {_line(row.request_id)}\n"
            f"{TRAILER_PLAN_HASH}: {_line(row.plan_hash)}\n"
            f"Cmapi-Approval: {_line(req.get('auto') or 'approved in cmapi')}\n"
            f"Cmapi-Requester: {_line(row.requester_username)}\n"
            f"Cmapi-Instance: {_line(row.instance)}\n")


def rendered(ctx: AppContext, row: Any) -> dict[str, str | None]:
    """The plan's files, rendered again from the stored spec, and the plan hash checked (as open_pr always did)."""
    plan = row.plan
    files = plan["files"]
    if plan.get("spec"):
        spec = spec_from(plan["spec"])
        spec.request_id = row.request_id
        files = ctx.pipeline.renderer.render(spec, previous=plan["prev"])
    if plan_hash(files) != row.plan_hash:
        raise RuntimeError(f"plan hash mismatch: stored {row.plan_hash[:12]}, rendered {plan_hash(files)[:12]}")
    return files


def branch_request(ctx: AppContext, row: Any) -> BranchRequest:
    approved = row.approved_at or row.created_at or datetime.now(timezone.utc)
    return BranchRequest(row.cluster_id, row.request_id, folder(row.cluster_id, row.namespace), row.plan_hash, commit_message(row),
                         rendered(ctx, row), dict(row.plan.get("prev") or {}), approved)


def planned(row: Any) -> dict[str, str]:
    return {p: t for p, t in row.plan["files"].items() if t is not None}


# The smoke namespace's birth (#765): the UID that the API server gave the Namespace when the smoke create's create-only write
# made it, an event of that create committed before any other write. The smoke test's delete removes that object and no other.
NAMESPACE_CREATED = "namespace_created"


class SmokeRefused(Exception):
    """A smoke create whose namespace on the cluster is not the one it made: nothing is written. `made` is True when it had
    made one (a resumed delivery), so the request is past its first write."""

    def __init__(self, why: str, *, made: bool):
        super().__init__(why)
        self.made = made


def is_smoke_create(row: Any) -> bool:
    """A create that cluster-onboard's smoke step opened: its reason and its sending client are set by cmapi, never by a
    caller. A create of a smoke name that is not (one approved before D13) is never delivered as the smoke test's."""
    from cmapi.core.operations import WORKFLOWS_CLIENT
    from cmapi.ops import SMOKE_REASON

    return row.action == "create" and row.reason == SMOKE_REASON and row.requester_client == WORKFLOWS_CLIENT


def smoke_birth(repo: RequestRepo, create_id: str | None, cluster_id: str, namespace: str) -> str | None:
    """The UID that this smoke create recorded when it made this namespace, or None: no such create, another cluster or
    name, or no record of a UID. Always one create's own record, never another's under the same name (#765, the third
    review's High 2)."""
    create = repo.s.get(ChangeRequestRow, create_id) if create_id else None
    if create is None or (create.cluster_id, create.namespace) != (cluster_id, namespace) or not is_smoke_create(create):
        return None
    uid = next(((e.detail or {}).get("uid") for e in repo.events(create.request_id) if e.event == NAMESPACE_CREATED), None)
    return uid if isinstance(uid, str) and uid else None


def make_smoke_namespace(ctx: AppContext, repo: RequestRepo, client: Any, row: Any, files: dict[str, str]) -> dict[str, str]:
    """The smoke create's first write (#765): its Namespace made by a create-only POST, which the API server refuses (409)
    when the name is held, where server-side apply would take the namespace over. The UID of the answer is recorded at once,
    in its own transaction, before any other write. A resumed delivery (a :retry, or watch_sync after the merge) finds the
    record and goes on only on the object it names. Returns the folder's other files, for the caller to apply: the Namespace
    is written once, by the POST, and never applied again by its name. SmokeRefused otherwise: nothing is written over a
    namespace that this request did not make, its own whose answer was lost included, which an operator checks."""
    from cmapi.core.pipeline import namespace_doc

    children = {p: t for p, t in files.items() if not p.endswith("/namespace.yaml")}
    if not is_smoke_create(row):
        raise SmokeRefused(f"{row.request_id} takes the smoke name {row.namespace} and is not cluster-onboard's smoke test's "
                           "create; nothing applied (#765, D13)", made=False)
    birth = smoke_birth(repo, row.request_id, row.cluster_id, row.namespace)
    if birth is not None:
        live = client.get_object("Namespace", None, row.namespace)
        if ((live or {}).get("metadata") or {}).get("uid") != birth:
            raise SmokeRefused(f"{row.namespace} on the cluster is not the namespace this request made (UID {birth}); "
                               "nothing applied", made=True)
        return children
    try:
        made = client.create(namespace_doc(files))
    except KubeError as exc:
        if exc.status != 409:
            raise
        raise SmokeRefused(f"{row.namespace} exists on the cluster: this request makes its namespace with a create-only write "
                           "and found one there, another's or its own whose answer was lost; nothing applied, an operator "
                           "checks it", made=False) from exc
    uid = (made.get("metadata") or {}).get("uid")
    if made.get("metadata", {}).get("name") != row.namespace or not (isinstance(uid, str) and uid):
        raise SmokeRefused(f"the API server's answer to the create of {row.namespace} names no UID of it: whether and what it "
                           "made is not known, so nothing more is applied; an operator checks it", made=True)
    # Its own transaction, as mark_apply_started's, so a crash after it still finds the record. watch_sync's session holds the
    # request's row FOR NO KEY UPDATE (#1040): this one only inserts the event, whose foreign key check takes FOR KEY SHARE, and
    # writes no request row, so it never waits for the job's. The job's session marks the row updated.
    with ctx.db.session() as s:
        s.add(RequestEventRow(request_id=row.request_id, event=NAMESPACE_CREATED, status=row.status, by="cmapi-deliverer",
                              note=f"made {row.namespace} with a create-only write (UID {uid})", detail={"uid": uid}))
    row.updated_at = utcnow()
    return children


def pr_of(row: Any) -> PrRef:
    return PrRef(number=row.pr["number"], url=row.pr["url"], branch=row.pr["branch"], head_sha=row.pr["head"])


def mode_of(ctx: AppContext, cluster_id: str) -> str:
    return ctx.delivery.mode_for(ctx.registry.get(cluster_id).policy)


@contextmanager
def request_context(ctx: AppContext, row: Any, job: JobRow) -> Iterator[None]:
    """The fields of every git_op event a job logs for its request (Fable 6.1)."""
    pr = row.pr or {}
    with git_context(request_id=row.request_id, cluster=row.cluster_id, namespace=row.namespace,
                     branch=request_branch(row.cluster_id, row.request_id), attempt=job.attempts, pr_number=pr.get("number"),
                     platform=getattr(ctx.git, "name", None)):
        yield


def apply_started(repo: RequestRepo, row: Any) -> str | None:
    """The head of the last apply_started event: an apply has begun, so the cluster may be ahead of main."""
    heads = [(e.detail or {}).get("head") for e in repo.events(row.request_id) if e.event == APPLY_STARTED]
    return heads[-1] if heads else None


def mark_apply_started(ctx: AppContext, request_id: str, head: str) -> bool:
    """apply_started, in its own transaction, under the request's row lock (Fable 1.4): committed before the first write, so a
    crash after it still finds it, and a :cancel that takes the same lock either waits for it and then refuses, or wins first
    and this returns False. The job's own session holds no lock on the row yet, so the two cannot deadlock."""
    with ctx.db.session() as s:
        repo = RequestRepo(s)
        row = repo.get_for_update(request_id)
        if row.status not in (S.PR_OPEN.value, S.SYNC_FAILED.value):
            return False
        repo.event(row, APPLY_STARTED, "cmapi-deliverer", f"applying {head[:8]} before the merge", {"head": head})
    return True


def merge_started(repo: RequestRepo, row: Any) -> str | None:
    """The head of the merge_started event of the PR that is open now: its merge was sent before any apply, so main may hold
    the change (#858). None after a :retry from failed until the new PR's merge is sent (RequestRepo.delivery_mark)."""
    mark = repo.delivery_mark(row.request_id, MERGE_STARTED)
    return (mark.detail or {}).get("head") if mark is not None else None


def mark_merge_started(ctx: AppContext, request_id: str, head: str) -> bool:
    """merge_started, in its own transaction, under the request's row lock, before the merge PUT of a request in pr_open (#858).
    A merge whose answer is lost leaves cmapi uncertain: the host may have merged, and only a read of the PR can tell. So the
    mark is committed before the PUT, as apply_started is before the first write, and survives the attempt's rollback: a :cancel
    that takes the same lock afterwards is refused, and the worker never fails the request when the attempts run out. A :cancel
    that wins the lock first is seen here, and this returns False. One event per head: a retry of the same merge adds none.
    The job's own session holds no lock on the row yet, so the two cannot deadlock."""
    with ctx.db.session() as s:
        repo = RequestRepo(s)
        row = repo.get_for_update(request_id)
        if row.status != S.PR_OPEN.value:
            return False
        if merge_started(repo, row) != head:
            repo.event(row, MERGE_STARTED, "cmapi-bot", f"merging {head[:8]} into {ctx.git.default_branch}", {"head": head})
    return True


ADOPTION_STALE = "adoption-plan-stale"
ADOPTION_LABEL_REMOVED = "adoption-label-removed"


def adoption_stored(row: Any) -> dict[str, Any] | None:
    """The snapshot that an adoption's plan stored (the adoption design's D6a and D16), or None for any other request."""
    return (row.plan or {}).get("adoption") if row.plugin == "adoption" else None


def adoption_staleness(ctx: AppContext, row: Any) -> Staleness | None:
    """D16: read the live objects again and compare them with the plan's snapshot. None for any other request, and for an
    adoption whose objects are still the ones it read. A cluster that does not answer raises, and the job retries."""
    stored = adoption_stored(row)
    if stored is None:
        return None
    live, quotas, limits = ctx.pipeline.live_objects(row.cluster_id, row.namespace)
    consent = AdoptionSettings(label=stored.get("label") or ADOPT_LABEL, value=stored.get("value") or "true")
    return stale(stored, live, quotas, limits, consent)


def adoption_writes(ctx: AppContext, row: Any, files: dict[str, str], *, resuming: bool
                    ) -> tuple[Staleness | None, dict[str, str]]:
    """D16 at the write itself (apply mode). The live objects are read again, and each manifest carries the uid and
    resourceVersion that the plan read, so the API server refuses the write of an object that was replaced or changed after
    this read: a uid on an object that is gone is 409, another uid is 422 (immutable), another resourceVersion is 409.

    A resumed delivery (a retry after apply_started, or watch_sync after the merge) skips each object that already holds
    this request's manifest, which cmapi wrote; its live resourceVersion then stands for the plan's in the comparison. An
    object changed by anyone else fails the comparison, so cmapi never writes the old values over the new ones.
    Returns the staleness, or None and the files to write. A cluster that does not answer raises (Problem 503)."""
    stored = adoption_stored(row) or {}
    ns, quotas, limits = ctx.pipeline.live_objects(row.cluster_id, row.namespace)
    live = {("ResourceQuota", o["metadata"]["name"]): o for o in quotas}
    live.update({("LimitRange", o["metadata"]["name"]): o for o in limits})
    if ns is not None:
        live["Namespace", row.namespace] = ns
    approved = {(i["kind"], i["name"]): dict(i) for i in stored.get("identity") or []}
    skipped = [(d["kind"], d["key"]) for d in stored.get("keys") or [] if not d["kept"]]
    writes: dict[str, str] = {}
    for path, text in files.items():
        doc, = kube_yaml.load_all(text)                    # one object in each file (D8)
        key = doc["kind"], doc["metadata"]["name"]
        ident = approved.get(key)
        if not ident or not ident["uid"] or not ident["resourceVersion"]:
            return Staleness("stale", f"the plan holds no uid and resourceVersion of {key[0]} {key[1]}"), {}
        if resuming and key in live:
            current = cleaned(live[key], key[0])
            if key[0] == "Namespace":                       # D3a's decisions are the Namespace's keys
                for kind, name in skipped:
                    (current["metadata"].get("labels" if kind == "label" else "annotations") or {}).pop(name, None)
            if current == doc:
                ident["resourceVersion"] = live[key]["metadata"].get("resourceVersion", "")
                continue
        doc["metadata"].update(uid=ident["uid"], resourceVersion=ident["resourceVersion"])
        writes[path] = kube_yaml.dump(doc, sort_keys=False)
    consent = AdoptionSettings(label=stored.get("label") or ADOPT_LABEL, value=stored.get("value") or "true")
    found = stale({"identity": list(approved.values())}, ns, quotas, limits, consent)
    return found, ({} if found else writes)


def adoption_base(row: Any) -> dict[str, str]:
    """D6a, step 2: the base of an adoption's policy check is the snapshot that the approved plan stored, never a file of the
    pull request. ValueError when the stored snapshot is not the one whose digest the plan recorded."""
    stored = adoption_stored(row) or {}
    files = dict(stored.get("snapshot") or {})
    if snapshot_hash(files, stored.get("identity") or []) != stored.get("snapshotHash"):
        raise ValueError("the stored snapshot of the adoption is not the one its plan recorded")
    return files


def end_adoption(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row: Any, found: Staleness, by: str) -> None:
    """D16: a removed opt-in label cancels the request (the label is the consent); any other change since the plan fails it
    with adoption-plan-stale. cmapi never writes the old values over the new ones: the operator plans again. The PR, if one is
    open, is closed and the branch deleted."""
    if found.code == "label-removed":
        repo.event(row, ADOPTION_LABEL_REMOVED, by, found.detail[:300])
        repo.move(row, Event.CANCEL, by, f"{ADOPTION_LABEL_REMOVED}: {found.detail}"[:240], actor_is_operator=True)
    else:
        repo.event(row, ADOPTION_STALE, by, found.detail[:300])
        repo.move(row, Event.PR_FAILED, by, f"{ADOPTION_STALE}: {found.detail}"[:240])
    end_pr(ctx, repo, jobs, row, f"{ADOPTION_LABEL_REMOVED if found.code == 'label-removed' else ADOPTION_STALE}: {found.detail}")


def end_pr(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row: Any, why: str) -> None:
    """A PR that will not merge, with nothing applied: comment, close, and leave the branch to git_cleanup."""
    if row.pr and row.pr.get("number"):
        jobs.fence()
        ctx.git.close(pr_of(row), f"cmapi: {row.request_id} is {row.status}: {why}. This PR will not merge.")
        repo.event(row, "pr_closed", "worker", f"#{row.pr['number']}: {why}"[:300], {"number": row.pr["number"]})
    jobs.enqueue("git_cleanup", request_id=row.request_id, cluster_id=row.cluster_id)


def retargeted(ctx: AppContext, status: PrStatus) -> str | None:
    """Why cmapi will not merge an open PR, or None (#818). A person with write access can change the PR's base after cmapi opened
    it ("base: The name of the branch you want your changes pulled into", GitHub REST docs, Update a pull request; Gitea's
    EditPullRequest takes `base`), and the merge names no base (PUT .../merge takes commit_title, commit_message, sha and
    merge_method), so the merge would land there while the merge check, _merged and watch_sync read the default branch. cmapi
    does not set the base back: the person's change stands, and the request ends with this reason
    (docs/reviews/2026-12-02-issue-818). A base the host did not report is refused too."""
    default = ctx.git.default_branch
    if status.base == default:
        return None
    return f"the PR's base is {status.base or 'not reported by the Git host'}, not {default}: cmapi merges only into {default}"


def merged_elsewhere(ctx: AppContext, sha: str, base: str | None) -> str | None:
    """Why a merge the host reports is not on the default branch, or None when it is (#818). The default branch holding the
    merge sha is the evidence; base, the PR's base as the host reports it, names where the merge went when it does not:

    - the default branch holds sha: None, whatever the base (a branch merged on into the default branch holds it too);
    - no sha to read and the base is the default branch: None, and _merged's own gate fails it as before (#449);
    - the base is another branch: the reason, naming it;
    - the base is the default branch and the default branch does not hold sha: GitUnavailable, retried with the worker's
      backoff. The host merged into the default branch, so the read is behind it; past five attempts the worker's failure
      handling ends the job: merge_failed after an apply, and before one the request waits in pr_open for merge_recheck's
      read (#858)."""
    default = ctx.git.default_branch
    if sha:
        head = ctx.git.branch_head(default)
        if head and ctx.git.contains(head, sha):
            return None
    elif base == default:
        return None
    if base == default:
        raise GitUnavailable(f"the PR merged into {default} at {sha[:8]}, and {default} does not hold it yet")
    return f"the PR was merged into {base or 'a branch the Git host did not name'}, not into {default}"


def merged_meanwhile(ctx: AppContext, pr: PrRef) -> PrStatus | None:
    """The PR read back from the host after a step refused it or failed, and its status when it is merged; else None, and the
    step's own outcome stands (#834, #836). Neither a refusal nor an error of the merge says that nothing merged: GitHub
    answers 405 "if merge cannot be performed" (REST docs, Merge a pull request) for a PR merged already, Gitea 405 "The PR
    is already merged", and a reply lost after the merge is an error. Only the PR's own state says it. A read that fails
    raises, so the job retries, and its next attempt reads the PR first."""
    state = ctx.git.pr_status(pr)
    return state if state.state == "merged" else None


def end_merged_elsewhere(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row: Any, why: str, by: str) -> None:
    """Before any apply, a PR merged into another branch (#818): it can no longer merge into the default branch, so the request
    is failed, as for a PR closed unmerged, and may be retried. The reason goes on the PR, and the branch to git_cleanup."""
    repo.move(row, Event.PR_FAILED, by, why[:240])
    jobs.fence()
    ctx.git.comment(pr_of(row), f"cmapi: {row.request_id} is {row.status}: {why}. cmapi records only a merge into "
                                f"{ctx.git.default_branch}; the request may be retried.")
    jobs.enqueue("git_cleanup", request_id=row.request_id, cluster_id=row.cluster_id)
