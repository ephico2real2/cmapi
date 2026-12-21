"""watch_sync: the request is merged. Deliver (apply mode), wait for Argo CD (argocd mode), or wait for whatever
applies Git main (gitops mode, #751), then confirm by a read of the full plan; a delete stops in awaiting_prune.
Re-enqueues itself every poll interval until synced, or sync_failed after the timeout; a gitops change whose only
differences are objects its deliverer did not prune goes to awaiting_prune instead. prune: in apply mode an operator
confirmed, so remove the namespace; in every mode, confirm by a read that what the plan removes is gone."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from cmapi.core.clients.kube import BadResponse, ClusterUnreachable, KubeError, uid_of
from cmapi.core.context import AppContext
from cmapi.core.db.models import JobRow
from cmapi.core.db.repo import JobRepo, RequestRepo
from cmapi.core.errors import Problem
from cmapi.core.git.base import GitUnavailable, as_plan
from cmapi.core.lifecycle import Event as E, State as S
from cmapi.core.naming import is_smoke_name
from cmapi.core.observability import LEAD_TIME, log
from cmapi.core.render.manifests import folder
from cmapi.core.sync import (KIND_NOT_WRITTEN, ApplyDelivery, ApplyRefused, ArgoCdSignal, PlanRead, PruneRefused, Unreadable,
                             application_name, check_plan, check_readable, confirmed_by_read, deliverer_signal, not_synced,
                             read_plan, set_aside_names, unwritten_set_aside, written_documents_match)
from cmapi.jobs.delivery import ADOPTION_STALE, SmokeRefused, adoption_stored, adoption_writes, make_smoke_namespace, smoke_birth


def _deliverer(ctx: AppContext, cluster_id: str):
    """The write identity for apply delivery: the cluster's deliverer Secret when one is mounted at
    /etc/cmapi/deliverer/<clusterId>, else the worker's own ServiceAccount, which writes the hub alone (_hub_deliverer)."""
    from pathlib import Path

    from cmapi.core.clients.kube import KubeClient
    from cmapi.core.clients.trust import require_https

    if ctx.deliverer_factory is not None:
        return ctx.deliverer_factory(cluster_id)
    s = ctx.settings
    secret_dir = Path(f"/etc/cmapi/deliverer/{cluster_id}")
    if (secret_dir / "token").exists():
        api_url = (secret_dir / "apiUrl").read_text().strip()
        require_https(api_url, str(secret_dir / "apiUrl"))
        ca = secret_dir / "ca.crt"
        return KubeClient(cluster_id, api_url, (secret_dir / "token").read_text().strip(),
                          str(ca) if ca.exists() else None)
    if s.kube_token_file.exists():
        require_https(s.kube_api_url, "CMAPI_KUBE_API_URL")
        return _hub_deliverer(ctx, cluster_id)
    raise RuntimeError(f"no deliverer credential for {cluster_id}")


def _kube_system_uid(client) -> str | None:
    """The cluster's identity: the uid of its kube-system namespace, or None when the answer holds none."""
    meta = (client.get_object("Namespace", None, "kube-system") or {}).get("metadata")
    uid = meta.get("uid") if isinstance(meta, dict) else None
    return uid if isinstance(uid, str) and uid else None


def _hub_deliverer(ctx: AppContext, cluster_id: str):
    """The worker's own ServiceAccount, for a cluster with no deliverer Secret, and only when that cluster is the hub (#983).

    The identity reaches one cluster, the one the worker runs on: "pods may reference kubernetes.default.svc as a DNS name for
    the local API server" (Kubernetes, "Accessing the Kubernetes API from a Pod", fetched 2026-12-05). Before #983 it wrote
    every cluster in apply mode that had no Secret, so a second cluster's request landed on the hub. The cluster's own reader
    shows which cluster it is: the uid of its kube-system namespace, the cluster id KEP-2149 recommends ("A recommended option
    that meets these broad restrictions is a cluster's kube-system.uuid", sig-multicluster ClusterId, fetched 2026-12-05).
    No other cluster has it ("Kubernetes UIDs are universally unique identifiers (also known as UUIDs)", Kubernetes, "Object
    Names and IDs"), and it lasts as long as the cluster: NamespaceLifecycle "prevents deletion of three system reserved
    namespaces default, kube-system, kube-public".

    The reader is read first. One that is not connected, or does not answer, raises ClusterUnreachable before the hub client
    exists: a wait, never a write. A reader that reads another cluster, or no uid, is refused as a cluster with no deliverer
    credential, and the hub client is closed. Both uids are read on every call, never cached: an import Secret can point the
    same cluster id at another cluster, and a kept answer would then write that cluster's requests on the hub.

    A reader in the `insecure` mode (instance.clusterTLS) is refused before any read: it authenticates no server, the hub's
    uid is no secret, and whoever answers on that connection could say it. The issuer's TokenRequest refuses the same mode
    for the same reason (plugins/sa_tokens)."""
    from cmapi.core.clients.kube import KubeClient

    s = ctx.settings
    st = ctx.registry.get(cluster_id)
    reader = st.client                  # once: `_set` or the relist may clear it between a check and a use (#402)
    if reader is None:
        raise ClusterUnreachable(f"{cluster_id} is {st.status}: the worker's own ServiceAccount writes only the hub, and "
                                 f"only {cluster_id}'s reader can show that it is the hub")
    if getattr(reader, "verified", False) is not True:
        log.warning("hub_deliverer_refused", cluster_id=cluster_id, reason="cluster TLS is not verified")
        raise RuntimeError(f"no deliverer credential for {cluster_id}: the worker's own ServiceAccount writes only the hub, "
                           f"and {cluster_id} is read with insecure: \"true\", which cannot show that it is the hub; mount "
                           f"its deliverer Secret at /etc/cmapi/deliverer/{cluster_id}")
    target = _kube_system_uid(reader)
    hub = KubeClient(cluster_id, s.kube_api_url, s.kube_token_file.read_text().strip(),
                     str(s.kube_ca_file) if s.kube_ca_file.exists() else None)
    try:
        ours = _kube_system_uid(hub)
        if target is None or target != ours:
            log.warning("hub_deliverer_refused", cluster_id=cluster_id, cluster_uid=target, hub_uid=ours)
            raise RuntimeError(f"no deliverer credential for {cluster_id}: the worker's own ServiceAccount writes only the "
                               f"hub, and {cluster_id}'s reader does not read the hub's kube-system namespace; mount its "
                               f"deliverer Secret at /etc/cmapi/deliverer/{cluster_id}")
    except BaseException:
        hub.close()
        raise
    return hub


