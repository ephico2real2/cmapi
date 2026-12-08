"""The operations router (docs/02, routers/operations.py; story #26, criterion 3): start a template, list the runs, read one as
the status of record, and cancel one. "The same on every engine" (docs/02): the engine named in integrations.yaml runs the
steps; this build has the built-in engine, which runs them in the cmapi worker with their state in PostgreSQL.

Each route needs `operations:run` where the run acts: in each environment a tiers-rerender names, in the environment of the
cluster that rebuild-verify or cluster-onboard names, and in every environment (an unrestricted grant) for a run of the whole
instance or of a cluster that clusters.yaml does not name yet, as `:probe` asks for an import with no environment (routers/me.py).
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import Depends, Header, Path, Query
from pydantic import Field
from sqlalchemy import select
from starlette.convertors import StringConvertor, register_url_convertor

from cmapi import __version__
from cmapi.core.config import environment_not_served
from cmapi.core.context import AppContext
from cmapi.core.db.models import OperationRow, OperationStepRow
from cmapi.core.db.repo import AuditRepo, fingerprint, utcnow
from cmapi.core.docs import DocumentedRouter
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.listquery import ListQuery
from cmapi.core.models import Api, PageInfo, RequestBody
from cmapi.core.observability import AUTHZ_DENIED
from cmapi.core.operations import FINAL_RUN, OperationTemplate, lock_engine, new_operation_id, progress
from cmapi.routers import Cursor, Limit, ctx, require

PERMISSION = "operations:run"

router = DocumentedRouter("operations", prefix="/api/v1", version=__version__, group="Operations",
                          description="Operations: runs of a template of steps (tiers-rerender, rebuild-verify, reconcile, "
                                      "cluster-onboard) that report each step's progress, retry a step that fails, and open "
                                      "ordinary requests, approved as any request is, for every change they make.")

RunPhase = Literal["Pending", "Running", "Succeeded", "Failed", "Error", "Stopped"]
StepPhase = Literal["Pending", "Running", "Waiting", "Succeeded", "Skipped", "Failed", "Error", "Stopped"]
OperationId = Annotated[str, Path(description="The operation's ID, as the start returned it.", examples=["op-20261201-3f9a1c2e"])]


class OperationIdConvertor(StringConvertor):
    """An operation ID in a path: never a colon, which starts a custom method (Google AIP-136), as RequestIdConvertor
    (routers/requests.py) keeps `:cancel` from reading as an ID."""
    regex = "[^/:]+"


register_url_convertor("operation_id", OperationIdConvertor())


class OperationStart(RequestBody):
    template: str = Field(description="The template to run: `tiers-rerender`, `rebuild-verify`, `reconcile` or "
                                      "`cluster-onboard`", examples=["tiers-rerender"])
    parameters: dict[str, Any] = Field(default_factory=dict,
                                       description="The template's parameters. tiers-rerender: `tier`, `environments`, and "
                                                   "optionally `clusterSelector` ({matchLabels}), `batchSize` (default 20) and "
                                                   "`maxOpenPerCluster` (default 5). rebuild-verify: `cluster-id`, and "
                                                   "optionally `parallelism` (default 10). cluster-onboard: `cluster-id`. "
                                                   "reconcile: none",
                                       examples=[{"tier": "small", "environments": ["dev"]}])


class OperationStep(Api):
    step: str = Field(description="The step's name in its template", examples=["rerender-namespace"])
    item: str = Field(description="The fan-out item, such as `<cluster>/<namespace>`; empty for a step that is not fanned out",
                      examples=["CRC/payments-dev"])
    cluster_id: str = Field(description="The item's cluster; empty when the step is not about one cluster", examples=["CRC"])
    phase: StepPhase = Field(description="Pending (not started), Running (queued or running now), Waiting (for a request, an "
                                         "import or a retry's backoff), or final: Succeeded, Skipped, Failed, Error (the "
                                         "engine failed) or Stopped (cancelled)", examples=["Waiting"])
    attempts: int = Field(description="Failed attempts so far; the template's retry block retries until its limit",
                          examples=[0])
    outputs: dict[str, Any] | None = Field(description="What the step recorded: a request it opened (`requestId`), its "
                                                       "`outcome`, a `note`, and the step's own results",
                                           examples=[{"requestId": "req-20261201-0001", "outcome": "pending_approval",
                                                      "note": "request req-20261201-0001 is pending_approval"}])
    last_error: str | None = Field(description="The last failure, with the problem code where there is one",
                                   examples=[None])
    started_at: datetime | None = Field(description="When the step first ran", examples=["2026-12-01T10:00:00Z"])
    finished_at: datetime | None = Field(description="When it reached a final phase", examples=[None])


class OperationProgress(Api):
    total: int = Field(description="Step rows so far: a fan-out step has one per item", examples=[4])
    finished: int = Field(description="Rows in a final phase", examples=[1])
    phases: dict[str, int] = Field(description="Rows in each phase", examples=[{"Succeeded": 1, "Waiting": 3}])


class OperationLinks(Api):
    self: str = Field(description="This operation", examples=["/api/v1/operations/op-20261201-3f9a1c2e"])
    cancel: str = Field(description="Where to cancel it", examples=["/api/v1/operations/op-20261201-3f9a1c2e:cancel"])


class OperationSummary(Api):
    operation_id: str = Field(description="The operation's ID", examples=["op-20261201-3f9a1c2e"])
    template: str = Field(description="The template it runs", examples=["tiers-rerender"])
    engine: str = Field(description="The engine that runs it", examples=["builtin"])
    run_name: str = Field(description="The run's name on its engine: the operation's ID on the built-in engine",
                          examples=["op-20261201-3f9a1c2e"])
    phase: RunPhase = Field(description="Pending, Running, or final: Succeeded, Failed (a step failed), Error (the engine "
                                        "failed) or Stopped (cancelled)", examples=["Running"])
    parameters: dict[str, Any] = Field(description="The parameters it was started with, with their defaults",
                                       examples=[{"tier": "small", "environments": ["dev"], "batchSize": 20,
                                                  "maxOpenPerCluster": 5}])
    environments: list[str] | None = Field(description="Where it acts; null for the whole instance", examples=[["dev"]])
    started_by: str = Field(description="The username of the person who started it", examples=["opal"])
    started_at: datetime = Field(description="When it started", examples=["2026-12-01T10:00:00Z"])
    finished_at: datetime | None = Field(description="When it ended", examples=[None])
    cancel_requested_by: str | None = Field(description="Who asked to cancel it", examples=[None])
    cancel_requested_at: datetime | None = Field(description="When", examples=[None])
    progress: OperationProgress = Field(description="Its step rows, counted by phase")
    links: OperationLinks = Field(description="Links")


class Operation(OperationSummary):
    steps: list[OperationStep] = Field(description="Every step row, in the template's order")
    report: dict[str, Any] | None = Field(description="Once it ended: each step's rows by phase, and each item that did not "
                                                      "succeed, or that found something, with why. A step that is not fanned "
                                                      "out also names the requests it opened (`requests`) and, when it "
                                                      "failed, why (`outcome`, `note`, `error`) and the namespace it left "
                                                      "(`namespace`)",
                                          examples=[None])


class OperationPage(Api):
    items: list[OperationSummary] = Field(description="One page of operations, newest first")
    page: PageInfo = Field(description="Paging")
    letters: dict[str, int] = Field(description="Rows per first letter of the template", examples=[{"T": 2}])


def start_key(idempotency_key: str | None = Header(default=None, alias="Idempotency-Key",
                                                    examples=["0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10"],
                                                    description="A new random value for each new operation, such as a UUID, "
                                                                "of at most 100 characters. Required. The same caller retrying "
                                                                "the same body with the same key gets the original request in "
                                                                "its current state: the operation that the key started, as "
                                                                "`GET /api/v1/operations/{id}` returns it now, for as long as "
                                                                "the operation is kept. The same key with another body is 409 "
                                                                "`idempotency-replay`.")) -> str:
    if not idempotency_key:
        raise Problem.bad_request("idempotency-key-required", "Idempotency-Key header is required on writes")
    if len(idempotency_key) > 100:
        raise Problem.bad_request("idempotency-key-required", "Idempotency-Key is at most 100 characters")
    return idempotency_key


def _require(c: AppContext, who: Identity, permission: str, environments: list[str] | None) -> None:
    """The permission in each environment where the run acts; for a run with none named, an unrestricted grant (env "")."""
    try:
        for env in environments or [""]:
            if not c.cfg.roles.allowed(who, permission, env):
                if env and c.cfg.roles.allowed(who, permission):
                    c.cfg.roles.require(who, permission, env)            # 403 environment-forbidden, naming where it holds
                raise Problem.forbidden(f"Missing permission {permission} "
                                        + (f"in {env}" if env else "in every environment: this operation acts on the "
                                                                   "whole instance or on a cluster with no environment"),
                                        code="environment-forbidden" if c.cfg.roles.allowed(who, permission) else "forbidden")
    except Problem:
        AUTHZ_DENIED.labels(permission).inc()
        raise


def _environments(c: AppContext, template: OperationTemplate, p: dict[str, Any]) -> list[str] | None:
    """Where a run of this template acts, from its parameters: what the permission is checked in."""
    if template.scope == "environments":
        for env in p["environments"]:
            if env not in c.cfg.allowed_environments:
                raise environment_not_served(c.cfg, env)
        return sorted(p["environments"])
    if template.scope in ("cluster", "new-cluster"):
        st = c.registry.clusters.get(p["cluster-id"])
        if st is None and template.scope == "cluster":
            c.registry.get(p["cluster-id"])                   # 404 cluster-not-found
        return [st.environment] if st is not None and st.environment else None
    return None


def view(row: OperationRow, steps: list[OperationStepRow] | None) -> dict[str, Any]:
    out = {"operationId": row.operation_id, "template": row.template, "engine": row.engine, "runName": row.run_name,
           "phase": row.phase, "parameters": row.parameters, "environments": row.environments,
           "startedBy": row.started_by.get("username"), "startedAt": row.started_at, "finishedAt": row.finished_at,
           "cancelRequestedBy": row.cancel_requested_by, "cancelRequestedAt": row.cancel_requested_at,
           "links": {"self": f"/api/v1/operations/{row.operation_id}",
                     "cancel": f"/api/v1/operations/{row.operation_id}:cancel"}}
    return out if steps is None else {**out, "steps": [_step_view(r) for r in steps]}


def _step_view(r: OperationStepRow) -> dict[str, Any]:
    return {"step": r.step, "item": r.item, "clusterId": r.cluster_id, "phase": r.phase, "attempts": r.attempts,
            "outputs": r.outputs, "lastError": r.last_error, "startedAt": r.started_at, "finishedAt": r.finished_at}


def _full(c: AppContext, s: Any, row: OperationRow) -> dict[str, Any]:
    template = c.operations.templates.get(row.template)
    rows = list(s.scalars(select(OperationStepRow).where(OperationStepRow.operation_id == row.operation_id)))
    order = {st.name: i for i, st in enumerate(template.steps)} if template else {}
    rows.sort(key=lambda r: (order.get(r.step, len(order)), r.item))
    return {**view(row, rows), "progress": progress(rows), "report": row.report}


def _get(s: Any, operation_id: str, *, lock: bool = False) -> OperationRow:
    q = select(OperationRow).where(OperationRow.operation_id == operation_id)
    row = s.scalars(q.with_for_update() if lock else q).first()
    if row is None:
        raise Problem(404, "object-not-found", f"No operation {operation_id}")
    return row


@router.write("/operations", summary="Start an operation",
              returns="The operation, started: its first steps are queued for the worker. `links.self` is its status.",
              permission=PERMISSION, response_model=Operation,
              problems=["operation-template-unknown", "validation-failed", "environment-forbidden", "environment-not-served",
                        "cluster-not-found", "policy-violation", "idempotency-key-required",
                        "idempotency-replay", "operations-engine-unavailable"])
def start(body: OperationStart, who: Identity = Depends(require(PERMISSION)), key: str = Depends(start_key),
          c: AppContext = Depends(ctx)) -> dict:
    """Starts a run of a template on the engine that integrations.yaml names. The answer comes before any step runs; read
    `GET /api/v1/operations/{id}` for its progress. A step that changes a namespace opens an ordinary request, which the
    approval rules decide as any other: the run waits for each one, and the person who started the run cannot approve them.
    Runs start only through this call (docs/02, rule 2)."""
    from cmapi.ops import START_CHECKS

    c.operations.check_available()
    sent = fingerprint({"template": body.template, "parameters": body.parameters})
    with c.db.session() as s:
        # The engine's lock before the key is read: of two starts with one key at the same moment, the second waits here and
        # then finds the first one's run. Without it both miss the key, and the second insert breaks uq_op_idempotency (500).
        lock_engine(s)
        held = s.scalars(select(OperationRow).where(OperationRow.started_by_sub == who.sub,
                                                    OperationRow.idempotency_key == key)).first()
        if held is not None:
            # A replay is a read of the run it started: checked where that run acts, as GET is, before the run or its ID
            # is returned. The caller's grant may be narrower now than when it started the run (design.md, D13).
            _require(c, who, PERMISSION, held.environments)
            if held.idempotency_fingerprint != sent:
                raise Problem.conflict("idempotency-replay", "Idempotency-Key was used for a different operation",
                                       operationId=held.operation_id)
            for permission in c.operations.template(held.template).permissions:
                _require(c, who, permission, held.environments)
            return _full(c, s, held)
        template = c.operations.template(body.template)
        params = template.validate(body.parameters)
        environments = _environments(c, template, params)
        for permission in (PERMISSION, *template.permissions):
            _require(c, who, permission, environments)
        if template.name in START_CHECKS:
            START_CHECKS[template.name](c, params)
        op_id = new_operation_id()
        row = OperationRow(operation_id=op_id, template=template.name, parameters=params, engine=c.operations.engine.name,
                           run_name=op_id, phase="Pending", environments=environments, started_by_sub=who.sub,
                           started_by={**who.record(), "roles": sorted(who.roles), "groups": sorted(who.groups)},
                           idempotency_key=key, idempotency_fingerprint=sent, updated_at=utcnow())
        s.add(row)
        s.flush()
        row.run_name = c.operations.engine.submit(s, row, template)
        AuditRepo(s).record(who, "operation.start", op_id, {"template": template.name, "parameters": params})
        return _full(c, s, row)


@router.read("/operations", summary="List operations",
             returns="One page of operations, newest first, each with its progress.",
             permission=PERMISSION, response_model=OperationPage,
             problems=["invalid-cursor", "invalid-limit", "validation-failed"])
def list_operations(
        template: str | None = Query(default=None, examples=["tiers-rerender"], description="Only the runs of this template."),
        phase: RunPhase | None = Query(default=None, examples=["Running"], description="Only the runs in this phase."),
        limit: Limit = 50,
        cursor: Cursor = None,
        who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """The operations that the caller may run where they act, newest first, with each one's progress."""
    with c.db.session() as s:
        q = select(OperationRow)
        if template:
            q = q.where(OperationRow.template == template)
        if phase:
            q = q.where(OperationRow.phase == phase)
        rows = [r for r in s.scalars(q) if all(c.cfg.roles.allowed(who, PERMISSION, e) for e in (r.environments or [""]))]
        counts: dict[str, list[OperationStepRow]] = {r.operation_id: [] for r in rows}
        if rows:
            for st in s.scalars(select(OperationStepRow).where(OperationStepRow.operation_id.in_(list(counts)))):
                counts[st.operation_id].append(st)
        # The shared sort "newest" breaks a tie by name, then by clusterId: here the operation's ID, so the order is total.
        paging = [{"name": r.template, "clusterId": r.operation_id, "_created": r.started_at.timestamp(), "_row": r}
                  for r in rows]
        page = c.lister.page(paging, ListQuery(q="", sort="newest", limit=limit, cursor=cursor,
                                               context={"template": template or "", "phase": phase or ""}))
        page["items"] = [{**view(it["_row"], None), "progress": progress(counts[it["_row"].operation_id])}
                         for it in page["items"]]
    return page


