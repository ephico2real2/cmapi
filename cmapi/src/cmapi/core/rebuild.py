"""Rebuilding a request from its bot branch after a database restore (#762; docs/01, "Database recovery").

docs/01: after a restore "a reconcile job rebuilds requests already in Git (pr_open and later) from the bot's branches and PR
bodies, which carry the request ID and plan hash". A rebuilt row is a request made from text in Git, and anyone who can push
a branch named cmapi/<cluster>/<requestId> can write that text. Git's author and committer are what the client wrote
(git-commit(1): "This name has no effect on authentication"), and the bot does not sign its commits, so GitHub's verification
of them reads "unsigned". Nothing in Git proves who pushed the branch. So the rebuild does four things:

1. It shows that the head has exactly the shape of the bot's commit for this request (`verify`). That means one parent on
   main, the bot's name and email as author and committer with one date, and the trailers the bot writes: this request, this
   instance and one plan hash. The subject must be the bot's, the changes must sit inside one namespace folder, and the plan
   hash computed again from the files must equal the trailer's and the one the PR body states. Anything else is reported and
   never rebuilt.
2. It never takes the approval from Git. docs/01, "Approval of record": "cmapi records every approval; Git reviews carry no
   authority". The approvals were lost with the database and Git holds no proof of them, so the row lands in
   pending_approval with no approval. Today's rules decide it again with at least one approver, no auto-approval and no
   self-approval (ApprovalRules, the fact `rebuilt`). Once approved it goes on as any request does: push_branch adopts the
   same branch and open_pr the same PR.
3. It holds the files to what a request can write (Pipeline.check_rebuilt). The plan hash says that the trailer names
   these files, and nothing about what they are, so they take the checks a request's body takes and must be the files the
   renderer gives for the values they state. A branch that fails is reported with the outcome `refused`.
4. In apply mode it rebuilds a create or a change only when the cluster holds none of it (check_not_applied, #813). A request
   lost after its apply has its change on the cluster and not in main, and a rejection must not leave it there: it is
   reported with the outcome `cluster-ahead`, and a person decides.

The decision record and its sources: docs/reviews/2026-12-01-issue-762/README.md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import quote

from sqlalchemy.orm import Session

from cmapi.core import kube_yaml
from cmapi.core.db.models import ChangeRequestRow
from cmapi.core.db.repo import REQUEST_ID, AuditRepo, JobRepo, RequestRepo, fingerprint
from cmapi.core.errors import Problem
from cmapi.core.git.base import CommitRecord, HostGitProvider, NotUtf8
from cmapi.core.git.workspace import TRAILER_PLAN_HASH, TRAILER_REQUEST, request_branch
from cmapi.core.identity.claims import Identity
from cmapi.core.ports import PrRef
from cmapi.core.render.manifests import folder, plan_hash

TRAILER_INSTANCE = "Cmapi-Instance"
TRAILER_REQUESTER = "Cmapi-Requester"
TRAILER_APPROVAL = "Cmapi-Approval"
# The subject the bot writes (jobs/delivery.py, title_of): "<action> <namespace> (<requestId>)".
_SUBJECT = re.compile(r"(?P<action>create|update|delete|adopt) (?P<ns>[a-z0-9]([-a-z0-9]*[a-z0-9])?) \((?P<rid>\S+)\)")
# The line the bot writes in the PR body (jobs/delivery.py, body_of).
_BODY_HASH = re.compile(r"^Plan hash: (\S+)$", re.MULTILINE)


class NotRebuilt(Exception):
    """A branch the reconcile operation reports and does not rebuild. `outcome` names the case in the report. `failed` is
    False for a case that needs nobody (merged already, or moved on in Git): the step is then Skipped, not Failed."""

    def __init__(self, outcome: str, reason: str, *, failed: bool = True):
        super().__init__(reason)
        self.outcome, self.reason, self.failed = outcome, reason, failed


@dataclass(frozen=True)
class Proven:
    """What a bot commit that passed `verify` says, to plan the request again from."""
    namespace: str
    action: str
    files: dict[str, str | None]                 # the plan's files: the folder at the head, and None for each path it removes
    prev: dict[str, str]                         # the folder at the parent, which main still holds
    base: str                                    # the parent
    head: str
    plan_hash: str
    named_requester: str | None
    approval: str | None


def _one(record: CommitRecord, key: str) -> str | None:
    values = record.trailers.get(key, ())
    return values[0] if len(values) == 1 else None


def verify(git: HostGitProvider, record: CommitRecord, *, cluster_id: str, request_id: str, instance: str,
           bot: tuple[str, str], pr: PrRef | None) -> Proven:
    """The head of cmapi/<cluster_id>/<request_id> as the bot's commit for that request, or NotRebuilt with the first check
    it fails. The checks read only what the commit and the PR say, and what main holds now."""
    def foreign(why: str) -> NotRebuilt:
        return NotRebuilt("not-the-bot", f"{record.sha[:8]} is not the bot's commit for {request_id}: {why}")

    if len(record.parents) != 1:
        raise foreign(f"it has {len(record.parents)} parents, and the bot's commit has one")
    people = {f"{n} <{e}>" for n, e in (record.author, record.committer) if (n, e) != tuple(bot)}
    if people:
        raise foreign(f"it was written by {', '.join(sorted(people))}, and the bot writes as {bot[0]} <{bot[1]}>")
    if record.author_time != record.committer_time:
        raise foreign("its author and committer dates differ, and the bot dates both with the approval")
    stated = _one(record, TRAILER_PLAN_HASH)
    if _one(record, TRAILER_REQUEST) != request_id or stated is None or _one(record, TRAILER_INSTANCE) != instance:
        raise foreign(f"its trailers do not name this request, one plan hash and the instance {instance} as the bot's do")
    named = _one(record, TRAILER_REQUESTER)
    if not named:
        # The bot names one requester in every commit (jobs/delivery.py, commit_message). With none, or two, nobody would be
        # kept from deciding the request as its requester (ApprovalLedger.named_requester).
        raise foreign(f"its trailers do not name one requester ({TRAILER_REQUESTER}) as the bot's do")
    subject = _SUBJECT.fullmatch(record.subject)
    if subject is None or subject["rid"] != request_id:
        raise foreign(f"its subject {record.subject[:80]!r} is not the bot's for {request_id}")
    if subject["action"] == "adopt":
        raise NotRebuilt("adoption", f"{request_id} is an adoption: the live objects it read are not in Git, so it is not "
                                     "rebuilt. Adopt the namespace again")
    ns = subject["ns"]
    base = folder(cluster_id, ns)
    outside = sorted(p for p in record.changed if not p.startswith(base))
    if outside or not record.changed:
        raise foreign(f"it changes {outside[:3] or 'nothing'}, outside the folder {base}")
    if pr is not None:
        if pr.head_sha != record.sha:
            raise NotRebuilt("pr-moved", f"PR #{pr.number} is on {pr.head_sha[:8]}, not on the branch's head {record.sha[:8]}")
        said = _BODY_HASH.findall(pr.body or "")
        if said != [stated]:
            raise NotRebuilt("hash-mismatch", f"PR #{pr.number}'s body states the plan hash {said[0][:12] if said else 'none'}, "
                                              f"not {stated[:12]} as the commit's trailer does")
    parent = record.parents[0]
    try:
        at_head, _ = git.read_folder(base, record.sha)
        prev, _ = git.read_folder(base, parent)
    except NotUtf8 as exc:
        raise foreign(f"its folder holds a path a plan cannot carry: {exc}") from exc
    removed = {p for p, status in record.changed.items() if status == "D"}
    unread = sorted(p for p in record.changed if p not in removed and p not in at_head)
    if unread:
        raise foreign(f"it writes {unread[:3]}, which are not manifests of the folder")
    files: dict[str, str | None] = {**at_head, **dict.fromkeys(removed)}
    computed = plan_hash(files)
    if computed != stated:
        raise NotRebuilt("hash-mismatch", f"the files on the branch hash to {computed[:12]}, not to the plan hash {stated[:12]} "
                                          "that the commit states")
    from cmapi.core.pipeline import namespace_doc

    action = "delete" if not at_head else "create" if namespace_doc(prev) is None else "update"
    if action != "delete" and namespace_doc(at_head) is None:
        raise foreign("the folder at its head holds no Namespace")
    if action != subject["action"]:
        raise foreign(f"its subject says {subject['action']}, and its files are a {action}")
    # Main now: a change merged already needs no request, and one whose folder moved on would end superseded.
    now, main = git.read_folder(base)
    if git.contains(main, record.sha):
        raise NotRebuilt("merged", f"{record.sha[:8]} is in {git.default_branch} already: there is nothing to deliver",
                         failed=False)
    if not git.contains(main, parent):
        raise foreign(f"its parent {parent[:8]} is not on {git.default_branch}")
    if now != prev:
        raise NotRebuilt("superseded", f"the folder on {git.default_branch} at {main[:8]} changed since the commit's parent: the "
                                       "request would end superseded. Ask for the change again", failed=False)
    return Proven(ns, action, files, prev, parent, record.sha, stated, named, _one(record, TRAILER_APPROVAL))


def _shown(value: Any) -> str:
    return "absent" if value is None else repr(value)


def _foreign_object(files: Mapping[str, str | None], namespace: str) -> str | None:
    """The first document of a branch's folder that is not an object a request for `namespace` writes, or None.

    check_not_applied reads the cluster before Pipeline.check_rebuilt has held the branch's files to the renderer's, so
    whoever pushed the branch chose every kind and name in them. The reader builds a GET path from the kind and the name
    with no escaping (core/clients/kube.py, get_object), and httpx removes dot segments and reads a "?" as the start of the
    query. A name such as "a/../../../kube-system" or "a?resourceVersion=0" would send the reader's token to another path,
    or to the watch cache that #753 B4 rules out. And an object that the reader cannot read, or one in another namespace,
    would be reported as `cluster-ahead`, whose note says to merge the PR. So each document must be what the renderer
    always gives (core/render/manifests.py):

    - a kind the renderer writes (plan_read._ORDER);
    - for a namespaced object, the request's own namespace in metadata.namespace, or none there;
    - for a kind the reader gets by name, a name that is one URL path segment as it is written: only the characters that
      RFC 3986 section 2.3 leaves unescaped, and not "." or "..". Kubernetes holds a ResourceQuota's and a LimitRange's
      name to a DNS subdomain (kubernetes v1.31.0 pkg/apis/core/validation/validation.go, NameIsDNSSubdomain), which is
      within that. A ServiceAccount or a RoleBinding is found in a list of the namespace (jobs/watch_sync.py, _LISTED), so
      its name reaches no path, and a RoleBinding's may hold any character but "/" and "%" (ValidateRBACName)."""
    from cmapi.core.plan_read import _ORDER
    from cmapi.jobs.watch_sync import _LISTED

    for path in sorted(files):
        text = files[path]
        if not text or not path.endswith(".yaml"):
            continue
        for doc in kube_yaml.load_all(text):
            kind, meta = doc.get("kind"), doc.get("metadata")
            name = meta.get("name") if isinstance(meta, dict) else None
            if (isinstance(kind, str) and kind in _ORDER and isinstance(name, str) and name
                    and (kind == "Namespace" or (meta.get("namespace") or namespace) == namespace)
                    and (kind in _LISTED or (name not in (".", "..") and quote(name, safe="") == name))):
                continue
            return f"{str(kind)[:40]}/{str(name)[:80]} in {path.rsplit('/', 1)[-1][:80]}"
    return None