def _mode(ctx: AppContext, cluster_id: str) -> str:
    return ctx.delivery.mode_for(ctx.registry.get(cluster_id).policy)


def _managed(obj: dict | None) -> bool:
    return ((obj or {}).get("metadata", {}).get("labels") or {}).get("cmapi.net/managed") == "true"


# Who a move is recorded by, in each mode.
ACTOR = {"apply": "cmapi-deliverer", "argocd": "argocd", "gitops": "gitops"}


# The kinds the reader may list in a namespace but not get (deploy/manifests/environments/crc/reader, #748, #1165).
_LISTED = ("ServiceAccount", "RoleBinding", "Pod", "PersistentVolumeClaim")


def _live(reader):
    """read_plan's Getter on the cluster's reader: every object read live from the API server, never from the watch cache
    (#753 B4; the owner, 2026-12-01). A watch that missed an event serves the old object until its next relist, so a cache
    hit could confirm a cluster that no longer matches the plan. A get or list with no resourceVersion is "Most Recent":
    "The returned data must be consistent" (Kubernetes, API concepts, "Semantics for get and list").

    A read of one object that fails is Unreadable, never an absence; a cluster that cannot be read raises ClusterUnreachable,
    a wait (#751, D2)."""
    def get(kind: str, ns: str | None, name: str):
        try:
            if kind in _LISTED:
                # One list of the namespace, unpaged: without `limit` the API server answers in one response.
                return next((o for o in reader.list(kind, namespace=ns)["items"]
                             if (o.get("metadata") or {}).get("name") == name), None)
            return reader.get_object(kind, ns, name)
        except (KubeError, BadResponse, KeyError) as exc:       # KeyError: a kind the reader has no path for (RESOURCES)
            raise Unreadable(str(exc) or type(exc).__name__) from exc
    return get


def _rules(ctx: AppContext) -> dict:
    """read_plan's skip rules from this instance's files: liveOnlyKeys (metadata-keys.yaml) and the D3 skip prefixes
    (adoption.yaml)."""
    return {"live_only": ctx.cfg.metadata.live_only, "skip_prefixes": ctx.cfg.adoption.skip_prefixes}


def _reader_cache(ctx: AppContext, cluster_id: str):
    """The watch cache, whose `client` is the cluster's reader; a cluster whose import is not connected is something to wait
    for, not a job failure."""
    try:
        return ctx.registry.cache(cluster_id)
    except Problem as exc:
        raise _NotYet(exc.detail) from exc


@dataclass(frozen=True)
class _Scope:
    """What one apply-mode attempt after the merge delivers (_apply_scope)."""
    files: dict[str, str]           # the folder it applies, and its read confirms
    previous: dict[str, str]        # the folder its prune and its read compare with
    left: list[str]                 # the objects set aside, neither written nor deleted, by name (set_aside_names)
    revision: str | None            # the Git revision of `files`, for the note of `applied`


def _retry_asked(repo: RequestRepo, row) -> bool:
    """Whether a person :retry'd the request since it last became sync_failed. Every way into sync_failed is SYNC_TIMEOUT
    (core/lifecycle.py), and :retry records RETRY. The watch that the merge queued can still be waiting when another job of the
    request spends its attempts and moves it to sync_failed (worker.py _record_failure): it reads main as the first attempt
    does, until a person decides (#1040's review). A :retry while it waits is queued onto it (uq_jobs_pending), so the decision
    is read from the events, not from the job."""
    return (row.status == S.SYNC_FAILED.value
            and repo.last_event(row.request_id, (E.RETRY.value, E.SYNC_TIMEOUT.value)) == E.RETRY.value)


