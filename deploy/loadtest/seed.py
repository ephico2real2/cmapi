"""Writes the load test's plan (plan.py) into cmapi's database, through cmapi's own code where it has some (#92).

- The request history. Each planned request is a clone of a real request that the run made through the API first (a
  template: one a policy approved, one people approved), with the plan's namespace, times, status, requirement and
  approvals. The requester and approval shapes come from the templates. Each synthetic plan carries one namespace
  manifest and its hash. No Git revision, PR or job belongs to the clone. Its events are checked with transition(),
  so no seeded status is one the lifecycle cannot reach. The worker's delivery marks (branch_pushed, ci, apply_started,
  merge_verified) are not seeded: no KPI and no list reads them, and a seeded request has no branch or job of its own.
- The usage sweep of the plan's cluster: cmapi's sweep (capacity/sweep.py sweep_cluster, VerdictRepo.store), with a usage
  source that gives the plan's 14-day peaks where Thanos would.
- One capacity snapshot of each cluster of plan.snapshot_ages: cmapi's capacity/snapshots.py build_rows and
  SnapshotRepo.put, from the plan's nodes.

Run, on a database with no seeded rows, after the two template requests:
    CMAPI_DATABASE_URL=... python seed.py --auto-template req-... --people-template req-...
It prints one JSON line: the anchor (the oracle's "now" for this history), the rows written and the seconds of each part.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Mapping

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from cmapi.capacity.snapshots import SnapshotRepo, build_rows, floor_to_interval, node_facts
from cmapi.capacity.sweep import VerdictRepo, sweep_cluster
from cmapi.capacity.usage import Figures, NamespaceUsage, QuotaHistory
from cmapi.capacity.verdicts import AnalysisSettings
from cmapi.core.capacity import SNAPSHOT_INTERVAL_DEFAULT
from cmapi.core.db import Database
from cmapi.core.db.models import ApprovalRow, ChangeRequestRow, RequestEventRow
from cmapi.core.db.repo import requirement_from_json, requirement_to_json
from cmapi.core.errors import Problem
from cmapi.core.lifecycle import Event, transition
from cmapi.core.registry import ClusterPolicy, ClusterState
from cmapi.core.render.manifests import diff_files, folder, plan_hash
from plan import APPROVALS, FALLBACK_GUARD, Plan, Request, run_plan

SEEDER = "cmapi-seed"                       # who a seeded event names, but for a decision, which names its approver
NOTE = "seeded by the load test (#92)"
DECISIONS = ("approved", "rejected")

# Columns that still describe the synthetic request. Git references have no historical counterpart.
KEPT = ("instance", "plugin", "action", "reason", "justification", "requester", "requester_sub",
        "requester_kind", "requester_client", "requester_username")


def historical_plan(r: Request, template: ChangeRequestRow, env: str, team_key: str) -> dict[str, Any]:
    """The stored-files form read by jobs.delivery.rendered when spec is null. JSON is valid YAML."""
    tier = template.plan["facts"]["tier"]
    labels = {"cmapi.net/cluster-id": r.cluster_id, "cmapi.net/managed": "true", "cmapi.net/env": env,
              "cmapi.net/tier": tier, team_key: r.team}
    manifest = {"apiVersion": "v1", "kind": "Namespace", "metadata": {
        "name": r.namespace, "labels": labels,
        "annotations": {"cmapi.net/request-id": r.request_id, "cmapi.net/instance": template.instance}}}
    files = {folder(r.cluster_id, r.namespace) + "namespace.yaml": json.dumps(manifest)}
    facts = {"plugin": template.plugin, "action": template.action, "clusterId": r.cluster_id, "namespace": r.namespace,
             "environment": env, "team": r.team, "tier": tier}
    capacity = {key: template.plan["capacity"][key] for key in ("status", "fresh")}
    return {"spec": None, "files": files, "prev": {}, "changes": diff_files({}, files), "facts": facts,
            "capacity": capacity, "findings": [], "beyondTier": None, "placementId": None}


def check_path(r: Request) -> list[str]:
    """The status after each of the request's events, by cmapi's lifecycle; ValueError when the lifecycle refuses an event or
    ends anywhere but the planned status."""
    state = None
    after: list[str] = []
    for event, _ in r.events:
        try:
            state = transition(state, Event(event)).after
        except Problem as exc:
            raise ValueError(f"{r.request_id}: the lifecycle refuses {event} in {after[-1] if after else 'a new request'}: "
                             f"{exc.detail}") from None
        after.append(state.value)
    if not after or after[-1] != r.status:
        raise ValueError(f"{r.request_id}: its events end in {after[-1:]}, not the planned {r.status}")
    return after


def history(session: Session, requests: list[Request], templates: Mapping[str, str], env: str,
            team_key: str = "cmapi.net/team") -> int:
    """Writes each request, its events and its decision rows, cloned from `templates` ({"auto": request ID of a request a
    policy approved, "people": one people approved}). Returns the number of requests written."""
    rows = {kind: session.get(ChangeRequestRow, rid) for kind, rid in templates.items()}
    if set(rows) != {"auto", "people"} or None in rows.values():
        raise ValueError(f"the templates are one auto and one people request that exist, not {dict(templates)}")
    auto, people = rows["auto"], rows["people"]
    if not str((auto.requirement or {}).get("auto") or "").startswith("auto:") or \
            (people.requirement or {}).get("auto") is not None:
        raise ValueError("the auto template is a request a policy approved, and the people template one people approved")
    if any((row.plugin, row.action) != ("namespaces", "create") for row in rows.values()):
        raise ValueError("the seed needs namespace-create templates")
    human = requirement_from_json(people.requirement)
    if human is None or human.total != 1 or len(human.slots) != 1:
        raise ValueError("the people template needs one approval seat")
    approver = session.scalars(select(ApprovalRow).where(ApprovalRow.request_id == people.request_id,
                                                         ApprovalRow.decision == "approve")).first()
    if approver is None:
        raise ValueError(f"the people template {people.request_id} has no approval to copy the approver from")
    seat = human.slots[0]
    if human.token_group(seat.group) not in approver.groups:
        raise ValueError("the template approver does not hold its required group")
    clones: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    for r in requests:
        statuses = check_path(r)
        template = auto if r.approval == "auto" else people
        if r.approval not in APPROVALS:
            raise ValueError(f"{r.request_id}: unknown historical approval {r.approval!r}")
        decided = next((at for event, at in r.events if event in DECISIONS), None)
        if len(r.counted_for) != int(decided is not None):
            raise ValueError(f"{r.request_id}: each human decision needs one recorded group")
        requirement = auto.requirement
        username, sub, groups = approver.username, approver.approver_sub, approver.groups
        if r.approval != "auto":
            group = (r.counted_for[0] if r.counted_for else None) or seat.group
            guard = (r.auto_fallback or FALLBACK_GUARD) if r.approval == "fallback" else None
            req = replace(human, auto_fallback=guard)
            if group != seat.group:
                reason = f"historical approval by {group}"
                req = replace(req, slots=(replace(seat, group=group, reason=reason),), reasons=(reason,))
                username, sub, groups = f"lt-{group}", f"loadtest:{group}", [req.token_group(group)]
            requirement = requirement_to_json(req)
        entered_approved = next((at for (event, at), s in zip(r.events, statuses) if s == "approved"), None)
        # A fallback matched the auto policy before a guard sent it to people.
        plan = historical_plan(r, auto if r.approval == "fallback" else template, env, team_key)
        clones.append({**{key: getattr(template, key) for key in KEPT}, "request_id": r.request_id,
                       "cluster_id": r.cluster_id, "namespace": r.namespace, "env": env, "team": r.team,
                       "status": r.status, "requirement": requirement, "plan": plan, "plan_hash": plan_hash(plan["files"]),
                       "attempts": 0, "created_at": r.created, "updated_at": r.events[-1][1], "approved_at": entered_approved,
                       "merged_at": r.merged, "finished_at": r.finished})
        for (event, at), state in zip(r.events, statuses):
            if event == "approved":
                # RequestRepo.record_approval's own event, before the move that the approval completes.
                events.append(_event(r, "approval", at, "pending_approval", username, NOTE))
            # The submit's event names the requester, as Pipeline.submit writes it; a decision its approver.
            by = username if event in DECISIONS else \
                template.requester_username if event.startswith("plan_") else SEEDER
            events.append(_event(r, event, at, state, by, NOTE))
        for group in r.counted_for:
            decisions.append({"request_id": r.request_id, "approver_sub": sub, "username": username,
                              "groups": groups, "decision": "reject" if r.status == "rejected" else "approve",
                              "counted_for": group, "comment": NOTE, "at": decided})
    if clones:
        session.execute(insert(ChangeRequestRow.__table__), clones)
    if events:
        session.execute(insert(RequestEventRow), events)
    if decisions:
        session.execute(insert(ApprovalRow), decisions)
    return len(clones)


def _event(r: Request, event: str, at: datetime, state: str, by: str, note: str) -> dict[str, Any]:
    return {"request_id": r.request_id, "at": at, "event": event, "status": state, "by": by, "note": note}


class PlanUsage:
    """The plan's 14-day usage peaks where Thanos would give them (capacity/usage.py, UsageSource.cluster). A namespace with
    no peaks is left out, as Thanos leaves out one with no sample: the sweep then gives it insufficient-data."""
    configured = True

    def __init__(self, plan: Plan):
        self.plan = plan

    def cluster(self, cluster_id: str, *, idle_days: int, ceiling: float, at: datetime) -> dict[str, NamespaceUsage]:
        out = {}
        for n in self.plan.namespaces:
            if n.state != "managed" or n.peaks is None or n.cpu is None or n.memory is None:
                continue
            cpu, memory = n.peaks
            share = {"cpu": n.cpu[0] / n.cpu[1], "memory": n.memory[0] / n.memory[1]}
            out[n.name] = NamespaceUsage("ok", None, 1.0, cpu=Figures(cpu, cpu, cpu, cpu, cpu),
                                         memory=Figures(memory, memory, memory, memory, memory),
                                         quota={r: QuotaHistory(share[r], 0.0, share[r]) for r in share}, evaluated_at=at)
        return out


def sweep(session: Session, plan: Plan, at: datetime, analysis: AnalysisSettings | None = None) -> int:
    """The plan's cluster's usage sweep at `at`, judged and stored by cmapi's sweep. Returns the namespaces swept."""
    policy = ClusterPolicy(plan.cluster, plan.environment, f"clusters/{plan.cluster}", writes=False)
    st = ClusterState(plan.cluster, policy, cache=SimpleNamespace(all=plan.objects))  # type: ignore[arg-type] - reads `all` only
    swept = sweep_cluster(st, PlanUsage(plan), analysis or AnalysisSettings(None, {plan.environment}), at)
    if swept is None:
        raise ValueError(f"cmapi's sweep found no environment or cache for {plan.cluster}")
    VerdictRepo(session).store(swept)
    return len(swept.verdicts)


