"""ORM models for the cmapi schema (docs/01, Data model; docs/02, Schemas).

The migrations make the schema. The models say the same schema, each index included, so that `alembic check`
finds no difference between them (tests/service/test_models_match_migrations.py, #185). The indexes that carry
correctness: one open request per namespace (a partial unique index on cluster_id and namespace), one idempotency
key per caller (#592, #603), one approval per person, and one pending job of a kind per request.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Date, DateTime, Float, ForeignKey, Index, Integer, Numeric, String,
                        Text, Uuid, func, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from cmapi.core.lifecycle import Event as E
from cmapi.core.models import CLUSTER_ID_PATTERN

OPEN_STATES = ("pending_approval", "approved", "pr_open", "applied", "merge_failed", "merged", "awaiting_prune", "sync_failed")

# The events that decide a request's approval (core/lifecycle.py): people's, a policy's at the submit, and a rejection.
DECISION_EVENTS = (E.APPROVED.value, E.PLAN_AUTO_APPROVED.value, E.REJECTED.value)


class Base(DeclarativeBase):
    pass


class ChangeRequestRow(Base):
    __tablename__ = "change_requests"
    # ck_cr_requester_kind is 0001's. A row that holds an Idempotency-Key names its caller (0009, #603):
    # uq_cr_idempotency_caller is the key's only unique index, and NULLs are distinct in it, so a keyed row with no caller
    # would escape it and the lookup. A request's cluster ID has ClusterId's form (0019, #891; 0020, #1030): a ChangeRequest
    # response carries the stored value, and its pattern requires that form. Built from the pattern, so that a change to it
    # fails test_models_match_migrations until a migration changes the check too.
    __table_args__ = (
        CheckConstraint("requester_kind IN ('user', 'service')", name="ck_cr_requester_kind"),
        CheckConstraint("idempotency_key IS NULL OR idempotency_sub IS NOT NULL", name="ck_cr_idempotency_caller"),
        CheckConstraint(f"""(cluster_id COLLATE "C") ~ '{CLUSTER_ID_PATTERN}'""", name="ck_cr_cluster_id"),
    )
    request_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    instance: Mapped[str] = mapped_column(String(40), nullable=False)
    cluster_id: Mapped[str] = mapped_column(String(63), nullable=False)
    namespace: Mapped[str] = mapped_column(String(63), nullable=False)
    env: Mapped[str] = mapped_column(String(20), nullable=False)
    plugin: Mapped[str] = mapped_column(String(40), nullable=False)
    action: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(80))
    justification: Mapped[str | None] = mapped_column(Text)
    team: Mapped[str | None] = mapped_column(String(63))
    plan: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)        # files, prev, facts, spec
    plan_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    base_sha: Mapped[str | None] = mapped_column(String(64))
    requirement: Mapped[dict[str, Any] | None] = mapped_column(JSONB)          # the Requirement, as data
    requester: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)   # Requester.record()
    requester_sub: Mapped[str] = mapped_column(String(100), nullable=False)
    requester_kind: Mapped[str] = mapped_column(String(8), nullable=False)
    requester_client: Mapped[str] = mapped_column(String(100), nullable=False)
    requester_username: Mapped[str] = mapped_column(String(100), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    idempotency_fingerprint: Mapped[str | None] = mapped_column(String(64))
    # The subject of the caller that sent the key: the service, not the person, on a write sent with onBehalfOf (#592,
    # migration 0008). Never null on a row that holds a key (ck_cr_idempotency_caller, 0009). A row with no key may keep
    # one: a 0007 pod's expiry cleared the key and left it (docs/16).
    idempotency_sub: Mapped[str | None] = mapped_column(String(100))
    pr: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    merge_sha: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(),
                                                 onupdate=func.now())
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    merged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RequestEventRow(Base):
    __tablename__ = "request_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(40), ForeignKey("change_requests.request_id"), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())
    event: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str | None] = mapped_column(String(20))
    by: Mapped[str] = mapped_column(String(100), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class ApprovalRow(Base):
    """One decision of one person on one request: an approval, or a rejection (migration 0014, #780)."""
    __tablename__ = "approvals"
    __table_args__ = (CheckConstraint("decision IN ('approve', 'reject')", name="ck_approvals_decision"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(40), ForeignKey("change_requests.request_id"), nullable=False)
    approver_sub: Mapped[str] = mapped_column(String(100), nullable=False)
    username: Mapped[str] = mapped_column(String(100), nullable=False)
    groups: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    # approve or reject. The server default keeps each row from before 0014, and each insert of an earlier release's pod
    # during a rolling update, an approval. Only approve rows fill slots (RequestRepo.approvals).
    decision: Mapped[str] = mapped_column(String(10), nullable=False, default="approve", server_default="approve")
    # The approving group of approval-rules.yaml whose slot this approval fills, from the ledger's assignment; for a
    # rejection, the group it was decided for (ApprovalLedger.reject). `groups` is each group of the person, so cannot say that.
    # NULL: an approval recorded before migration 0004, and not known (#171).
    counted_for: Mapped[str | None] = mapped_column(String(100))
    comment: Mapped[str] = mapped_column(Text, nullable=False, default="")
    relayed_by: Mapped[str | None] = mapped_column(String(100))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class JobRow(Base):
    __tablename__ = "jobs"
    job_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(40), ForeignKey("change_requests.request_id"))
    cluster_id: Mapped[str] = mapped_column(String(63), nullable=False, default="")
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    locked_by: Mapped[str | None] = mapped_column(String(100))
    lease_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AdoptionScanRow(Base):
    __tablename__ = "adoption_scans"
    caller: Mapped[str] = mapped_column(String(100), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    candidates: Mapped[list[str]] = mapped_column(JSONB)
    items: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class AuditEventRow(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    actor_sub: Mapped[str] = mapped_column(String(100), nullable=False)
    actor_username: Mapped[str] = mapped_column(String(100), nullable=False)
    actor_client: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    action: Mapped[str] = mapped_column(String(60), nullable=False)
    target: Mapped[str] = mapped_column(String(255), nullable=False)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class JwksRow(Base):
    __tablename__ = "jwks_keys"
    issuer: Mapped[str] = mapped_column(String(255), primary_key=True)
    keys: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class SwitchRow(Base):
    """Admin switches: auto-approval paused, with who and why."""
    __tablename__ = "admin_switches"
    name: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    set_by: Mapped[str] = mapped_column(String(100), nullable=False)
    set_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ApprovalNotificationRow(Base):
    __tablename__ = "approval_notifications"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(40), ForeignKey("change_requests.request_id"), nullable=False)
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)       # pending | approved | rejected | timeout
    recipients: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    link_id: Mapped[str | None] = mapped_column(String(64))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class ExpirationNoticeRow(Base):
    __tablename__ = "expiration_notices"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    cluster_id: Mapped[str] = mapped_column(String(63), nullable=False)
    namespace: Mapped[str] = mapped_column(String(63), nullable=False)
    expires_at: Mapped[str] = mapped_column(String(10), nullable=False)
    threshold_days: Mapped[int] = mapped_column(Integer, nullable=False)   # 14, 7, 1; 0 for grace, -1 for the delete
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    request_id: Mapped[str | None] = mapped_column(String(40))
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")


class PolicyRejectionRow(Base):
    """A refusal of cmapi before Git, or Kyverno's warnings on a plan that went on (#302, migration 0006).

    One row per refusal per UTC day: the same refusal again that day adds to `count` and moves `last_at`, never the row's
    place, since the list is ordered by `first_at`. Who asked is the username only: never the email, the employee ID or the
    justification (the owner, 2026-11-17). A refused plan has no request (`request_id` is NULL); a warned plan and a CI
    refusal belong to theirs."""
    __tablename__ = "policy_rejections"
    __table_args__ = (
        CheckConstraint("count >= 1", name="ck_rej_count"),
        CheckConstraint("stage IN ('plan', 'ci')", name="ck_rej_stage"),
        CheckConstraint("outcome IN ('refused', 'warned')", name="ck_rej_outcome"),
        CheckConstraint("(stage = 'plan' AND outcome = 'refused') = (request_id IS NULL)", name="ck_rej_request"),
        CheckConstraint("(stage = 'plan' AND outcome = 'refused') = (problem IS NOT NULL)", name="ck_rej_problem"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    first_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    stage: Mapped[str] = mapped_column(String(4), nullable=False)
    outcome: Mapped[str] = mapped_column(String(8), nullable=False)
    problem: Mapped[str | None] = mapped_column(String(60))
    cluster_id: Mapped[str] = mapped_column(String(63), nullable=False)
    env: Mapped[str] = mapped_column(String(20), nullable=False)
    namespace: Mapped[str] = mapped_column(String(63), nullable=False)
    plugin: Mapped[str] = mapped_column(String(40), nullable=False)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(40), ForeignKey("change_requests.request_id"))
    username: Mapped[str] = mapped_column(String(100), nullable=False)
    automated: Mapped[bool] = mapped_column(Boolean, nullable=False)
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)


class CapacityReservationRow(Base):
    """Capacity that one request holds on its cluster until its quota is live (#62, migration 0011; docs/02, Placement,
    "Reservations"). The columns are docs/02's, with three added: the namespace, and the namespace's binding quota after the
    change (`target_cpu`, `target_memory`). The capacity check stops counting a hold once the cluster's quota ledger shows
    that quota ("observed"), so it is never counted twice. `cpu` and `memory` are the increase the plan was checked for.

    `restore` (#1221, migration 0022): the hold of a revert or of a request rebuilt from its branch. Such a request raises the
    quota to the target from whatever is live, so the check counts `max(target - live, 0)` for it at each read, and `cpu`
    and `memory` only record the increase that submit checked."""
    __tablename__ = "capacity_reservations"
    __table_args__ = (
        CheckConstraint("cpu >= 0 AND memory >= 0 AND pods >= 0", name="ck_resv_amounts"),
        CheckConstraint("(released_at IS NULL) = (released_why IS NULL)", name="ck_resv_released"),
    )
    reservation_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    request_id: Mapped[str | None] = mapped_column(String(40), ForeignKey("change_requests.request_id"))
    cluster_id: Mapped[str] = mapped_column(String(63), nullable=False)
    namespace: Mapped[str | None] = mapped_column(String(63))
    zone: Mapped[str | None] = mapped_column(String(63))
    cpu: Mapped[Decimal] = mapped_column(Numeric(12, 3), nullable=False)
    memory: Mapped[int] = mapped_column(BigInteger, nullable=False)
    pods: Mapped[int] = mapped_column(Integer, nullable=False)
    target_cpu: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    target_memory: Mapped[int | None] = mapped_column(BigInteger)
    restore: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_why: Mapped[str | None] = mapped_column(String(20))
    # A placement's hold (#21, migration 0012): its id, and the environment and team that the create must match. A hold that
    # a request takes at submit has none of the three; a placement hold keeps its id once the create claims it.
    placement_id: Mapped[str | None] = mapped_column(String(40))
    env: Mapped[str | None] = mapped_column(String(20))
    team: Mapped[str | None] = mapped_column(String(63))
    placed_by: Mapped[str | None] = mapped_column(String(100))      # the caller of the placement


class CapacitySnapshotRow(Base):
    """One scope of one cluster's capacity at the end of one snapshot interval (#21, migration 0012; docs/02, "Stored
    capacity"): the whole cluster, `zone:<name>` or `role:<worker|infra|master>`. Amounts are cores and bytes; a figure that
    was not measured is null, never 0. `complete` is false when a query of the row failed or warned, the nodes could not be
    listed, or Thanos's allocatable and the API's differ by more than 5% (`detail` says which)."""
    __tablename__ = "capacity_snapshots"
    __table_args__ = (
        CheckConstraint("source IN ('thanos', 'api')", name="ck_snapshot_source"),
        CheckConstraint("complete = (detail IS NULL)", name="ck_snapshot_detail"),
    )
    cluster_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    scope: Mapped[str] = mapped_column(String(80), primary_key=True)
    interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    cpu: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    memory: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    pods: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    storage: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    nodes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    complete: Mapped[bool] = mapped_column(Boolean, nullable=False)
    detail: Mapped[str | None] = mapped_column(Text)


# Each index of the migrations, in the same words, so that autogenerate has nothing to add and nothing to drop.
Index("uq_cr_open_namespace", ChangeRequestRow.cluster_id, ChangeRequestRow.namespace, unique=True,
      postgresql_where=text("status IN ('" + "', '".join(OPEN_STATES) + "')"))
Index("uq_cr_idempotency_caller", ChangeRequestRow.idempotency_sub, ChangeRequestRow.idempotency_key, unique=True,
      postgresql_where=text("idempotency_key IS NOT NULL"))
# PostgreSQL's per-column index collation is absent from SQLAlchemy reflection. Put the column
# suffix in postgresql_ops so Alembic compares the columns and the pg_indexes test compares the full DDL.
Index("idx_cr_page", ChangeRequestRow.created_at.desc(), ChangeRequestRow.request_id,
      postgresql_ops={"request_id": 'COLLATE "C"'})
Index("idx_decision_page", RequestEventRow.at.desc(), RequestEventRow.request_id,
      postgresql_ops={"request_id": 'COLLATE "C"'}, postgresql_where=RequestEventRow.event.in_(DECISION_EVENTS))
Index("idx_cr_namespace", ChangeRequestRow.cluster_id, ChangeRequestRow.namespace, ChangeRequestRow.created_at)
Index("uq_approvals_person", ApprovalRow.request_id, ApprovalRow.approver_sub, unique=True)
Index("idx_jobs_due", JobRow.run_after, postgresql_where=text("done_at IS NULL"))
Index("uq_jobs_pending", JobRow.kind, text("coalesce(request_id, '')"), text("coalesce(payload->>'kind', '')"), unique=True,
      postgresql_where=text("done_at IS NULL"))
Index("idx_audit_at", AuditEventRow.at)
Index("idx_approval_notifications_request", ApprovalNotificationRow.request_id)
Index("idx_request_events_request", RequestEventRow.request_id, RequestEventRow.id)
Index("idx_approvals_request", ApprovalRow.request_id)
Index("idx_cr_status", ChangeRequestRow.status, ChangeRequestRow.created_at)
Index("idx_expiration_notices_ns", ExpirationNoticeRow.cluster_id, ExpirationNoticeRow.namespace,
      ExpirationNoticeRow.expires_at, ExpirationNoticeRow.threshold_days)
Index("uq_rej_fingerprint_day", PolicyRejectionRow.fingerprint, PolicyRejectionRow.day, unique=True)
Index("idx_rej_env_first", PolicyRejectionRow.env, PolicyRejectionRow.first_at, PolicyRejectionRow.id)
Index("idx_rej_last", PolicyRejectionRow.last_at)
Index("idx_resv_active", CapacityReservationRow.cluster_id, postgresql_where=text("released_at IS NULL"))
Index("idx_resv_request", CapacityReservationRow.request_id)
Index("uq_resv_placement", CapacityReservationRow.placement_id, unique=True, postgresql_where=text("placement_id IS NOT NULL"))
Index("idx_snapshots_cluster_taken", CapacitySnapshotRow.cluster_id, CapacitySnapshotRow.taken_at)
Index("idx_snapshots_taken", CapacitySnapshotRow.taken_at)


class AnalysisSweepRow(Base):
    """One usage sweep of one cluster on one UTC day (#310, migration 0010; docs/03, "Data model and API"). `evaluated_at` is
    the single instant every query of the sweep used. `failed` means no query answered cleanly: its namespaces got
    insufficient-data for the day, never a zero."""
    __tablename__ = "analysis_sweeps"
    __table_args__ = (CheckConstraint("status IN ('complete', 'partial', 'failed')", name="ck_sweep_status"),)
    cluster_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    step: Mapped[str] = mapped_column(String(5), nullable=False)
    namespaces: Mapped[int | None] = mapped_column(Integer)
    detail: Mapped[str | None] = mapped_column(Text)


class NamespaceVerdictRow(Base):
    """A verdict of one namespace's resource on one day, with the numbers and the threshold behind it (`evidence`, which also
    holds the sentence a person reads). Kept 13 months (capacity/sweep.py)."""
    __tablename__ = "namespace_verdicts"
    __table_args__ = (
        CheckConstraint("kind IN ('ok', 'info', 'waste', 'risk')", name="ck_verdict_kind"),
        CheckConstraint("resource IN ('cpu', 'memory', 'pods')", name="ck_verdict_resource"),
        Index("idx_verdicts_cluster_day", "cluster_id", "day"),
        Index("idx_verdicts_day", "day"),
    )
    cluster_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    namespace: Mapped[str] = mapped_column(String(63), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    resource: Mapped[str] = mapped_column(String(10), primary_key=True)
    verdict: Mapped[str] = mapped_column(String(30), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


RUN_PHASES = ("Pending", "Running", "Succeeded", "Failed", "Error", "Stopped")
STEP_PHASES = ("Pending", "Running", "Waiting", "Succeeded", "Skipped", "Failed", "Error", "Stopped")


def _among(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


class OperationRow(Base):
    """One run of an operation template (story #26, migration 0013; docs/02, "One step library, any engine"). The status of
    record of GET /api/v1/operations/{id}: its phase, the run's steps (OperationStepRow) and, once finished, its report."""
    __tablename__ = "operations"
    __table_args__ = (
        CheckConstraint(_among("phase", RUN_PHASES), name="ck_op_phase"),
        CheckConstraint("(finished_at IS NULL) = (phase IN ('Pending', 'Running'))", name="ck_op_finished"),
        CheckConstraint("(idempotency_key IS NULL) = (idempotency_fingerprint IS NULL)", name="ck_op_idempotency"),
        CheckConstraint("(cancel_requested_at IS NULL) = (cancel_requested_by IS NULL)", name="ck_op_cancel"),
        Index("uq_op_idempotency", "started_by_sub", "idempotency_key", unique=True,
              postgresql_where=text("idempotency_key IS NOT NULL")),
        Index("idx_op_started", "started_at"),
        Index("idx_op_active", "phase", postgresql_where=text("finished_at IS NULL")),
    )
    operation_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    template: Mapped[str] = mapped_column(String(80), nullable=False)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    engine: Mapped[str] = mapped_column(String(20), nullable=False)
    run_name: Mapped[str] = mapped_column(String(253), nullable=False)
    phase: Mapped[str] = mapped_column(String(20), nullable=False, server_default="Pending")
    environments: Mapped[list[str] | None] = mapped_column(JSONB)          # None: instance-wide
    started_by_sub: Mapped[str] = mapped_column(String(100), nullable=False)
    started_by: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)   # Identity.record() with roles and groups
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    idempotency_fingerprint: Mapped[str | None] = mapped_column(String(64))
    cancel_requested_by: Mapped[str | None] = mapped_column(String(100))
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    report: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(),
                                                 onupdate=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OperationStepRow(Base):
    """One step of a run, or one item of a fan-out step (item '' for a step that is not fanned out). Its phase is the progress
    the API reports; its attempts and last_error are the template's retry block at work."""
    __tablename__ = "operation_steps"
    __table_args__ = (
        CheckConstraint(_among("phase", STEP_PHASES), name="ck_opstep_phase"),
        CheckConstraint("attempts >= 0", name="ck_opstep_attempts"),
        CheckConstraint("(finished_at IS NULL) = (phase IN ('Pending', 'Running', 'Waiting'))", name="ck_opstep_finished"),
        Index("idx_opstep_active", "phase", "cluster_id", postgresql_where=text("phase IN ('Running', 'Waiting')")),
    )
    operation_id: Mapped[str] = mapped_column(String(40), ForeignKey("operations.operation_id"), primary_key=True)
    step: Mapped[str] = mapped_column(String(80), primary_key=True)
    item: Mapped[str] = mapped_column(String(253), primary_key=True, server_default="")
    cluster_id: Mapped[str] = mapped_column(String(63), nullable=False, server_default="")
    phase: Mapped[str] = mapped_column(String(20), nullable=False, server_default="Pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    inputs: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    outputs: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    last_error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(),
                                                 onupdate=func.now())


class WebhookDeliveryRow(Base):
    """One delivery of the Git host's webhook, kept by its delivery ID (#783, migration 0015). The receiver inserts it in the
    transaction that moves the request's PR check to now, so a second delivery with the same ID finds it and does nothing.
    GitHub keeps the ID of a redelivery: "If you request a redelivery, the X-GitHub-Delivery header will be the same as in the
    original delivery" (docs.github.com, "Best practices for using webhooks", read 2026-12-01). The worker's daily
    webhook_prune deletes a row older than core/webhooks.py DELIVERY_RETENTION."""
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        CheckConstraint("outcome IN ('queued', 'ignored')", name="ck_webhook_outcome"),
        CheckConstraint("outcome = 'ignored' OR request_id IS NOT NULL", name="ck_webhook_queued_request"),
        Index("idx_webhook_received", "received_at"),
    )
    provider: Mapped[str] = mapped_column(String(20), primary_key=True)
    delivery_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    event: Mapped[str] = mapped_column(String(60), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    outcome: Mapped[str] = mapped_column(String(10), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(40), ForeignKey("change_requests.request_id"))
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")


class ComponentSampleRow(Base):
    """The last two cgroup samples of one process, a component's pod (migration 0018; #147, #311). Each api and worker process
    writes its own row every core/component_samples.py SAMPLE_SECONDS, moving the sample before it to `previous_*`, so the CPU
    rate is the change of the cumulative `usage_usec` between the two (docs/01: "rate(usage) / limit is utilisation")."""
    __tablename__ = "component_samples"
    __table_args__ = (CheckConstraint("(previous_at IS NULL) = (previous IS NULL)", name="ck_sample_previous"),)
    component: Mapped[str] = mapped_column(String(20), primary_key=True)
    pod: Mapped[str] = mapped_column(String(253), primary_key=True)
    sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    figures: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)       # core/kpi.py cgroup_figures()
    previous_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    previous: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class KpiExportRow(Base):
    """One KPI of one calendar month (UTC) for one scope: the instance (scope_value ''), a cluster or a team (migration 0018;
    docs/02, "Worker jobs", kpi_export). Written once by the worker job kpi_export; `samples` is how many records gave the
    value. A value that could not be measured is NULL, never 0."""
    __tablename__ = "kpi_exports"
    __table_args__ = (
        CheckConstraint("scope IN ('instance', 'cluster', 'team')", name="ck_kpi_export_scope"),
        CheckConstraint("(scope = 'instance') = (scope_value = '')", name="ck_kpi_export_scope_value"),
        CheckConstraint("samples >= 0", name="ck_kpi_export_samples"),
    )
    month: Mapped[date] = mapped_column(Date, primary_key=True)
    kpi_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    scope: Mapped[str] = mapped_column(String(10), primary_key=True)
    scope_value: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[float | None] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String(10), nullable=False)
    samples: Mapped[int] = mapped_column(Integer, nullable=False)
    exported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


RECOMMENDATION_STATES = ("open", "applied", "dismissed", "superseded", "expired")


class RecommendationRow(Base):
    """A rightsizing recommendation for one namespace (#29, migration 0016; docs/03, "Recommendations and rightsizing"): the
    size it has and the size it should have, what that frees or adds, and the evidence that produced it. Advice until a
    person, or the opted-in weekly loop, applies it through a normal change request (`request_id`)."""
    __tablename__ = "recommendations"
    __table_args__ = (
        CheckConstraint(_among("state", RECOMMENDATION_STATES), name="ck_reco_state"),
        CheckConstraint("direction IN ('decrease', 'increase', 'mixed')", name="ck_reco_direction"),
        CheckConstraint("state <> 'dismissed' OR (dismissed_reason IS NOT NULL AND dismissed_until IS NOT NULL)",
                        name="ck_reco_dismissed"),
        CheckConstraint("state <> 'applied' OR request_id IS NOT NULL", name="ck_reco_applied"),
        Index("uq_reco_open", "cluster_id", "namespace", unique=True, postgresql_where=text("state = 'open'")),
        Index("idx_reco_cluster_state", "cluster_id", "state"),
        Index("idx_reco_namespace", "cluster_id", "namespace", "created_on"),
    )
    recommendation_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    cluster_id: Mapped[str] = mapped_column(String(63), nullable=False)
    namespace: Mapped[str] = mapped_column(String(63), nullable=False)
    environment: Mapped[str] = mapped_column(String(20), nullable=False)
    created_on: Mapped[date] = mapped_column(Date, nullable=False)
    state: Mapped[str] = mapped_column(String(12), nullable=False, server_default="open", default="open")
    direction: Mapped[str] = mapped_column(String(10), nullable=False)
    current_size: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    proposed_size: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    freed: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    workloads: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    opted_in: Mapped[bool] = mapped_column(Boolean, nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(40), ForeignKey("change_requests.request_id"))
    state_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    state_by: Mapped[str | None] = mapped_column(String(100))
    state_by_sub: Mapped[str | None] = mapped_column(String(100))
    dismissed_reason: Mapped[str | None] = mapped_column(Text)
    dismissed_until: Mapped[date | None] = mapped_column(Date)
    notified_on: Mapped[date | None] = mapped_column(Date)


REPORT_KINDS = ("rebalance", "placement-backtest")


class CapacityReportRow(Base):
    """One stored report of a period (#29, migration 0016): the weekly rebalance report, or the 30-day placement backtest.
    `summary` holds the headline figures, `body` the rows."""
    __tablename__ = "capacity_reports"
    __table_args__ = (
        CheckConstraint(_among("kind", REPORT_KINDS), name="ck_report_kind"),
        CheckConstraint("period_start <= period_end", name="ck_report_period"),
    )
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    period_end: Mapped[date] = mapped_column(Date, primary_key=True)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