def _apply_scope(ctx: AppContext, row, files: dict[str, str], previous: dict[str, str], after_retry: bool) -> _Scope | None:
    """What apply mode delivers after the merge, or None when Git main's folder is not the approved plan.

    The first attempt delivers the plan as approved, and main must hold it exactly. A plan that writes or removes an object
    that cmapi does not write is refused before the first write (#924), and on this path main already holds the plan, so the
    request stays sync_failed with the namespace's lock. A :retry (`after_retry`, _retry_asked) is its way out (#949; docs/01,
    sync_failed: "synced (:retry re-watches the sync)"):

    - Main may differ from the plan only by such objects taken out (written_documents_match), as a person does in Git after
      the refusal. Then the approved plan with them set aside is applied, in the plan's order: never main's text, so exactly
      the approved objects that cmapi writes reach the API server. Any other difference is still a change that no request
      made, refused as before.
    - Such objects are set aside from the previous folder too, so one that the plan removes is neither deleted nor refused,
      and the read does not wait for its absence. cmapi's prune deletes only the objects of the kinds it writes that the
      previous folder holds and the delivered folder does not, as kubectl's `--prune-allowlist` limits `--prune` ("Delete
      previously applied objects that are not in the set passed to the current invocation") to the kinds it names
      (Kubernetes, "Declarative Management of Kubernetes Objects Using Configuration Files",
      https://kubernetes.io/docs/tasks/manage-kubernetes-objects/declarative-config/, fetched 2026-12-08). The note of
      `applied` names each one set aside, and the revision of main that was read.

    A main that still holds such a document is the plan exactly, and check_plan refuses it again with kind-not-written."""
    main: dict[str, str] | None = None
    head: str | None = None

    def same() -> bool:
        nonlocal main, head
        main, head = ctx.git.read_folder(folder(row.cluster_id, row.namespace))
        return main == files

    # A folder that holds a name or text that is not UTF-8 is never the plan's: as_plan reads it as False (#626).
    exact = as_plan(same)
    if not after_retry:
        return _Scope(files, previous, [], row.merge_sha) if exact else None
    if exact:
        delivered, revision = files, row.merge_sha
    elif main is not None and written_documents_match(main, files):
        delivered, revision = unwritten_set_aside(files), head
    else:
        return None
    return _Scope(delivered, unwritten_set_aside(previous), set_aside_names(row.namespace, files, previous), revision)


def _left_note(left: list[str]) -> str:
    """The objects that a :retry set aside (_apply_scope), for the note of `applied`: every one, as the operator acts on each
    (request_events.note is text, as _await_prune's)."""
    if not left:
        return ""
    return (f"; left as they are on the cluster, neither written nor deleted, of a kind that cmapi does not write "
            f"({KIND_NOT_WRITTEN}): {', '.join(left)}")


