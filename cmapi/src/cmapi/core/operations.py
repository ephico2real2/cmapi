"""The operations engine (story #26, criterion 3; docs/02, "One step library, any engine").

An operation template is data (cmapi/ops/templates/*.yaml): its parameters, its retry block and its steps, each a Python
function of the step library (cmapi/ops). The built-in engine runs the steps in the cmapi worker and keeps their state in
PostgreSQL: one `operations` row per run and one `operation_steps` row per step, or per item of a fan-out step (migration
0013). Each step that is due is one job of kind `operation_step` in the jobs table, so a worker that dies mid-step leaves a job
that another worker claims when the lease runs out, and the step runs again from the state it committed.

How a run moves (`advance`, under one advisory lock for the whole engine):

1. A step gets its rows once every step it runs `after` is Succeeded or Skipped. A fan-out step (`withParam`) gets one row
   per item that the step it names wrote in its `items` output, and one Skipped row when there is none.
2. A Pending row starts (Running, and its job queued) while fewer than `maxConcurrentSteps` rows of the whole instance are
   Running, so a run never fills the queue ahead of the request jobs. A fan-out row also waits while its step has
   `parallelism` rows in flight (Running or Waiting), or `perCluster` on its cluster.
3. A row that waits for something outside the engine (a request's approval and delivery, an import, a retry's backoff) is
   Waiting: its next job is queued for later and holds no slot.
4. A template's exit step (`onExit`, docs/02) gets its row once no other row is Pending, Running or Waiting, whatever the
   run's end, a cancel included, and a cancel does not stop it: Argo's exit handler, which "always executes, irrespective of
   success or failure, at the end of the workflow" (#765).
5. The run ends when no row is Pending, Running or Waiting: Stopped when someone cancelled it, else Error, Failed or Succeeded
   by its worst row other than the exit step's; a run whose other rows succeeded is Failed (Error) when its exit step Failed
   (Errored), as Argo's controller decides. The report is in the row (docs/02: "reports go into the operations row as JSON").

The four rules of docs/02 that hold on every engine, and where each holds here:

- Steps change managed objects only by calling cmapi: a step opens an ordinary request through `Pipeline` (cmapi/ops).
- Runs start only through cmapi, which records an operations row: `Operations.start`, from POST /api/v1/operations.
- No pause nodes: a step that needs approval opens a request and polls it (StepResult.wait).
- Steps act as svc-cmapi-workflows, and every request they open records that client and the person who started the run
  (`StepContext.actor`, `StepContext.starter`; `Pipeline.plan_namespace(starter, ..., submitted_by=actor)`).

The design decisions, with their sources: docs/reviews/2026-12-01-issue-26-operations/design.md.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from importlib import resources
from typing import Any, Callable, Mapping

import yaml
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from cmapi.core.db.models import JobRow, OperationRow, OperationStepRow
from cmapi.core.db.repo import JobRepo, utcnow
from cmapi.core.errors import Problem
from cmapi.core.identity.claims import Identity
from cmapi.core.observability import OPERATION_RUNS, log

ENGINES = ("builtin", "argo-workflows", "tekton")
STEP_JOB = "operation_step"
# docs/02, rule 4: "Steps call cmapi as svc-cmapi-workflows". On the built-in engine the step runs in the worker, with no token:
# this is the client the requests record, acting under the grant of the person who started the run (design.md, D3).
WORKFLOWS_CLIENT = "svc-cmapi-workflows"
ACTIVE = ("Pending", "Running", "Waiting")
IN_FLIGHT = ("Running", "Waiting")
FINAL_RUN = ("Succeeded", "Failed", "Error", "Stopped")
DONE_OK = ("Succeeded", "Skipped")
_DURATION = re.compile(r"^([0-9]+)([smh])$")
_REFERENCE = re.compile(r"^\{\{(steps|parameters)\.([A-Za-z0-9-]+)(?:\.outputs\.([A-Za-z0-9-]+))?\}\}$")
_CLUSTER_ID = re.compile(r"^[A-Za-z0-9]([-A-Za-z0-9_.]{0,61}[A-Za-z0-9])?$")
_ENGINE_LOCK = int.from_bytes(hashlib.sha256(b"cmapi-operations").digest()[:8], "big", signed=True)


def valid_cluster_id(value: str) -> bool:
    """A cluster ID as an import Secret's cmapi.net/cluster-id label holds one: a label value of 1 to 63 characters."""
    return bool(_CLUSTER_ID.fullmatch(value))


