"""The plan of the load test (#92): every object and record that the stand-in serves and the seed writes, from a fixed seed.

One generator feeds the three readers, so they cannot disagree:
- standin.py serves the plan's Namespaces, ResourceQuotas and Nodes as the Kubernetes API of cluster SEED;
- seed.py writes the plan's request history, usage sweep and capacity snapshots into cmapi's database through cmapi's code;
- oracle.py computes each KPI's expected value from the plan, never from the database under test.

Python's standard library only, and nothing of cmapi: the oracle reads the plan, so the plan does not depend on the code it
checks. The sizes are design A's (5,000 managed namespaces, 600 unmanaged, 50 reserved, three requests for each managed one;
workbench design-92, ARBITRATION.md). The cohorts are a starting point that the first kind run calibrates (PR 3).
"""
from __future__ import annotations

import random
import string
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cached_property
from typing import Any, Mapping

CLUSTER = "SEED"
GI, MI = 2**30, 2**20
# cmapi's KPI window (cmapi/core/kpi_catalog.py WINDOW_DAYS; a service test holds the two equal). No planned event lies
# within EDGE_DAYS of its start, so a run shorter than that cannot move a record across it while the KPIs are read.
WINDOW_DAYS = 30
EDGE_DAYS = 1.0

# A tier's hard values: requests.cpu in millicores, requests.memory in bytes, pods. The tier names are the reference
# catalog's (examples/instances/nonprod/tiers.yaml), because the quota list resolves each row's tier in the catalog.
TIERS = {"small": (1000, 2 * GI, 10), "medium": (2000, 4 * GI, 20), "large": (4000, 8 * GI, 40)}
APPS = ("payments", "ledger", "orders", "search", "billing", "catalog", "checkout", "identity", "inventory", "reports")

# An outcome: the lifecycle events after the decision (a policy's approval at the submit, or people's), and the status they
# end in. Each is a path of cmapi's lifecycle table (core/lifecycle.py, delivery mode apply unless noted); seed.py checks
# it with cmapi's own transition() before it writes a row.
OUTCOMES: dict[str, tuple[tuple[str, ...], str]] = {
    "synced": (("pr_opened", "applied", "merged", "synced"), "synced"),
    "sync_failed": (("pr_opened", "sync_timeout"), "sync_failed"),           # an apply started and did not finish
    "sync_failed_after_merge": (("pr_opened", "merged", "sync_timeout"), "sync_failed"),     # delivery mode argocd
    "failed": (("pr_failed",), "failed"),
    "reverted": (("pr_opened", "sync_timeout", "revert"), "reverted"),
    "rejected": ((), "rejected"),
    "pending": ((), "pending_approval"),
}
# The statuses whose entry sets finished_at (cmapi/core/db/repo.py, RequestRepo.move), and those that hold the namespace's
# lock (OPEN_STATES of cmapi/core/db/models.py): one open request per namespace.
FINISHING = frozenset({"synced", "rejected", "cancelled", "timeout", "failed", "superseded", "reverted", "sync_failed"})
OPEN = frozenset({"pending_approval", "approved", "pr_open", "applied", "merge_failed", "merged", "awaiting_prune",
                  "sync_failed"})
APPROVALS = ("auto", "people", "fallback")       # a policy approved it; people did; a guard stopped a policy, then people
FALLBACK_GUARD = "paused"                        # a historical policy pause, as in design A workload W5


@dataclass(frozen=True)
class Cohort:
    """`count` requests of one approval and outcome. The submits are spread evenly over `days` days before the anchor; each
    request takes the next value of `lead_seconds` (submit to its last event) and of `wait_seconds` (submit to people's
    decision), cycling. `approved_for` is the group that people's decision counted for: the platform group, the team's own
    group, or legacy (an approval from before migration 0004, which stored none)."""
    name: str
    count: int
    approval: str
    outcome: str
    lead_seconds: tuple[float, ...] = (0.0,)
    wait_seconds: tuple[float, ...] = (0.0,)
    approved_for: str = "platform"
    days: tuple[float, float] = (1.0, 28.0)