def watch_sync(ctx: AppContext, s: Session, job: JobRow) -> None:
    repo, jobs = RequestRepo(s), JobRepo(s)
    # Locked until this job's transaction ends, so the request's state cannot move under its write: a :revert (open_revert)
    # or a :retry waits for this watch to record what it did, and a revert committed first ends it here (#1040's review).
    # FOR NO KEY UPDATE: make_smoke_namespace records the smoke namespace's birth in its own transaction under this lock (#765).
    row = repo.get_for_update(job.request_id, no_key=True)
    if row.status not in (S.MERGED.value, S.SYNC_FAILED.value):
        jobs.done(job)
        return
    # A :retry restarts the clock; the merge time would leave it one attempt.
    retried = (job.payload or {}).get("since")
    since = datetime.fromisoformat(retried) if retried else (row.merged_at or row.updated_at or datetime.now(timezone.utc))
    waited = (datetime.now(timezone.utc) - since).total_seconds()
    files = {p: t for p, t in row.plan["files"].items() if t is not None}
    previous = row.plan.get("prev") or {}
    mode = _mode(ctx, row.cluster_id)
    if row.action == "delete":
        if row.status == S.MERGED.value:
            note = ("waiting for the deliverer to remove the namespace; a read of its absence ends the request, and a "
                    "deliverer that does not prune waits for an operator to remove it" if mode == "gitops"
                    else "Prune=confirm: waiting for an operator to confirm the prune")
            repo.move(row, E.PRUNE_PENDING, ACTOR[mode], note)
        jobs.done(job)
        if mode in ("argocd", "gitops"):
            # The confirmation happens in the deliverer, with no call to cmapi: only a watch of the namespace ends the request.
            jobs.enqueue("prune", request_id=row.request_id, cluster_id=row.cluster_id, delay=ctx.delivery.poll_seconds)
        return
    try:
        if mode == "apply":
            # Each stored file first, so that one the reader refuses (a plan stored before #1048) is a refusal that names it.
            check_readable(files, previous)
            scope = _apply_scope(ctx, row, files, previous, _retry_asked(repo, row))
            if scope is None:
                return _refuse(repo, jobs, row, job, "Git main's folder differs from the approved plan; nothing applied")
            files, previous = scope.files, scope.previous       # what this attempt applies, prunes and reads (#949)
            d = ApplyDelivery(_deliverer(ctx, row.cluster_id))
            writes = files
            if adoption_stored(row) is not None:
                # An approved adoption writes only the objects its plan read, unchanged since but by cmapi's own write
                # (story #26, D16); a namespace that is gone, or managed by another write, is refused too.
                try:
                    found, writes = adoption_writes(ctx, row, files, resuming=True)
                except Problem as exc:                    # live_objects: the cluster did not answer
                    raise ClusterUnreachable(exc.detail) from exc
                if found is not None:
                    return _refuse(repo, jobs, row, job, f"{ADOPTION_STALE}: {found.detail}; nothing applied")
            else:
                live = d.client.get_object("Namespace", None, row.namespace)
                if live is not None and not _managed(live):
                    # The plan-time check is hours old by now. Server-side apply with force would take it over.
                    return _refuse(repo, jobs, row, job, f"{row.namespace} exists on the cluster and cmapi does not manage it; nothing applied")
            # check_plan (#924), then every request of the apply built, none sent (#1048's review).
            delivery_writes = writes
            if is_smoke_name(row.namespace):
                check_plan(row.namespace, writes, files, previous)
                # The Namespace is created once by POST; build only its children's PATCHes before that write.
                delivery_writes = {p: t for p, t in writes.items() if not p.endswith("/namespace.yaml")}
            prepared = d.prepare(row.namespace, delivery_writes, files, previous)
            jobs.fence()
            if is_smoke_name(row.namespace):
                make_smoke_namespace(ctx, repo, d.client, row, writes)   # its first write, create-only (#765)
            n, _ = d.deliver(prepared)
            repo.event(row, "applied", "cmapi-deliverer",
                       f"server-side applied {n} objects from Git {scope.revision[:8] if scope.revision else 'main'}"
                       f"{_left_note(scope.left)}")
        elif mode == "gitops":
            # Whatever applies the folder applies main: a folder that is not the plan cannot reach the cluster as approved,
            # so a later change of it is refused at once, as in argocd mode (#751, D3 step 1; D7).
            if not as_plan(lambda: ctx.git.read_folder(folder(row.cluster_id, row.namespace))[0] == files):
                return _refuse(repo, jobs, row, job, "Git main's folder differs from the approved plan")
        else:
            # Three things must hold before a read can confirm: Git main still carries the approved plan (a later
            # change to the folder is a new request, not this one), Argo CD has compared a revision at or after the
            # merge (status.sync.revision is the head of main, so a later merge moves it), and this folder's own objects
            # are Synced (the Application's status covers every namespace, so a neighbour's pending prune says nothing).
            if not as_plan(lambda: ctx.git.read_folder(folder(row.cluster_id, row.namespace))[0] == files):
                return _refuse(repo, jobs, row, job, "Git main's folder differs from the approved plan")
            st = ctx.registry.get(row.cluster_id)
            reader = st.client                  # once: `_set` or the relist may clear it between a check and a use (#402)
            if reader is None:
                raise ClusterUnreachable(f"{row.cluster_id} is {st.status}")
            app = ArgoCdSignal(reader, ctx.delivery.argocd_namespace,
                               application_name(ctx.delivery.argocd_root_application, row.cluster_id, row.namespace)).status(row.cluster_id)
            observed = app.revisions or (frozenset({app.revision}) if app.revision else frozenset())
            repo.event(row, "argocd", "argocd", f"{app.sync} {app.health} at {','.join(sorted(r[:8] for r in observed)) or '?'}")
            # A merged request with no merge sha has nothing to compare: it fails closed, not open.
            if not row.merge_sha or not any(ctx.git.contains(r, row.merge_sha) for r in observed):
                raise _NotYet(f"Argo CD compared {sorted(r[:8] for r in observed)}, none holding {(row.merge_sha or 'an unknown merge')[:8]}")
            waiting = not_synced(app, files, previous)
            if waiting:
                raise _NotYet(f"Argo CD reports {waiting[:3]}")
        cache = _reader_cache(ctx, row.cluster_id)
        if mode == "gitops":
            found = read_plan(_live(cache.client), row.namespace, files, previous, **_rules(ctx))
            if not found.ok:
                raise _Differs(found, deliverer_signal(cache.client, ctx.delivery, row.cluster_id, row.namespace))
            why = found.summary()
        else:
            ok, why = confirmed_by_read(_live(cache.client), row.namespace, files, previous, **_rules(ctx))
            if not ok:
                raise _NotYet(why)
    except (ApplyRefused, PruneRefused, SmokeRefused) as exc:     # nothing written
        return _refuse(repo, jobs, row, job, str(exc))
    except (_NotYet, ClusterUnreachable, KubeError, BadResponse, GitUnavailable) as exc:
        # BadResponse: an answer that is not JSON (a proxy's page, #419) is the cluster's answer for now, a wait as an
        # error answer is; raised, it spent the job's five attempts in minutes, and the request was sync_failed.
        if waited > ctx.delivery.sync_timeout_seconds:
            if isinstance(exc, _Differs) and exc.found.only_removals:
                return _await_prune(ctx, repo, jobs, row, job, exc)
            if isinstance(exc, _Differs):
                # Every difference in the event's detail (request_events.detail, docs/16); the move's note names the first ones.
                repo.event(row, "sync_differences", "worker", str(exc)[:500],
                           {"differences": [d.view() for d in exc.found.differences], "signal": exc.signal})
            if row.status == S.MERGED.value:
                repo.move(row, E.SYNC_TIMEOUT, "worker",
                          f"not synced after {int(waited)} s: {str(exc)[:500 if isinstance(exc, _Differs) else 160]}")
            jobs.done(job)
            return
        repo.event(row, "sync_wait", "worker", str(exc)[:500 if isinstance(exc, _Differs) else 200])
        jobs.retry(job, str(exc)[:300], ctx.delivery.poll_seconds)
        job.attempts = 0                                  # waiting is not a failure
        return
    repo.move(row, E.SYNCED, ACTOR[mode], f"confirmed by a read: {why}")
    approval = "auto" if (row.requirement or {}).get("auto") else "human"
    LEAD_TIME.labels(row.plugin, row.action, approval).observe((datetime.now(timezone.utc) - row.created_at).total_seconds())
    jobs.done(job)


