"""Rightsizing recommendations (#29; docs/03, "Recommendations and rightsizing"), as pure functions of one namespace's verdicts,
its 14-day usage and its quota now.

    "A waste or risk verdict with enough data produces a recommendation: the requests and quota the namespace should have, the
    capacity that would be freed or added, and the workloads responsible. Recommendations are advice until someone, or an
    opted-in policy, applies them through a normal cmapi request." (docs/03)

**Sizing** (docs/03, quoted):

- "Recommended CPU requests are the CPU usage p95 × the environment's headroom factor, rounded up to 0.25 cores."
- "Recommended memory requests are the memory peak × the headroom factor, rounded up to 256 MiB."
- "Recommended quota is the larger of the recommended and the current requests, × the environment's quota buffer. It snaps to
  the small, medium or large tier when within 10% of one; otherwise it is custom, rounded to whole cores and GiB."
- "Quota is never recommended below current requests, which would block the namespace's next rollout."

This is the method of the Kubernetes Vertical Pod Autoscaler's recommender, in the form the design fixes: a percentile of the
observed usage plus a safety margin, with memory sized from its peaks because it cannot be throttled. The VPA recommender's
flags (kubernetes/autoscaler, vertical-pod-autoscaler/docs/flags.md, read 2026-12-02): `recommendation-margin-fraction` 0.15,
"Fraction of usage added as the safety margin to the recommended request"; `target-cpu-percentile` 0.9, "CPU usage percentile
that will be used as a base for CPU target recommendation"; `memory-aggregation-interval` 24h, "Default length of a single
interval, for which the peak memory usage is computed". Its code (pkg/recommender/logic/recommender.go, same day):
`targetCPU = WithCPUMargin(config.SafetyMarginFraction, targetCPU)`. The design's factors (1.10 to 1.30) and percentiles (CPU
p95, memory peak) are its own starting points (docs/03, "Decisions needed"); docs/reviews/2026-12-02-cap/README.md records it.

**Guardrails** (docs/03, quoted), applied before anything is stored:

- "A change under 20% is not recommended, to avoid churn."
- "A decrease is capped at 50% per step."
- "A namespace whose quota changed in the last 30 days gets nothing."
- "A namespace with any risk verdict gets no decrease."
- "prod and uat recommendations are advice only and always need human approval."
- "An increase always goes to the owning team, never auto-applied."

Amounts here are cores and bytes, as the verdicts' evidence holds them (capacity/sweep.py, quota_now).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Mapping

from cmapi.capacity.usage import NamespaceUsage
from cmapi.capacity.verdicts import Sizing, Verdict
from cmapi.core.tiers import qty

CPU_STEP = 0.25                         # docs/03: "rounded up to 0.25 cores"
MEMORY_STEP = 256 * 2**20               # docs/03: "rounded up to 256 MiB"
GIB = 2**30
CHURN = 0.20                            # docs/03: "A change under 20% is not recommended"
MAX_DECREASE = 0.50                     # docs/03: "A decrease is capped at 50% per step"
QUIET_DAYS = 30                         # docs/03: "quota changed in the last 30 days gets nothing"
TIER_TOLERANCE = 0.10                   # docs/03: "snaps to the small, medium or large tier when within 10% of one"
EXPIRES_AFTER_DAYS = 14                 # docs/03: "expired (not acted on within 14 days and recomputed)"
ADVICE_ONLY = frozenset({"uat", "prod"})
RESOURCES = ("cpu", "memory")
QUOTA_KEYS = {"cpu": "requests.cpu", "memory": "requests.memory"}


def ceil_to(value: float, step: float) -> float:
    return math.ceil(value / step - 1e-9) * step


@dataclass(frozen=True)
class Proposal:
    """What a namespace should have. Amounts in cores and bytes. `tier` is a named tier the quota snapped to, or None (custom)."""
    direction: str                                  # decrease, increase or mixed
    current: dict[str, Any]                         # quota (requests.cpu, requests.memory, pods) and requests, now
    proposed: dict[str, Any]                        # the requests to aim for, the quota and its tier
    freed: dict[str, Any]                           # per resource: quota (cores or bytes) and nodes (requests that return)
    evidence: dict[str, Any]                        # the verdicts, figures, thresholds, factors and guardrails applied
    advice_only: bool                               # docs/03: prod and uat, and every increase


@dataclass(frozen=True)
class Skipped:
    """Why no recommendation was made, in a sentence; stored nowhere, logged by the sweep at debug level."""
    reason: str


def _fmt(resource: str, value: float) -> str:
    return f"{value:g} cores" if resource == "cpu" else f"{value / GIB:g} GiB"


def _quantity(resource: str, value: float) -> str:
    """A Kubernetes quantity of whole millicores or whole MiB, so the PATCH a recommendation opens is on the tier's step."""
    if resource == "cpu":
        millis = int(round(value * 1000))
        return f"{millis // 1000}" if millis % 1000 == 0 else f"{millis}m"
    mib = int(round(value / 2**20))
    return f"{mib // 1024}Gi" if mib % 1024 == 0 else f"{mib}Mi"