def check_not_applied(ctx: Any, cluster_id: str, proven: Proven, *, request_id: str, pr: PrRef | None) -> None:
    """NotRebuilt (`cluster-ahead`) when the cluster may hold any of the branch's change (#813). In apply mode a create or a
    change is applied before its PR merges (docs/02, Git delivery, #286), so a request lost in applied, merge_failed, or
    sync_failed after its apply started has its change on the cluster and not in main. Rebuilt into pending_approval, a
    rejection, a cancel or the approval timeout would release the namespace with the cluster ahead of Git, which #286 allows
    no event to do from applied or merge_failed (core/lifecycle.py). Its approval cannot be taken from Git, nor from the cluster (D1 of the #762
    record), so it is reported and a person decides. Argo CD and gitops modes, and every delete, merge first: their branch
    was never delivered, and nothing is read. The decision and its sources: docs/reviews/2026-12-01-issue-813/README.md.

    The read is the one that ends a request (core/plan_read.py), live from the API server (#753 B4), against what main holds.
    Any way the cluster is not main is reported, since the read cannot tell a part of the change from other drift. A cluster
    that cannot be read raises, and the operations engine tries the step again.

    A branch that holds a document no request writes is refused before the read (`refused`, _foreign_object): the reader is
    never sent for an object that whoever pushed the branch named."""
    from cmapi.core.plan_read import read_unapplied
    from cmapi.jobs.delivery import mode_of
    from cmapi.jobs.watch_sync import _live, _rules

    if proven.action == "delete" or mode_of(ctx, cluster_id) != "apply":
        return
    foreign = _foreign_object(proven.files, proven.namespace)
    if foreign is not None:
        raise NotRebuilt("refused", f"{request_id} is not rebuilt: validation-failed: its branch holds {foreign}, which is "
                                    f"not an object that a request for {proven.namespace} writes, so the cluster was not "
                                    "read for it. Ask for the change again")
    found = read_unapplied(_live(ctx.registry.cache(cluster_id).client), proven.namespace, proven.files, proven.prev,
                           **_rules(ctx))
    if found.ok:
        return
    main = ctx.git.default_branch
    shown = "; ".join(f"{d.object} {d.field}".rstrip() + f": {main} {_shown(d.plan)}, live {_shown(d.live)}"
                      for d in found.differences[:3])
    more = len(found.differences) - 3
    if more > 0:
        shown += f"; and {more} more"
    where = f"PR #{pr.number}" if pr is not None else f"the branch at {proven.head[:8]}"
    raise NotRebuilt("cluster-ahead", f"{request_id} is not rebuilt: the cluster is not what {main} holds for {proven.namespace}, "
                                      f"so it may hold the change that apply mode applies before the merge ({shown}). Rebuilt "
                                      f"for approval, a rejection would leave the cluster ahead of Git. Merge {where} by the "
                                      f"break-glass path, or put the cluster back to what {main} holds and run reconcile again")