def _refuse(repo: RequestRepo, jobs: JobRepo, row, job: JobRow, why: str) -> None:
    """A delivery that must not happen: no retry can make it right, an operator looks at the request."""
    if row.status == S.MERGED.value:
        repo.move(row, E.SYNC_TIMEOUT, "worker", why)
    else:
        repo.event(row, "refused", "worker", why)
    jobs.done(job)


def _await_prune(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row, job: JobRow, exc: "_Differs") -> None:
    """#751, D5: at the timeout every difference is an object the plan removes, still on the cluster. The deliverer does not
    prune (Argo CD's automated sync does not by default; Flux with prune: false never does), so this is an operator's wait,
    not a failure: awaiting_prune, with a notice that names each object, and the prune job reads until they are gone."""
    names = ", ".join(d.object for d in exc.found.differences)
    note = (f"the deliverer has not removed {len(exc.found.differences)} object(s) this plan removes: {names}. Remove them, "
            f"or prune in the deliverer; a read of their absence ends the request")
    if exc.signal:
        note += f" ({exc.signal})"
    log.warning("prune_waiting", job=job.job_id, request_id=row.request_id, reason=note[:200])
    repo.move(row, E.PRUNE_PENDING, "gitops", note)      # whole: the operator acts on every name (request_events.note is text)
    jobs.done(job)
    jobs.enqueue("prune", request_id=row.request_id, cluster_id=row.cluster_id, delay=ctx.delivery.poll_seconds)


def _prune_change(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row, job: JobRow) -> None:
    """A gitops change in awaiting_prune (D5): synced once the full-plan read matches, which is when each removed object is
    gone. While only removed objects are left, the operator's wait, unbounded, with the reason on the request once
    (CmapiPruneStuck after a day). Anything else, a cluster or an object that cannot be read or a difference that is no
    removal, is bounded by syncTimeout, as for a delete (_cannot_read): awaiting_prune has no :retry or :revert of its own.
    Git main is read first, as watch_sync does (D3 step 1): the deliverer applies main, not this plan."""
    files = {p: t for p, t in row.plan["files"].items() if t is not None}
    try:
        if not as_plan(lambda: ctx.git.read_folder(folder(row.cluster_id, row.namespace))[0] == files):
            repo.move(row, E.SYNC_TIMEOUT, "worker", "Git main's folder differs from the approved plan")
            jobs.done(job)
            return
        cache = _reader_cache(ctx, row.cluster_id)
        found = read_plan(_live(cache.client), row.namespace, files, row.plan.get("prev") or {}, **_rules(ctx))
    except (_NotYet, ClusterUnreachable, GitUnavailable) as exc:
        _cannot_read(ctx, repo, jobs, row, job, f"{type(exc).__name__}: {exc}")
        return
    if not found.ok and not found.only_removals:
        _cannot_read(ctx, repo, jobs, row, job, found.summary(), failing="the plan did not match in more than removals")
        return
    if (job.payload or {}).get("unreachable_since"):
        job.payload = {k: v for k, v in job.payload.items() if k != "unreachable_since"}
    if not found.ok:
        _prune_wait(repo, jobs, row, job, ctx.delivery.poll_seconds, found.summary())
        return
    repo.move(row, E.PRUNE_CONFIRMED, "gitops", f"absence confirmed by a successful read: {found.summary()}")
    jobs.done(job)


def _prune_wait(repo: RequestRepo, jobs: JobRepo, row, job: JobRow, poll: int, why: str) -> None:
    """Waiting is not a failure: the attempts reset, so the one job this request has is never exhausted. It is not
    silent either: each new reason lands on the request once, and in the log every time."""
    log.warning("prune_waiting", job=job.job_id, request_id=row.request_id, reason=why[:200])
    if job.last_error != why[:2000]:
        repo.event(row, "prune_waiting", "worker", why[:300])
    jobs.retry(job, why, poll)
    job.attempts = 0


# The workload read's own clock before #1157's review: a pending job written by an older worker can still carry it.
WORKLOADS_CLOCK = "workloads_unreadable_since"