def seconds(value: Any, where: str) -> int:
    """A duration of a template: `30s`, `5m`, `24h`, or a number of seconds."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    m = _DURATION.fullmatch(str(value))
    if not m:
        raise ValueError(f"{where}: {value!r} is not a duration such as 30s, 5m or 24h")
    return int(m.group(1)) * {"s": 1, "m": 60, "h": 3600}[m.group(2)]


# --------------------------------------------------------------------------- configuration


@dataclass(frozen=True)
class SmokeTest:
    """integrations.yaml `operations.smokeTest` (#765): whether cluster-onboard runs its smoke test, and what its namespace
    carries. Off unless `enabled` is true (owner decision 37): the step is then Skipped and says so. Its required keys are the
    instance's own (metadata-keys.yaml), so they are configured once, by the platform team, and checked by the create's plan as
    a person's create is. Empty, the smoke test's create is refused with each missing key named."""
    enabled: bool = False
    labels: Mapping[str, str] = field(default_factory=dict)
    annotations: Mapping[str, str] = field(default_factory=dict)
    tier: str | None = None                    # None: the create's own default

    @classmethod
    def from_raw(cls, raw: Any) -> "SmokeTest":
        where = "integrations.yaml operations.smokeTest"
        if raw is None:
            return cls()
        if not isinstance(raw, Mapping):
            raise ValueError(f"{where} must be a mapping of enabled, labels, annotations and tier")
        unknown = sorted(set(raw) - {"enabled", "labels", "annotations", "tier"})
        if unknown:
            raise ValueError(f"{where} takes enabled, labels, annotations and tier, not {unknown}")
        enabled = raw.get("enabled", False)
        if not isinstance(enabled, bool):
            raise ValueError(f"{where}.enabled is true or false")
        maps = {}
        for name in ("labels", "annotations"):
            value = raw.get(name) or {}
            if not isinstance(value, Mapping) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
                raise ValueError(f"{where}.{name} is a mapping of keys to text values")
            maps[name] = dict(value)
        tier = raw.get("tier")
        if tier is not None and not (isinstance(tier, str) and tier.strip()):
            raise ValueError(f"{where}.tier is a tier's name")
        return cls(enabled=enabled, labels=maps["labels"], annotations=maps["annotations"], tier=tier)


@dataclass(frozen=True)
class OperationsSettings:
    """integrations.yaml `operations` (docs/18). `engine` picks the engine; `builtin.maxConcurrentSteps` caps the steps of all
    runs that are Running at once ("separate from request jobs, so operations never starve them", docs/02); `smokeTest` is
    what cluster-onboard's smoke namespace carries (#765)."""
    engine: str = "builtin"
    max_concurrent_steps: int = 4
    smoke_test: SmokeTest = field(default_factory=SmokeTest)

    @classmethod
    def from_integrations(cls, raw: Mapping[str, Any] | None) -> "OperationsSettings":
        ops = (raw or {}).get("operations") or {}
        if not isinstance(ops, Mapping):
            raise ValueError("integrations.yaml operations must be a mapping")
        engine = ops.get("engine", "builtin")
        if engine not in ENGINES:
            raise ValueError(f"integrations.yaml operations.engine is one of {list(ENGINES)}, not {engine!r}")
        limit = (ops.get("builtin") or {}).get("maxConcurrentSteps", 4)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 64:
            raise ValueError(f"integrations.yaml operations.builtin.maxConcurrentSteps is a whole number from 1 to 64, "
                             f"not {limit!r}")
        return cls(engine=engine, max_concurrent_steps=limit, smoke_test=SmokeTest.from_raw(ops.get("smokeTest")))


# --------------------------------------------------------------------------- templates


@dataclass(frozen=True)
class Param:
    name: str
    type: str                                  # string, integer, list (of strings) or object
    required: bool = False
    default: Any = None
    minimum: int | None = None
    maximum: int | None = None
    description: str = ""


@dataclass(frozen=True)
class Retry:
    """Argo Workflows' retryStrategy: `limit` is "the maximum number of retry attempts [...] the maximum number of total
    attempts will be limit + 1", and each retry waits `backoff` times `factor` to the power of the retries before it."""
    limit: int = 3
    backoff_seconds: int = 30
    factor: float = 2.0

    def delay(self, retry: int) -> int:
        return int(self.backoff_seconds * self.factor ** (retry - 1))


@dataclass(frozen=True)
class StepDef:
    name: str
    after: tuple[str, ...] = ()
    with_param: str | None = None              # the step whose `items` output fans this one out
    parallelism: int | str | None = None       # a number, or the name of an integer parameter
    per_cluster: int | str | None = None
    timeout_seconds: int | None = None         # a step still not final this long after it started is Failed
    inputs: dict[str, tuple[str, str]] = field(default_factory=dict)   # input -> (step, output)
    not_built: str | None = None               # the issue that builds this step; the step refuses until then


@dataclass(frozen=True)
class OperationTemplate:
    name: str
    description: str
    scope: str                                 # environments, cluster, new-cluster or instance: what a start is checked in
    permissions: tuple[str, ...]               # what the starter needs beside operations:run, where the run acts
    parameters: tuple[Param, ...]
    retry: Retry
    steps: tuple[StepDef, ...]
    # The exit step (docs/02's `onExit`): run once every other row is final, whatever the run's end. Not one of `steps`.
    on_exit: StepDef | None = None

    def step(self, name: str) -> StepDef:
        if self.on_exit is not None and name == self.on_exit.name:
            return self.on_exit
        return next(s for s in self.steps if s.name == name)

    def order(self, name: str) -> int:
        """A step's place in the template; the exit step comes after every other."""
        if self.is_exit(name):
            return len(self.steps)
        return next(i for i, s in enumerate(self.steps) if s.name == name)

    def is_exit(self, name: str) -> bool:
        return self.on_exit is not None and name == self.on_exit.name

    def cap(self, value: int | str | None, parameters: Mapping[str, Any]) -> int | None:
        return parameters.get(value) if isinstance(value, str) else value

    def validate(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        """The run's parameters, with their defaults; 422 validation-failed naming each one that is wrong."""
        errors = []
        known = {p.name: p for p in self.parameters}
        for name in sorted(set(raw) - set(known)):
            errors.append({"field": f"parameters.{name}", "code": "unknown_parameter",
                           "message": f"{self.name} takes no parameter {name}; it takes {sorted(known)}"})
        out: dict[str, Any] = {}
        for p in self.parameters:
            value = raw.get(p.name, p.default)
            if value is None:
                if p.required:
                    errors.append({"field": f"parameters.{p.name}", "code": "missing", "message": "required"})
                continue
            problem = _type_problem(p, value)
            if problem:
                errors.append({"field": f"parameters.{p.name}", "code": "invalid_value", "message": problem})
                continue
            out[p.name] = value
        if errors:
            raise Problem(422, "validation-failed", f"The parameters of {self.name} are not valid", errors)
        return out


def _type_problem(p: Param, value: Any) -> str | None:
    if p.type == "string":
        return None if isinstance(value, str) and value.strip() and len(value) <= 253 else "a text of 1 to 253 characters"
    if p.type == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            return "a whole number"
        if (p.minimum is not None and value < p.minimum) or (p.maximum is not None and value > p.maximum):
            return f"from {p.minimum} to {p.maximum}"
        return None
    if p.type == "list":
        ok = isinstance(value, list) and value and all(isinstance(v, str) and v for v in value) and len(set(value)) == len(value)
        return None if ok else "a list of distinct texts, not empty"
    if p.type == "selector":
        # A clusterSelector as approval rules write one (core/approvals.py): {matchLabels: {key: value}}, nothing else.
        labels = value.get("matchLabels") if isinstance(value, Mapping) else None
        ok = isinstance(labels, Mapping) and set(value) == {"matchLabels"} and \
            all(isinstance(k, str) and isinstance(v, str) for k, v in labels.items())
        return None if ok else "{matchLabels: {key: value}}"
    return f"unknown type {p.type}"


_TEMPLATE_KEYS = {"name", "description", "scope", "permissions", "parameters", "retry", "steps", "onExit"}
_STEP_KEYS = {"name", "after", "withParam", "parallelism", "perCluster", "timeout", "inputs", "outputs", "notBuilt"}
SCOPES = ("environments", "cluster", "new-cluster", "instance")


def parse_template(raw: Mapping[str, Any], steps: Mapping[tuple[str, str], Callable[..., Any]]) -> OperationTemplate:
    """A template from its YAML, checked: every key known, every step after the steps it names, every reference to an earlier
    step or a parameter, and every step a function of the library. `onExit` names the exit step: a function of the library
    under a name that no step has, which takes no key of a step (it reads what it needs from the run's rows). ValueError
    names what is wrong."""
    name = raw.get("name")
    where = f"template {name}"
    unknown = set(raw) - _TEMPLATE_KEYS
    if unknown:
        raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
    if raw.get("scope") not in SCOPES:
        raise ValueError(f"{where}: scope is one of {list(SCOPES)}")
    params = []
    for p in raw.get("parameters") or []:
        if isinstance(p, str):
            p = {"name": p, "type": "string", "required": True}
        params.append(Param(name=p["name"], type=p.get("type", "string"), required=bool(p.get("required", False)),
                            default=p.get("default"), minimum=p.get("minimum"), maximum=p.get("maximum"),
                            description=p.get("description", "")))
    pnames = {p.name for p in params}
    r = raw.get("retry") or {}
    retry = Retry(limit=int(r.get("limit", 3)), backoff_seconds=seconds(r.get("backoff", "30s"), f"{where} retry"),
                  factor=float(r.get("factor", 2)))
    defs: list[StepDef] = []
    seen: set[str] = set()
    for s in raw.get("steps") or []:
        sname = s.get("name")
        sw = f"{where} step {sname}"
        if set(s) - _STEP_KEYS:
            raise ValueError(f"{sw}: unknown keys {sorted(set(s) - _STEP_KEYS)}")
        if sname in seen or not sname:
            raise ValueError(f"{sw}: a step name must be given once")
        after = tuple(s.get("after") or ())
        if set(after) - seen:
            raise ValueError(f"{sw}: runs after {sorted(set(after) - seen)}, which no earlier step is")
        with_param = None
        if s.get("withParam") is not None:
            kind, source, key = _reference(s["withParam"], sw)
            if kind != "steps" or key != "items" or source not in after:
                raise ValueError(f"{sw}: withParam names the `items` output of a step that it runs after")
            with_param = source
        inputs = {}
        for iname, ref in (s.get("inputs") or {}).items():
            kind, source, key = _reference(ref, sw)
            if kind != "steps" or key is None or source not in seen:
                raise ValueError(f"{sw}: input {iname} names an output of an earlier step")
            inputs[iname] = (source, key)
        caps = {}
        for k in ("parallelism", "perCluster"):
            v = s.get(k)
            if isinstance(v, str):
                kind, pname, _ = _reference(v, sw)
                if kind != "parameters" or pname not in pnames:
                    raise ValueError(f"{sw}: {k} is a number or {{{{parameters.<name>}}}}")
                v = pname
            caps[k] = v
        not_built = s.get("notBuilt")
        if not_built is None and (raw["name"], sname) not in steps:
            raise ValueError(f"{sw}: no function in the step library (cmapi/ops)")
        defs.append(StepDef(name=sname, after=after, with_param=with_param, parallelism=caps["parallelism"],
                            per_cluster=caps["perCluster"],
                            timeout_seconds=seconds(s["timeout"], sw) if s.get("timeout") is not None else None,
                            inputs=inputs, not_built=not_built))
        seen.add(sname)
    if not defs:
        raise ValueError(f"{where}: no steps")
    on_exit = None
    if raw.get("onExit") is not None:
        exit_name = raw["onExit"]
        if not isinstance(exit_name, str) or not exit_name or exit_name in seen:
            raise ValueError(f"{where}: onExit names one step function under a name that no step of the template has")
        if (raw["name"], exit_name) not in steps:
            raise ValueError(f"{where} onExit {exit_name}: no function in the step library (cmapi/ops)")
        on_exit = StepDef(name=exit_name)
    from cmapi.core.authz import PERMISSIONS
    extra = tuple(raw.get("permissions") or ())
    if set(extra) - PERMISSIONS:
        raise ValueError(f"{where}: unknown permissions {sorted(set(extra) - PERMISSIONS)}")
    return OperationTemplate(name=name, description=str(raw.get("description", "")).strip(), scope=raw["scope"],
                             permissions=extra, parameters=tuple(params), retry=retry, steps=tuple(defs), on_exit=on_exit)


def _reference(value: Any, where: str) -> tuple[str, str, str | None]:
    m = _REFERENCE.fullmatch(str(value))
    if not m:
        raise ValueError(f"{where}: {value!r} is not {{{{steps.<name>.outputs.<key>}}}} or {{{{parameters.<name>}}}}")
    return m.group(1), m.group(2), m.group(3)


def load_templates() -> dict[str, OperationTemplate]:
    """The templates that ship with this build (cmapi/ops/templates). A template that does not parse stops the start."""
    from cmapi.ops import STEPS

    out: dict[str, OperationTemplate] = {}
    for entry in sorted(resources.files("cmapi.ops").joinpath("templates").iterdir(), key=lambda e: e.name):
        if entry.name.endswith(".yaml"):
            t = parse_template(yaml.safe_load(entry.read_text()), STEPS)
            out[t.name] = t
    return out


# --------------------------------------------------------------------------- engines


class OperationsEngine:
    """docs/02's OperationsEngine, synchronous as the rest of cmapi: `available`, `submit` (the run's name) and `cancel`. The
    built-in engine writes its own state, so it needs no `watch`; the Argo and Tekton adapters, not built, would add it."""
    name = "builtin"

    def available(self) -> tuple[bool, str]:
        return True, ""

    def submit(self, s: Session, op: OperationRow, template: OperationTemplate) -> str:
        raise NotImplementedError

    def cancel(self, s: Session, op: OperationRow) -> None:
        raise NotImplementedError


class UnavailableEngine(OperationsEngine):
    """An engine that integrations.yaml names and this build has no adapter for (Argo Workflows, Tekton). docs/02: "cmapi starts
    anyway and stays ready. POST /api/v1/operations returns 503 operations-engine-unavailable"; reads still answer."""

    def __init__(self, name: str):
        self.name = name

    def available(self) -> tuple[bool, str]:
        return False, (f"The {self.name} engine that integrations.yaml operations.engine names has no adapter in this build; "
                       "set it to builtin, which runs the same templates in the cmapi worker")

    def submit(self, s: Session, op: OperationRow, template: OperationTemplate) -> str:
        raise Problem(503, "operations-engine-unavailable", self.available()[1])


class BuiltinEngine(OperationsEngine):
    name = "builtin"

    def __init__(self, settings: OperationsSettings, templates: Mapping[str, OperationTemplate]):
        self.settings, self.templates = settings, templates

    def submit(self, s: Session, op: OperationRow, template: OperationTemplate) -> str:
        advance(s, self)
        return op.operation_id

    def cancel(self, s: Session, op: OperationRow) -> None:
        advance(s, self)


# --------------------------------------------------------------------------- the scheduler


def lock_engine(s: Session) -> None:
    """One scheduler at a time across the instance, until this transaction ends: the counts of rows in flight that the caps read
    stay true while it starts rows. The order of the locks, everywhere: a step's job locks its own row, then this lock, then the
    runs' rows (`advance`); a cancel takes this lock before its run's row. A scheduler pass touches no row a job holds: only
    Pending rows, and Waiting rows it can lock without waiting (SKIP LOCKED)."""
    s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ENGINE_LOCK})


