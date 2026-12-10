"""Response bodies built from rows: the ChangeRequest view every request route returns."""
from __future__ import annotations

from typing import Any, Mapping

from cmapi.core.approvals import ApprovalLedger
from cmapi.core.db.models import ChangeRequestRow
from cmapi.core.db.repo import RequestRepo, requirement_from_json
from cmapi.core.identity.checks import public_record
from cmapi.core.pipeline import approval_view
from cmapi.core.render.manifests import diff_files


def request_view(repo: RequestRepo, row: ChangeRequestRow, *, with_events: bool = True,
                 ledgers: Mapping[str, ApprovalLedger] | None = None) -> dict[str, Any]:
    ledger = repo.ledger(row) if ledgers is None else ledgers.get(row.request_id)
    events = [{"at": e.at, "event": e.event, "status": e.status, "by": e.by, "note": e.note}
              for e in repo.events(row.request_id)] if with_events else []
    return request_body(row, ledger, events)


def request_body(row: ChangeRequestRow, ledger: ApprovalLedger | None, events: list[dict]) -> dict[str, Any]:
    req = requirement_from_json(row.requirement)
    plan = row.plan or {}
    pr = row.pr or None
    base = f"/api/v1/requests/{row.request_id}"
    links = {"self": base, "events": f"{base}/events"}
    if pr:
        links["pr"] = pr["url"]
    return {
        "requestId": row.request_id, "instance": row.instance, "clusterId": row.cluster_id, "namespace": row.namespace,
        "env": row.env, "plugin": row.plugin, "action": row.action, "reason": row.reason,
        "justification": row.justification, "status": row.status, "planHash": row.plan_hash, "baseSha": row.base_sha,
        # submittedBySub and clientOwners are what the ledger needs (self-approval through onBehalfOf, #789); they are not
        # part of the public contract, so they stay in the row and out of the response.
        "approval": approval_view(req, ledger), "requester": public_record(row.requester),
        "pr": None if not pr else {"number": pr["number"], "url": pr["url"], "branch": pr["branch"], "head": pr["head"][:8]},
        "mergeSha": row.merge_sha and row.merge_sha[:8],
        "files": diff_files(plan.get("prev", {}), plan.get("files", {})),
        "beyondTier": plan.get("beyondTier"),
        "events": events,
        "createdAt": row.created_at, "updatedAt": row.updated_at, "links": links,
    }
