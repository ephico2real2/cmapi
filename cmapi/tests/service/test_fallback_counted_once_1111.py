"""#1111 (and #266): cmapi_auto_approval_fallbacks_total counts each recorded request's fallback once.

Pipeline._decide counted the fallback each time the rules ran: at the plan, and again at submit when the decision is taken again
under the day's lock (a team's daily allowance, or a capacity answer that moved). A create always names its team (metadata-keys,
requiredLabels), so each one that fell back counted twice, and every dry run once. The auto-approval-rate KPI is one definition
(docs/17): requests that a policy approved, over requests that matched a policy, approved or stopped by a guard, read from
`change_requests.requirement`, the decision stored at submit (core/kpi.py). Now Pipeline.submit counts the stored decision beside
cmapi_auto_approvals_total, so /metrics and GET /admin/kpi count the same requests.

The counters are read from the registry by name, so this file also runs on the code before the fix.
"""
from __future__ import annotations

from prometheus_client import REGISTRY
from sqlalchemy import text

from cmapi.core.db.repo import SwitchRepo
from cmapi.core.kpi import AUTO
from test_flow import NS, OLA, auth

APPROVALS, FALLBACKS = "cmapi_auto_approvals_total", "cmapi_auto_approval_fallbacks_total"
ADMIN = dict(roles=["cmapi-admin"], groups=["/cmapi/app-cmapi-rbac-admin"])


def counted() -> dict[str, float]:
    """Each counter's total over its labels, as this process exports it."""
    return {name: sum(s.value for family in REGISTRY.collect() for s in family.samples if s.name == name)
            for name in (APPROVALS, FALLBACKS)}


def moved(before: dict[str, float]) -> dict[str, float]:
    now = counted()
    return {name: now[name] - before[name] for name in now}


def stored(ctx) -> dict[str, int]:
    """The two parts of auto-approval-rate as GET /admin/kpi counts them: the numerator (core/kpi.py's AUTO), and the requests
    that matched a policy and were stopped by a guard (the rest of its denominator)."""
    with ctx.db.session() as s:
        return {APPROVALS: s.execute(text(f"SELECT count(*) FROM change_requests WHERE {AUTO}")).scalar_one(),
                FALLBACKS: s.execute(text("SELECT count(*) FROM change_requests "
                                          "WHERE requirement->>'autoFallback' IS NOT NULL")).scalar_one()}


def pause(client, keys) -> None:
    r = client.post("/api/v1/admin/auto-approval:pause", json={"reason": "#1111"}, headers=auth(keys, "root", **ADMIN))
    assert r.status_code == 200 and r.json()["paused"] is True, r.text


def test_a_create_that_falls_back_counts_once(world):
    """Auto-approval paused, a create of team payments: planned, then decided again at submit for the team's allowance. One
    request, one fallback, as the database counts it. Before the fix: 2."""
    client, ctx, *_, keys = world
    pause(client, keys)
    before = counted()
    r = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA))
    assert r.status_code == 202 and r.json()["approval"]["autoFallback"] == "paused", r.text
    assert moved(before) == {APPROVALS: 0, FALLBACKS: 1}
    assert stored(ctx) == {APPROVALS: 0, FALLBACKS: 1}


def test_a_dry_run_counts_nothing(world):
    """A dry run shows the fallback and records nothing, so it counts nothing. Before the fix: 1."""
    client, ctx, *_, keys = world
    pause(client, keys)
    before = counted()
    r = client.post("/api/v1/clusters/CRC/namespaces?dryRun=true", json=NS, headers=auth(keys, "ola", **OLA))
    assert r.status_code == 200 and r.json()["approval"]["autoFallback"] == "paused", r.text
    assert moved(before) == {APPROVALS: 0, FALLBACKS: 0}
    assert stored(ctx) == {APPROVALS: 0, FALLBACKS: 0}


def test_a_request_decided_again_at_submit_counts_the_decision_it_records(world, monkeypatch):
    """An admin resumes auto-approval between a create's plan and its submit. The plan falls back (paused); submit decides again
    under the day's lock, reads the switch in its own transaction, and a policy approves. The request is recorded approved by
    the policy, so it counts once, as an approval, and no fallback. Before the fix: the plan's fallback counted too."""
    client, ctx, *_, keys = world
    pause(client, keys)
    submit = ctx.pipeline.submit

    def resumed_first(*args, **kwargs):
        with ctx.db.session() as s:                  # the admin's :resume, committed before the submit reads the switch
            SwitchRepo(s).set("auto-approval", {"paused": False, "reason": "#1111"}, "root")
        return submit(*args, **kwargs)

    monkeypatch.setattr(ctx.pipeline, "submit", resumed_first)
    before = counted()
    r = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA))
    assert r.status_code == 202, r.text
    approval = r.json()["approval"]
    assert approval["auto"].startswith("auto:") and approval["autoFallback"] is None, approval
    assert moved(before) == {APPROVALS: 1, FALLBACKS: 0}
    assert stored(ctx) == {APPROVALS: 1, FALLBACKS: 0}