def _cannot_read(ctx: AppContext, repo: RequestRepo, jobs: JobRepo, row, job: JobRow, why: str,
                 failing: str = "the cluster could not be read") -> None:
    """A cluster that cannot be read, unreachable or its reader not connected (never connecting included), is a wait
    bounded by time, not by attempts: one clock from the first failed read, running for the design's syncTimeout, the
    bound watch_sync gives the same failure. The registry's relist, up to five minutes away, never decides the outcome.
    Within the bound the reason lands on the request once; past it the request is sync_failed, a legal state that
    keeps the lock and offers :retry (this job again, a new clock) and :revert.

    A stale read rejected at delete (#1202) shares this clock with failed reads: the reader's, the deliverer's and a smoke
    prune's workload count. Polls in a row that each miss a read are one outage, even when a different read fails each
    time (#1157 and its review). A clock that an older worker kept under WORKLOADS_CLOCK is taken over when it is older."""
    now = datetime.now(timezone.utc)
    payload = dict(job.payload or {})
    since = payload.get("unreachable_since")
    older = payload.pop(WORKLOADS_CLOCK, None)
    if older and (since is None or datetime.fromisoformat(older) < datetime.fromisoformat(since)):
        since = older
    if since is None:
        since = now.isoformat()
    payload["unreachable_since"] = since
    job.payload = payload
    waited = (now - datetime.fromisoformat(since)).total_seconds()
    if waited < ctx.delivery.sync_timeout_seconds:
        _prune_wait(repo, jobs, row, job, ctx.delivery.poll_seconds, why)
        return
    note = f"{failing} for {int(waited)} s: {why[:160]}"
    if row.status == S.AWAITING_PRUNE.value:
        repo.move(row, E.SYNC_TIMEOUT, "worker", note)
    else:
        repo.event(row, "error", "worker", note)
    jobs.done(job)


def _clear_read_clock(job: JobRow) -> None:
    """Clear the clock only after the last read and any delete preconditions have succeeded. Clearing it after the
    reader's first answer would let a failing deliverer restart the clock on every poll (#1157, #1202)."""
    if job.payload:
        job.payload = {k: v for k, v in job.payload.items() if k not in ("unreachable_since", WORKLOADS_CLOCK)}


def _not_managed(repo: RequestRepo, jobs: JobRepo, row, job: JobRow, why: str | None = None) -> None:
    """The namespace a delete would remove is not cmapi's, or not the one the delete was opened for (`why`): nothing is
    deleted, and waiting cannot fix it."""
    why = why or f"{row.namespace} on the cluster is not cmapi-managed; nothing deleted"
    if row.status == S.AWAITING_PRUNE.value:
        repo.move(row, E.SYNC_TIMEOUT, "worker", why)      # :revert restores the folder; waiting cannot fix this
    else:
        repo.event(row, "refused", "worker", why)
    jobs.done(job)


# What a person does with a delete whose prune refused the namespace on the cluster (#1051). Not a smoke delete's: it is never
# reverted (#765, D14), and an operator checks its namespace.
_NOT_RECORDED_NEXT = ("Check the namespace on the cluster: to keep it, :revert restores the folder; to remove it, delete it "
                      "by hand, then :retry reads that it is gone")


def _recorded_uid(repo: RequestRepo, row, *, smoke: bool) -> str | None:
    """The UID of the one Namespace this delete may remove (#1051), or None when none is on record. An ordinary delete's is
    the UID its plan read (the fact namespaceUid); cluster-onboard's smoke delete (#765) uses the UID its own create
    recorded (the create the delete names)."""
    facts = row.plan.get("facts") or {}
    if smoke:
        return smoke_birth(repo, facts.get("smokeCreate"), row.cluster_id, row.namespace)
    uid = facts.get("namespaceUid")
    return uid if isinstance(uid, str) and uid else None


def _not_the_recorded_namespace(name: str, uid: str | None, reader: str, seen: str | None, *, smoke: bool) -> str:
    """Why a prune deletes nothing: the namespace that `reader` read has UID `seen`, not `uid`, the one on record."""
    if smoke:
        return (f"{name} on the cluster is not the namespace its smoke create made (UID {uid}; {reader} read UID "
                f"{seen or 'unknown'}); nothing deleted")
    if uid is None:
        return (f"this delete's plan holds no UID for {name} (it was planned before cmapi recorded one, or the cluster held no "
                f"such namespace then), so cmapi cannot tell that the namespace there now is the one the delete was approved "
                f"for; nothing deleted. {_NOT_RECORDED_NEXT}")
    return (f"{name} on the cluster is not the namespace this delete was planned for (UID {uid}; {reader} read UID "
            f"{seen or 'unknown'}): it was deleted and made again since; nothing deleted. {_NOT_RECORDED_NEXT}")


