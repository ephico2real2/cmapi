"""Admin routes: prune confirmation, the reload of the rules, the auto-approval kill switch, integrations, the plugins, the Git
log, KPIs."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import Depends, Request
from pydantic import Field

from cmapi import __version__
from cmapi.core.context import AppContext
from cmapi.core.db.repo import AuditRepo, JobRepo, RequestRepo, SwitchRepo
from cmapi.core.docs import DocumentedRouter
from cmapi.core.errors import Problem
from cmapi.core.git.base import GitUnavailable
from cmapi.core.identity.claims import Identity
from cmapi.core.kpi import kpi_report
from cmapi.core.lifecycle import Event as E, State as S
from cmapi.core.models import Api, ChangeRequest, Policy, PruneConfirm, RequestBody
from cmapi.core.observability import AUTO_PAUSED
from cmapi.core.plugins import BUILT_IN
from cmapi.core.views import request_view
from cmapi.routers import ctx, require

router = DocumentedRouter("admin", prefix="/api/v1/admin", version=__version__, group="Admin",
                          description="What an operator of the instance uses: the auto-approval switch, the prune confirmation, "
                                      "the integration modes, the plugins, the Git log and the system KPIs.")


class SwitchBody(RequestBody):
    reason: str = Field(description="Why the switch is being changed", examples=["incident 1234"])


class SwitchView(Api):
    paused: bool = Field(description="Whether auto-approval is paused", examples=[False])
    reason: str | None = Field(default=None, description="Why", examples=["incident 1234"])
    set_by: str | None = Field(default=None, description="Who set it", examples=["opal"])
    set_at: str | None = Field(default=None, description="When", examples=["2026-11-05T10:00:00+00:00"])


class GitLog(Api):
    log: list[str] = Field(description="Recent commits on the default branch", examples=[["0a1b2c3d create payments-dev"]])


class Integrations(Api):
    delivery: dict[str, Any] = Field(description="Delivery mode and its settings", examples=[{"mode": "apply"}])
    sync_signal: dict[str, Any] = Field(description="poll or notify, per the default", examples=[{"default": "poll"}])
    operations: dict[str, Any] = Field(description="Operations engine", examples=[{"engine": "builtin"}])
    events: dict[str, Any] = Field(description="Event publisher", examples=[{"publisher": "none"}])
    clusters: dict[str, str] = Field(description="Cluster ID to import status", examples=[{"CRC": "connected"}])
    policy: Policy = Field(description="The policy engine (kyverno or none), the mode of each served environment "
                                       "(audit, the default; enforce; or off), and kyvernoVersion: the Kyverno CLI that the image "
                                       "pins, the least version that the clusters must run (null outside the image)")


class PluginRow(Api):
    name: str = Field(description="The plugin's name: its tag in this document, and its name in `plugins.yaml`", examples=["namespaces"])
    core: bool = Field(description="True for a part of the service itself, which `plugins.yaml` cannot switch", examples=[False])
    enabled: bool = Field(description="Whether this instance mounts the plugin's routes", examples=[True])
    version: str | None = Field(description="The version of the plugin. Null for a plugin that is not enabled: its code is not loaded",
                                examples=["0.1.0"])
    disabled_environments: list[str] = Field(description="The served environments where an override of `plugins.yaml` stops the "
                                                         "plugin's writes. The reads stay", examples=[["dev"]])


class PluginList(Api):
    instance: str = Field(description="The instance that answered", examples=["nonprod"])
    configured: bool = Field(description="False when the instance has no `plugins.yaml`: each built-in plugin is then enabled",
                             examples=[True])
    items: list[PluginRow] = Field(description="The core parts, then each built-in plugin, enabled or not")


class KpiThreshold(Api):
    comparison: str = Field(description="How the value meets the target: `below`, `atMost`, `above` or `atLeast` the value",
                            examples=["below"])
    value: float = Field(description="The target's figure, in the KPI's unit", examples=[0.05])


class ReloadView(Api):
    outcome: Literal["reloaded", "unchanged"] = Field(description="`reloaded`: the files changed and the new rules run in this "
                                                                 "process now. `unchanged`: the files are the running ones",
                                                     examples=["reloaded"])
    changed: list[str] = Field(description="The files that changed since the running configuration was loaded",
                               examples=[["tiers.yaml"]])
    hashes: dict[str, str | None] = Field(description="Each config file's content hash, as this process reads it now; null for an "
                                                      "absent file. Every pod reports the hash it runs as cmapi_config_info",
                                          examples=[{"tiers.yaml": "5e1f2a9c0b3d4e6f"}])
    reloaded_files: list[str] = Field(description="The files a reload replaces; a change to any other needs a restart",
                                      examples=[["approval-rules.yaml", "tiers.yaml", "expiration.yaml", "authz-roles.yaml",
                                                 "adoption.yaml"]])
    others_within_seconds: int = Field(description="The local watch interval. Projection delay and running jobs "
                                                   "can delay convergence.",
                                       examples=[30])


class KpiRow(Api):
    id: str = Field(description="The stable ID of the KPI, as docs/17-kpis.md names it", examples=["change-failure-rate"])
    name: str = Field(description="The name that the portal shows", examples=["Change failure rate"])
    group: str = Field(description="docs/17's group: `Delivery`, `Reliability and state`, `Capacity` or `System`",
                       examples=["Delivery"])
    value: float | None = Field(description="The measured value. Null means not measured, never zero; `unavailableReason` "
                                            "says why", examples=[0.021])
    unit: str = Field(description="`seconds`, `ratio` (0 to 1) or `count`", examples=["ratio"])
    target: str = Field(description="The target, as text", examples=["under 5%"])
    target_status: str = Field(description="`proposed` until the owner agrees the target, then `agreed`", examples=["proposed"])
    threshold: KpiThreshold | None = Field(description="The target as a comparison and a figure. Null for a KPI that is "
                                                       "tracked, with no target")
    result: str = Field(description="The value against the target: `on-target`, `off-target`, `tracked` (no target) or "
                                    "`not-measured`", examples=["on-target"])
    window: str = Field(description="What the value covers: `30d` (the 30 days before the call, `window` of the answer), `7d`, "
                                    "`now`, `latest-sweep` (each cluster's latest usage sweep), `last-sample` (each process's "
                                    "last two samples) or `month`", examples=["30d"])
    samples: int | None = Field(description="How many records the value was computed from: the requests, namespaces, clusters "
                                            "or processes. Null for a KPI that cmapi does not compute", examples=[48])
    source: str = Field(description="Where the value comes from, and its formula in words",
                        examples=["database: failed, sync_failed or reverted requests over merged requests"])
    unavailable_reason: str | None = Field(description="Why the value is null: nothing in the window, or what cmapi would "
                                                       "need to compute it. Null when there is a value",
                                           examples=[None])


class KpiComponent(Api):
    component: str = Field(description="`api`, `worker` or `capacity`", examples=["api"])
    pod: str = Field(description="The process's pod: the container's host name", examples=["cmapi-api-7d9f8b6c5-x2k4q"])
    measured_at: float = Field(description="When the newest sample was read, in seconds since 1970", examples=[1794580977.07])
    interval_seconds: float | None = Field(description="The seconds between the process's last two samples, which the rates "
                                                       "cover. Null with no earlier sample", examples=[30.0])
    memory_bytes: int | None = Field(description="cgroup `memory.current`. Null outside a cgroup v2 container", examples=[183500800])
    memory_limit_bytes: int | None = Field(description="cgroup `memory.max`. Null when the container has no limit", examples=[536870912])
    memory_ratio: float | None = Field(description="Memory used over its limit, 0 to 1. Null without both", examples=[0.34])
    cpu_usage_seconds: float | None = Field(description="cgroup `cpu.stat` `usage_usec`, in seconds, since the container started", examples=[412.6])
    cpu_limit_cores: float | None = Field(description="cgroup `cpu.max` as cores. Null when the container has no limit", examples=[0.5])
    cpu_cores: float | None = Field(description="CPU in use: the change of `usage_usec` between the last two samples over the "
                                                "seconds between them. Null with no earlier sample or after a reset",
                                    examples=[0.21])
    cpu_ratio: float | None = Field(description="`cpuCores` over `cpuLimitCores`, 0 to 1", examples=[0.42])
    cpu_periods: int | None = Field(description="cgroup `cpu.stat` `nr_periods`, since the container started", examples=[90210])
    cpu_throttled_periods: int | None = Field(description="cgroup `cpu.stat` `nr_throttled`, since the container started",
                                              examples=[12])
    cpu_throttled_seconds: float | None = Field(description="cgroup `cpu.stat` `throttled_usec`, in seconds", examples=[0.8])
    cpu_throttled_ratio: float | None = Field(description="Throttled periods over periods between the last two samples: the "
                                                          "saturation signal", examples=[0.004])


class KpiAbsentComponent(Api):
    component: str = Field(description="`api`, `worker` or `capacity`", examples=["capacity"])
    reason: str = Field(description="Why no process of it reports", examples=["no worker process has sampled itself in the last 90 seconds"])


class KpiDatabase(Api):
    pool_size: int | None = Field(description="The size of this process's connection pool", examples=[5])
    pool_in_use: int | None = Field(description="Connections of the pool that are in use now", examples=[1])
    connections: int | None = Field(description="Connections to the server, from `pg_stat_activity`", examples=[8])
    connections_max: int | None = Field(description="The server's `max_connections`", examples=[100])
    size_bytes: int | None = Field(description="`pg_database_size` of cmapi's database", examples=[10255383])
    wal_bytes: int | None = Field(description="The size of the WAL folder. Null without the `pg_monitor` role", examples=[83886080])
    oldest_transaction_seconds: float | None = Field(
        description="The age in seconds of the oldest open transaction in cmapi's database, idle ones included, 0 when none is "
                    "open. Not another database's on the same server. Without `pg_read_all_stats` (which `pg_monitor` has), "
                    "only the sessions of cmapi's role are seen", examples=[0.0])


class KpiWindow(Api):
    since: datetime = Field(description="The start of the window, included", examples=["2026-11-02T10:00:00Z"])
    until: datetime = Field(description="The end of the window, the time of the call", examples=["2026-12-02T10:00:00Z"])
    days: int = Field(description="Its length in days", examples=[30])


class KpiView(Api):
    instance: str = Field(description="Instance", examples=["nonprod"])
    window: KpiWindow = Field(description="The window of each KPI whose `window` is `30d`")
    thresholds: dict[str, float] = Field(description="The limit of each watch rule, as a percent or as hours",
                                         examples=[{"memoryPercent": 80, "cpuPercent": 80}])
    components: list[KpiComponent] = Field(description="Each process of the instance that sampled itself in the last 90 "
                                                       "seconds, by component then pod, with its cgroup figures and rates")
    absent_components: list[KpiAbsentComponent] = Field(description="Each component with no process in `components`, and why")
    database: KpiDatabase = Field(description="Pool, connections and size. A null value means not measured")
    kpis: list[KpiRow] = Field(description="One row for each KPI of docs/17-kpis.md, in its order: measured, or null with "
                                           "`unavailableReason`")
    unavailable: str = Field(description="How to read a null value", examples=["a null value means not measured, never zero"])


@router.write("/prune:confirm", summary="Confirm the prune of a deleted namespace",
              returns="The delete request, with the prune confirmed.",
              permission="operations:run",
              response_model=ChangeRequest, status_code=200, problems=["nothing-to-prune", "validation-failed", "environment-forbidden"])
def prune_confirm(body: PruneConfirm, who: Identity = Depends(require("operations:run")), c: AppContext = Depends(ctx)) -> dict:
    """An operator confirms that a merged delete may remove the namespace. In `argocd` delivery the
    confirmation happens in Argo CD and the worker observes it; in `apply` delivery this call is the
    confirmation and the worker's delivery job removes the namespace. In `gitops` delivery the deliverer
    removes it, and a read of its absence ends the request: this call only makes the worker read again."""
    with c.db.session() as s:
        repo, jobs = RequestRepo(s), JobRepo(s)
        # sync_failed: a delete that failed before anyone confirmed it, still waiting for this call in apply mode.
        rows = [r for r in repo.in_states([S.AWAITING_PRUNE.value, S.SYNC_FAILED.value])
                if r.namespace == body.namespace and r.action == "delete"
                and (body.cluster_id is None or r.cluster_id == body.cluster_id)]
        if not rows:
            raise Problem.conflict("nothing-to-prune", f"No delete of {body.namespace} is awaiting a prune")
        if len(rows) > 1:
            raise Problem.unprocessable("validation-failed", f"{body.namespace} is awaiting a prune on "
                                        f"{sorted(r.cluster_id for r in rows)}; send clusterId")
        row = rows[0]
        c.cfg.roles.require(who, "operations:run", row.env)
        repo.event(row, "prune_confirm", who.username, "operator confirmed the prune")
        AuditRepo(s).record(who, "prune.confirm", f"{row.cluster_id}/{row.namespace}", {"requestId": row.request_id})
        jobs.enqueue("prune", request_id=row.request_id, cluster_id=row.cluster_id)
        return request_view(repo, row)


@router.write("/reload", summary="Reload the instance's rules", permission="admin:reload", response_model=ReloadView,
              status_code=200, returns="The files reloaded, or unchanged, with each file's hash.",
              problems=["config-invalid", "reload-needs-restart"])
def reload(who: Identity = Depends(require("admin:reload")), c: AppContext = Depends(ctx)) -> dict:
    """Reads the instance's config files again and puts the new rules in place in this process, with no restart. Every file
    is checked together, as the start checks them, and the running configuration is replaced only when all pass: otherwise
    422 `config-invalid` names each problem, and nothing changes.

    A reload replaces approval-rules.yaml, tiers.yaml, expiration.yaml, authz-roles.yaml and adoption.yaml, and renders the
    Kyverno bundle again from them. A change to any other file (instance.yaml, metadata-keys.yaml, plugins.yaml,
    clusters.yaml, integrations.yaml, capacity.yaml, analysis.yaml, placement.yaml) needs a restart: 409
    `reload-needs-restart` names it, and nothing changes.

    The API process that answers reloads now. Other processes poll their mounted files at 30-second intervals,
    and workers check between jobs. A request that is
    being planned keeps the rules it started with."""
    from cmapi.core.reload import RELOADED, WATCH_SECONDS, ReloadRefused
    try:
        result = c.reloader.reload(trigger=f"api:{who.username}")
    except ReloadRefused as exc:
        with c.db.session() as s:
            AuditRepo(s).record(who, "config.reload", c.cfg.name, {"outcome": "refused", "restart": exc.restart,
                                                                   "problems": exc.problems[:20]})
        if exc.restart:
            raise Problem.conflict("reload-needs-restart", f"{', '.join(exc.restart)} changed: a reload replaces only "
                                   f"{', '.join(RELOADED)}. Nothing was reloaded; start the pods again",
                                   files=exc.restart) from None
        raise Problem(422, "config-invalid", "The configuration files are not valid, and the running configuration stays: "
                                             + "; ".join(exc.problems)[:400], extra={"problems": exc.problems[:50]}) from None
    with c.db.session() as s:
        AuditRepo(s).record(who, "config.reload", c.cfg.name, {"outcome": result.outcome, "changed": result.changed})
    return {"outcome": result.outcome, "changed": result.changed, "hashes": result.hashes, "reloadedFiles": list(RELOADED),
            "othersWithinSeconds": WATCH_SECONDS}


@router.write("/auto-approval:pause", summary="Pause auto-approval",
              returns="The kill switch, now on, with who set it, when and why.",
              permission="approvals:pause",
              response_model=SwitchView, status_code=200)
def pause(body: SwitchBody, who: Identity = Depends(require("approvals:pause")), c: AppContext = Depends(ctx)) -> dict:
    """The kill switch: every request follows the normal rules until resumed. Immediate, no PR; recorded with who and why."""
    with c.db.session() as s:
        SwitchRepo(s).set("auto-approval", {"paused": True, "reason": body.reason}, who.username)
        AuditRepo(s).record(who, "auto-approval.pause", "instance", {"reason": body.reason})
    AUTO_PAUSED.set(1)
    return _switch(c)


@router.write("/auto-approval:resume", summary="Resume auto-approval",
              returns="The kill switch, now off, with who set it and when.",
              permission="approvals:pause",
              response_model=SwitchView, status_code=200)
def resume(body: SwitchBody, who: Identity = Depends(require("approvals:pause")), c: AppContext = Depends(ctx)) -> dict:
    """Turns the kill switch off again."""
    with c.db.session() as s:
        SwitchRepo(s).set("auto-approval", {"paused": False, "reason": body.reason}, who.username)
        AuditRepo(s).record(who, "auto-approval.resume", "instance", {"reason": body.reason})
    AUTO_PAUSED.set(0)
    return _switch(c)


@router.read("/auto-approval", summary="Get the auto-approval switch state",
             returns="Whether the kill switch is on, with who set it, when and why.",
             permission="requests:read", response_model=SwitchView)
def switch_state(who: Identity = Depends(require("requests:read")), c: AppContext = Depends(ctx)) -> dict:
    """Whether the kill switch is on, who set it and why."""
    return _switch(c)


def _switch(c: AppContext) -> dict:
    with c.db.session() as s:
        v = SwitchRepo(s).get("auto-approval") or {}
    return {"paused": bool(v.get("paused")), "reason": v.get("reason"), "setBy": v.get("setBy"), "setAt": v.get("setAt")}


@router.read("/integrations", summary="Get integration modes and health",
             returns="Each integration's mode and health, and the import status of each cluster.",
             permission="clusters:read", response_model=Integrations)
def integrations(who: Identity = Depends(require("clusters:read")), c: AppContext = Depends(ctx)) -> dict:
    """Each integration's mode (delivery, sync signal, operations engine, event publisher, policy engine) and the import
    status per cluster."""
    i = c.integrations
    return {"delivery": {"mode": c.delivery.mode, "pollSeconds": c.delivery.poll_seconds,
                         "syncTimeoutSeconds": c.delivery.sync_timeout_seconds},
            "syncSignal": i.get("syncSignal") or {"default": "poll"}, "operations": i.get("operations") or {"engine": "builtin"},
            "events": i.get("events") or {"publisher": "none"}, "clusters": c.registry.status_map(),
            "policy": c.cfg.policy.view(c.cfg.allowed_environments)}


@router.read("/plugins", summary="List this instance's plugins",
             returns="Each plugin with its version, whether plugins.yaml enables it, and where an override stops its "
                     "writes.",
             permission="clusters:read", response_model=PluginList)
def plugins(request: Request, who: Identity = Depends(require("clusters:read")), c: AppContext = Depends(ctx)) -> dict:
    """Each part of the API with its version, and what `plugins.yaml` says for this instance: whether a plugin is
    enabled, and the environments where an override stops its writes. A plugin that is not enabled has no route and
    is not in this document."""
    mounted, switch = request.app.state.plugins, c.cfg.plugins
    core = [{"name": name, "core": True, "enabled": True, "version": r.version, "disabledEnvironments": []}
            for name, r in sorted(mounted.items()) if name not in BUILT_IN]
    built_in = [{"name": name, "core": False, "enabled": switch.is_enabled(name),
                 "version": mounted[name].version if name in mounted else None,
                 "disabledEnvironments": switch.disabled_environments(name)} for name in sorted(BUILT_IN)]
    return {"instance": c.cfg.name, "configured": switch.configured, "items": core + built_in}


@router.read("/git-log", summary="List recent commits in cluster-configs",
             returns="The last commits on the default branch of cluster-configs.",
             permission="reports:read", response_model=GitLog,
             problems=["git-unavailable"])
def git_log(who: Identity = Depends(require("reports:read")), c: AppContext = Depends(ctx)) -> dict:
    """The last commits on the repository's default branch: the bot's merges."""
    try:
        return {"log": c.git.log()}
    except GitUnavailable as exc:
        raise Problem(502, "git-unavailable", str(exc)[:300]) from exc


@router.read("/kpi", summary="Get system KPIs",
             returns="Each component's memory and CPU against its limit with its CPU rate, the database figures, and one "
                     "row for each KPI of docs/17 with its result against the target; a figure not measured is null.",
             permission="reports:read", response_model=KpiView)
def kpi(who: Identity = Depends(require("reports:read")), c: AppContext = Depends(ctx)) -> dict:
    """The KPIs tab's data (#147, #311). `components`: each api and worker process that sampled its own cgroup in the last 90
    seconds, with its memory and CPU against its limits, and its CPU rate and throttled share between its last two samples, 30
    seconds apart; `absentComponents` names a component that none reports, and why. `database`: the pool, connections and
    size. `kpis`: one row for each KPI of docs/17-kpis.md, with its value over its `window` (the delivery KPIs over the 30
    days of `window`), the number of records behind it, and the value against the target (`result`). A KPI that cmapi does
    not compute, or that has nothing to measure, has a null value and `unavailableReason`, never 0."""
    return kpi_report(c)