def snapshots(session: Session, plan: Plan, anchor: datetime, interval_seconds: int = SNAPSHOT_INTERVAL_DEFAULT) -> int:
    """One complete capacity snapshot of each cluster of plan.snapshot_ages, from the plan's nodes. Returns the clusters."""
    if interval_seconds <= 0:
        raise ValueError("snapshot interval must be positive")
    nodes = [node_facts(obj, ()) for obj in plan.objects("Node")]
    repo = SnapshotRepo(session)
    for cluster, age in plan.snapshot_ages_by_cluster.items():
        at = floor_to_interval(anchor - timedelta(seconds=age), interval_seconds)
        repo.put(build_rows(cluster, at, interval_seconds, nodes, None, None))
    return len(plan.snapshot_ages_by_cluster)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Seed cmapi's database with the load test's plan (#92).")
    parser.add_argument("--auto-template", required=True, help="a request that a policy approved, made through the API")
    parser.add_argument("--people-template", required=True, help="a request that people approved, made through the API")
    parser.add_argument("--interval-seconds", type=int, default=SNAPSHOT_INTERVAL_DEFAULT,
                        help="capacity.yaml snapshotInterval, in seconds")
    parser.add_argument("--run-plan", action="store_true")
    args = parser.parse_args(argv)
    plan, anchor = (run_plan() if args.run_plan else Plan()), datetime.now(timezone.utc)
    templates = {"auto": args.auto_template, "people": args.people_template}
    written: dict[str, int] = {}
    seconds: dict[str, float] = {}
    began = time.monotonic()
    # One transaction: a seed that fails part way leaves nothing behind to clash with the next attempt's request IDs.
    with Database(os.environ["CMAPI_DATABASE_URL"]).session() as s:
        written["requests"] = history(s, plan.requests(anchor), templates, plan.environment, plan.team_key)
        seconds["requests"], began = round(time.monotonic() - began, 3), time.monotonic()
        written["swept"] = sweep(s, plan, anchor)
        seconds["swept"], began = round(time.monotonic() - began, 3), time.monotonic()
        written["snapshots"] = snapshots(s, plan, anchor, args.interval_seconds)
        seconds["snapshots"] = round(time.monotonic() - began, 3)
    print(json.dumps({"anchor": anchor.isoformat(), "written": written, "seconds": seconds}))


if __name__ == "__main__":
    main()