def _delete_conflict(ctx, repo, jobs, row, job, deliverer, uid: str, smoke: bool, exc: KubeError) -> None:
    """A 409 can mean either precondition failed. Ask the same deliverer what holds the name now."""
    try:
        current = deliverer.get_object("Namespace", None, row.namespace)
    except ClusterUnreachable as error:
        return _cannot_read(ctx, repo, jobs, row, job, f"after the delete conflict: {error}")
    seen = uid_of(current)
    if seen == uid and not _managed(current):
        return _not_managed(repo, jobs, row, job)
    # The API server compares the UID first, and its 409 names the UID it found when that is another one. A 409 that names
    # none was about this namespace's version.
    if current is None and exc.found_uid is None:
        # The name is free now, so this namespace is gone: the end the request waits for, which the next poll's read confirms.
        # No clock here: one at its end would say of a namespace that is gone that it could not be deleted.
        return _prune_wait(repo, jobs, row, job, ctx.delivery.poll_seconds,
                           f"{row.namespace} was removed while its delete was refused (409)")
    if seen == uid:
        log.warning("prune_version_conflict", request_id=row.request_id, namespace=row.namespace, error=str(exc)[:300])
        # A stale read counts against syncTimeout. The next poll repeats every check, including the smoke workload count.
        # The clock may have started at an outage, so the note at its end says only what is true of both.
        return _cannot_read(ctx, repo, jobs, row, job, f"{row.namespace} changed resourceVersion before delete (409)",
                            failing="the namespace could not be deleted")

    # Another namespace holds the name, or held it at the delete. The note keeps the UID that the server named (#1052), and
    # the UID of the read above only when the server named none.
    # A smoke step quotes only the first 200 characters, so both UIDs come before the name.
    log.warning("prune_uid_conflict", request_id=row.request_id, namespace=row.namespace, error=str(exc)[:300])
    next_step = "An operator checks it" if smoke else _NOT_RECORDED_NEXT
    return _not_managed(repo, jobs, row, job, f"409, nothing deleted: the API server refused the delete with UID "
                                              f"{uid}, finding UID {exc.found_uid or seen or 'unknown'} under the name "
                                              f"{row.namespace}. {next_step}")