DEFAULT_COHORTS = (
    Cohort("auto-synced", 4000, "auto", "synced", lead_seconds=(180, 240, 300, 420, 900)),
    Cohort("people-platform", 2000, "people", "synced", lead_seconds=(7200, 18000, 32400, 93600),
           wait_seconds=(3600, 10800, 21600, 72000), days=(2, 28)),
    Cohort("people-team", 2500, "people", "synced", lead_seconds=(5400, 14400), wait_seconds=(1800, 7200),
           approved_for="team", days=(2, 28)),
    Cohort("fallback", 500, "fallback", "synced", lead_seconds=(10800,), wait_seconds=(7200,), days=(2, 28)),
    Cohort("auto-failed", 60, "auto", "failed", lead_seconds=(600,)),
    Cohort("auto-reverted", 40, "auto", "reverted", lead_seconds=(3600,)),
    Cohort("people-rejected", 100, "people", "rejected", wait_seconds=(14400,), days=(2, 28)),
    # Younger than the rule's timeoutHours (8 h on the reference rules), so the worker's hourly approval_timeout leaves them.
    Cohort("people-pending", 30, "people", "pending", days=(0.05, 0.15)),
    Cohort("auto-old", 3000, "auto", "synced", lead_seconds=(300,), days=(33, 395)),
    Cohort("people-old", 2770, "people", "synced", lead_seconds=(36000,), wait_seconds=(18000,), approved_for="team",
           days=(33, 395)),
)


@dataclass(frozen=True)
class Namespace:
    """One namespace of cluster SEED. `state` is managed, unmanaged or excluded (a name that core/naming.py reserves).
    A managed one has a quota: (used, hard) of requests.cpu in millicores, requests.memory in bytes and pods; and `peaks`,
    the 14-day usage peaks of CPU in cores and memory in bytes that its usage sweep reads, None when it has no usage."""
    name: str
    state: str
    team: str | None = None
    app: str | None = None
    tier: str | None = None
    cpu: tuple[int, int] | None = None
    memory: tuple[int, int] | None = None
    pods: tuple[int, int] | None = None
    peaks: tuple[float, float] | None = None


@dataclass(frozen=True)
class Request:
    """One change request, seeded or sent. `approved` is people's approval, the request's `approved` event (#889): None
    for a policy's approval, a rejection or a request still pending. `counted_for` is the group each decision row counted
    for (None: an approval from before migration 0004). `events` are its lifecycle events, in order."""
    request_id: str
    namespace: str
    team: str
    approval: str
    status: str
    created: datetime
    approved: datetime | None
    merged: datetime | None
    finished: datetime | None
    counted_for: tuple[str | None, ...]
    events: tuple[tuple[str, datetime], ...]
    cluster_id: str = CLUSTER
    auto_fallback: str | None = None             # a stopped policy can also leave a live request with no seats