def advance(s: Session, engine: BuiltinEngine) -> None:
    """Move every run that is not finished as far as it can go now: create the rows of the steps that are ready, start Pending
    rows within the caps, and end a run that has nothing left in flight."""
    lock_engine(s)
    s.flush()
    # populate_existing: a step's job loaded its run before the step ran, and a cancel may have committed since. Without it
    # the ORM keeps the row it holds, and this pass would start the next step, or end the run Succeeded, of a cancelled run.
    runs = list(s.scalars(select(OperationRow).where(OperationRow.finished_at.is_(None))
                          .order_by(OperationRow.started_at, OperationRow.operation_id).with_for_update()
                          .execution_options(populate_existing=True)))
    for op in runs:
        template = engine.templates.get(op.template)
        if template is None:
            _finish(s, op, "Error", f"this build has no template {op.template}")
            continue
        _create_ready_rows(s, op, template)
    s.flush()
    running = s.scalar(select(func.count()).select_from(OperationStepRow).where(OperationStepRow.phase == "Running")) or 0
    for op in runs:
        template = engine.templates.get(op.template)
        if template is None or op.finished_at is not None:
            continue
        running = _start_rows(s, op, template, running, engine.settings.max_concurrent_steps)
        _end_if_done(s, op, template)


def _rows(s: Session, op_id: str) -> list[OperationStepRow]:
    return list(s.scalars(select(OperationStepRow).where(OperationStepRow.operation_id == op_id)))