def propose(env: str, sizing: Sizing, verdicts: list[Verdict], usage: NamespaceUsage, requests: Mapping[str, float | None],
            quotas: Mapping[str, float | None], pods_hard: str | None, *, quota_changed_recently: bool,
            snap: Any = None, minimum: Mapping[str, float] | None = None,
            step: Mapping[str, float] | None = None) -> Proposal | Skipped:
    """The recommendation of one namespace, or why there is none.

    `requests` and `quotas`: the ResourceQuota's used and hard now (cores, bytes). `pods_hard`: its pods hard, kept as it is.
    `snap(env, hard) -> (tier, its quota) | None`: TierCatalog.match with TIER_TOLERANCE and that tier's quota as the
    catalog renders it, or None to keep custom values. `minimum` and `step`: the custom tier's bounds of the environment
    (tiers.yaml `custom.min` and `step`, cores and bytes), which a custom quota must meet, so the change a recommendation
    opens is one the catalog accepts."""
    kinds = {v.kind for v in verdicts}
    if usage.state != "ok":
        return Skipped(f"usage is {usage.state}: {usage.reason}")
    if any(v.verdict == "insufficient-data" for v in verdicts):
        # Missing is not zero (docs/03): a resource that could not be judged may hold a risk, and "a namespace with any risk
        # verdict gets no decrease". So the whole namespace waits for a sweep that judges both resources.
        return Skipped("a resource has insufficient data, so no risk verdict could be ruled out")
    if not kinds & {"waste", "risk"}:
        return Skipped("no waste or risk verdict")
    if quota_changed_recently:
        return Skipped(f"the quota changed in the last {QUIET_DAYS} days")
    risk = "risk" in kinds
    recommended: dict[str, float] = {}
    quota_new: dict[str, float] = {}
    applied: list[str] = []
    for r in RESOURCES:
        f = usage.figures(r)
        req, quota = requests.get(r), quotas.get(r)
        basis = f.p95 if r == "cpu" else f.peak
        if basis is None or req is None or quota is None or quota <= 0:
            return Skipped(f"no {r} p95, peak, requests or quota to size from")
        request_step = CPU_STEP if r == "cpu" else MEMORY_STEP
        recommended[r] = ceil_to(basis * sizing.headroom_factor, request_step)
        target = max(recommended[r], req) * sizing.quota_buffer
        # A finite request can overflow after buffering or conversion to millicores (#1189).
        if not math.isfinite(target * 1000 if r == "cpu" else target):
            return Skipped(f"the buffered {r} quota is too large to recommend")
        whole = max(1.0 if r == "cpu" else float(GIB), (step or {}).get(r) or 0.0)
        target = ceil_to(target, whole)
        floor = (minimum or {}).get(r)
        if floor is not None and target < floor:
            applied.append(f"{r}: raised to the custom tier's minimum of {_fmt(r, floor)}")
            target = floor
        if target < quota:
            if risk:
                applied.append(f"{r}: no decrease while a risk verdict stands")
                target = quota
            elif target < quota * (1 - MAX_DECREASE):
                applied.append(f"{r}: the decrease is capped at {MAX_DECREASE:.0%} of {_fmt(r, quota)} for this step")
                target = ceil_to(quota * (1 - MAX_DECREASE), whole)
        if abs(target - quota) < quota * CHURN:
            if target != quota:
                applied.append(f"{r}: a change under {CHURN:.0%} is not recommended")
            target = quota
        # docs/03: never below current requests, even after the cap and the churn rule moved it.
        quota_new[r] = max(target, req)
    if all(quota_new[r] == quotas[r] for r in RESOURCES):
        return Skipped("every change is under the churn threshold or held by a guardrail")
    hard = {QUOTA_KEYS[r]: _quantity(r, quota_new[r]) for r in RESOURCES}
    if pods_hard is not None:
        hard["pods"] = pods_hard
    tier = None
    snapped = snap(env, hard) if snap is not None else None
    if snapped is not None:
        # A named tier is applied with its own values, not the ones above: up to 10% away from them. So the guardrails are
        # checked again on the tier's values, and the recommendation then says those. Else it stays custom.
        name, tier_hard = snapped
        tier_new = {r: float(qty(tier_hard[QUOTA_KEYS[r]])) for r in RESOURCES}
        same_pods = pods_hard is not None and "pods" in tier_hard and qty(tier_hard["pods"]) == qty(pods_hard)
        if same_pods and all(_within_guardrails(quotas[r], tier_new[r], requests[r], risk) for r in RESOURCES) \
                and any(tier_new[r] != quotas[r] for r in RESOURCES):
            tier, quota_new = name, tier_new
            hard = {k: str(tier_hard[k]) for k in hard}
    ups = [r for r in RESOURCES if quota_new[r] > quotas[r]]
    downs = [r for r in RESOURCES if quota_new[r] < quotas[r]]
    direction = "mixed" if ups and downs else "increase" if ups else "decrease"
    current = {"quota": {QUOTA_KEYS[r]: quotas[r] for r in RESOURCES} | ({"pods": pods_hard} if pods_hard else {}),
               "requests": {r: requests[r] for r in RESOURCES}}
    proposed = {"tier": tier, "quota": hard, "requests": {r: recommended[r] for r in RESOURCES},
                "quotaAmounts": {QUOTA_KEYS[r]: quota_new[r] for r in RESOURCES}}
    freed = {r: {"quota": quotas[r] - quota_new[r], "nodes": max(requests[r] - recommended[r], 0.0)} for r in RESOURCES}
    evidence = {"environment": env, "window": "14d", "coverage": usage.coverage,
                "evaluatedAt": usage.evaluated_at.isoformat() if usage.evaluated_at else None,
                "verdicts": [{"resource": v.resource, "verdict": v.verdict, "kind": v.kind, "reason": v.reason}
                             for v in verdicts if v.kind in ("waste", "risk")],
                "figures": {r: {"p95": usage.figures(r).p95, "peak": usage.figures(r).peak, "mean": usage.figures(r).avg7d}
                            for r in RESOURCES},
                "headroomFactor": sizing.headroom_factor, "quotaBuffer": sizing.quota_buffer,
                "method": "CPU requests: p95 × headroom, up to 0.25 cores; memory requests: peak × headroom, up to 256 MiB; "
                          "quota: the larger of those and the requests now × buffer, up to whole cores and GiB",
                "guardrails": applied}
    advice_only = env in ADVICE_ONLY or bool(ups)
    return Proposal(direction, current, proposed, freed, evidence, advice_only)


def _within_guardrails(now: float, new: float, requested: float, risk: bool) -> bool:
    """docs/03's guardrails on one resource's quota going from `now` to `new`: never below the requests now, a decrease of at
    most 50%, no decrease while a risk verdict stands, and no change under 20%."""
    if new < requested or new < now * (1 - MAX_DECREASE) or (risk and new < now):
        return False
    return new == now or abs(new - now) >= now * CHURN


def same_proposal(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """Two proposals of one namespace say the same thing: the same quota and tier. The requests to aim for move with every
    day's usage and do not, alone, supersede an open recommendation."""
    return a.get("quota") == b.get("quota") and a.get("tier") == b.get("tier")


def decrease_only(proposed: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
    """Whether the proposal lowers at least one quota and raises none: what the opted-in weekly loop may apply (docs/03:
    "applies open rnd and qa decreases")."""
    amounts = proposed.get("quotaAmounts") or {}
    now = current.get("quota") or {}
    lowered = [k for k in QUOTA_KEYS.values() if Decimal(str(amounts[k])) < Decimal(str(now[k]))]
    raised = [k for k in QUOTA_KEYS.values() if Decimal(str(amounts[k])) > Decimal(str(now[k]))]
    return bool(lowered) and not raised