def rebuild(ctx: Any, s: Session, *, starter: Identity, actor: Identity, cluster_id: str, branch: str, request_id: str,
            key: str, operation_id: str) -> ChangeRequestRow:
    """The request of a bot branch that the database lacks, back in pending_approval under its own ID, or NotRebuilt."""
    if not REQUEST_ID.fullmatch(request_id) or branch != request_branch(cluster_id, request_id):
        raise NotRebuilt("layout", f"{branch} is not cmapi/<cluster>/<requestId>, the branch the bot writes")
    git = ctx.git
    head = git.branch_head(branch)
    if head is None:
        raise NotRebuilt("gone", f"{branch} is gone: there is nothing to rebuild from", failed=False)
    try:
        record, bot = git.commit_record(head), git.bot_author()
    except NotImplementedError as exc:
        raise NotRebuilt("unreadable", f"{exc}: {branch} is reported and not rebuilt") from exc
    pr = git.find_pr(branch)
    proven = verify(git, record, cluster_id=cluster_id, request_id=request_id, instance=ctx.cfg.name, bot=bot, pr=pr)
    repo = RequestRepo(s)
    holder = repo.open_for(cluster_id, proven.namespace)
    if holder is not None:
        raise NotRebuilt("namespace-held", f"{holder.request_id} ({holder.status}) holds {proven.namespace} now, so {request_id} "
                                           "cannot take it back. Decide which change stands, then ask for the other again")
    check_not_applied(ctx, cluster_id, proven, request_id=request_id, pr=pr)
    evidence = {"branch": branch, "head": proven.head, "base": proven.base,
                "pr": {"number": pr.number, "url": pr.url} if pr is not None else None,
                "requester": proven.named_requester, "approval": proven.approval, "operationId": operation_id}
    try:
        plan = ctx.pipeline.plan_rebuild(starter, actor, cluster_id, proven.namespace, action=proven.action,
                                         request_id=request_id, files=proven.files, prev=proven.prev, base_sha=proven.base,
                                         rebuilt=evidence, session=s)
    except Problem as exc:
        if exc.status >= 500:
            raise                         # the cluster, the validator or Git did not answer: the step is tried again
        # What a request for the same change would be refused for today: the same answer at each try, so it is reported.
        raise NotRebuilt("refused", f"{request_id} is not rebuilt: {branch} is refused as a request for the same change would "
                                    f"be ({exc.status} {exc.code}: {exc.detail})") from exc
    row = ctx.pipeline.submit(actor, plan, repo, JobRepo(s), idempotency_key=key, body_fingerprint=fingerprint({"operation": key}),
                              justification=f"Rebuilt from {branch} by operation {operation_id} after a database restore",
                              request_id=request_id)
    if row.plan_hash != proven.plan_hash:
        # submit hashes the files it stores: the same files, so the same hash. Anything else is a bug, and nothing is kept.
        raise RuntimeError(f"{request_id}: stored plan hash {row.plan_hash[:12]} is not Git's {proven.plan_hash[:12]}")
    detail = {k: v for k, v in evidence.items() if v is not None}
    repo.event(row, "rebuilt", actor.username, f"rebuilt from {branch} at {proven.head[:8]}; its approval is asked for again",
               detail)
    AuditRepo(s).record(starter, "request.rebuild", request_id, detail)
    return row


def outcome_of(row: ChangeRequestRow) -> Mapping[str, Any]:
    return {"outcome": "rebuilt", "requestId": row.request_id, "status": row.status, "planHash": row.plan_hash}