def prune(ctx: AppContext, s: Session, job: JobRow) -> None:
    """Ends a delete: only a successful read that finds no namespace confirms it.

    Failed reads and stale versions at delete share one clock from the first failure (#1157, #1202). At
    delivery.syncTimeout the request becomes sync_failed (_cannot_read). Waiting for the operator's confirmation, or
    for a namespace that a successful read still finds (Active or Terminating), is unbounded, with the reason
    recorded once and CmapiPruneStuck after a day.
    Everything else, a read refused, a cluster gone from the config, a bug, is a failure: it takes the worker's five
    attempts, and after the last the request is sync_failed, a legal state that keeps the lock and offers :retry (this
    job again) and :revert. A done job on an awaiting_prune request, with nothing left to end it, cannot happen.

    Apply mode deletes only after POST /admin/prune:confirm, and only the recorded UID (#1051) at the version
    the deliverer checked for the managed label (#1202). A :retry looks again, it confirms nothing."""
    repo, jobs = RequestRepo(s), JobRepo(s)
    row = repo.get(job.request_id)
    retrying = row.status == S.SYNC_FAILED.value and row.action == "delete"
    if row.status != S.AWAITING_PRUNE.value and not retrying:
        jobs.done(job)
        return
    if row.action != "delete":
        return _prune_change(ctx, repo, jobs, row, job)
    mode = _mode(ctx, row.cluster_id)
    smoke = mode == "apply" and is_smoke_name(row.namespace)
    if retrying:
        # A delete is done when its folder has left Git and its namespace the cluster. A sync_failed delete may have failed on
        # the first (_merged found a path left at the merge, #616), so the retry reads main before the cluster. A Git error is
        # the worker's retry, never a confirmation.
        left, main = ctx.git.list_folder(folder(row.cluster_id, row.namespace))
        if left:
            _refuse(repo, jobs, row, job, f"the folder on {ctx.git.default_branch} at {main[:8]} still holds {len(left)} "
                                          f"path(s), {sorted(left)[0]!r} first: remove them in Git, then retry")
            return
    try:
        reader = _reader_cache(ctx, row.cluster_id).client
        live = reader.get_object("Namespace", None, row.namespace)
    except (_NotYet, ClusterUnreachable) as exc:
        _cannot_read(ctx, repo, jobs, row, job, f"{type(exc).__name__}: {exc}")
        return
    if live is not None and not _managed(live):
        return _not_managed(repo, jobs, row, job)
    terminating = live is not None and live.get("status", {}).get("phase") == "Terminating"
    unsent = ""
    if mode == "apply" and terminating:
        # Someone else's delete is under way, and the prune waits for it. Not for another namespace's under the name: this
        # request's is gone, and a finalizer could hold the other for ever (#1051).
        uid = _recorded_uid(repo, row, smoke=smoke)
        if uid is not None and uid_of(live) != uid:
            return _not_managed(repo, jobs, row, job,
                                _not_the_recorded_namespace(row.namespace, uid, "the reader", uid_of(live), smoke=smoke))
    if mode == "apply" and live is not None and not terminating:
        if not any(e.event == "prune_confirm" for e in repo.events(row.request_id)):
            _clear_read_clock(job)
            _prune_wait(repo, jobs, row, job, ctx.delivery.poll_seconds, "waiting for POST /admin/prune:confirm")
            return
        try:
            # Built before the fence, which stays right before the write: the hub's own identity reads the cluster first (#983).
            deliverer = _deliverer(ctx, row.cluster_id)
        except ClusterUnreachable as exc:
            _cannot_read(ctx, repo, jobs, row, job, f"{type(exc).__name__}: {exc}")
            return
        with closing(deliverer):
            try:
                # The identity that deletes reads what it deletes. `live` is the reader's answer: an import re-pointed since that
                # read, or a deliverer Secret for another cluster, would have the delete land where nothing was checked (#983).
                target = deliverer.get_object("Namespace", None, row.namespace)
            except ClusterUnreachable as exc:
                _cannot_read(ctx, repo, jobs, row, job, f"{type(exc).__name__}: {exc}")
                return
            if target is not None and not _managed(target):
                return _not_managed(repo, jobs, row, job)
            # Every delete removes one object and no other: the Namespace with the UID on record (#1051).
            # A namespace deleted and made again under the same name since has another UID, and stays.
            # The reader and the deliverer must each have read that UID: a different one from the deliverer can mean another
            # cluster (#983), so the note names which read it.
            uid = _recorded_uid(repo, row, smoke=smoke)
            if uid is None:
                return _not_managed(repo, jobs, row, job, _not_the_recorded_namespace(row.namespace, None, "the reader",
                                                                                      uid_of(live), smoke=smoke))
            for reader_name, read in (("the reader", live), ("the deliverer", target)):
                if read is not None and uid_of(read) != uid:
                    return _not_managed(repo, jobs, row, job, _not_the_recorded_namespace(row.namespace, uid, reader_name,
                                                                                          uid_of(read), smoke=smoke))
            if smoke and target is not None:
                # A pod or PVC in the smoke namespace (its delete would take them), counted by the reader that read it, is
                # refused; with no namespace there, nothing is sent.
                try:
                    pods, pvcs = ctx.pipeline.workload_counts(row.cluster_id, row.namespace, client=reader)
                except Problem as exc:
                    _cannot_read(ctx, repo, jobs, row, job, exc.detail)
                    return
                if pods or pvcs:
                    return _not_managed(repo, jobs, row, job, f"{row.namespace} holds {pods} pod(s) and {pvcs} PVC(s), which "
                                                              "the smoke test does not make; nothing deleted")
            if target is None:
                # Nothing is sent where the deliverer finds no namespace. A reader that goes on reading one does not read the
                # same cluster (#983): the wait below says so, to the person whom CmapiPruneStuck sends there.
                unsent = ("; the deliverer finds no such namespace and sent no delete: check that the deliverer's Secret and "
                          "the reader's import name the same cluster")
            else:
                # The UID survives a label change. Bind the delete to the read that saw the label as well (#1202).
                version = target["metadata"].get("resourceVersion")
                if not isinstance(version, str) or not version:
                    return _cannot_read(ctx, repo, jobs, row, job, f"no resourceVersion for {row.namespace} from the deliverer")
                jobs.fence()
                try:
                    deliverer.delete("Namespace", None, row.namespace, uid=uid, resource_version=version)
                except KubeError as exc:
                    if exc.status != 409:
                        raise
                    return _delete_conflict(ctx, repo, jobs, row, job, deliverer, uid, smoke, exc)
                repo.event(row, "pruned", "cmapi-deliverer", "namespace delete issued")
        try:
            live = reader.get_object("Namespace", None, row.namespace)
        except ClusterUnreachable as exc:
            _cannot_read(ctx, repo, jobs, row, job, f"after the delete, {type(exc).__name__}: {exc}")
            return
    if live is None and smoke:
        # A smoke delete is done when the namespace is gone from the cluster it deletes on, which the deliverer reads (#765).
        try:
            deliverer = _deliverer(ctx, row.cluster_id)
        except ClusterUnreachable as exc:
            _cannot_read(ctx, repo, jobs, row, job, f"{type(exc).__name__}: {exc}")
            return
        try:
            live = deliverer.get_object("Namespace", None, row.namespace)
        except ClusterUnreachable as exc:
            _cannot_read(ctx, repo, jobs, row, job, f"{type(exc).__name__}: {exc}")
            return
        finally:
            deliverer.close()
    _clear_read_clock(job)
    if live is not None:
        # Terminating is not gone: a finalizer can hold it for ever; CmapiPruneStuck says when it has waited too long.
        phase = live.get("status", {}).get("phase", "Unknown")
        _prune_wait(repo, jobs, row, job, ctx.delivery.poll_seconds, f"namespace still present ({phase}){unsent}")
        return
    event = E.SYNCED if retrying else E.PRUNE_CONFIRMED
    repo.move(row, event, ACTOR[mode], "absence confirmed by a successful read")
    jobs.done(job)


class _NotYet(RuntimeError):
    pass


class _Differs(_NotYet):
    """gitops: the full-plan read is not the plan yet. Carries what was found and the deliverer's signal, for the timeout."""

    def __init__(self, found: PlanRead, signal: str | None):
        super().__init__(found.summary() + (f"; deliverer: {signal}" if signal else ""))
        self.found, self.signal = found, signal