def _create_ready_rows(s: Session, op: OperationRow, template: OperationTemplate) -> None:
    rows = _rows(s, op.operation_id)
    if op.cancel_requested_at is not None:
        # Nothing new starts but the exit step. A Pending row is Stopped now, and so is a Waiting row that no job holds: its
        # next poll finds it final and does nothing. A row whose job runs now is stopped by that job (run_step). The exit
        # step's row is never stopped: Argo's `stop` "still run[s] exit handlers".
        waiting = {(r.step, r.item) for r in s.scalars(select(OperationStepRow).where(
            OperationStepRow.operation_id == op.operation_id, OperationStepRow.phase == "Waiting")
            .with_for_update(skip_locked=True))}
        for r in rows:
            if template.is_exit(r.step):
                continue
            if r.phase == "Pending" or (r.phase == "Waiting" and (r.step, r.item) in waiting):
                _final(r, "Stopped", note=f"stopped by {op.cancel_requested_by}")
    else:
        rows.extend(_ready_rows(s, op, template, rows))
    if template.on_exit is not None and not any(template.is_exit(r.step) or r.phase in ACTIVE for r in rows):
        # Every other row is final, and none can be made: the run would end now, so its exit step runs first.
        _new_row(s, op, template.on_exit.name, "", "", None)