@dataclass(frozen=True)
class Plan:
    seed: int = 92
    managed: int = 5000
    unmanaged: int = 600
    reserved: int = 50
    teams: int = 50
    environment: str = "dev"
    team_key: str = "cmapi.net/team"             # metadata-keys.yaml teamKey of the instance
    platform_group: str = "approver-platform"    # approval-rules.yaml defaults.group of the instance
    nodes: int = 3
    peak_range: tuple[float, float] = (0.05, 1.2)   # a peak is this share of its quota's hard value, drawn evenly
    no_usage_every: int = 10                     # every n-th managed namespace has no usage figure; 0: none
    cohorts: tuple[Cohort, ...] = DEFAULT_COHORTS
    # The age of each cluster's one capacity snapshot, seconds before the anchor (seed.py writes them).
    snapshot_ages: Mapping[str, float] | None = None
    cluster: str = CLUSTER

    @property
    def snapshot_ages_by_cluster(self) -> Mapping[str, float]:
        return {self.cluster: 7200.0} if self.snapshot_ages is None else self.snapshot_ages

    @cached_property
    def namespaces(self) -> tuple[Namespace, ...]:
        """Every namespace, managed first. The names start with each letter of the alphabet in turn, so the list's letter
        jump (`startsWith`) has every letter."""
        rng = random.Random(self.seed)
        letters = string.ascii_lowercase
        out = []
        for i in range(self.managed):
            app = APPS[(i // len(letters)) % len(APPS)]
            tier = rng.choice(sorted(TIERS))
            cpu_hard, memory_hard, pods_hard = TIERS[tier]
            cpu = (rng.randint(0, cpu_hard), cpu_hard)
            memory = (rng.randint(0, memory_hard // MI) * MI, memory_hard)
            pods = (rng.randint(0, pods_hard), pods_hard)
            low, high = self.peak_range
            peaks = (round(rng.uniform(low, high) * cpu_hard / 1000, 3), float(int(rng.uniform(low, high) * memory_hard)))
            if self.no_usage_every and i % self.no_usage_every == self.no_usage_every - 1:
                peaks = None
            out.append(Namespace(f"{letters[i % len(letters)]}{app}-{i:04d}", "managed", f"lt-team-{i % self.teams:02d}",
                                 app, tier, cpu, memory, pods, peaks))
        out += [Namespace(f"u{letters[i % len(letters)]}-scratch-{i:04d}", "unmanaged") for i in range(self.unmanaged)]
        # Reserved by core/naming.py's built-in patterns openshift-* and kube-*, whatever the instance adds.
        out += [Namespace(f"{'openshift' if i % 2 == 0 else 'kube'}-lt-{i:03d}", "excluded") for i in range(self.reserved)]
        return tuple(out)

    def counts(self) -> dict[str, int]:
        """The namespaces of each state: what cmapi_namespaces{cluster_id="SEED"} reports for this cluster."""
        found = Counter(n.state for n in self.namespaces)
        return {state: found[state] for state in ("managed", "unmanaged", "excluded")}

    def objects(self, kind: str) -> list[dict[str, Any]]:
        """The plan's objects of one kind as the API server would hold them, without the fields that the server sets (uid,
        resourceVersion, creationTimestamp): standin.py adds those."""
        if kind == "Namespace":
            return [self._namespace(n) for n in self.namespaces]
        if kind == "ResourceQuota":
            return [self._quota(n) for n in self.namespaces if n.state == "managed"]
        if kind == "Node":
            return [self._node(i) for i in range(self.nodes)]
        if kind == "LimitRange":
            return []
        raise KeyError(f"the plan holds no {kind}")

    def _namespace(self, n: Namespace) -> dict[str, Any]:
        labels = {"kubernetes.io/metadata.name": n.name}
        if n.state == "managed":
            labels.update({"cmapi.net/managed": "true", self.team_key: n.team, "cmapi.net/app": n.app,
                           "cmapi.net/tier": n.tier, "cmapi.net/env": self.environment})
        return {"metadata": {"name": n.name, "labels": labels}, "spec": {"finalizers": ["kubernetes"]},
                "status": {"phase": "Active"}}

    @staticmethod
    def _quota(n: Namespace) -> dict[str, Any]:
        """A managed namespace's ResourceQuota, named as cmapi names its own (`<namespace>-quota`)."""
        hard ={"requests.cpu": cpu_text(n.cpu[1]), "requests.memory": memory_text(n.memory[1]), "pods": str(n.pods[1])}
        used = {"requests.cpu": cpu_text(n.cpu[0]), "requests.memory": memory_text(n.memory[0]), "pods": str(n.pods[0])}
        return {"metadata": {"name": f"{n.name}-quota", "namespace": n.name, "labels": {"cmapi.net/managed": "true"}},
                "spec": {"hard": hard}, "status": {"hard": dict(hard), "used": used}}

    @staticmethod
    def _node(i: int) -> dict[str, Any]:
        resources = {"cpu": "16", "memory": "64Gi", "pods": "250"}
        return {"metadata": {"name": f"seed-worker-{i}",
                             "labels": {"node-role.kubernetes.io/worker": "", "topology.kubernetes.io/zone": f"zone-{i % 3}"}},
                "spec": {}, "status": {"capacity": dict(resources), "allocatable": dict(resources),
                                       "conditions": [{"type": "Ready", "status": "True"}]}}

    def requests(self, anchor: datetime) -> list[Request]:
        """The request history, as of `anchor` (an aware UTC time: when it is seeded). ValueError for a cohort that cannot
        happen: an event after the anchor or near the KPI window's start, a lead not after the decision, an auto request
        that people decide, or more open requests than managed namespaces."""
        managed = [n for n in self.namespaces if n.state == "managed"]
        schedule = []
        for cohort in self.cohorts:
            after, status = OUTCOMES[cohort.outcome]
            if cohort.approval not in APPROVALS:
                raise ValueError(f"cohort {cohort.name}: approval is one of {APPROVALS}, not {cohort.approval!r}")
            if cohort.approval == "auto" and cohort.outcome in ("rejected", "pending"):
                raise ValueError(f"cohort {cohort.name}: a policy's approval is never rejected or pending")
            low, high = cohort.days
            for j in range(cohort.count):
                created = anchor - timedelta(days=low + (high - low) * (j + 0.5) / cohort.count)
                schedule.append((created, len(schedule), cohort, j, after, status))

        # Offer namespaces round-robin in submit order. A closed request can lend its namespace
        # again at its finish. A final-open one never returns to the queue (even sync_failed).
        pool = deque((ns, None) for ns in managed)
        per_day: Counter[str] = Counter()
        assigned = {}
        for created, order, cohort, j, after, status in sorted(schedule):
            for _ in range(len(pool)):
                ns, release = pool.popleft()
                if release is None or release <= created:
                    break
                pool.append((ns, release))
            else:
                raise ValueError(f"cohort {cohort.name}: more open requests than managed namespaces")
            day = created.strftime("%Y%m%d")
            per_day[day] += 1
            rid = f"req-{day}-{900000 + per_day[day]}"
            request = self._request(cohort, j, rid, ns, created, after, status)
            assigned[order] = request
            if request.status not in OPEN:
                pool.append((ns, request.finished))
        out = [assigned[i] for i in range(len(schedule))]
        self._check_times(out, anchor)
        return out

    def _request(self, cohort: Cohort, j: int, request_id: str, ns: Namespace, created: datetime,
                 after: tuple[str, ...], status: str) -> Request:
        lead = timedelta(seconds=cohort.lead_seconds[j % len(cohort.lead_seconds)])
        wait = timedelta(seconds=cohort.wait_seconds[j % len(cohort.wait_seconds)])
        approved: datetime | None = None
        counted_for: tuple[str | None, ...] = ()
        if cohort.approval == "auto":
            decided = created
            events = [("plan_auto_approved", created)]
        else:
            decided = created + wait
            events = [("plan_needs_approval", created)]
            if wait < timedelta(0):
                raise ValueError(f"cohort {cohort.name}: decision before submission")
            if status != "pending_approval":
                group = {"platform": self.platform_group, "team": f"approver-{ns.team}", "legacy": None}[cohort.approved_for]
                counted_for = (group,)
                if status == "rejected":
                    events.append(("rejected", decided))
                else:
                    events.append(("approved", decided))
                    approved = decided
        if after:
            finish = created + lead
            if finish <= decided:
                raise ValueError(f"cohort {cohort.name}: a lead of {lead} is not after the decision at {wait}")
            step = (finish - decided) / len(after)
            events += [(event, decided + step * (i + 1)) for i, event in enumerate(after)]
        merged = next((at for event, at in events if event == "merged"), None)
        finished = events[-1][1] if status in FINISHING else None
        return Request(request_id, ns.name, ns.team or "", cohort.approval, status, created, approved, merged, finished,
                       counted_for, tuple(events), cluster_id=self.cluster,
                       auto_fallback=FALLBACK_GUARD if cohort.approval == "fallback" else None)

    @staticmethod
    def _check_times(requests: list[Request], anchor: datetime) -> None:
        start = anchor - timedelta(days=WINDOW_DAYS)
        edge = timedelta(days=EDGE_DAYS)
        for r in requests:
            for event, at in r.events:
                if at > anchor:
                    raise ValueError(f"{r.request_id}: {event} at {at} is after the anchor {anchor}")
                if abs(at - start) < edge:
                    raise ValueError(f"{r.request_id}: {event} at {at} is within {EDGE_DAYS:g} day of the KPI window's start")


def cpu_text(millicores: int) -> str:
    """A CPU quantity as the API server writes one: whole cores, else millicores."""
    return str(millicores // 1000) if millicores % 1000 == 0 else f"{millicores}m"


def memory_text(size: int) -> str:
    """A memory quantity in the largest binary suffix that holds it exactly."""
    for suffix, unit in (("Gi", GI), ("Mi", MI)):
        if size and size % unit == 0:
            return f"{size // unit}{suffix}"
    return str(size)


def run_plan() -> Plan:
    """Retain all 15,000 records and their decision/event counts. Only the small
    active cohorts influence the 30-day KPIs. Keep pending requests recent."""
    from dataclasses import replace

    active = (
        Cohort("active-auto", 8, "auto", "synced", (420, 420, 420, 420, 420, 480, 900, 900)),
        Cohort("active-human", 5, "people", "synced", (44000, 45000, 46000, 100000, 110000),
               (15000, 16000, 18000, 90000, 95000), days=(3, 25)),
    )
    historical = []
    for c in DEFAULT_COHORTS:
        if c.outcome == "pending" or c.days[0] > WINDOW_DAYS:
            historical.append(c)
            continue
        removed = {"auto-synced": 8, "people-platform": 5}.get(c.name, 0)
        historical.append(replace(c, count=c.count - removed, days=(35, 395)))
    return Plan(unmanaged=548, cohorts=tuple(historical) + active)


def recovery_requests(anchor: datetime) -> list[Request]:
    """One historical replay after the real writes, to move day-scale targets back."""
    from dataclasses import replace

    plan = Plan(cohorts=(Cohort("slow-auto", 8, "auto", "synced", (1200,)),
                         Cohort("slow-human", 40, "people", "synced", (120000,), (100000,), days=(4, 20))))
    return [replace(r, request_id=f"req-{r.created:%Y%m%d}-{800000+i}", namespace=f"lt-history-{i}-dev")
            for i, r in enumerate(plan.requests(anchor))]