@router.read("/operations/{operation_id:operation_id}", summary="Get an operation",
             returns="The operation with every step row: its phase, attempts, outputs and last error; and its report once "
                     "it ended.",
             permission=PERMISSION, response_model=Operation, problems=["object-not-found", "environment-forbidden"])
def get_operation(operation_id: OperationId, who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """The status of record of one operation (docs/02): each step row with its phase, the requests it opened and why any
    did not succeed."""
    with c.db.session() as s:
        row = _get(s, operation_id)
        _require(c, who, PERMISSION, row.environments)
        return _full(c, s, row)


@router.write("/operations/{operation_id}:cancel", summary="Cancel an operation",
              returns="The operation: no new step starts, the steps not started and the steps waiting are Stopped, and it "
                      "ends Stopped once the step that runs now ends and then the template's exit step, which a cancel does "
                      "not stop.",
              permission=PERMISSION, response_model=Operation, status_code=200,
              problems=["object-not-found", "invalid-transition", "environment-forbidden"])
def cancel(operation_id: OperationId, who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)) -> dict:
    """Stops a run that has not ended. A request that a step opened is not cancelled with it: it is an ordinary request,
    which its requester or an operator cancels on its own (`POST /api/v1/requests/{id}:cancel`); the report lists it. The
    template's exit step still runs once the other steps have ended, as Argo's `stop` still runs exit handlers:
    cluster-onboard's cleanup removes the namespace its smoke test made. A second cancel returns the operation as it is."""
    with c.db.session() as s:
        # The engine's lock before the run's row, in the order every scheduler pass takes them (a step's job takes the engine's
        # lock, then the runs' rows): the other order would deadlock with a step of this run that ends now.
        lock_engine(s)
        row = _get(s, operation_id, lock=True)
        _require(c, who, PERMISSION, row.environments)
        if row.phase in FINAL_RUN:
            raise Problem.conflict("invalid-transition", f"{operation_id} ended {row.phase}", state=row.phase)
        if row.cancel_requested_at is None:
            row.cancel_requested_by, row.cancel_requested_at, row.updated_at = who.username, utcnow(), utcnow()
            AuditRepo(s).record(who, "operation.cancel", operation_id, None)
            c.operations.engine_for(row).cancel(s, row)
        return _full(c, s, row)