def _ready_rows(s: Session, op: OperationRow, template: OperationTemplate,
                rows: list[OperationStepRow]) -> list[OperationStepRow]:
    """The rows of each step whose `after` steps all ended Succeeded or Skipped and that has none yet."""
    by_step: dict[str, list[OperationStepRow]] = {}
    for r in rows:
        by_step.setdefault(r.step, []).append(r)
    made: list[OperationStepRow] = []
    for step in template.steps:
        if step.name in by_step:
            continue
        deps = [by_step.get(a) for a in step.after]
        if any(d is None or any(r.phase not in DONE_OK for r in d) for d in deps):
            continue                                    # not ready, or never: a step it runs after did not succeed
        if step.with_param is None:
            by_step[step.name] = [_new_row(s, op, step.name, "", "", None)]
        else:
            source = by_step[step.with_param][0]
            items = list((source.outputs or {}).get("items") or [])
            if items:
                by_step[step.name] = [_new_row(s, op, step.name, str(it["item"]), str(it.get("clusterId") or ""), dict(it))
                                      for it in items]
            else:
                row = _new_row(s, op, step.name, "", "", None)
                _final(row, "Skipped", note=f"{step.with_param} found nothing to do")
                by_step[step.name] = [row]
        made.extend(by_step[step.name])
    return made


def _new_row(s: Session, op: OperationRow, step: str, item: str, cluster_id: str,
             inputs: dict[str, Any] | None) -> OperationStepRow:
    row = OperationStepRow(operation_id=op.operation_id, step=step, item=item, cluster_id=cluster_id, phase="Pending",
                           attempts=0, inputs=inputs, outputs=None, updated_at=utcnow())
    s.add(row)
    return row


def _start_rows(s: Session, op: OperationRow, template: OperationTemplate, running: int, limit: int) -> int:
    rows = sorted(_rows(s, op.operation_id), key=lambda r: (template.order(r.step), r.item))
    flight_step: dict[str, int] = {}
    flight_cluster: dict[tuple[str, str], int] = {}
    for r in rows:
        if r.phase in IN_FLIGHT:
            flight_step[r.step] = flight_step.get(r.step, 0) + 1
            flight_cluster[(r.step, r.cluster_id)] = flight_cluster.get((r.step, r.cluster_id), 0) + 1
    jobs = JobRepo(s)
    for r in rows:
        if r.phase != "Pending":
            continue
        if running >= limit:
            break
        step = template.step(r.step)
        parallel = template.cap(step.parallelism, op.parameters)
        per_cluster = template.cap(step.per_cluster, op.parameters)
        if parallel is not None and flight_step.get(r.step, 0) >= parallel:
            continue
        if per_cluster is not None and r.cluster_id and flight_cluster.get((r.step, r.cluster_id), 0) >= per_cluster:
            continue
        r.phase, r.started_at, r.updated_at = "Running", r.started_at or utcnow(), utcnow()
        queue_step(jobs, r)
        running += 1
        flight_step[r.step] = flight_step.get(r.step, 0) + 1
        flight_cluster[(r.step, r.cluster_id)] = flight_cluster.get((r.step, r.cluster_id), 0) + 1
    if op.phase == "Pending" and any(r.phase != "Pending" for r in rows):
        op.phase = "Running"
    return running


