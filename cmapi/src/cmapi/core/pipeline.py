"""The write pipeline (docs/01, Request lifecycle): authorize, idempotency, lock, plan, decide;
on approval, hand over to the worker.

Every write plugin plans through here. The namespace planner is the one examples/local proved;
it is kept as code here with the stand-ins replaced: the folder is read from the Git host, the
store is PostgreSQL, the lock is the partial unique index, and the capacity check is the
CapacityBackend. A plan is pure (no Git write, no row); submit() records it and the first
lifecycle event in one transaction.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Callable, Mapping

import yaml

from cmapi.capacity.usage import NoUsage, UsageSource, plan_usage
from cmapi.core import kube_yaml
from cmapi.core.adoption import (ADOPT_PERMISSION, INSTANCE_LABEL, SYNC_OPTIONS_ANNOTATION, UNADOPTED_KINDS, Owner, Standing,
                                 actionable_count, adopted_files, held_owned_keys, object_findings, snapshot,
                                 snapshot_hash, standing, unmanaged_phrase)
from cmapi.core.approvals import BEYOND_FACTS, ApprovalLedger, Requirement
from cmapi.core.capacity_backend import CapacityHold, SimulatedCapacity, capacity_exceeded
from cmapi.core.capacity_ledger import (MANAGED, REQUEST_KEYS, binding_hard, is_scoped, nano_units, quota_facts, read_quantity,
                                        totals_of)
from cmapi.core.clients.kube import BadResponse, ClusterUnreachable, KubeError, uid_of
from cmapi.core.config import InstanceConfig, environment_not_served
from cmapi.core.db.models import ChangeRequestRow
from cmapi.core.db.repo import JobRepo, RequestRepo, fingerprint, hold_term, requirement_to_json, utcnow
from cmapi.core.docs import PROBLEMS
from cmapi.core.errors import Problem
from cmapi.core.etag import if_match_tags
from cmapi.core.git.base import GitUnavailable, HostGitProvider, NotUtf8
from cmapi.core.git.workspace import BRANCH_PREFIX
from cmapi.core.identity.checks import Requester, add_client_owners, public_record, resolve_requester, sends_as_client
from cmapi.core.identity.claims import EXPIRY_NAME, RIGHTSIZING_NAME, Identity, automation_roles_of, label_value_of
from cmapi.core.identity.directory import CachedDirectory, DirectoryUnavailable
from cmapi.core.identity.owners import OwnerUnknown
from cmapi.core.lifecycle import Event as E
from cmapi.core.naming import check_name, check_not_unmanaged, is_label, is_smoke_name
from cmapi.core.observability import (AUTO_APPROVALS, AUTO_FALLBACKS, CHANGE_REQUESTS, ENV_NOT_SERVED, PLUGIN_DISABLED,
                                      VALIDATION_FAILURES, VALIDATOR_BUSY, log)
from cmapi.core.ports import CapacityBackend, CapacityResult, Finding, Validator
from cmapi.core.validate import ValidatorBusy, ValidatorUnavailable
from cmapi.core.registry import ClusterRegistry
from cmapi.core.render.manifests import (DELETED, ManifestRenderer, NamespaceSpec, diff_files, folder, objects_of,
                                         own_limit_range, own_quota, plan_hash, quotas_kept)
from cmapi.core.tiers import EXPOSURE_KEYS, QuotaChange, TierError, flatten_limits, qty
from cmapi.plugins.expiration.rules import ExpiryInfo, utc_day, utc_today

ADOPTION_PLUGIN = "adoption"
REBUILD_REASON = "rebuild"           # the reason of a request rebuilt from its bot branch after a restore (#762)
# How far before the start of cmapi's day the submit reads the host's PRs (#855). A PR's created_at is the host's clock and the
# day is cmapi's, so a host clock behind cmapi's would date the day's first PRs the day before. An hour is far past the skew of
# two NTP-synchronised clocks, and costs at most an hour more of PRs on the page the submit reads.
PR_CLOCK_MARGIN = timedelta(hours=1)
# The requester of the delete that expire_check opens after an expiry's grace: cmapi itself, never a person's identity.
EXPIRY_REQUESTER = Identity(sub=EXPIRY_NAME, username=EXPIRY_NAME, kind="service", client_id="cmapi-worker")
# The requester of a rightsizing decrease that the opted-in weekly loop opens (#29): cmapi itself, as for the expiry delete.
RIGHTSIZING_REQUESTER = Identity(sub=RIGHTSIZING_NAME, username=RIGHTSIZING_NAME, kind="service", client_id="cmapi-worker")


@dataclass
class Plan:
    cluster_id: str
    namespace: str
    env: str
    action: str
    plugin: str
    spec: NamespaceSpec | None
    files: dict[str, str | None]
    prev: dict[str, str]
    changes: dict[str, str]
    requirement: Requirement
    capacity: CapacityResult
    facts: dict[str, Any]
    requester: Requester
    findings: list[Finding]
    base_sha: str
    reason: str | None = None
    etag: str = ""
    warnings: list[str] = field(default_factory=list)
    beyond_tier: dict[str, Any] | None = None      # the new beyond-tier keys of this request and the approvals they add
    metadata: dict[str, Any] | None = None         # a create's final labels and annotations, each with its source (#479)
    metadata_diff: dict[str, Any] | None = None    # a change's effective label and annotation changes, with sources (#481)
    usage: dict[str, Any] | None = None            # a quota change's live 14-day usage (#310); None when nothing was read
    adoption: dict[str, Any] | None = None         # an adoption's snapshot and key decisions (story #26); stored with the plan
    # The files again with the request's ID, for a plan that has no NamespaceSpec to render from (an adoption): submit calls it.
    rerender: Callable[[str], dict[str, str | None]] | None = None
    hold: CapacityHold | None = None               # the increase that submit holds on the cluster (#62); None: no increase
    placement_id: str | None = None                # the placement whose hold a create claims (#21)
    rebuilt: dict[str, Any] | None = None          # a request rebuilt from its bot branch (#762): what Git said; stored

    @property
    def hash(self) -> str:
        return plan_hash(self.files)

    def view(self) -> dict[str, Any]:
        r = self.requirement
        return {"changes": self.changes, "planHash": self.hash, "etag": self.etag,
                "requester": public_record(self.requester.record()),
                "capacity": {"status": self.capacity.status, "fresh": self.capacity.fresh,
                             "bindingResource": self.capacity.binding_resource, **dict(self.capacity.detail)},
                "approval": approval_view(r, None),
                "files": {k: v for k, v in self.files.items() if k in self.changes and v is not None},
                "findings": [f.view() for f in self.findings], "beyondTier": self.beyond_tier, "metadata": self.metadata,
                "metadataDiff": self.metadata_diff, "usage": self.usage,
                "adoption": adoption_view(self.adoption) if self.adoption else None}

    def stored(self) -> dict[str, Any]:
        """What change_requests.plan holds: enough for the worker to render and verify."""
        return {"files": self.files, "prev": self.prev, "changes": self.changes, "facts": self.facts,
                "capacity": {"status": self.capacity.status, "fresh": self.capacity.fresh, **dict(self.capacity.detail)},
                "spec": _spec_json(self.spec), "findings": [f.view() for f in self.findings],
                "beyondTier": self.beyond_tier, "placementId": self.placement_id,
                **({"adoption": self.adoption} if self.adoption else {}),
                **({"rebuilt": self.rebuilt} if self.rebuilt else {})}


def _spec_json(spec: NamespaceSpec | None) -> dict[str, Any] | None:
    if spec is None:
        return None
    d = asdict(spec)
    d["expires_at"] = spec.expires_at.isoformat() if spec.expires_at else None
    return d


def folder_etag(files: Mapping[str, str]) -> str:
    """The ETag of a namespace: a hash of its folder's content, stable until the folder changes, and "0" for no files.

    A strong validator changes with every change of the content (RFC 9110 section 8.8.1). plan_hash writes an empty file
    as DELETED and ends each path and content with NUL, so a file holding DELETED or a NUL read as another folder (#584);
    a Git path has no NUL. Only such a folder is hashed from JSON, unambiguous for Git's strict UTF-8 (no lone surrogate).
    Every other folder keeps its tag; a tag given for such a folder before #584 still matches the folder it read as."""
    if not files:
        return "0"
    if any(text == DELETED or "\0" in text for text in files.values()):
        identity = "folder-v2:" + json.dumps(sorted(files.items()), separators=(",", ":"))
    else:
        identity = plan_hash(files)
    return hashlib.sha256(identity.encode()).hexdigest()[:16]


def require_if_match(if_match: str | None, write: str) -> None:
    """428 when a write to an existing namespace has no If-Match (RFC 6585 section 3), or has `*`. The plan checks it after
    the namespace is found (404 first, as RFC 9110 section 13.2.1 orders a precondition after the resource). The routes also
    check it on an Idempotency-Key replay, which never reaches the plan (#495). The ETag comparison is not repeated
    there, so a replay carrying its first ETag still returns the original request, in its current state, after Git moved.

    `*` departs on purpose from RFC 9110 section 13.1.1, step 1, where it holds for any resource that exists (the owner,
    #571): it proves no read, and cmapi requires If-Match so that clients "are working with the correct copies" (RFC 6585
    section 3). So it is refused here, on a replay as on a first request.

    Only SP and HTAB pad `*` (OWS, RFC 9110 section 5.6.3). str.strip() with no argument would also take U+0085 and U+00A0,
    which Starlette's latin-1 decode gives for the obs-text octets 0x85 and 0xA0, and those are opaque data (section 5.5),
    not whitespace (#581)."""
    if if_match is None:
        raise Problem(428, "precondition-required", f"If-Match is required on a {write}; GET the namespace for its etag")
    if if_match.strip(" \t") == "*":
        raise Problem(428, "precondition-required", f"If-Match must name the namespace's etag, not *, on a {write}; "
                                                    "GET the namespace for its etag")


def check_if_match(if_match: str | None, etag: str, write: str) -> None:
    """The precondition of a change or a delete of an existing namespace (RFC 9110 section 13.1.1): 428 without If-Match or
    with `*` (require_if_match), then 412 unless one strong tag it lists is the namespace's etag. Each 412 carries the
    current `etag`; its detail says whether the value listed no tag that could match, or the namespace changed."""
    require_if_match(if_match, write)
    tags = if_match_tags(if_match or "")
    if not tags:
        raise Problem(412, "precondition-failed", "If-Match lists no strong entity tag: send the namespace's etag from GET "
                                                  "in double quotes", extra={"etag": etag})
    if etag not in tags:
        raise Problem(412, "precondition-failed", "The namespace changed in Git since you read it", extra={"etag": etag})


def approval_view(req: Requirement | None, ledger: ApprovalLedger | None) -> dict[str, Any] | None:
    if req is None:
        return None
    return {"rule": req.rule, "auto": req.auto, "autoFallback": req.auto_fallback, "selfApproval": req.self_approval,
            "timeoutHours": req.timeout_hours,
            "slots": [{"group": s.group, "count": s.count, "reason": s.reason} for s in req.slots],
            "remaining": ledger.remaining() if ledger else [{"group": s.group, "needed": s.count} for s in req.slots],
            "approvals": [{"username": e["username"], "sub": e.get("sub"), "comment": e.get("comment", ""),
                           "relayedBy": e.get("relayedBy"), "at": e.get("at")} for e in (ledger.entries if ledger else [])],
            "reasons": list(req.reasons)}


class Pipeline:
    def __init__(self, cfg: InstanceConfig, registry: ClusterRegistry, git: HostGitProvider, validator: Validator,
                 capacity: CapacityBackend | SimulatedCapacity, directory: CachedDirectory | None,
                 reserved_patterns: list[str], auto_paused: Any = lambda session=None: False, usage: UsageSource | None = None):
        self.cfg, self.registry, self.git, self.validator = cfg, registry, git, validator
        self.usage: UsageSource = usage or NoUsage()
        self.capacity, self.directory, self.reserved = capacity, directory, reserved_patterns
        self.renderer = ManifestRenderer(cfg.tiers, cfg.metadata)
        self.auto_paused = auto_paused
        self.identity = cfg.raw_instance["instance"].get("identity", {})
        self._unowned_named: set[str] = set()      # the clients without owners that this process has logged (#789)

    # ---- who
    def requester_for(self, who: Identity, on_behalf_of: str | None) -> Requester:
        try:
            requester = resolve_requester(who, on_behalf_of, self.directory, self.identity.get("requireEmployeeId", True),
                                          self.identity.get("requireOnBehalfOf", False),
                                          automation_roles_of(self.identity))
        except DirectoryUnavailable as exc:
            raise directory_unavailable(exc) from exc
        return self.with_client_owners(requester, warn=bool(on_behalf_of))

    def revert_initiator(self, who: Identity, *, warn: bool = False) -> Requester:
        """The caller of :revert as the submitter of the request it opens (#807), checked as on its own request (#816): a
        person needs the employee_id claim where the instance requires one (identity-incomplete), and whether it is
        automated is decided now, from its roles, for the rules (#815). It names no person and needs none: the new request is
        for the original requester, whom the reverted request names, so identity.requireOnBehalfOf is met and no directory
        is read for a person. Then its client's owners, as when a client files a request (with_client_owners)."""
        requester = resolve_requester(who, None, None, self.identity.get("requireEmployeeId", True), False,
                                      automation_roles_of(self.identity))
        return self.with_client_owners(requester, warn=warn)

    def with_client_owners(self, requester: Requester, *, warn: bool = False) -> Requester:
        """The requester with the owners of the service client that sends it (identity.clientOwners, #789), resolved now and
        stored with the request: the ledger refuses them as approvers unless the rule has selfApproval: true.

        warn: a client without an entry that names another person (onBehalfOf) keeps the rule from before #789, no owners,
        and is logged once in each process (`client_without_owners`), as the start logs the clients it knows of
        (main.py, check_client_owners)."""
        caller = requester.caller
        if sends_as_client(caller) and not self.cfg.client_owners.configured(caller.client_id):
            if warn and caller.client_id not in self._unowned_named:
                self._unowned_named.add(caller.client_id)
                log.warning("client_without_owners", client_ids=[caller.client_id], detail=UNOWNED_DETAIL)
            return requester
        try:
            return add_client_owners(requester, self.cfg.client_owners, self.directory)
        except DirectoryUnavailable as exc:
            raise directory_unavailable(exc) from exc
        except OwnerUnknown as exc:
            # The instance's configuration is at fault, not the request: internal-error, and the cause in this log line,
            # which carries the answer's request ID (OWASP Secure Coding Practices: "Access controls should fail securely").
            log.error("client_owner_unknown", client_id=exc.client_id, username=exc.username, directory=exc.directory)
            raise Problem(500, "internal-error", PROBLEMS["internal-error"][1]) from exc

    def environment_of(self, cluster_id: str) -> str:
        st = self.registry.get(cluster_id)
        if st.policy is None:
            raise Problem.unprocessable("cluster-not-writable", f"{cluster_id} is imported but has no clusters.yaml entry")
        return st.policy.environment

    def check_env_served(self, env: str) -> None:
        if env in self.cfg.allowed_environments:
            return
        ENV_NOT_SERVED.labels(env).inc()
        raise environment_not_served(self.cfg, env)

    def check_plugin_offered(self, plugin: str, env: str) -> None:
        """Refuse a write of a plugin that plugins.yaml disables in this environment of this instance."""
        if self.cfg.plugins.offers(plugin, env):
            return
        PLUGIN_DISABLED.labels(plugin, env).inc()
        raise Problem.unprocessable("plugin-disabled", f"The {plugin} plugin takes no writes in {env} on the {self.cfg.name} "
                                                       "instance: plugins.yaml disables it there",
                                    plugin=plugin, environment=env)

    def refuse_smoke_name(self, ns: str, *, smoke: bool = False) -> None:
        """#765: a smoke name (core/naming.is_smoke_name) is taken by no request but cluster-onboard's smoke test's own create
        and delete (`smoke`). Every planner calls this first, so no other request can make, change, adopt, rebuild or delete
        such a namespace, and the smoke test deletes only what its own create made (docs/reviews/2026-12-08-issue-765, D13)."""
        if is_smoke_name(ns) and not smoke:
            raise Problem.unprocessable("reserved-namespace", f"{ns} is reserved for cluster-onboard's smoke test, which alone "
                                                              "makes, changes and deletes it", pattern="cmapi-smoke-*")

    def _read_folder(self, cluster_id: str, ns: str) -> tuple[dict[str, str], str]:
        if not is_label(ns):              # a path parameter such as "..": never a folder, never sent to the Git host
            raise Problem(404, "object-not-found", f"{ns!r} is not a namespace name")
        try:
            files, sha = self.git.read_folder(folder(cluster_id, ns))
        except GitUnavailable as exc:
            raise Problem(502, "git-unavailable", str(exc)[:300]) from exc
        except NotUtf8 as exc:
            raise folder_not_utf8(ns, exc) from exc
        # Every reader of the folder parses it with kube_yaml.load_all; a file it cannot parse is refused once, here (#680).
        errors = {}
        for path in sorted(files):
            try:
                kube_yaml.load_all(files[path])
            except yaml.YAMLError as exc:
                errors[path] = exc
        if errors:
            raise folder_not_yaml(ns, errors)
        return files, sha

    def ids_in_git(self) -> list[str]:
        """The request ID that each branch under cmapi/ names, and each PR from one that the host created today: what next_id
        numbers past. The ID is a branch's last segment, as git_reconcile reads it. After a database restore these include the
        lost requests, whose branches and PRs are their only record (#797). Every cluster's count, since an ID is unique in the
        database whatever the cluster, and the reconcile matches a branch to its row by the ID alone.

        The branches hold each request in flight. A request that reached Git and ended has none: git_cleanup deletes the branch
        after the merge, and closes the PR and deletes the branch of one that ended unmerged (failed, cancelled, superseded).
        Its PR is kept, merged or closed, and a merged one's merge commit on main names the ID too, so the day's PRs hold each
        of those (#855). Only the day's are read: next_id numbers within the day, and a request's PR is opened after its row is
        recorded. The decision and its sources: docs/reviews/2026-12-02-issue-855/README.md. A list the host cannot give
        refuses the submit (502 git-unavailable): an ID given without it could be a lost request's."""
        since = utcnow().replace(hour=0, minute=0, second=0, microsecond=0) - PR_CLOCK_MARGIN
        try:
            heads = [*self.git.list_branches(BRANCH_PREFIX), *self.git.pr_branches(BRANCH_PREFIX, since)]
        except GitUnavailable as exc:
            raise Problem(502, "git-unavailable", str(exc)[:300]) from exc
        return [b.rsplit("/", 1)[-1] for b in heads if b.startswith(BRANCH_PREFIX)]

    def read_folder(self, cluster_id: str, ns: str) -> tuple[dict[str, str], str]:
        """The namespace's folder on the default branch and its head: the files a plan starts from, checked as a plan checks
        them (502 git-unavailable, 409 folder-not-utf8 or folder-not-yaml)."""
        return self._read_folder(cluster_id, ns)

    def removable_folder(self, cluster_id: str, ns: str, ref: str) -> dict[str, str]:
        """Every path a delete of the namespace removes: each file of its folder at ref, at any depth, whatever made it (#616).
        A submodule is refused: its removal also changes .gitmodules at the repository's root, outside the folder, which the
        request branch never touches."""
        try:
            listed, _ = self.git.list_folder(folder(cluster_id, ns), ref)
        except GitUnavailable as exc:
            raise Problem(502, "git-unavailable", str(exc)[:300]) from exc
        except NotUtf8 as exc:
            raise folder_not_utf8(ns, exc) from exc
        submodules = sorted(p for p, kind in listed.items() if kind == "commit")
        if submodules:
            raise Problem.conflict("folder-holds-submodule",
                                   f"The folder of {ns} holds the submodule {submodules[0]}: cmapi removes files, not submodules. "
                                   "Remove it in Git, then delete the namespace", paths=submodules)
        return listed

    def workload_counts(self, cluster_id: str, ns: str, client: Any = None) -> tuple[int, int]:
        """Pods and PVCs in a namespace, for the delete thresholds. A live read: unknown is 503, never 0. `client`: the reader
        that the caller has already checked is reading the cluster it means (a smoke prune, #765); else the registry's now."""
        client = client or self.registry.cache(cluster_id).client
        try:
            # `items` without a default: KubeClient.list refuses an answer without it (#421), so none counts as 0 workloads.
            return (len(client.list("Pod", namespace=ns)["items"]),
                    len(client.list("PersistentVolumeClaim", namespace=ns)["items"]))
        except (ClusterUnreachable, KubeError, BadResponse) as exc:
            raise Problem(503, "cluster-unreachable", f"Cannot count the workloads in {ns}: {str(exc)[:200]}",
                          extra={"retryAfter": 30}) from exc

    def delete_facts(self, cluster_id: str, ns: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """The live Namespace that a delete is planned for, and what its plan judges and records of it: its age, its pods and
        PVCs, and its UID, the fact `namespaceUid`, the one object the prune may remove (#1051).

        All of one object. The Namespace is read before and after the workloads are counted, by one client, and a UID that
        changed between the two reads is 412: the namespace was deleted and made again meanwhile, and the counts may be the
        new one's. Live reads, as workload_counts: unknown is 503, and the watch cache, which may be behind, is not asked."""
        client = self.registry.cache(cluster_id).client
        live = self._live_namespace(client, ns)
        pods, pvcs = self.workload_counts(cluster_id, ns, client=client)
        uid = uid_of(live)
        if uid_of(self._live_namespace(client, ns)) != uid:
            raise Problem(412, "precondition-failed", f"{ns} was deleted and made again while its delete was planned: plan "
                                                      "the delete again")
        created = created_day(live)
        return live, {"namespaceAgeDays": (utc_today() - created).days if created else 0, "pods": pods, "pvcs": pvcs,
                      "namespaceUid": uid}

    @staticmethod
    def _live_namespace(client: Any, ns: str) -> dict[str, Any] | None:
        """The Namespace on the cluster now, or None when there is none. An answer without a UID is no answer (503): it
        would read as "no namespace", and the prune could not tell which object the delete was approved for."""
        try:
            live = client.get_object("Namespace", None, ns)
        except (ClusterUnreachable, KubeError, BadResponse) as exc:
            raise Problem(503, "cluster-unreachable", f"Cannot read the namespace {ns}: {str(exc)[:200]}",
                          extra={"retryAfter": 30}) from exc
        if live is not None and uid_of(live) is None:
            raise Problem(503, "cluster-unreachable", f"The cluster's answer for the namespace {ns} holds no UID",
                          extra={"retryAfter": 30})
        return live

    # ---- plan a create or update
    def plan_namespace(self, who: Identity, cluster_id: str, body: Mapping[str, Any], *, action: str,
                       if_match: str | None = None, reason: str | None = None, submitted_by: Identity | None = None,
                       plugin: str = "namespaces", permission: str | None = None, smoke: bool = False) -> Plan:
        """`submitted_by`: the client that sends the request for `who`, when it is not `who` (an operation's step: `who` is
        the person who started the run and `submitted_by` is svc-cmapi-workflows, docs/02 rule 4). `who` is checked as on
        their own request: the permission, the identity rules (requester_for) and the approval rules. The approval rules
        are also decided for the sender, and the request must satisfy both (ApprovalRules.decide; design.md, D3).

        `plugin` and `permission`: a sub-resource of the namespace (`.../quota`, `.../limitrange`, `.../metadata`) plans its
        change as a namespace update, checked by its own plugin's switch (plugins.yaml) and its route's permission in the
        cluster's environment, and its request names its plugin, which the approval rules match on (`match.plugin`). The
        body keys that only they send: `sizes` and `replaceSizes` (quota), `replaceLimits` and a null limit (limitrange),
        and `replaceMetadata` (metadata). Left out, the namespace plugin and the action's own permission.

        `smoke`: cluster-onboard's smoke create (#765), the one request that may take a smoke name (refuse_smoke_name). Its
        folder must be empty, at any depth, at the plan's own base: the plan judges the commit it read, never an older one."""
        try:
            return self._plan_namespace(who, cluster_id, body, action=action, if_match=if_match, reason=reason,
                                        submitted_by=submitted_by, plugin=plugin, permission=permission, smoke=smoke)
        except Problem as exc:
            count_refusal(exc)
            raise

    def plan_rightsizing(self, cluster_id: str, ns: str, body: Mapping[str, Any], *, if_match: str,
                         facts: Mapping[str, Any]) -> Plan:
        """The quota decrease that the opted-in weekly rightsizing loop opens (#29; docs/03, "From recommendation to change",
        step 3): the normal change plan, decided by the approval rules with the recommendation's facts beside the plan's own,
        and delivered by a bot PR. Its requester is cmapi itself (RIGHTSIZING_REQUESTER), not a person: no token stands
        behind it, so no role is checked, and no person is kept from approving it. `if_match`: the folder's ETag that the loop
        read with the quota it compared against the recommendation."""
        requester = Requester(person=RIGHTSIZING_REQUESTER, caller=RIGHTSIZING_REQUESTER, automated=True)
        try:
            return self._plan_namespace(RIGHTSIZING_REQUESTER, cluster_id, {**body, "namespace": ns, "clusterId": cluster_id},
                                        action="update", if_match=if_match, reason="rightsizing", system=requester,
                                        extra_facts=facts)
        except Problem as exc:
            count_refusal(exc)
            raise

    def _plan_namespace(self, who: Identity, cluster_id: str, body: Mapping[str, Any], *, action: str,
                        if_match: str | None = None, reason: str | None = None, submitted_by: Identity | None = None,
                        plugin: str = "namespaces", permission: str | None = None,
                        system: Requester | None = None, extra_facts: Mapping[str, Any] | None = None,
                        smoke: bool = False) -> Plan:
        """`system`: the requester of a request that cmapi opens itself (plan_rightsizing), checked for no role and resolved
        through no directory; `extra_facts`: what the approval rules read beside the plan's own facts."""
        ns = body["namespace"]
        self.refuse_smoke_name(ns, smoke=smoke)
        st = self.registry.writable(cluster_id)
        env = st.policy.environment
        self.check_env_served(env)
        if system is None:
            self.cfg.roles.require(who, permission or ("namespaces:create" if action == "create" else "namespaces:write"), env)
        self.check_plugin_offered(plugin, env)
        cache = self.registry.cache(cluster_id)
        if action == "create":
            check_name(ns, self.reserved)
            check_not_unmanaged(ns, cache.namespace(ns))
        direct = system if system is not None else self.requester_for(who, body.get("onBehalfOf"))
        requester = direct
        if submitted_by:
            # The starter's own request would refuse the owners of the starter's client, so the step's request refuses
            # them too, beside the owners of the client that sends it: delegation lowers no check (ApprovalRules.decide).
            requester = self.with_client_owners(Requester(direct.person, submitted_by, automated=True,
                                                          starter_client_owners=direct.client_owners))
        if action == "create":
            # The label is only written at create; refuse here, not as a 422 from the API server at apply. The refusal is
            # explicit: a ValueError that escapes a route is the service's fault, 500 internal-error (#648).
            try:
                label_value_of(requester.person.username)
            except ValueError as exc:
                raise Problem.unprocessable("validation-failed", str(exc)[:300]) from exc
        operator = self.cfg.roles.is_operator(who, env)
        prev_files, base_sha = self._read_folder(cluster_id, ns)
        prev_ns = namespace_doc(prev_files)
        if action == "create" and prev_ns:
            raise Problem.conflict("namespace-exists", f"{ns} is already in Git")
        if action == "create" and smoke and (prev_files or self.removable_folder(cluster_id, ns, base_sha)):
            # A delete removes every file of the folder (#616): the smoke test's folder holds nothing but what it writes.
            raise Problem.conflict("namespace-exists", f"{ns} is in Git already at {base_sha[:8]}: the smoke test makes a "
                                                       "namespace of its own, in an empty folder")
        if action != "create" and not prev_ns:
            raise Problem(404, "object-not-found", f"{ns} is not managed on {cluster_id}")
        etag = folder_etag(prev_files)
        if action != "create":
            check_if_match(if_match, etag, "change")
        cur_l, cur_a = self._kept_metadata(prev_ns, "label"), self._kept_metadata(prev_ns, "annotation")
        labels, anns = dict(body.get("labels") or {}), dict(body.get("annotations") or {})
        if body.get("replaceMetadata"):
            # PUT .../metadata: the keys of the governed and team set that the body leaves out are removed, as if it sent null.
            labels = {**self.cfg.metadata.put_removals("label", cur_l, labels), **labels}
            anns = {**self.cfg.metadata.put_removals("annotation", cur_a, anns), **anns}
        sent = {"label": dict(labels), "annotation": dict(anns)}
        # The request's target: cmapi fills each value.from key of metadata-keys.yaml from it, never from the body.
        sources = {"namespace": ns, "environment": env, "cluster": cluster_id, "instance": self.cfg.name}
        # cmapi's own metadata check is the refusal in every policy mode and with no Kyverno at all (#342). A refused body is
        # still rendered and validated, so the 422 lists what the validator found beside cmapi's errors: in audit, Kyverno's
        # warning on the same value. Anything that fails after the refusal came from the refused body, and the refusal stands,
        # as it did when the check stopped the plan here.
        refusal = self._metadata_refusal(labels, anns, operator=operator, current_labels=cur_l, current_annotations=cur_a,
                                         sources=sources, existing=prev_ns is not None, create=action == "create")
        metadata_view = None
        if action == "create":
            # Steps 1 and 2 of the check (#479): what cmapi fills in is rendered, and the dry run says where each value came from.
            filled = self.cfg.metadata.filled(labels, anns, sources)
            by_kind = self.cfg.metadata.value_sources(labels, anns, filled)
            metadata_view = {"namespace": ns, "labels": by_kind["label"], "annotations": by_kind["annotation"]}
            labels, anns = filled["label"], filled["annotation"]
        labels = self.cfg.metadata.merge_patch(cur_l, labels)
        anns = self.cfg.metadata.merge_patch(cur_a, anns)
        if plugin == "metadata" and refusal is None and labels == cur_l and anns == cur_a:
            # A write of .../metadata changes metadata. With none changed, a plan would still render an outdated tier again
            # (#710) and be a request of the metadata plugin that changes only the quota.
            raise Problem.unprocessable("no-change", "The request changes no label or annotation")

        try:
            old_tier = (prev_ns or {}).get("metadata", {}).get("labels", {}).get("cmapi.net/tier")
            old_exp = (prev_ns or {}).get("metadata", {}).get("annotations", {}).get("cmapi.net/expires-at")
            quotas = objects_of(prev_files, "ResourceQuota")
            old_rq = own_quota(quotas, ns)
            old_quota = _hard(old_rq)
            custom_before = bool(old_tier) and self.cfg.tiers.resolve(env, old_tier).custom
            tier = body.get("tier") or old_tier or "small"
            quota, limits = body.get("quota"), body.get("limitRange")
            sent_named = bool(body.get("tier"))
            sizing = body.get("sizes") is not None
            held_limits = objects_of(prev_files, "LimitRange") if custom_before else []
            held_sizes = old_quota or {}
            if sizing:
                if len(quotas) > 1:
                    raise several_quotas(ns, quotas, kept=quotas_kept(quotas, ns))
                refuse_unread_quota(prev_files, ns, current=True)       # the sizes merge over Git's quota (#1211)
                # PUT or PATCH .../quota: the sizable values, the whole set or merged over Git's, decide the tier.
                # Merged over the bounds that Git's quota enforces: a quota that bounds CPU by `cpu`, alone or tighter than
                # its `requests.cpu` (an adopted one), keeps that bound when the request names another key (binding_hard).
                held_sizes = binding_hard(old_quota)
                tier, quota = self._sized_tier(env, body["sizes"], replace=bool(body.get("replaceSizes")),
                                               held=held_sizes, custom_before=custom_before, quota_doc=old_rq,
                                               limit_ranges=held_limits)
                sent_named = True
            # A change that sends a tier to a namespace whose Namespace has no tier label moves it too; only the default
            # ("small", for a change that sends none) does not. A create is not a move (its documented answers have no such 409).
            moved = action != "create" and tier != old_tier and (old_tier is not None or sent_named)
            # D9 (#250): "Any other request, a change of a label for example, leaves every object unchanged", so a change that
            # sends no quota, tier move or limits keeps every ResourceQuota and LimitRange when none of the quotas is cmapi's
            # <ns>-quota, a lone one too. With several, the plan cannot tell which one a request means, and when none is
            # cmapi's own it keeps them all, so a change of the quota, the tier or (then) the limits is refused. A PUT of the
            # limits that sends none still changes them: it removes every override.
            changes_quota = action == "create" or sizing or bool(quota) or moved or bool(limits) or bool(body.get("replaceLimits"))
            quotas_held = quotas_kept(quotas, ns, changes_quota=changes_quota, existing_custom=custom_before)
            if not quotas_held:
                # The change is sized from Git's own quota (old_hard below), so a value that cmapi cannot read refuses it
                # (#1211). A quota kept as Git holds it is read by nothing here, and refuses no change of a label or expiry.
                refuse_unread_quota(prev_files, ns, current=True)
            if len(quotas) > 1 and (quota or moved or (quotas_held and (limits or body.get("replaceLimits")))):
                raise several_quotas(ns, quotas, kept=quotas_held)
            # A change that sends no expiry keeps the date that Git holds, also where expiration is off now (#479).
            kept = date.fromisoformat(old_exp) if old_exp and action != "create" else None
            expires = _date(body["expiresAt"]) if body.get("expiresAt") else kept
            exp_facts: dict[str, Any] = {}
            if action == "create":
                p = self.cfg.expiration.plan_create(env, expires, utc_today()) if expires else None
                if p:
                    exp_facts = p.facts()
            elif body.get("extendDays") or body.get("extendUntil") or body.get("expiresAt") or body.get("makePermanent"):
                # maxLifetimeDays counts from the day the namespace was created on its cluster (docs/01, Namespace expiration).
                # A namespace that is not on the cluster yet counts from today, as a create does. A cluster that cannot be read
                # is a 503 from the cache, never a lifetime of zero days: that would skip approver-platform.
                created = created_day(cache.namespace(ns)) or utc_today()
                info = ExpiryInfo(ns, env, created=created, expires_at=date.fromisoformat(old_exp) if old_exp else None)
                if body.get("makePermanent"):
                    p = self.cfg.expiration.plan_make_permanent(info)
                    expires = None
                elif body.get("extendDays") or body.get("extendUntil"):
                    # :extend moves the date that exists, by days or to a date; :set (expiresAt) gives a permanent one its first.
                    p = self.cfg.expiration.plan_extend(info, utc_today(),
                                                        days=int(body["extendDays"]) if body.get("extendDays") else None,
                                                        until=_date(body["extendUntil"]) if body.get("extendUntil") else None)
                    expires = p.new_date
                else:
                    p = self.cfg.expiration.plan_set(info, expires, utc_today())
                    expires = p.new_date
                exp_facts = p.facts()
            resolved = self.cfg.tiers.resolve(env, tier)
            if "replaceLimits" in body and not resolved.custom:
                # PUT or PATCH .../limitrange, an empty one too: a named tier has no override to set or remove, and the
                # empty PUT would otherwise count as a change of the limits and render over an adopted quota.
                raise TierError("limits-with-named-tier", f"Tier {tier} fixes its container limits", tier=tier)
            # The custom values that Git holds: the sizable keys, and each key that the objects name as beyond the tier.
            # A change merges the request over them, key by key, so a change of one label keeps the approved sizes (#214).
            # A quota kept as Git holds it is read by nothing (#1211): its overrides are kept with it, not read.
            approved: dict[str, str] = {}
            if custom_before and not quotas_held:
                approved = {**{k: v for k, v in held_sizes.items() if k in self.cfg.tiers.sizable},
                            **self.cfg.tiers.rendered_overrides(old_rq, held_limits)}
            if resolved.custom and custom_before:
                quota = {**{k: v for k, v in approved.items() if not k.startswith("limitRange.")}, **(quota or {})}
                # A PUT of the limits replaces the overrides: what it leaves out goes back to the tier's value.
                limits = _merge_limits({} if body.get("replaceLimits") else approved, limits)
            if quotas_held:
                # Nothing of the tier is rendered (manifests.quotas_kept), so the plan has no quota or limits to size or check.
                hard, limit_range = {}, {}
            else:
                hard = self.cfg.tiers.quota_for(env, tier, quota, approved)
                limit_range = self.cfg.tiers.limits_for(env, tier, limits, hard, approved)
            spec = NamespaceSpec(namespace=ns, cluster_id=cluster_id, instance=self.cfg.name, env=env, tier=tier,
                                 request_id="(planned)", requested_by_user=requester.person.username.lower(),
                                 requested_by_email=requester.email, labels=labels, annotations=anns,
                                 quota=quota if resolved.custom else None, limit_range=limits if resolved.custom else None,
                                 approved=approved if resolved.custom else {}, expires_at=expires,
                                 changes_quota=changes_quota)
            files = self.renderer.render(spec, previous=prev_files)
            changes = {p: s for p, s in diff_files(prev_files, files).items() if s != "unchanged"}
            if not changes:
                raise Problem.unprocessable("no-change", "The request changes nothing")
            try:
                findings = self.validator.validate(files, cluster_id, env, previous=prev_files)
            except ValidatorBusy as exc:
                if refusal is not None:
                    raise  # the metadata 422 found above is the answer (the handler below), so no 503 is counted
                # Every slot of this pod is taken (#708): the plan is not refused, it is to be sent again.
                VALIDATOR_BUSY.labels(exc.reason).inc()
                log.warning("validator_busy", reason=exc.reason, retry_after=exc.retry_after, cluster_id=cluster_id,
                            namespace=ns)
                raise Problem(503, "validator-busy", ValidatorBusy.public_detail,
                              extra={"retryAfter": exc.retry_after}) from exc
            except ValidatorUnavailable as exc:
                raise Problem(503, "validator-unavailable", str(exc)[:300], extra={"retryAfter": 60}) from exc
        except Exception as exc:
            if refusal is None:
                raise
            raise refusal from exc
        if refusal is not None:
            refusal.extra["findings"] = [f.view() for f in findings]
            raise refusal
        refuse_errors(findings)
        metadata_diff = None
        if action != "create":
            metadata_diff = self.cfg.metadata.metadata_diff(metadata_of(prev_ns), metadata_of(namespace_doc(files)), sent)
            findings = [*findings, *self._environment_moved(cluster_id, ns, prev_ns, env)]
        if plugin == "metadata":
            findings = [*findings, *self._beside_metadata(cluster_id, ns, changes)]
        if action == "update" and (reason is None or submitted_by is not None):
            # A PATCH, whose body can add a key: the expiry calls (reason expiration:...) cannot, so they get no finding. An
            # operation's request is decided as its starter's own PATCH would be, so it carries the finding, and the warning
            # keeps auto-approval from applying to it as it does to the PATCH.
            findings = [*findings, *self._held_key_findings(cluster_id, sources, labels, anns)]
        # Every change is sized from the quota that Git holds and the cluster enforces, never from the catalog (#710). A
        # namespace rendered from an older catalog is tier-outdated, and the change that renders it again is "an ordinary
        # update request: the plan diff shows old and new values, increases go through the capacity check and reserve the
        # delta, [...] and the approval rules apply as for any quota change" (docs/02, "Changing a tier"). A label change
        # renders the tier too, so a catalog that grew since must not reach Git as a raise of zero. A create has nothing in
        # Git; a custom value that Git holds was approved, so no bound is checked again (#214). A short name (`cpu`, `memory`)
        # is the same resource as its long one, and the smaller binds (binding_hard, #393).
        old_hard = binding_hard(old_quota) if action != "create" and not quotas_held else {}
        deltas = {k: qty(hard.get(f"requests.{k}", "0")) - qty(old_hard.get(f"requests.{k}", "0")) for k in ("cpu", "memory")}
        cpu_delta, mem_delta = float(deltas["cpu"]), float(deltas["memory"])
        target = binding_hard(hard)
        placement_id = self._placement(body, action, cluster_id, env, self.cfg.metadata.team_of(labels), target)
        cap = self.capacity.check(cluster_id, env, max(cpu_delta, 0), max(mem_delta, 0), exclude_placement=placement_id,
                                  namespace=ns)
        # Keep the cluster's status for approval even when this change adds nothing (#1223).
        if cap.status == "exceeded" and (cpu_delta > 0 or mem_delta > 0):
            raise capacity_exceeded(cap)
        # What submit holds until the quota is live (#62): the increase just checked, and the binding quota it leads to.
        hold = CapacityHold.of(ns, {**deltas, "pods": qty(hard.get("pods", "0")) - qty(old_hard.get("pods", "0"))},
                               {k: qty(target[f"requests.{k}"]) if f"requests.{k}" in target else None
                                for k in ("cpu", "memory")})
        # A quota change on an existing namespace reads its live 14-day usage (docs/01, "Quota changes on existing namespaces");
        # nothing else does: "Never queried while creating a namespace or setting its first quota" (docs/01, Thanos on onboarding).
        usage_view, usage_facts = None, {}
        if old_hard:  # empty for a create, for quotas that Git keeps as they are, and for a first quota
            # Compare the hard limits in Git with what will be rendered. The tier catalog can change
            # between requests, and a change can move only pods, limits, or another quota resource.
            if old_hard.keys() != hard.keys() or any(qty(old_hard[k]) != qty(hard[k]) for k in hard):
                usage_view, usage_facts = plan_usage(self.usage.namespace(cluster_id, ns), old_hard, hard)
        facts = {"plugin": plugin, "action": action, "environment": env, "namespace": ns, "clusterId": cluster_id,
                 "team": self.cfg.metadata.team_of(labels), "tier": tier, "capacity": cap.status, "capacityFresh": cap.fresh,
                 "automated": requester.automated, "requesterClient": who.client_id if who.kind == "service" else None,
                 "clusterLabels": dict(st.policy.labels), "warnings": [f.message for f in findings], "reason": reason,
                 **exp_facts, **usage_facts,
                 **self.cfg.metadata.change_facts(cur_l, labels, cur_a, anns, existing=prev_ns is not None)}
        if quotas_held:
            # The tier is the one Git holds (a move is refused above) and no quota changes.
            facts.update(QuotaChange("custom" if resolved.custom else "same", {}, {}).facts())
        elif action != "create":
            # quotaIncreasePct over what Git holds; none held is a write from nothing, 100% on each key (compare). tierChange
            # is from the tier that Git's Namespace names; one that names none and is not moved is rendered on `tier`.
            facts.update(self.cfg.tiers.compare(env, old_tier if old_tier or moved else tier, old_hard, tier, hard,
                                                self._use_if_lowered(cluster_id, ns, old_rq, old_hard, hard)).facts())
        # Beyond the tier: each overridable value that differs from the tier and from the value that Git holds. A value that
        # was approved before is not beyond the tier again.
        beyond = {k: v for k, v in self.cfg.tiers.beyond(env, tier, hard, limit_range).items()
                  if k not in approved or qty(approved[k]) != qty(v["requested"])}
        # Network exposure: the new quota has more load balancers or NodePorts than Git holds (for a new namespace: than the
        # tier gives). It does not depend on the beyond-tier keys: a change to a tier with a higher value raises it too.
        exposure_base = hard if quotas_held else resolved.quota if action == "create" else old_hard
        raised = exposure_raised(exposure_base, hard)
        if submitted_by:
            # What the rules read about the sender, as the starter's own request would say it: decided beside the facts of
            # the request as sent, which name the workflow client (ApprovalRules.decide). Stored with the plan, so the
            # decision that submit takes again is the same one.
            facts["starterApprovalFacts"] = {"automated": direct.automated, "requesterClient": facts["requesterClient"],
                                             "reason": None}
            facts["requesterClient"] = submitted_by.client_id
        facts.update({"beyondTier": bool(beyond), "beyondTierKeys": sorted(beyond), "networkExposure": bool(raised)})
        if extra_facts:
            # A system request's own facts never replace the plan's (rightsizing's are its own names, docs/03).
            facts.update({k: v for k, v in extra_facts.items() if k not in facts})
        requirement = self._decide(facts)
        beyond_view = self.beyond_view(facts, beyond)
        return Plan(cluster_id, ns, env, action, plugin, spec, files, prev_files, changes, requirement, cap, facts,
                    requester, findings, base_sha, reason=reason, etag=etag, warnings=[f.message for f in findings],
                    beyond_tier=beyond_view, metadata=metadata_view, metadata_diff=metadata_diff, usage=usage_view, hold=hold,
                    placement_id=placement_id)

    def _placement(self, body: Mapping[str, Any], action: str, cluster_id: str, env: str, team: str | None,
                   target: Mapping[str, str]) -> str | None:
        """The placement a create claims (#21): its hold must be active and unclaimed, and on the path's cluster, environment
        and team (NamespaceCreate.placement_id: "must match the path cluster, team and env"). The plan's check then leaves the
        placement's hold out, since the create's own amount is the delta: counted once. The create may ask for less CPU and
        memory than the placement holds, never more: placement checked only its own amounts against the zone-failure headroom
        (docs/02: "so a placed namespace still fits after losing a zone"), which the plan's check does not compute."""
        pid = body.get("placementId")
        if pid is None or action != "create":
            return None
        held = self.capacity.placement(pid)
        if held is None:
            raise Problem.unprocessable("placement-not-found", f"No active placement {pid}: it expired, was used by another "
                                                               "create, or never existed. Place again.")
        wrong = [f"the placement's {what} is {theirs!r}, the create's {mine!r}" for what, mine, theirs in
                 (("cluster", cluster_id, held.cluster_id), ("environment", env, held.env), ("team", team, held.team))
                 if mine != theirs]
        if wrong:
            raise Problem.unprocessable("placement-mismatch", f"Placement {pid} was made for another target: "
                                                              + "; ".join(wrong))
        over = [r for r, amount in (("cpu", held.cpu), ("memory", held.memory)) if qty(target.get(f"requests.{r}", "0")) > amount]
        if over:
            raise Problem.unprocessable("placement-mismatch", f"Placement {pid} holds less {' and '.join(over)} than this create "
                                                              "asks for. Place again for this tier.")
        return pid

    def _sized_tier(self, env: str, sizes: Mapping[str, str], *, replace: bool, held: Mapping[str, str], custom_before: bool,
                    quota_doc: Mapping[str, Any] | None, limit_ranges: list[dict[str, Any]]) -> tuple[str, dict[str, str] | None]:
        """The tier and the custom quota of PUT or PATCH .../quota (docs/02, Tiers: "PATCH or PUT .../quota | normalise(env,
        hard) | The named tier when the values equal one exactly, otherwise custom"). PUT sends every sizable value; PATCH is
        a JSON Merge Patch (RFC 7396) of them over the sizable values of the quota that Git holds (#710: a change is sized
        from Git, never from the catalog). A named tier takes no values of its own, so its quota is None; the custom tier
        takes the values, which quota_for checks against the bounds, with the values that Git holds as approved (#214).

        A custom namespace with approved values beyond its tier (rendered_overrides) stays custom when its sizes equal a
        named tier: the move would drop each override (docs/02, "A change to a named tier drops each override"), which a
        call of the quota does not ask for. A move to a named tier is the namespace PATCH with `tier`."""
        sizable = self.cfg.tiers.sizable
        merged = dict(sizes) if replace else {**{k: v for k, v in held.items() if k in sizable}, **sizes}
        overrides = self.cfg.tiers.rendered_overrides(quota_doc, limit_ranges) if custom_before else {}
        tier = self.cfg.tiers.tier_for_sizes(env, merged, keep_custom=bool(overrides))
        return tier, merged if self.cfg.tiers.resolve(env, tier).custom else None

    def _kept_metadata(self, prev_ns: Mapping[str, Any] | None, kind: str) -> dict[str, str]:
        """The keys of one kind that Git holds and a change merges its patch over: every key but a system one, which the
        renderer writes again from the spec. An operator-only key (cmapi.net/protected) is kept, so a change that does not
        name it keeps it, and only an operator's patch sets or removes it (#374). A reserved, adoption or disallowed key
        is kept as Git holds it, and no request may send one (#481, design section 3)."""
        held = metadata_of(prev_ns)[kind]
        return {k: v for k, v in held.items() if self.cfg.metadata.classify(k, kind) != "system"}

    def _environment_moved(self, cluster_id: str, ns: str, prev_ns: Mapping[str, Any] | None, env: str) -> list[Finding]:
        """A warning when Git's cmapi.net/env is not the cluster's environment any more: the renderer writes the system
        label from the cluster, while each automatic key (app-environment) stays as Git holds it (#481, design section
        3, row 5), and metadataDiff lists neither, since a system key is not one that a request names."""
        held = metadata_of(prev_ns)["label"].get("cmapi.net/env")
        if not held or held == env:
            return []
        return [Finding("cmapi", "environment_moved", folder(cluster_id, ns) + "namespace.yaml",
                        f"Git holds the environment {held} and the cluster is now {env}: this change writes {env}",
                        "warning")]

    def _beside_metadata(self, cluster_id: str, ns: str, changes: Mapping[str, str]) -> list[Finding]:
        """A warning when a write of .../metadata changes a file beside namespace.yaml: every plan renders the folder again,
        so the quota and the limits of a tier-outdated namespace change with the label (#710). docs/02, "Changing a tier":
        "the approval rules apply as for any quota change". A policy that auto-approves the metadata plugin by its key
        classes (the reference team-metadata, in every environment) reads nothing of the quota; the warning stops it
        (ApprovalRules._auto, the `warnings` guard), and the environment's own approval decides (review of #908)."""
        namespace_file = folder(cluster_id, ns) + "namespace.yaml"
        others = sorted(path for path in changes if path != namespace_file)
        if not others:
            return []
        names = ", ".join(path.removeprefix(folder(cluster_id, ns)) for path in others)
        return [Finding("cmapi", "objects_rendered_again", others[0],
                        f"This change of labels or annotations also changes {names}: the plan renders the namespace's other "
                        "objects again, such as the quota of a tier that the catalog changed. No auto-approval covers it",
                        "warning")]

    def _held_key_findings(self, cluster_id: str, sources: Mapping[str, str], labels: Mapping[str, str],
                           annotations: Mapping[str, str]) -> list[Finding]:
        """Each required key that the namespace lacks and the change leaves out: held, not refused (#234), and reported as
        a warning (#481, design section 3, the adoption finding) with how a request adds it: any valid value, or for a key that
        cmapi fills in or that starts the name, exactly the value that it would have had at create (#732)."""
        path = folder(cluster_id, sources["namespace"]) + "namespace.yaml"
        maps = {"label": labels, "annotation": annotations}
        findings = []
        for kind, key in self.cfg.metadata.missing_required(labels, annotations):
            rule = self.cfg.metadata.rules[kind][key]
            if key in maps[kind] and (rule.derived or rule.namespace_prefix or rule.namespace_suffix):
                message = f"the required {kind} {key} is empty in Git: a change keeps that value"
            else:
                remedy = self.cfg.metadata.remedy(kind, key, sources)
                message = f"the {kind} {key} is required and the namespace lacks it: {remedy}"
            findings.append(Finding("cmapi", "missing_required_key", path, message, "warning"))
        return findings

    def _metadata_refusal(self, labels: Mapping[str, Any], annotations: Mapping[str, Any], **kw: Any) -> Problem | None:
        """cmapi's own metadata check: the policy-violation it refuses with, or None. A key that only an operator may set
        is a 403 at once: that request is never rendered.

        A label of protected.labels (approval-rules.yaml) takes only the value that protects, or null to remove it (#366):
        another value ("false") would be stored and shown while the namespace stays deletable."""
        want = self.cfg.approvals.protected_values()
        protection = [{"code": "invalid_value", "key": k, "kind": "label",
                       "detail": f"only {want[k]!r}, the value that protects; null removes it"}
                      for k, v in labels.items() if k in want and v is not None and v != want[k]]
        try:
            self.cfg.metadata.check(labels, annotations, **kw)
        except Problem as refusal:
            if refusal.code != "policy-violation":
                raise
            refusal.errors.extend(protection)
            return refusal
        return Problem.policy_violation("Metadata refused", protection) if protection else None

    def _decide(self, facts: Mapping[str, Any], team_auto_today: int = 0, session: Any = None) -> Requirement:
        """`session`: the transaction to read the auto-approval switch in, when the caller holds one (submit, the revert job)."""
        # Refused here, before the rules, so the answer names the instance that serves the environment (#671). The revert job
        # reaches this with an environment from a stored request, which a later configuration may no longer serve.
        if facts["environment"] not in self.cfg.allowed_environments:
            raise environment_not_served(self.cfg, facts["environment"])
        # Nothing is counted here: a plan, a dry run's too, records nothing, and submit may decide again. Submit counts the
        # decision it stores (#1111).
        return self.cfg.approvals.decide(facts, paused=bool(self.auto_paused(session)), team_auto_today=team_auto_today)

    # ---- plan a delete
    def plan_delete(self, who: Identity, cluster_id: str, ns: str, *, if_match: str | None, reason: str | None = None,
                    extra_facts: Mapping[str, Any] | None = None, submitted_by: Identity | None = None,
                    smoke: bool = False) -> Plan:
        """`submitted_by`: the client that sends the delete for `who`, as plan_namespace's (an operation's step, #765): `who` is
        checked as on their own delete, and the rules decide it as sent and as `who`'s own (`starterApprovalFacts`,
        ApprovalRules.decide), so the step never gets an approval that `who`'s own delete would not (design.md, D3).
        `smoke`: cluster-onboard's smoke delete (#765), the one delete that may take a smoke name (refuse_smoke_name)."""
        self.refuse_smoke_name(ns, smoke=smoke)
        st = self.registry.writable(cluster_id)
        env = st.policy.environment
        self.check_env_served(env)
        self.cfg.roles.require(who, "namespaces:write", env)
        self.check_plugin_offered("namespaces", env)
        direct = self.requester_for(who, None)
        if submitted_by is None:
            return self._plan_delete(st, who, direct, ns, if_match=if_match, reason=reason, extra_facts=extra_facts)
        requester = self.with_client_owners(Requester(direct.person, submitted_by, automated=True,
                                                      starter_client_owners=direct.client_owners))
        delegated = {**(extra_facts or {}), "requesterClient": submitted_by.client_id,
                     "starterApprovalFacts": {"automated": direct.automated,
                                              "requesterClient": who.client_id if who.kind == "service" else None,
                                              "reason": None}}
        return self._plan_delete(st, who, requester, ns, if_match=if_match, reason=reason, extra_facts=delegated)

    def plan_expiry_delete(self, cluster_id: str, ns: str, *, expires_at: date, facts: Mapping[str, Any]) -> Plan:
        """The delete that expire_check opens after grace (docs/01, Namespace expiration): the normal delete plan, decided by
        the approval rules (the expired-namespace policy and its guards, or the environment's delete rule), delivered by a bot
        PR and held by Argo CD for an operator's prune confirmation. Its requester is cmapi itself (EXPIRY_REQUESTER), not a
        person: no token stands behind it, so no role is checked, and no person is kept from approving it.

        Refused, so the check holds it and tries the next day, when expiration is off in the environment (prod is always
        off) or when Git's `cmapi.net/expires-at` is not the date the check acted on (412 precondition-failed): the date moved
        after the read."""
        self.refuse_smoke_name(ns)
        st = self.registry.writable(cluster_id)
        env = st.policy.environment
        self.check_env_served(env)
        self.check_plugin_offered("namespaces", env)
        if not self.cfg.expiration.allows(env):
            raise Problem.unprocessable("expiration-not-allowed", f"Namespaces in {env} do not expire")
        requester = Requester(person=EXPIRY_REQUESTER, caller=EXPIRY_REQUESTER, automated=True)
        return self._plan_delete(st, EXPIRY_REQUESTER, requester, ns, if_match=None, reason="expired", extra_facts=facts,
                                 expires_at=expires_at)

    def _plan_delete(self, st: Any, who: Identity, requester: Requester, ns: str, *, if_match: str | None,
                     reason: str | None, extra_facts: Mapping[str, Any] | None, expires_at: date | None = None) -> Plan:
        cluster_id, env = st.cluster_id, st.policy.environment
        prev, base_sha = self._read_folder(cluster_id, ns)
        ns_doc = namespace_doc(prev)
        if ns_doc is None:
            raise Problem(404, "object-not-found", f"{ns} is not managed on {cluster_id}")
        etag = folder_etag(prev)
        if reason != "expired":
            check_if_match(if_match, etag, "delete")
        if expires_at is not None:
            held = (ns_doc["metadata"].get("annotations") or {}).get("cmapi.net/expires-at")
            if held != expires_at.isoformat():
                # The date moved after expire_check read it, as a 412 says of a folder that changed since a caller's read.
                raise Problem(412, "precondition-failed", f"Git holds the expiry {held!r} for {ns}, not {expires_at.isoformat()}")
        removed = self.removable_folder(cluster_id, ns, base_sha)
        labels = ns_doc["metadata"].get("labels", {})
        # The expiry delete reads the prune option of the object its plan records: unknown is tried again (503).
        live, read = self.delete_facts(cluster_id, ns)
        if expires_at is not None:
            check_prune_confirm(live, ns)
        facts = {"plugin": "namespaces", "action": "delete", "environment": env, "namespace": ns, "clusterId": cluster_id,
                 "team": self.cfg.metadata.team_of(labels), "automated": requester.automated,
                 "requesterClient": who.client_id if who.kind == "service" else None,
                 "protected": self.cfg.approvals.is_protected(labels), "namespaceAgeDays": read["namespaceAgeDays"],
                 "pods": read["pods"], "pvcs": read["pvcs"], "reason": reason, "clusterLabels": dict(st.policy.labels),
                 **(extra_facts or {}),
                 # Last, so that no caller's fact replaces it: the one object this delete's prune may remove (#1051).
                 "namespaceUid": read["namespaceUid"]}
        requirement = self._decide(facts)
        files = self.renderer.delete(cluster_id, ns, removed)
        cap = CapacityResult("fits", True, None, {"source": "delete"})
        return Plan(cluster_id, ns, env, "delete", "namespaces", None, files, prev, {p: "removed" for p in files},
                    requirement, cap, facts, requester, [], base_sha, reason=reason, etag=etag)

    # ---- plan an adoption (story #26, docs/reviews/2026-11-14-issue-26-adoption)
    def live_objects(self, cluster_id: str, ns: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
        """The live Namespace, and each ResourceQuota and LimitRange in it, read now from the cluster through cmapi's read
        client, with uid, resourceVersion and managedFields (D2). Not the watch cache: D16 compares exactly what was read. A
        cluster that does not answer is 503, never "no objects"."""
        client = self.registry.cache(cluster_id).client
        try:
            live = client.get_object("Namespace", None, ns)
            if live is None:
                return None, [], []
            return (live, list(client.list("ResourceQuota", namespace=ns)["items"]),
                    list(client.list("LimitRange", namespace=ns)["items"]))
        except (ClusterUnreachable, KubeError, BadResponse) as exc:
            raise Problem(503, "cluster-unreachable", f"Cannot read {ns} on {cluster_id}: {str(exc)[:200]}",
                          extra={"retryAfter": 30}) from exc

    def _unadopted_counts(self, cluster_id: str, ns: str) -> dict[str, int | None]:
        """D2: how many ServiceAccounts and RoleBindings the namespace has, which the adoption leaves unmanaged. A kind that
        cannot be read is null (not known), never 0."""
        client = self.registry.cache(cluster_id).client
        out: dict[str, int | None] = {}
        for kind in UNADOPTED_KINDS:
            try:
                out[kind] = len(client.list(kind, namespace=ns)["items"])
            except (ClusterUnreachable, KubeError, BadResponse):
                out[kind] = None
        return out

    def plan_adoption(self, who: Identity, cluster_id: str, ns: str, *, own_application: str | None,
                      permission: str = ADOPT_PERMISSION,
                      labels: Mapping[str, str] | None = None, annotations: Mapping[str, str] | None = None) -> Plan:
        try:
            return self._plan_adoption(who, cluster_id, ns, own_application=own_application, labels=labels,
                                       annotations=annotations, permission=permission)
        except Problem as exc:
            count_refusal(exc)
            raise

    def _plan_adoption(self, who: Identity, cluster_id: str, ns: str, *, permission: str, own_application: str | None,
                       labels: Mapping[str, str] | None = None, annotations: Mapping[str, str] | None = None) -> Plan:
        """The plan of one adoption: the live objects as they are (D3), cmapi's system keys (D4), tier custom (D5), one file
        for each object (D8), and each difference from the rules as a finding, never a change (D6, D17). The rendered
        policies run with the snapshot as their base (D6a, #248), so a value the namespace already holds is reported, not
        refused, in enforce too. Nothing is written to the cluster or to Git.

        `labels` and `annotations` (#739, D20 of the design): keys the live namespace lacks, which the request adds. Each is
        checked as a change of an existing namespace checks a key it adds (a derived or prefix key only with its one value,
        #732), and a key the namespace has is refused, since the adoption keeps every key as it is (D3). None adds nothing.

        Self-service (#739): namespaces:write in the cluster's environment, as for any change of a namespace; the approval
        rules gate the adoption (D10)."""
        self.refuse_smoke_name(ns)
        st = self.registry.writable(cluster_id)
        env = st.policy.environment
        self.check_env_served(env)
        self.cfg.roles.require(who, permission, env)
        self.check_plugin_offered(ADOPTION_PLUGIN, env)
        if not is_label(ns):
            raise Problem(404, "object-not-found", f"{ns!r} is not a namespace name")
        live, quotas, limits = self.live_objects(cluster_id, ns)
        if live is None:
            raise Problem(404, "object-not-found", f"{ns} is not on {cluster_id}")
        prev_files, base_sha = self._read_folder(cluster_id, ns)
        settings = self.cfg.adoption
        where = standing(live, in_git=bool(prev_files), environment=env, cluster_id=cluster_id, settings=settings,
                         keys=self.cfg.metadata, own_application=own_application, reserved_patterns=self.reserved)
        if where.state != "candidate":
            raise not_adoptable(ns, where)
        requester = self.requester_for(who, None)
        try:
            user = label_value_of(requester.person.username)
        except ValueError as exc:
            raise Problem.unprocessable("validation-failed", str(exc)[:300]) from exc
        sources = {"namespace": ns, "environment": env, "cluster": cluster_id, "instance": self.cfg.name}
        added = {"label": dict(labels or {}), "annotation": dict(annotations or {})}
        live_meta = metadata_of(live)
        refuse_held_keys(ns, added, live_meta)
        tier = next((r.name for r in self.cfg.tiers.offered(env) if r.custom), None)
        if tier is None:
            # D5 adopts under the custom tier; an environment that offers none cannot hold an adopted namespace.
            raise TierError("tier-not-offered", f"No custom tier is offered in {env}: an adopted namespace takes the custom tier",
                            offered=[r.name for r in self.cfg.tiers.offered(env)])
        snap, decisions = snapshot(live, quotas, limits, settings)
        held_meta = metadata_of(snap.namespace)
        if added["label"] or added["annotation"]:
            # The rules of a change that adds a key to an existing namespace (#732), over what the adoption writes to Git.
            refusal = self._metadata_refusal(added["label"], added["annotation"], operator=self.cfg.roles.is_operator(who, env),
                                             current_labels=held_meta["label"], current_annotations=held_meta["annotation"],
                                             sources=sources, existing=True)
            if refusal is not None:
                raise refusal
        adopted_meta = {kind: {**held_meta[kind], **added[kind]} for kind in held_meta}
        owner = Owner(cluster_id, self.cfg.name, env, tier, "(planned)", user, requester.email)
        files, replaced = adopted_files(snap, owner, self.cfg.metadata, added)
        base_files = snap.files(cluster_id)
        path = folder(cluster_id, ns) + "namespace.yaml"
        # The findings of the namespace as adopted: a key that the request adds is no longer missing (#739).
        findings: list[Finding] = [
            Finding("cmapi", f["code"], path, f"{f['kind']} {f['key']}: {f['detail']}", "warning")
            for f in self.cfg.metadata.adoption_findings(adopted_meta["label"], adopted_meta["annotation"], sources,
                                                          ignore=frozenset({settings.label}))]
        for d in decisions:
            managers = f" (managers: {', '.join(d.managers)})" if d.managers else ""
            findings.append(Finding("cmapi", "skipped-key-kept" if d.kept else "skipped-key", path,
                                    f"{d.kind} {d.key}: {'kept in Git' if d.kept else 'left out of Git'}, {d.why}{managers}",
                                    "warning"))
        for r in replaced:
            code = "sync-options-replaced" if r["key"] == SYNC_OPTIONS_ANNOTATION else "system-key-replaced"
            findings.append(Finding("cmapi", code, path, f"{r['object']}: the {r['kind']} {r['key']} was {r['before']!r}; "
                                                         f"cmapi writes {r['after']!r}", "warning"))
        live_labels = (live.get("metadata") or {}).get("labels") or {}
        if live_labels.get(INSTANCE_LABEL) and not settings.label_tracking:
            findings.append(Finding("cmapi", "instance-label", path,
                                    f"label {INSTANCE_LABEL}={live_labels[INSTANCE_LABEL]}: Argo CD tracks by annotation here, "
                                    "so the label names no owner; kept as it is", "warning"))
        # A key of cmapi's or of an operator that an object already holds: kept (D3), and judged, since no request set it.
        findings += [Finding("cmapi", f.code, f.path, f.message, "warning")
                     for f in held_owned_keys(snap, owner, self.cfg.metadata)]
        kept, beyond = object_findings(snap, cluster_id=cluster_id, environment=env, tiers=self.cfg.tiers)
        findings += [Finding("cmapi", f.code, f.path, f.message, "warning") for f in kept]
        others = self._unadopted_counts(cluster_id, ns)
        shown = unmanaged_phrase(others)
        if shown:
            findings.append(Finding("cmapi", "not-adopted", folder(cluster_id, ns),
                                    f"{shown}: adoption takes the Namespace, ResourceQuotas and LimitRanges only",
                                    "warning"))
        held: list[Finding] = []
        try:
            validated = self.validator.validate(files, cluster_id, env, previous=base_files, held=held)
        except ValidatorBusy as exc:
            VALIDATOR_BUSY.labels(exc.reason).inc()
            raise Problem(503, "validator-busy", ValidatorBusy.public_detail, extra={"retryAfter": exc.retry_after}) from exc
        except ValidatorUnavailable as exc:
            raise Problem(503, "validator-unavailable", str(exc)[:300], extra={"retryAfter": 60}) from exc
        errors = [f for f in validated if f.severity == "error"]
        if errors:
            # Only what the adoption itself writes can fail here: each value the namespace holds is the base (D6a).
            raise Problem.policy_violation("Rendered files failed validation",
                                           [{"code": f.rule, "source": f.source, "path": f.path, "detail": f.message,
                                             "kyvernoRule": f.kyverno_rule} for f in errors],
                                           findings=[f.view() for f in [*findings, *validated] if f.severity != "error"])
        # D10, #746: every validator finding counts, as its rule is a policy's name and may equal an informational code.
        actionable = actionable_count(f.rule for f in findings) + len(validated) + len(held)
        findings += validated
        findings += [Finding("cmapi", "policy-ratcheted", h.path, f"{h.rule}: {h.message}", "warning", kyverno_rule=h.kyverno_rule)
                     for h in held]
        counts: dict[str, int] = {}
        for f in findings:
            counts[f.rule] = counts.get(f.rule, 0) + 1
        facts = {"plugin": ADOPTION_PLUGIN, "action": "adopt", "environment": env, "namespace": ns, "clusterId": cluster_id,
                 "team": self.cfg.metadata.team_of(adopted_meta["label"]), "tier": tier, "capacity": "fits", "capacityFresh": True,
                 "automated": requester.automated, "requesterClient": who.client_id if who.kind == "service" else None,
                 "clusterLabels": dict(st.policy.labels), "warnings": [f.message for f in findings], "reason": None,
                 "findings": dict(sorted(counts.items())), "findingCount": len(findings),
                 "actionableFindingCount": actionable, "beyondTier": bool(beyond),
                 "beyondTierKeys": sorted(beyond), "networkExposure": False, "trackedElsewhere": False}
        requirement = self._decide(facts)
        beyond_view = self.beyond_view(facts, {k: {"tier": v["bound"], "requested": v["requested"]} for k, v in beyond.items()})
        identity = snap.identity
        adoption = {"identity": identity, "snapshot": base_files, "snapshotHash": snapshot_hash(base_files, identity),
                    "label": settings.label, "value": settings.value, "recognised": list(where.recognised),
                    "keys": [{"kind": d.kind, "key": d.key, "kept": d.kept, "managers": list(d.managers), "why": d.why}
                             for d in decisions],
                    "notAdopted": others,
                    "supplied": {"labels": added["label"], "annotations": added["annotation"]},
                    "missingKeys": self.cfg.metadata.missing_keys({**live_meta["label"], **added["label"]},
                                                                  {**live_meta["annotation"], **added["annotation"]}, sources)}
        metadata_diff = None
        if added["label"] or added["annotation"]:
            metadata_diff = self.cfg.metadata.metadata_diff(held_meta, adopted_meta, added)

        def rerender(request_id: str) -> dict[str, str | None]:
            return dict(adopted_files(snap, replace(owner, request_id=request_id), self.cfg.metadata, added)[0])

        cap = CapacityResult("fits", True, None, {"source": "adoption"})
        return Plan(cluster_id, ns, env, "adopt", ADOPTION_PLUGIN, None, dict(files), prev_files, {p: "added" for p in files},
                    requirement, cap, facts, requester, findings, base_sha, etag=folder_etag(prev_files),
                    warnings=[f.message for f in findings], beyond_tier=beyond_view, adoption=adoption, rerender=rerender,
                    metadata_diff=metadata_diff)

    # ---- record it
    def submit(self, who: Identity, plan: Plan, repo: RequestRepo, jobs: JobRepo, *, idempotency_key: str | None,
               body_fingerprint: str, justification: str | None, request_id: str | None = None) -> ChangeRequestRow:
        """`request_id`: the ID that Git already names, for a request rebuilt from its bot branch (#762); else the next."""
        # Each takes the day's advisory lock: submits are serial from here to the commit. Git is read before it, so the lock
        # never waits on the host. A branch that the database lacks predates the restore, so a list read now holds it; one
        # that a worker caught by the restore pushes after this read is refused by push_branch (#797).
        rid = repo.claim_id(request_id) if request_id else repo.next_id(in_git=self.ids_in_git())
        # A delete too: the expired-namespace policy approves one, and the team's daily allowance is a guard that no policy
        # switches off (docs/01). Any other delete falls back on the guard "delete" first, as when it was planned.
        decide_again = bool(plan.facts.get("team"))
        if plan.hold is not None:
            # The cluster as it is now, under its lock, with every hold taken since the plan (#62): what the rules decide on.
            # A request that no longer fits is refused here and nothing is recorded.
            hold = plan.hold
            cap = self.capacity.reserve_check(repo.s, plan.cluster_id, plan.env, hold, placement_id=plan.placement_id)
            if hold.restore and cap.increase is not None:
                # The row records what the locked check counted; an unknown answer sized nothing, so the estimate stays.
                # The row is kept when that is 0: every later check counts the restore from its target (#1221).
                plan.hold = replace(hold, cpu=cap.increase["cpu"], memory=cap.increase["memory"])
            moved = (cap.status, cap.fresh) != (plan.capacity.status, plan.capacity.fresh)
            plan.capacity = cap
            plan.facts.update(capacity=cap.status, capacityFresh=cap.fresh)
            decide_again = decide_again or moved
        if decide_again:
            # the daily allowance is counted at submit, under that lock, against the rows already recorded
            # The switch is read in this transaction: a second pooled session here would wait for a connection that the
            # submits queued behind the advisory lock hold, and time out (the #695 review's pool starvation).
            team = plan.facts.get("team")
            plan.requirement = self._decide(plan.facts, team_auto_today=repo.auto_approvals_today(team) if team else 0,
                                            session=repo.s)
        files = plan.files
        if plan.spec is not None:
            plan.spec.request_id = rid
            files = self.renderer.render(plan.spec, previous=plan.prev)
            plan.files = files
        elif plan.rerender is not None:
            files = plan.rerender(rid)
            plan.files = files
        req = plan.requirement
        row = ChangeRequestRow(
            request_id=rid, instance=self.cfg.name, cluster_id=plan.cluster_id, namespace=plan.namespace, env=plan.env,
            plugin=plan.plugin, action=plan.action, status="", reason=plan.reason, justification=justification,
            team=plan.facts.get("team"), plan=plan.stored(), plan_hash=plan_hash(files), base_sha=plan.base_sha,
            requirement=requirement_to_json(req), requester=plan.requester.record(), requester_sub=plan.requester.sub,
            requester_kind=who.kind, requester_client=who.client_id, requester_username=plan.requester.username,
            idempotency_key=idempotency_key, idempotency_fingerprint=body_fingerprint,
            # The key is the caller's, which `_replay` looks up (#592): the service, not the person, with onBehalfOf.
            idempotency_sub=who.sub if idempotency_key else None)
        auto = req.approved_at_plan
        note = req.auto or f"waiting for {[(s.group, s.count) for s in req.slots]}"
        repo.insert(row, E.PLAN_AUTO_APPROVED if auto else E.PLAN_NEEDS_APPROVAL, who.username, note)
        if plan.hold is not None:
            # In the transaction that checked it, still under the cluster's lock: the next submit on the cluster counts it.
            self.capacity.reserve(repo.s, rid, plan.cluster_id, plan.hold, hold_term(row.requirement),
                                  placement_id=plan.placement_id)
        CHANGE_REQUESTS.labels(plan.plugin, plan.action, plan.env, row.status).inc()
        # The two parts of auto-approval-rate, once for each request and from the decision stored in its `requirement`, which
        # GET /admin/kpi counts (core/kpi.py): a policy's approval below, and the guard that stopped a matching policy (#1111).
        if req.auto_fallback:
            AUTO_FALLBACKS.labels(req.auto_fallback).inc()
        if auto:
            if req.auto and req.auto.startswith("auto:"):
                AUTO_APPROVALS.labels(req.auto.removeprefix("auto:"), plan.env).inc()
            jobs.enqueue("push_branch", request_id=rid, cluster_id=plan.cluster_id)
        else:
            jobs.enqueue("channel_notify", request_id=rid, cluster_id=plan.cluster_id, payload={"kind": "pending"})
        return row

    def check_rebuilt(self, who: Identity, cluster_id: str, env: str, ns: str, *, action: str, request_id: str,
                      files: Mapping[str, str | None], prev: Mapping[str, str], base_sha: str) -> None:
        """What a namespace request is refused for at plan time, asked of files that came from a branch and not from a
        request body (#762, the review's High 2). Whoever can push the branch wrote them, and the plan hash only says that
        the trailer names these files. A request body is checked and then rendered, so a plan never holds anything but the
        renderer's objects for its namespace; these files are held to the same: a Problem unless today's planner would
        write exactly them from the values they state.

        - a create: the name (check_name) and the cluster (check_not_unmanaged), as _plan_namespace;
        - a delete: a managed namespace, and every path of its folder removed, as _plan_delete (#616);
        - a create or a change: the labels and annotations it sets or removes pass cmapi's own metadata check, as the
          body's do (_metadata_refusal, with the starter's operator rights); a create's expiry is one a create may ask
          for (plan_create); and the files are the ones the renderer gives for the namespace's tier, sizes, expiry and
          metadata. So the Namespace is this namespace's, each object is one the renderer writes, in this namespace, no
          other file is added, changed or removed, and a custom tier's sizes are within the environment's bounds, which
          the rendering refuses otherwise (TierCatalog.render: quota_for, limits_for).

        A plan rendered from a catalog or a metadata-keys.yaml that changed since is refused too: the change is asked for
        again. What the values allow is the approval rules' to say (plan_rebuild, restore_facts). Not asked again: the
        expiry rules of a change (:set, :extend, :makePermanent), since the files do not say which of them it was; the
        rules read the new date's lifetime (restore_facts, plan_restore)."""
        prev_ns = namespace_doc(prev)
        if action == "create":
            check_name(ns, self.reserved)
            check_not_unmanaged(ns, self.registry.cache(cluster_id).namespace(ns))
        elif prev_ns is None:
            raise Problem(404, "object-not-found", f"{ns} is not managed on {cluster_id}")
        if action == "delete":
            if dict(files) != self.renderer.delete(cluster_id, ns, self.removable_folder(cluster_id, ns, base_sha)):
                raise Problem.unprocessable("validation-failed", f"A delete removes every file of the folder of {ns}, and "
                                                                 "nothing else: the branch does not")
            return
        refuse_unread_quota(prev, ns, current=True)
        target_ns = namespace_doc(files)
        old, new = metadata_of(prev_ns), metadata_of(target_ns)
        held = {kind: self._kept_metadata(prev_ns, kind) for kind in ("label", "annotation")}
        kept = {kind: self._kept_metadata(target_ns, kind) for kind in ("label", "annotation")}
        # The patch a body would have sent: each key the branch sets, changes or removes (null). The renderer writes the
        # sync options whatever their class is (a reserved prefix in the shipped file), so no body sends them.
        sent = {kind: {k: kept[kind].get(k) for k in kept[kind].keys() | held[kind].keys()
                       if kept[kind].get(k) != held[kind].get(k) and k != SYNC_OPTIONS_ANNOTATION}
                for kind in ("label", "annotation")}
        sources = {"namespace": ns, "environment": env, "cluster": cluster_id, "instance": self.cfg.name}
        refusal = self._metadata_refusal(sent["label"], sent["annotation"], operator=self.cfg.roles.is_operator(who, env),
                                         current_labels=held["label"], current_annotations=held["annotation"],
                                         sources=sources, existing=prev_ns is not None, create=action == "create")
        if refusal is not None:
            raise refusal
        if action == "create":
            kept = self.cfg.metadata.filled(kept["label"], kept["annotation"], sources)
        tiers = self.cfg.tiers
        old_tier, tier = old["label"].get("cmapi.net/tier"), new["label"].get("cmapi.net/tier")

        def sizes(tree: Mapping[str, str | None]) -> dict[str, str]:
            # The custom values that the objects hold, as _plan_namespace reads the ones Git holds (`approved`).
            quota = own_quota(objects_of(tree, "ResourceQuota"), ns)
            return {**{k: v for k, v in (_hard(quota) or {}).items() if k in tiers.sizable},
                    **tiers.rendered_overrides(quota, objects_of(tree, "LimitRange"))}

        # A change that moves no ResourceQuota, LimitRange or tier is one that sent none: Git's are kept (D9, #250).
        changes_quota = action == "create" or tier != old_tier or any(
            objects_of(prev, kind) != objects_of(files, kind) for kind in ("ResourceQuota", "LimitRange"))
        try:
            custom = tiers.resolve(env, tier).custom
            custom_before = bool(old_tier) and tiers.resolve(env, old_tier).custom
            asked = sizes(files) if custom else {}
            expiry = new["annotation"].get("cmapi.net/expires-at")
            expires_at = date.fromisoformat(expiry) if expiry else None
            # Written at the create from the requester's token, and kept by every change (the renderer keeps Git's).
            creator = new["label"].get("cmapi.net/requested-by-user", "")
            if action == "create":
                self.cfg.expiration.plan_create(env, expires_at, utc_today())
                creator = label_value_of(creator)
            spec = NamespaceSpec(
                namespace=ns, cluster_id=cluster_id, instance=self.cfg.name, env=env, tier=tier, request_id=request_id,
                requested_by_user=creator, requested_by_email=new["annotation"].get("cmapi.net/requested-by"),
                labels=kept["label"], annotations=kept["annotation"],
                quota={k: v for k, v in asked.items() if not k.startswith("limitRange.")} or None,
                limit_range=_merge_limits(asked, None), approved=sizes(prev) if custom and custom_before else {},
                expires_at=expires_at, changes_quota=changes_quota)
            # TierError: the bounds of a custom tier, as a body's sizes take them (TierCatalog.render).
            rendered = self.renderer.render(spec, previous=prev)
        except (TierError, TypeError, ValueError) as exc:
            raise Problem.unprocessable("validation-failed", f"The tier, the sizes, the expiry or the creator that the branch "
                                                             f"states for {ns} are refused: {str(exc)[:200]}") from exc
        if dict(files) != rendered:
            raise Problem.unprocessable("validation-failed", f"The files on the branch are not the ones a request for {ns} "
                                                             "is rendered to today: ask for the change again")

    def plan_rebuild(self, who: Identity, submitted_by: Identity, cluster_id: str, ns: str, *, action: str, request_id: str,
                     files: Mapping[str, str | None], prev: Mapping[str, str], base_sha: str, rebuilt: Mapping[str, Any],
                     session: Any) -> Plan:
        """The plan of a request rebuilt from its bot branch after a restore (#762): the files and base that Git holds, judged
        as a revert judges a folder restored from Git (jobs/open_pr.py, open_revert): the change from what main holds, `prev`,
        to the branch's folder, with the capacity check, the facts the rules read, and the validator's findings. `who` started
        the reconcile run and `submitted_by` is svc-cmapi-workflows, as for every request an operation opens: `who` is checked
        as on their own request (the permission, the identity rules), and the rules are decided for both (design.md, D3).
        The files are a branch's, so they first take the checks a request's body takes (check_rebuilt, with `request_id`, the
        ID the rendered objects carry), and a validator error refuses the plan as it refuses a request's.

        The fact `rebuilt` makes the rules ask people again, at least one, with no auto-approval and no self-approval
        (ApprovalRules): the approvals were lost with the database, and Git carries no authority (docs/01). A smoke name
        is refused (refuse_smoke_name): Git does not say that a branch is the smoke test's, so none is rebuilt as another's."""
        self.refuse_smoke_name(ns)
        st = self.registry.writable(cluster_id)
        env = st.policy.environment
        self.check_env_served(env)
        self.cfg.roles.require(who, "namespaces:create" if action == "create" else "namespaces:write", env)
        self.check_plugin_offered("namespaces", env)
        self.check_rebuilt(who, cluster_id, env, ns, action=action, request_id=request_id, files=files, prev=prev,
                           base_sha=base_sha)
        direct = self.requester_for(who, None)
        requester = Requester(direct.person, submitted_by, automated=True)
        target = {p: t for p, t in files.items() if t is not None}
        # The namespace the rules judge is the one the request leaves in Git: for a delete, the one Git holds now.
        labels = metadata_of(namespace_doc(prev if action == "delete" else target))["label"]
        facts: dict[str, Any] = {
            "plugin": "namespaces", "action": action, "environment": env, "namespace": ns, "clusterId": cluster_id,
            "team": self.cfg.metadata.team_of(labels), "tier": labels.get("cmapi.net/tier"),
            "clusterLabels": dict(st.policy.labels), "automated": True, "requesterClient": submitted_by.client_id,
            "reason": REBUILD_REASON, "rebuilt": True, "capacity": "fits", "capacityFresh": True, "warnings": [],
            "starterApprovalFacts": {"automated": direct.automated,
                                     "requesterClient": who.client_id if who.kind == "service" else None, "reason": None}}
        cap, usage, beyond, hold = CapacityResult("fits", True, None, {"source": "rebuild"}), None, {}, None
        findings: list[Finding] = []
        if action == "delete":
            # As _plan_delete judges a delete: Git's protection labels (a protected namespace is refused), and the live
            # namespace's age, workloads and UID.
            facts.update(self.delete_facts(cluster_id, ns)[1], protected=self.cfg.approvals.is_protected(labels))
        else:
            cap, restored, usage, beyond, hold = self.restore_facts(cluster_id, env, ns, prev, target, session=session)
            facts.update(restored)
            findings = self.validator.validate(target, cluster_id, env, previous=prev)
            # An error refuses the plan, as it refuses a request's (_plan_namespace): these files are a branch's, and no
            # approver is asked to pass what cmapi's own check fails (the review's High 3).
            refuse_errors(findings)
            facts["warnings"] = [f.message for f in findings]
        requirement = self._decide(facts, session=session)
        changes = {p: c for p, c in diff_files(prev, files).items() if c != "unchanged"}
        return Plan(cluster_id, ns, env, action, "namespaces", None, dict(files), dict(prev), changes, requirement, cap, facts,
                    requester, findings, base_sha, reason=REBUILD_REASON, etag=folder_etag(prev), usage=usage,
                    warnings=facts["warnings"], beyond_tier=self.beyond_view(facts, beyond), hold=hold, rebuilt=dict(rebuilt))

    def restore_facts(self, cluster_id: str, env: str, ns: str, current: Mapping[str, str | None],
                      restored: Mapping[str, str | None], *, session: Any = None
                      ) -> tuple[CapacityResult, dict[str, Any], dict[str, Any] | None, dict[str, dict[str, str | None]],
                                 CapacityHold | None]:
        """The approval facts of a revert, which writes back the folder that Git held before a plan: "the revert is a new
        request through the same approval rules" (docs/01, the state reverted). Taken as _plan_namespace takes them for a
        change, from what Git holds now (#710) to what is restored: the capacity check, quotaIncreasePct and tierChange,
        networkExposure, beyondTier, the live usage of a quota that Git holds, and the metadata facts (sensitiveKeyChanged).
        Returns the check, the facts, the usage view, the values beyond the tier (beyond_view) and what the revert holds on
        the cluster (#62). Raises capacity-exceeded as a plan does, and validation-failed for a restored quota that holds a
        quantity cmapi cannot read (refuse_unread_quota). `session`: the caller's transaction, which the check reads the
        cluster's holds in (#696)."""
        refuse_unread_quota(restored, ns)
        (old_rq, old_lrs), (new_rq, new_lrs) = ((own_quota(objects_of(f, "ResourceQuota"), ns),
                                                 [d for d in objects_of(f, "LimitRange") if own_limit_range(d, ns)])
                                                for f in (current, restored))
        old_hard, hard = binding_hard(_hard(old_rq) or {}), binding_hard(_hard(new_rq) or {})
        # The cluster's commitment holds the quota that the namespace has now. After a failed sync that is Git's, the restored
        # one or neither, so the restore is sized over the live quota that the ledger counts: over Git's, the revert of a
        # lowering whose sync did not finish counted the quota still live twice (#718, reviewer 1's H1).
        committed = totals_of(f for q in objects_of(restored, "ResourceQuota") if (f := quota_facts(q)) is not None).committed
        cap = self.capacity.check(cluster_id, env, 0, 0, session=session, namespace=ns, target=committed)
        deltas = cap.increase
        if deltas is None:
            # An unknown check has no snapshot to size from. Keep the existing estimate until submit can check again.
            live = self._live_committed(cluster_id, ns, current)
            deltas = {k: committed[k] - live[k] for k in ("cpu", "memory")}
        if cap.status == "exceeded" and (deltas["cpu"] > 0 or deltas["memory"] > 0):
            raise capacity_exceeded(cap)
        hold = CapacityHold.of(ns, deltas, {k: committed[k] if committed[k] > 0 else None for k in ("cpu", "memory")},
                               restore=True)
        before, after = (metadata_of(namespace_doc(f)) for f in (current, restored))
        old_tier, tier = before["label"].get("cmapi.net/tier"), after["label"].get("cmapi.net/tier")
        # Beyond the tier as a plan judges it: each restored value that today's tier does not give (TierCatalog.beyond). An
        # object rendered while the catalog's default was its value names no key in cmapi.net/beyond-tier, so that record
        # alone missed it (#718, reviewer 1's H3); it is what remains of a tier that the catalog no longer offers. A value
        # that Git holds on the custom tier now was approved, and one that Git holds unchanged is not asked for again.
        tiers = self.cfg.tiers
        offered = {r.name: r for r in tiers.offered(env)}
        if tier in offered:
            beyond = tiers.beyond(env, tier, {k: v for k, v in (_hard(new_rq) or {}).items() if k not in ("cpu", "memory")},
                                  tiers.limits_of(new_lrs))
        else:
            beyond = {k: {"tier": None, "requested": v} for k, v in tiers.rendered_overrides(new_rq, new_lrs).items()}
        custom_before = old_tier in offered and offered[old_tier].custom
        approved = ({**(_hard(old_rq) or {}), **flatten_limits(tiers.limits_of(old_lrs))} if custom_before
                    else tiers.rendered_overrides(old_rq, old_lrs))
        beyond = {k: v for k, v in beyond.items() if k not in approved or qty(approved[k]) != qty(v["requested"])}
        existing = namespace_doc(current) is not None
        exposure_base = old_hard if existing or tier not in offered else offered[tier].quota
        # A create has no quota change: a planned one carries no tierChange or quotaIncreasePct, and neither does its restore.
        facts = {**(tiers.compare(env, old_tier, old_hard, tier, hard,
                                  self._use_if_lowered(cluster_id, ns, old_rq, old_hard, hard)).facts() if existing else {}),
                 "capacity": cap.status, "capacityFresh": cap.fresh, "beyondTier": bool(beyond), "beyondTierKeys": sorted(beyond),
                 # A folder that Git no longer holds is written again as a create: exposure over what the tier gives, and the
                 # metadata of a new namespace (the first cmapi.net/team is no change of it).
                 "networkExposure": bool(exposure_raised(exposure_base, hard)),
                 **self.cfg.metadata.change_facts(before["label"], after["label"], before["annotation"], after["annotation"],
                                                  existing=existing)}
        usage_view = None
        if old_hard and (old_hard.keys() != hard.keys() or any(qty(old_hard[k]) != qty(hard[k]) for k in hard)):
            usage_view, usage_facts = plan_usage(self.usage.namespace(cluster_id, ns), old_hard, hard)
            facts.update(usage_facts)
        held_expiry = before["annotation"].get("cmapi.net/expires-at")
        restored_expiry = after["annotation"].get("cmapi.net/expires-at")
        if restored_expiry != held_expiry:
            # The date that the restore writes, judged as the request that writes it: a create's expiry, a :set, an :extend or
            # a :makePermanent. Its lifetime counts from the day the namespace was created on its cluster, as a change's does:
            # one that is not there counts from today, as a create does.
            created = created_day(self.registry.cache(cluster_id).namespace(ns)) or utc_today()
            expiry = self.cfg.expiration.plan_restore(
                env, created, date.fromisoformat(restored_expiry) if restored_expiry else None,
                held=date.fromisoformat(held_expiry) if held_expiry else None, existing=existing)
            if expiry:
                facts.update(expiry.facts())
        return cap, facts, usage_view, beyond, hold

    def quota_used(self, cluster_id: str, ns: str, quota: Mapping[str, Any] | None) -> dict[str, str] | None:
        """What the pods of `ns` request now, per quota key, for the fact quotaBelowRequested (#256): the `status.used` of
        the live ResourceQuota that Git's `quota` is ("Used is the current observed total usage of the resource in the
        namespace", the ResourceQuota API reference), read from the cluster's watch cache, which the capacity check reads too.
        A short name (`cpu`, `memory`) reports the same use as its long one (capacity_ledger.REQUEST_KEYS).

        None when the use cannot be known: no quota in Git, no watch cache, a watch that is stale, has not listed, or is
        refused (401, 403) as the capacity check judges it (capacity_backend._read_cached_quotas), or a live namespace
        without that quota. TierCatalog.compare then counts each key that the change lowers as below (fail closed). A
        namespace that the fresh watch does not hold has no pods, so it requests nothing."""
        if quota is None:
            return self._use_unknown(cluster_id, ns, "Git holds no ResourceQuota that the change acts on")
        try:
            cache = self.registry.cache(cluster_id)
        except Problem as exc:
            return self._use_unknown(cluster_id, ns, f"no watch cache: {exc.detail}")
        for kind in ("Namespace", "ResourceQuota"):
            stale, last = cache.kind_stale(kind)
            status, error = cache.kind_error(kind)
            if stale or status in (401, 403):
                why = "has not listed" if last is None else "is stale" if stale else f"is refused ({status})"
                return self._use_unknown(cluster_id, ns, f"the {kind} watch {why}" + (f": {error}" if error else ""))
        if cache.get("Namespace", None, ns) is None:
            return {k: "0" for k in self.cfg.tiers.sizable}
        name = (quota.get("metadata") or {}).get("name")
        live = cache.get("ResourceQuota", ns, name) if isinstance(name, str) else None
        if live is None:
            return self._use_unknown(cluster_id, ns, f"the live namespace has no ResourceQuota {name}")
        if is_scoped(live.get("spec") or {}):
            return self._use_unknown(cluster_id, ns, f"ResourceQuota {name} measures only its scope")
        raw = (live.get("status") or {}).get("used") or {}
        used = {k: str(v) for k, v in raw.items() if nano_units(v) is not None}
        for long, short in REQUEST_KEYS.values():
            if long not in used and short in used:
                used[long] = used[short]
        return used

    def _use_if_lowered(self, cluster_id: str, ns: str, quota: Mapping[str, Any] | None, old_hard: Mapping[str, str],
                        hard: Mapping[str, str]) -> dict[str, str] | None:
        """quota_used for a change that lowers a sizable bound, None for any other: a change of a label, a raise or a quota
        kept as it is cannot fall below the use, so it reads no watch and logs no quota_used_unknown (TierCatalog.lowered)."""
        return self.quota_used(cluster_id, ns, quota) if self.cfg.tiers.lowered(old_hard, hard) else None

    @staticmethod
    def _use_unknown(cluster_id: str, ns: str, reason: str) -> None:
        log.info("quota_used_unknown", cluster_id=cluster_id, namespace=ns, reason=reason[:300])
        return None

    def _live_committed(self, cluster_id: str, ns: str, current: Mapping[str, str | None]) -> dict[str, Decimal]:
        """What the namespace adds to the cluster's commitment now (CapacityLedger), or, with no ledger to read, what Git's
        quotas bind: the capacity check then answers unknown whatever the delta."""
        try:
            ledger = self.registry.quota_watch(cluster_id)[1]
        except Problem:
            ledger = None
        if ledger is not None:
            return ledger.namespace_committed(ns)
        # Summed from every managed quota in Git now: one that cmapi cannot read would leave its live bound out (#1211).
        refuse_unread_quota(current, ns, current=True, include_managed=True)
        return totals_of(f for q in objects_of(current, "ResourceQuota") if (f := quota_facts(q)) is not None).committed

    def beyond_view(self, facts: Mapping[str, Any], beyond: Mapping[str, Mapping[str, str | None]]) -> dict[str, Any] | None:
        """What an approver reads of the values beyond the tier (the request's beyondTier): each key, and the approvals that
        the rules reading beyondTier add for these facts."""
        if not beyond:
            return None
        added = self.cfg.approvals.added_for(facts, BEYOND_FACTS)
        return {"keys": [{"key": k, **beyond[k]} for k in sorted(beyond)],
                "approvals": [{"group": s.group, "count": s.count, "reason": s.reason} for s in added]}


# The refusals of cmapi's own checks that are a verdict on the request (#302): its names and its expiry. A policy-violation
# counts each of its errors by its source (cmapi's metadata check, or the validator's kubeconform and Kyverno).
CMAPI_REFUSALS = frozenset({"reserved-namespace", "invalid-namespace-name", "expiration-not-allowed", "expiration-limit",
                            "expiration-in-past"})


def refuse_errors(findings: list[Finding]) -> None:
    """422 policy-violation when the validator found an error: no plan holds files that fail it. Warnings stay findings."""
    errors = [f for f in findings if f.severity == "error"]
    if errors:
        raise Problem.policy_violation("Rendered files failed validation",
                                       [{"code": f.rule, "source": f.source, "path": f.path, "detail": f.message,
                                         "kyvernoRule": f.kyverno_rule} for f in errors],
                                       findings=[f.view() for f in findings if f.severity != "error"])


def folder_not_utf8(ns: str, exc: NotUtf8) -> Problem:
    """409: the folder in Git holds a path that no plan can carry (#626). A conflict with the folder's state that the caller can
    resolve in Git and then send again (RFC 9110, section 15.5.10), as folder-holds-submodule is. Nothing is planned."""
    shown = ", ".join(exc.paths[:3]) + (f" and {len(exc.paths) - 3} more" if len(exc.paths) > 3 else "")
    action = "Rename it" if exc.part == "name" else "Write it again as UTF-8"
    return Problem.conflict("folder-not-utf8", f"The folder of {ns} holds {shown}, whose {exc.part} {exc.rule}: cmapi carries a "
                                               f"folder's names and manifests as UTF-8 text. {action} in Git, then send the request "
                                               "again", paths=exc.paths)


def folder_not_yaml(ns: str, errors: Mapping[str, yaml.YAMLError]) -> Problem:
    """409: a manifest of the folder is not YAML (#680), or holds a value that JSON cannot carry (#1048), so no plan can read
    the namespace. A conflict with the folder's state that the caller resolves in Git and then sends again (RFC 9110, section
    15.5.10), as folder-not-utf8 is. The detail names the first file and where PyYAML stopped (kube_yaml.problem_at, the words
    that apply mode's refusal of the same file uses); `paths` names each file."""
    paths = sorted(errors)
    more = f" and {len(paths) - 1} more" if len(paths) > 1 else ""
    return Problem.conflict("folder-not-yaml", f"The folder of {ns} holds {paths[0]}{more}, which is not YAML: "
                                               f"{kube_yaml.problem_at(errors[paths[0]])}. Correct it in Git, then send the "
                                               "request again", paths=paths)


def several_quotas(ns: str, quotas: list[dict[str, Any]], *, kept: bool) -> Problem:
    """409: the folder holds several ResourceQuotas, and the request changes the quota or the tier (or, when none of them is
    cmapi's own, the limits) without naming the object it changes (the adoption design's D9, #250). A conflict with the
    folder's state that the caller can resolve and send again (RFC 9110, section 15.5.10), as folder-holds-submodule is. The
    problem names the objects. Nothing is planned."""
    names = sorted(str((q.get("metadata") or {}).get("name")) for q in quotas)
    what = (f"none is cmapi's own {ns}-quota, so a change of the quota, the tier or the limits" if kept
            else "a change of the quota or the tier")
    return Problem.conflict("several-resource-quotas",
                            f"The folder of {ns} holds {len(names)} ResourceQuotas, {', '.join(names)}: {what} must name the "
                            "object it changes, and a request cannot name one. Change only labels, annotations or the expiry, or "
                            "leave one ResourceQuota in the folder in Git, then send the request again", resourceQuotas=names)


def quotas_with_paths(files: Mapping[str, str | None]) -> list[tuple[str, dict[str, Any]]]:
    """Keep the source file of each quota, including those in multi-document manifests."""
    return [(path, q) for path, text in sorted(files.items()) for q in objects_of({path: text}, "ResourceQuota")]


def quota_hard_and_unread(quota: Mapping[str, Any]) -> tuple[Mapping[str, Any] | None, list[str]]:
    """Return the hard limits and all unread keys. None means spec.hard itself is malformed. A null `spec` or `spec.hard`
    is one left out, as Kubernetes reads JSON null for an omitted field: no hard limits, as _hard read it before #1211."""
    spec = quota.get("spec")
    if spec is None:
        spec = {}
    if not isinstance(spec, Mapping):
        return None, []
    hard = spec.get("hard")
    if hard is None:
        hard = {}
    if not isinstance(hard, Mapping):
        return None, []
    return hard, sorted((k for k, v in hard.items() if read_quantity(v) is None), key=str)


def refuse_unread_quota(files: Mapping[str, str | None], ns: str, *, current: bool = False,
                        include_managed: bool = False) -> None:
    """Refuse a quota that a change is sized from and whose spec.hard is not a mapping or holds a value that read_quantity
    cannot read, naming the quota and the key.

    `current`: Git's folder now, which a change is sized from by the namespace's own quota alone (old_hard in
    _plan_namespace and restore_facts). A bad value there is a conflict like folder-not-yaml, 409 folder-quota-unreadable,
    that an edit of Git resolves (#1211). `include_managed`: each managed quota of the current folder too, where a revert
    with no ledger estimates the namespace's commitment from them (_live_committed). Otherwise the folder that a revert restores: the own quota and each quota
    labelled cmapi.net/managed=true, which restore_facts counts (quota_facts), 422 validation-failed (#1199). A revert
    reads the saved plan's prev folder on every attempt (jobs/open_pr.py, open_revert), and editing Git does not change it."""
    located = quotas_with_paths(files)
    quotas = [q for _, q in located]
    own = own_quota(quotas, ns)
    for path, quota in located:
        meta = quota.get("metadata") or {}
        managed = (meta.get("labels") or {}).get(MANAGED) == "true"
        if quota is not own and (not managed or (current and not include_managed)):
            continue
        hard, unread = quota_hard_and_unread(quota)
        if hard is None:
            key, reason = "spec.hard", "is not a mapping"
        elif unread:
            key = unread[0]
            reason = (f"is {str(hard[key])[:40]!r}, a quantity that cmapi cannot read (not a Kubernetes quantity, "
                      "or above 2^63-1)")
        else:
            continue
        field = f"{key} of ResourceQuota {meta.get('name')}"
        if current:
            raise Problem.conflict("folder-quota-unreadable", f"cmapi cannot read {field} in {path}. Correct it in Git, "
                                                              "then send the request again", paths=[path])
        raise Problem.unprocessable("validation-failed", f"{field} {reason}: the folder that holds it is not restored")


def not_adoptable(ns: str, where: Standing) -> Problem:
    """409: the namespace is not a candidate (the adoption design's D1): excluded, Terminating, managed already, tracked by
    another Argo CD Application, or without the opt-in label. `rule` names the step that stopped it; nothing is planned."""
    extra: dict[str, Any] = {"rule": where.rule, "state": where.state}
    if where.application:
        extra["application"] = where.application
    return Problem.conflict("namespace-not-adoptable", f"{ns} is not a candidate for adoption: {where.detail}", **extra)


def adoption_view(stored: Mapping[str, Any]) -> dict[str, Any]:
    """PlanAdoption: what an approver reads of an adoption's plan. The snapshot's files stay in the stored plan. A plan stored
    before #739 has no supplied keys and no missingKeys: it added none, and it is read with empty ones."""
    supplied = stored.get("supplied") or {}
    return {"objects": [dict(i) for i in stored.get("identity") or []], "label": stored.get("label"),
            "recognised": list(stored.get("recognised") or []), "keys": [dict(k) for k in stored.get("keys") or []],
            "notAdopted": dict(stored.get("notAdopted") or {}), "snapshotHash": stored.get("snapshotHash"),
            "supplied": {"labels": dict(supplied.get("labels") or {}), "annotations": dict(supplied.get("annotations") or {})},
            "missingKeys": [dict(m) for m in stored.get("missingKeys") or []]}


def refuse_held_keys(ns: str, added: Mapping[str, Mapping[str, str]], live: Mapping[str, Mapping[str, str]]) -> None:
    """422 adoption-key-held: the request adds a key that the live namespace already has, with any value, also an empty one
    or one under a skip prefix. The adoption keeps every key it finds as it is (the design's D3 and D6), so it never changes
    one; a change request after the adoption does, by the rules of a change (#739)."""
    held = [{"kind": kind, "key": key} for kind in ("label", "annotation") for key in sorted(added[kind]) if key in live[kind]]
    if held:
        names = ", ".join(f"{h['kind']} {h['key']}" for h in held)
        raise Problem.unprocessable("adoption-key-held", f"{ns} already has the {names}: an adoption keeps each key it finds as "
                                                         "it is. Leave it out, and change it with a request after the adoption",
                                    keys=held)


UNOWNED_DETAIL = ("no entry in identity.clientOwners: no person is refused as the owner of these clients; any other client is "
                  "named when it first sends onBehalfOf")


def directory_unavailable(exc: DirectoryUnavailable) -> Problem:
    """Keycloak down and the name not cached: 503 idp-unavailable, the answer GET /directory/users gives."""
    return Problem(503, "idp-unavailable", f"Directory unavailable: {exc}", extra={"retryAfter": 30})


def count_refusal(problem: Problem) -> None:
    """cmapi_validation_failures_total{source}: one for each error of a policy-violation, and one for each other refusal of
    CMAPI_REFUSALS. Before #302 only the validator's errors were counted, and cmapi's own refusals, raised first, were not."""
    if problem.code == "policy-violation":
        for error in problem.errors or [{}]:
            VALIDATION_FAILURES.labels(error.get("source") or "cmapi").inc()
    elif problem.code in CMAPI_REFUSALS:
        VALIDATION_FAILURES.labels("cmapi").inc()


def namespace_doc(files: Mapping[str, str | None]) -> dict[str, Any] | None:
    """The Namespace object of a folder's namespace.yaml, from any document of it (#250), or None when the folder has none."""
    text = next((t for p, t in files.items() if p.endswith("/namespace.yaml") and t), None)
    return next((d for d in kube_yaml.load_all(text) if d.get("kind") == "Namespace"), None)


def check_prune_confirm(live: Mapping[str, Any] | None, ns: str) -> None:
    """The expiry delete is opened by a timer, and the operator's prune confirmation is its last human step: docs/01, "so data
    and PVCs are never removed by a timer alone". Argo CD reads Prune=confirm from the live object when it prunes, since the
    object is no longer in Git (gitops-engine pkg/sync/sync_context.go: `HasAnnotationOption(task.liveObj,
    common.AnnotationSyncOptions, common.SyncOptionPruneRequireConfirm)`). So the live Namespace must be cmapi's and carry the
    option; otherwise 409, and expire_check holds the delete, logs it and tries the next day."""
    meta = (live or {}).get("metadata") or {}
    options = {o.strip() for o in ((meta.get("annotations") or {}).get("argocd.argoproj.io/sync-options") or "").split(",")}
    if (meta.get("labels") or {}).get("cmapi.net/managed") != "true" or "Prune=confirm" not in options:
        raise Problem.conflict("prune-confirmation-missing",
                               f"The live namespace {ns} is not a cmapi namespace whose argocd.argoproj.io/sync-options holds "
                               "Prune=confirm, so Argo CD would prune it without an operator: the expiry delete is held")


def metadata_of(doc: Mapping[str, Any] | None) -> dict[str, dict[str, str]]:
    """{label: ..., annotation: ...} of a Namespace object; empty maps for none."""
    meta = (doc or {}).get("metadata") or {}
    return {"label": dict(meta.get("labels") or {}), "annotation": dict(meta.get("annotations") or {})}


def _date(v: Any) -> date:
    return v if isinstance(v, date) else date.fromisoformat(str(v))


def created_day(obj: Mapping[str, Any] | None) -> date | None:
    """The UTC day a namespace was created on its cluster (metadata.creationTimestamp), or None when it is not known."""
    return utc_day(((obj or {}).get("metadata") or {}).get("creationTimestamp"))


def exposure_raised(old: Mapping[str, str], new: Mapping[str, str]) -> list[str]:
    """The exposure keys that a quota raises over another: a higher count, or no bound where the other had one. A quota that
    does not name services.nodeports sets no limit on them (Kubernetes, Resource Quotas), so removing the last bound opens
    them all. A key that neither names stays 0, as it always counted."""
    return [k for k in sorted(EXPOSURE_KEYS)
            if (k in old and k not in new) or qty(new.get(k, "0")) > qty(old.get(k, "0"))]


def _hard(doc: Mapping[str, Any] | None) -> dict[str, str] | None:
    if not doc:
        return None
    # A spec.hard that is not a mapping reads as none here; a plan that sizes from it refuses it (refuse_unread_quota).
    hard, _ = quota_hard_and_unread(doc)
    return {k: str(v) for k, v in (hard or {}).items()}


def _merge_limits(approved: Mapping[str, str], asked: Mapping[str, Any] | None) -> dict[str, dict[str, dict[str, str]]] | None:
    """The request's limitRange over the approved limit values of the namespace, as the nested object that a request sends.
    A value of null (PATCH .../limitrange, a JSON Merge Patch, RFC 7396 section 2) removes the override, so the key takes the
    tier's value again; flatten_limits would write it as the text "None"."""
    removed = {f"limitRange.{kind}.{part}.{res}" for kind, parts in (asked or {}).items() for part, vals in parts.items()
               for res, v in vals.items() if v is None}
    present = {kind: {part: {res: v for res, v in vals.items() if v is not None} for part, vals in parts.items()}
               for kind, parts in (asked or {}).items()}
    flat = {**{k: v for k, v in approved.items() if k.startswith("limitRange.") and k not in removed},
            **flatten_limits(present)}
    out: dict[str, dict[str, dict[str, str]]] = {}
    for key, value in flat.items():
        kind, part, res = key.removeprefix("limitRange.").split(".", 2)
        out.setdefault(kind, {}).setdefault(part, {})[res] = value
    return out or None


__all__ = ["CMAPI_REFUSALS", "Pipeline", "Plan", "approval_view", "count_refusal", "folder_etag", "fingerprint", "metadata_of",
           "folder_not_yaml", "namespace_doc", "several_quotas"]