def queue_step(jobs: JobRepo, row: OperationStepRow, delay: float = 0) -> None:
    """The job of one step row. uq_jobs_pending keeps one pending job per row: its payload's `kind` is the row's key."""
    jobs.s.flush()
    jobs.enqueue(STEP_JOB, cluster_id=row.cluster_id, delay=delay,
                 payload={"kind": f"{row.operation_id}/{row.step}/{row.item}", "operationId": row.operation_id,
                          "step": row.step, "item": row.item})


def _end_if_done(s: Session, op: OperationRow, template: OperationTemplate) -> None:
    rows = _rows(s, op.operation_id)
    if any(r.phase in ACTIVE for r in rows):
        return
    main = [r for r in rows if not template.is_exit(r.step)]
    phases = {r.phase for r in main}
    if op.cancel_requested_at is not None:
        phase = "Stopped"
    elif "Error" in phases:
        phase = "Error"
    elif phases & {"Failed", "Stopped"} or {r.step for r in main} != {st.name for st in template.steps}:
        phase = "Failed"           # a step failed, so the steps after it never ran
    else:
        phase = "Succeeded"
    exit_row = next((r for r in rows if template.is_exit(r.step)), None)
    if phase == "Succeeded" and exit_row is not None and exit_row.phase in ("Failed", "Error"):
        # Argo's controller (workflow/controller/operator.go): "if main workflow succeeded, but the exit node was unsuccessful
        # the workflow is now considered unsuccessful". A run that failed keeps its own phase.
        phase = exit_row.phase
    _finish(s, op, phase, None, template)


def _finish(s: Session, op: OperationRow, phase: str, error: str | None,
            template: OperationTemplate | None = None) -> None:
    now = utcnow()
    op.phase, op.finished_at, op.updated_at = phase, now, now
    op.report = build_report(_rows(s, op.operation_id), error, template)
    log.info("operation_finished", operation_id=op.operation_id, template=op.template, phase=phase)
    OPERATION_RUNS.labels(op.template, op.engine, phase).inc()


def _final(row: OperationStepRow, phase: str, *, note: str | None = None, error: str | None = None,
           outputs: Mapping[str, Any] | None = None) -> None:
    now = utcnow()
    row.phase, row.finished_at, row.updated_at = phase, now, now
    if outputs is not None:
        row.outputs = dict(outputs)
    if note:
        row.outputs = {**(row.outputs or {}), "note": note}
    if error is not None:
        row.last_error = error[:2000]


def build_report(rows: list[OperationStepRow], error: str | None, template: OperationTemplate | None) -> dict[str, Any]:
    """What the run did, by step: how many rows ended in each phase, each item that did not succeed with why, and for a step
    that is not fanned out the requests it names in its `requests` output and, when it Failed or Errored, why and what it left
    (cluster-onboard's smoke test names the namespace that remains, #765)."""
    steps: dict[str, dict[str, Any]] = {}
    order = {step.name: i for i, step in enumerate(template.steps)} if template else {}
    for r in sorted(rows, key=lambda r: (order.get(r.step, len(order)), r.step, r.item)):
        st = steps.setdefault(r.step, {"step": r.step, "phases": {}, "items": []})
        st["phases"][r.phase] = st["phases"].get(r.phase, 0) + 1
        if not r.item and (r.outputs or {}).get("requests"):
            st["requests"] = dict(r.outputs["requests"])
        if not r.item and r.phase in ("Failed", "Error"):
            outputs = r.outputs or {}
            st.update({k: outputs[k] for k in ("namespace", "outcome", "note") if outputs.get(k) is not None})
            if r.last_error:
                st["error"] = r.last_error
        # An item that did not succeed, and one that succeeded with something to read (rebuild-verify's drift).
        if r.item and (r.phase != "Succeeded" or (r.outputs or {}).get("outcome") not in (None, "synced", "match")):
            st["items"].append({"item": r.item, "phase": r.phase, "outcome": (r.outputs or {}).get("outcome"),
                                "requestId": (r.outputs or {}).get("requestId"), "note": (r.outputs or {}).get("note"),
                                "differenceCount": (r.outputs or {}).get("differenceCount"), "error": r.last_error})
    out: dict[str, Any] = {"steps": list(steps.values())}
    if error:
        out["error"] = error
    return out


def progress(rows: list[OperationStepRow]) -> dict[str, Any]:
    by: dict[str, int] = {}
    for r in rows:
        by[r.phase] = by.get(r.phase, 0) + 1
    return {"total": len(rows), "finished": sum(n for p, n in by.items() if p not in ACTIVE), "phases": by}


# --------------------------------------------------------------------------- one step's job


class StepRefused(Exception):
    """A step that cannot succeed by trying again: the row is Failed with this text, and the template's retries are not spent."""


@dataclass
class StepResult:
    """What a step function returns: final (Succeeded, Skipped, Failed) or Waiting, polled again in `poll_seconds`."""
    phase: str
    outputs: dict[str, Any] = field(default_factory=dict)
    note: str | None = None
    poll_seconds: int = 30

    @classmethod
    def done(cls, **outputs: Any) -> "StepResult":
        return cls("Succeeded", outputs)

    @classmethod
    def skipped(cls, note: str, **outputs: Any) -> "StepResult":
        return cls("Skipped", outputs, note)

    @classmethod
    def failed(cls, note: str, **outputs: Any) -> "StepResult":
        return cls("Failed", outputs, note)

    @classmethod
    def wait(cls, note: str, poll_seconds: int = 30, **outputs: Any) -> "StepResult":
        return cls("Waiting", outputs, note, poll_seconds)


@dataclass
class StepContext:
    """What a step function gets: the app, the job's transaction, its run, its row and the outputs of the earlier steps."""
    ctx: Any
    session: Session
    operation: OperationRow
    template: OperationTemplate
    row: OperationStepRow

    @property
    def parameters(self) -> dict[str, Any]:
        return dict(self.operation.parameters)

    @property
    def item(self) -> dict[str, Any]:
        return dict(self.row.inputs or {})

    @property
    def previous(self) -> dict[str, Any]:
        """This row's outputs from its earlier runs: a poll reads the request ID it recorded."""
        return dict(self.row.outputs or {})

    def output(self, step: str, key: str) -> Any:
        row = self.session.get(OperationStepRow, (self.operation.operation_id, step, ""))
        return (row.outputs or {}).get(key) if row is not None else None

    def input(self, name: str) -> Any:
        step, key = self.template.step(self.row.step).inputs[name]
        return self.output(step, key)

    @property
    def starter(self) -> Identity:
        return starter_identity(self.operation.started_by)

    @property
    def actor(self) -> Identity:
        """svc-cmapi-workflows with the roles of the token that started the run: a step can do no more than its starter
        could (design.md, D3: delegation, RFC 8693 section 1.1, not impersonation)."""
        st = self.starter
        return Identity(sub=WORKFLOWS_CLIENT, username=WORKFLOWS_CLIENT, kind="service", client_id=WORKFLOWS_CLIENT,
                        roles=st.roles)

    @property
    def key(self) -> str:
        """The Idempotency-Key of the request this row opens: one per row, so a step that runs again finds its request."""
        return _idempotency_key(f"{self.operation.operation_id}/{self.row.step}/{self.row.item}")

    def key_for(self, purpose: str) -> str:
        """The Idempotency-Key of one of several requests this row opens, named by `purpose` (#765: the smoke test's `create`
        and `delete`): distinct from the row's own key and from each other purpose's."""
        return _idempotency_key(f"{self.operation.operation_id}/{self.row.step}/{self.row.item}#{purpose}")


def _idempotency_key(raw: str) -> str:
    # change_requests.idempotency_key holds 100 characters, and a cluster ID and a namespace are up to 63 each. A key that fits
    # stays readable; a longer one is its hash, which is as stable and as distinct.
    if len(raw) <= 100:
        return raw
    return "op-step:" + hashlib.sha256(raw.encode()).hexdigest()


def starter_identity(record: Mapping[str, Any]) -> Identity:
    return Identity(sub=record["sub"], username=record["username"], kind=record.get("kind", "user"),
                    client_id=record.get("clientId", ""), email=record.get("email"), given_name=record.get("givenName"),
                    middle_name=record.get("middleName"), family_name=record.get("familyName"),
                    employee_id=record.get("employeeId"), roles=frozenset(record.get("roles") or ()),
                    groups=frozenset(record.get("groups") or ()))


def run_step(ctx: Any, s: Session, job: JobRow) -> None:
    """The handler of an operation_step job: run the row's step function once and record what it returned, then advance."""
    from cmapi.ops import STEPS

    p = job.payload or {}
    jobs = JobRepo(s)
    row = s.scalars(select(OperationStepRow).where(
        OperationStepRow.operation_id == p.get("operationId"), OperationStepRow.step == p.get("step"),
        OperationStepRow.item == p.get("item", "")).with_for_update()).first()
    jobs.done(job)
    if row is None or row.phase not in IN_FLIGHT:
        return                                          # stopped, or a job left over from before the row ended
    engine: BuiltinEngine = ctx.operations.builtin
    op = s.get(OperationRow, row.operation_id)
    template = engine.templates.get(op.template)
    if template is None:
        _final(row, "Error", error=f"this build has no template {op.template}")
        advance(s, engine)
        return
    step = template.step(row.step)
    s.refresh(op)
    if op.cancel_requested_at is not None and not template.is_exit(row.step):
        _final(row, "Stopped", note=f"stopped by {op.cancel_requested_by}")
        advance(s, engine)
        return
    if step.timeout_seconds is not None and row.started_at is not None \
            and utcnow() - row.started_at > timedelta(seconds=step.timeout_seconds):
        _final(row, "Failed", error=f"{row.step} did not finish within {step.timeout_seconds} seconds")
        advance(s, engine)
        return
    sc = StepContext(ctx, s, op, template, row)
    job_transaction = s.get_transaction()
    try:
        with s.begin_nested():                          # a step that raises leaves nothing it wrote
            # The run acts, and is read, where its start was authorized (operations.environments; design.md, D9). A cluster
            # that clusters.yaml moved to another environment since is refused: its report would be read under the old one.
            cluster = row.cluster_id or op.parameters.get("cluster-id")
            if cluster and op.environments is not None:
                current = ctx.registry.clusters.get(cluster)
                if current is None or current.environment not in op.environments:
                    raise StepRefused(f"{cluster} is not in the environments this run was started for "
                                      f"({', '.join(op.environments)}): start it again")
            if step.not_built:
                raise StepRefused(f"{row.step} is not built yet ({step.not_built}); the steps before it ran")
            result = STEPS[(template.name, row.step)](sc)
    except Exception as exc:                            # noqa: BLE001 - a step's failure is the row's, retried as the template says
        if s.get_transaction() is not job_transaction:
            # Something in the step rolled back the whole transaction (RequestRepo.insert does on a lost race for the
            # namespace lock): the row's lock and this job's own state went with it. Nothing of the step was kept, so the
            # worker retries the job as it is (worker.py, BACKOFF), and the step runs again.
            raise
        if isinstance(exc, StepRefused):
            _final(row, "Failed", error=str(exc))
        elif isinstance(exc, Problem) and exc.status < 500 and exc.status not in (409, 412):
            _final(row, "Failed", error=f"{exc.status} {exc.code}: {exc.detail}")   # the same answer again: no retry
        elif isinstance(exc, Problem):
            _retry_or_fail(jobs, row, template, f"{exc.status} {exc.code}: {exc.detail}")
        else:
            _retry_or_fail(jobs, row, template, f"{type(exc).__name__}: {exc}")
    else:
        row.updated_at = utcnow()
        if result.phase == "Waiting":
            row.phase = "Waiting"
            row.outputs = {**(row.outputs or {}), **result.outputs, "note": result.note}
            queue_step(jobs, row, delay=result.poll_seconds)
        else:
            _final(row, result.phase, note=result.note, outputs={**(row.outputs or {}), **result.outputs})
    log.info("operation_step", operation_id=row.operation_id, step=row.step, item=row.item, phase=row.phase,
             attempts=row.attempts, error=(row.last_error or "")[:200] if row.phase in ("Failed", "Waiting") else None)
    advance(s, engine)


def _retry_or_fail(jobs: JobRepo, row: OperationStepRow, template: OperationTemplate, error: str) -> None:
    row.attempts += 1
    if row.attempts > template.retry.limit:
        _final(row, "Failed", error=f"after {row.attempts} attempts: {error}")
        return
    row.phase, row.last_error, row.updated_at = "Waiting", error[:2000], utcnow()
    queue_step(jobs, row, delay=template.retry.delay(row.attempts))


def job_gave_up(ctx: Any, s: Session, payload: Mapping[str, Any], error: str) -> None:
    """The worker's last word on an operation_step job whose own bookkeeping failed every attempt (worker.py, MAX_ATTEMPTS):
    the row is Error, so the run ends instead of showing Running for ever."""
    row = s.get(OperationStepRow, (payload.get("operationId"), payload.get("step"), payload.get("item", "")))
    if row is None or row.phase not in IN_FLIGHT:
        return
    _final(row, "Error", error=f"the worker gave up: {error}")
    advance(s, ctx.operations.builtin)


# --------------------------------------------------------------------------- starting and cancelling


def new_operation_id(now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    return f"op-{now:%Y%m%d}-{secrets.token_hex(4)}"


@dataclass
class Operations:
    """What the API and the worker hold: the settings, the templates of this build, the engine that new runs start on, and the
    built-in engine, which finishes the runs it started even when integrations.yaml names another engine since."""
    settings: OperationsSettings
    templates: dict[str, OperationTemplate]
    engine: OperationsEngine
    builtin: BuiltinEngine

    @classmethod
    def from_integrations(cls, raw: Mapping[str, Any] | None) -> "Operations":
        settings = OperationsSettings.from_integrations(raw)
        templates = load_templates()
        builtin = BuiltinEngine(settings, templates)
        return cls(settings, templates, builtin if settings.engine == "builtin" else UnavailableEngine(settings.engine), builtin)

    def engine_for(self, op: OperationRow) -> OperationsEngine:
        return self.builtin if op.engine == "builtin" else self.engine

    def template(self, name: str) -> OperationTemplate:
        t = self.templates.get(name)
        if t is None:
            raise Problem.unprocessable("operation-template-unknown", f"No operation template {name!r}; this build has "
                                                                      f"{sorted(self.templates)}", templates=sorted(self.templates))
        return t

    def check_available(self) -> None:
        ok, why = self.engine.available()
        if not ok:
            raise Problem(503, "operations-engine-unavailable", why)
