"""#996, story #29: the opt-in automatic rnd and qa quota decreases of owner decision 30, on each shipped instance's own files.

    "automatic quota decreases are opt-in for rnd and qa only. A namespace labelled cmapi.net/rightsizing: auto in rnd or qa
    gets its decrease merged without an approver, never below what pods request (quotaBelowRequested), after the 30-day
    shadow period; every other namespace stays recommend-then-approve." (owner decision 30, 2026-12-05, on #29)

Each world here is built from one instance folder of examples/instances as it ships (analysis.yaml only where the instance has
one), with the suite's cluster CRC in the environment under test. The sweep, the loop, the approval rules and the pipeline are
the real ones; Thanos is usage_fake.FakeMetrics."""
from __future__ import annotations

import uuid
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from sqlalchemy import update

from conftest import AUDIENCE, EXAMPLES, ISSUER, ROOT, build_world
from cmapi.capacity.recommend import MAX_DECREASE                       # noqa: E402
from cmapi.capacity.usage import PromUsage                              # noqa: E402
from cmapi.capacity.verdicts import AnalysisSettings                    # noqa: E402
from cmapi.core.db.models import AnalysisSweepRow, ApprovalRow, ChangeRequestRow, RecommendationRow   # noqa: E402
from cmapi.core.pipeline import folder_etag                             # noqa: E402
from test_capacity_analysis_27_29 import RECOS, WASTEFUL, opted_in, sweep_now, weekly   # noqa: E402
from cmapi.capacity.rightsizing import risk_free                         # noqa: E402
from test_flow import NS, OLA, auth, run_jobs                           # noqa: E402
from test_usage_verdicts_310 import relist                              # noqa: E402
from usage_fake import GiB, Fake, FakeMetrics                           # noqa: E402

NAME = NS["namespace"]
QUOTA = ("ResourceQuota", NAME, f"{NAME}-quota")
POLICY = "auto:rightsizing-decrease"
INSTANCE_FILES = ("instance.yaml", "approval-rules.yaml", "authz-roles.yaml", "tiers.yaml", "expiration.yaml")
PLATFORM = dict(roles=["cmapi-approver"], groups=["/cmapi/app-cmapi-rbac-approver-platform"])
# Who approves a create that a policy does not: qa's and prod's own approver, and on rnd two of approver-platform (a custom
# create with a value beyond its tier asks the environment's one and the beyondTier rule's one).
APPROVERS = {"qa": [("quinn", dict(roles=["cmapi-approver"], groups=["/cmapi/app-cmapi-rbac-approver-qa"]))],
             "prod": [("pat", dict(roles=["cmapi-approver"], groups=["/cmapi/app-cmapi-rbac-approver-prod"]))],
             "rnd": [("amy", PLATFORM), ("abe", PLATFORM)]}
# WASTEFUL's CPU with a 14-day memory peak of 16 GiB: memory goes up to 20 GiB while CPU goes down, so the recommendation
# raises a key ("mixed"). With memory quota-tight too, a risk verdict holds the CPU decrease and memory goes up ("increase").
RAISES_MEMORY = Fake(cpu=WASTEFUL.cpu, memory=(GiB, GiB, GiB, 16 * GiB, None), quota=WASTEFUL.quota, pods=WASTEFUL.pods)
TIGHT_MEMORY = Fake(cpu=WASTEFUL.cpu, memory=(GiB, GiB, GiB, 16 * GiB, None),
                    quota={"cpu": (0.5, 0.0, 0.6), "memory": (0.4, 0.5, 0.5)}, pods=WASTEFUL.pods)
# The decrease the sweep recommends from WASTEFUL (test_capacity_analysis_27_29): 8 cores to 5, 16 GiB to 8 GiB, pods kept.
DECREASE = {"requests.cpu": "5", "requests.memory": "8Gi", "pods": "50"}


def shipped_config(tmp_path: Path, instance: str, environment: str) -> Path:
    """One instance folder of examples/instances as it ships, with the suite's issuer, audience and repository, and CRC in
    `environment`. analysis.yaml is copied only where the instance ships one: without it every default applies."""
    src, d = EXAMPLES / "instances" / instance, tmp_path / f"{instance}-{environment}"
    d.mkdir()
    for name in (*INSTANCE_FILES, "analysis.yaml"):
        if (src / name).exists():
            (d / name).write_text((src / name).read_text())
    (d / "instance.yaml").write_text((d / "instance.yaml").read_text()
                                     .replace("https://sso.ephico2real.com/realms/ephico2real", ISSUER)
                                     .replace(f"audience: cmapi-{instance}", f"audience: {AUDIENCE}")
                                     .replace(f"repository: caas/cluster-configs-{instance}",
                                              "repository: cmapi/cluster-configs-test"))
    (d / "metadata-keys.yaml").write_text((EXAMPLES / "cluster-configs/policies/metadata-keys.yaml").read_text())
    (d / "clusters.yaml").write_text(f"clusters:\n  CRC:\n    environment: {environment}\n    gitopsPath: clusters/CRC\n"
                                     "    labels: {region: us-central}\n    simulatedCapacity: {cpu: 64, memory: 256Gi}\n")
    served = yaml.safe_load((d / "instance.yaml").read_text())["instance"]["allowedEnvironments"]
    (d / "capacity.yaml").write_text(yaml.safe_dump({
        "overcommit": {e: {"cpu": 2.0, "memory": 1.25} for e in served},
        "targets": {e: {"commitment": {"warn": 0.85, "critical": 0.95}} for e in served}}))
    (d / "integrations.yaml").write_text("delivery:\n  mode: apply\n  syncTimeout: 30s\nsyncSignal:\n  default: poll\n"
                                         "  pollInterval: 1s\n")
    return d


@pytest.fixture
def on_instance(fresh_db, keys, monkeypatch, tmp_path):
    """on_instance(instance, environment, tier, body): the app on that instance's shipped files, payments-dev created there
    in `tier` (small unless named), or from `body`, approved by each approver it asks for, and synced."""
    with ExitStack() as stack:
        def make(instance: str, environment: str, tier: str = "small", body: dict | None = None):
            world = stack.enter_context(build_world(shipped_config(tmp_path, instance, environment), keys, monkeypatch))
            client, ctx = world[0], world[1]
            r = client.post("/api/v1/clusters/CRC/namespaces", json=body or {**NS, "tier": tier},
                            headers=auth(keys, "ola", **OLA))
            assert r.status_code == 202, r.text
            for user, who in APPROVERS[environment] if r.json()["status"] != "approved" else ():
                ok = client.post(f"/api/v1/requests/{r.json()['requestId']}:approve", json={}, headers=auth(keys, user, **who))
                assert ok.status_code == 200, ok.text
                if ok.json()["status"] == "approved":
                    break
            run_jobs(ctx)
            assert world[3].objects.get(QUOTA), "the namespace is live"
            return world
        yield make


def judged(world, fake: Fake = WASTEFUL) -> None:
    """payments-dev synced 40 days ago (older than docs/03's 30 quiet days), its pods requesting 4 cores and 6 GiB of its 8
    and 16, and Thanos answering `fake` for it."""
    ctx, kube = world[1], world[3]
    kube.objects[QUOTA]["status"]["used"].update({"requests.cpu": "4", "requests.memory": "6Gi"})
    relist(ctx)
    with ctx.db.session() as s:
        s.execute(update(ChangeRequestRow).values(merged_at=datetime.now(timezone.utc) - timedelta(days=40)))
    ctx.usage = ctx.pipeline.usage = PromUsage(FakeMetrics({NAME: fake}))


def shadow_over(ctx) -> None:
    """A sweep 30 days ago, the shipped shadowDays: the cluster's shadow period started then and is over today."""
    with ctx.db.session() as s:
        first = s.query(AnalysisSweepRow).order_by(AnalysisSweepRow.day).first()
        s.add(AnalysisSweepRow(cluster_id=first.cluster_id, day=first.day - timedelta(days=30),
                               evaluated_at=first.evaluated_at - timedelta(days=30), status="complete", step=first.step,
                               namespaces=first.namespaces))


def recommendation(ctx) -> RecommendationRow:
    with ctx.db.session() as s:
        rows = s.query(RecommendationRow).all()
        assert len(rows) == 1, [(r.state, r.direction) for r in rows]
        s.expunge(rows[0])
        return rows[0]


def rightsizing_requests(ctx) -> list[ChangeRequestRow]:
    with ctx.db.session() as s:
        rows = s.query(ChangeRequestRow).filter(ChangeRequestRow.reason == "rightsizing").all()
        for r in rows:
            s.expunge(r)
        return rows


def swept_and_opted_in(world, fake: Fake = WASTEFUL) -> RecommendationRow:
    """The recommendation of a sweep of payments-dev, past the shadow period, with the namespace opted in."""
    judged(world, fake)
    sweep_now(world)
    shadow_over(world[1])
    opted_in(world)
    return recommendation(world[1])


def told_not_applied(world) -> None:
    """The weekly loop told the team and opened no request: the recommendation stays open, notified today."""
    reco = recommendation(world[1])
    assert (reco.state, reco.request_id) == ("open", None)
    assert reco.notified_on == datetime.now(timezone.utc).date()
    assert rightsizing_requests(world[1]) == []


def auto_approved_and_merged(world) -> ChangeRequestRow:
    """The loop applied the recommendation as cmapi's own request, which the rightsizing-decrease policy approved with no
    approver slot and no person's approval; the normal pipeline then delivered it to synced, and the new quota is live."""
    ctx, kube = world[1], world[3]
    reco = recommendation(ctx)
    assert (reco.state, reco.state_by) == ("applied", "cmapi-rightsizing")
    [row] = rightsizing_requests(ctx)
    assert row.request_id == reco.request_id
    assert (row.requester_username, row.requester_kind, row.status) == ("cmapi-rightsizing", "service", "approved")
    assert row.requirement["auto"] == POLICY and row.requirement["slots"] == [], row.requirement
    assert row.plan["facts"]["quotaDecreasePct"] == 50.0 and row.plan["facts"]["quotaIncreasePct"] <= 0
    run_jobs(ctx)
    with ctx.db.session() as s:
        assert s.get(ChangeRequestRow, row.request_id).status == "synced"
        assert s.query(ApprovalRow).filter(ApprovalRow.request_id == row.request_id).count() == 0, "no person approved it"
    hard = kube.objects[QUOTA]["spec"]["hard"]
    assert (hard["requests.cpu"], hard["requests.memory"]) == ("5", "8Gi")
    return row


# --------------------------------------------------------------------------- the shipped files

def test_the_shipped_analysis_turns_automatic_decreases_on_for_rnd_and_qa_only_after_30_days():
    """Decision 30 in each instance's shipped analysis.yaml; prod ships none, so its defaults hold (off). The shadow period is
    the story's 30 days (#27: "a 30-day shadow period"), also the code's default (capacity/verdicts.py, SHADOW_DAYS)."""
    def loaded(instance: str) -> AnalysisSettings:
        served = set(yaml.safe_load((EXAMPLES / f"instances/{instance}/instance.yaml").read_text())["instance"]
                     ["allowedEnvironments"])
        path = EXAMPLES / f"instances/{instance}/analysis.yaml"
        return AnalysisSettings(yaml.safe_load(path.read_text()) if path.exists() else None, served)
    shipped = {i: loaded(i) for i in ("nonprod", "staging", "prod")}
    assert {i: (a.auto_apply_decreases, set(a.rightsizing_environments), a.shadow_days) for i, a in shipped.items()} == {
        "nonprod": (True, {"rnd"}, 30), "staging": (True, {"qa"}, 30), "prod": (False, set(), 30)}
    assert AnalysisSettings(None, {"rnd"}).shadow_days == 30, "the default agrees with the shipped value"


def test_the_shipped_rules_carry_the_rightsizing_decrease_policy_in_rnd_and_qa_only():
    def policy(path: Path) -> dict | None:
        rules = yaml.safe_load(path.read_text())
        return next((p for p in rules["autoApproval"]["policies"] if p["name"] == "rightsizing-decrease"), None)
    want = {"name": "rightsizing-decrease", "enabled": True,
            "match": {"plugin": "namespaces", "actions": ["update"], "reason": "rightsizing"},
            "guards": ["decreaseOnly", "noRiskVerdict", "decreaseAtMost50Pct"]}
    for instance, envs in {"nonprod": ["rnd"], "staging": ["qa"]}.items():
        got = policy(EXAMPLES / f"instances/{instance}/approval-rules.yaml")
        assert got == {**want, "match": {**want["match"], "environments": envs}}, instance
    assert policy(EXAMPLES / "instances/prod/approval-rules.yaml") is None
    assert policy(EXAMPLES / "config/approval-rules.yaml")["match"]["environments"] == ["rnd", "qa"]
    from cmapi.core.approvals import RIGHTSIZING_MAX_DECREASE_PCT    # here: a run of the code before #996 still collects
    assert RIGHTSIZING_MAX_DECREASE_PCT == MAX_DECREASE * 100, "the guard's bound is the recommendation's cap (docs/03)"


@pytest.mark.parametrize("site", ["kind", "crc"])
def test_each_site_deploys_the_nonprod_instances_analysis_and_rules(site):
    """The plain manifests and the chart values of kind and CRC (each a nonprod instance, rnd and dev) carry the files as
    examples/instances/nonprod has them, so decision 30 is on wherever cmapi is deployed from this repository."""
    data = next(yaml.safe_load_all((ROOT.parent / f"deploy/manifests/environments/{site}/20-config.yaml").read_text()))["data"]
    files = yaml.safe_load((ROOT.parent / f"helm/values/{site}.yaml").read_text())["config"]["files"]
    for name in ("analysis.yaml", "approval-rules.yaml"):
        shipped = (EXAMPLES / "instances/nonprod" / name).read_text()
        assert data[name] == shipped and files[name] == shipped, (site, name)


# --------------------------------------------------------------------------- the weekly loop on each instance

def test_an_opted_in_rnd_decrease_is_auto_approved_and_merged_with_no_approver(on_instance):
    world = on_instance("nonprod", "rnd")
    reco = swept_and_opted_in(world)
    assert (reco.direction, reco.proposed_size["quota"]) == ("decrease", DECREASE)
    assert weekly(world) == ["capacity_weekly"]
    auto_approved_and_merged(world)
    applied = world[0].get(RECOS + "?state=applied", headers=auth(world[5], "ola", **OLA)).json()["items"]
    assert [a["requestId"] for a in applied] == [recommendation(world[1]).request_id]


def test_a_qa_decrease_is_applied_only_once_its_namespace_opts_in(on_instance):
    """qa's rule asks an approver-qa for a change; for an opted-in decrease the policy replaces it. Without the label the
    decrease goes to the team."""
    world = on_instance("staging", "qa")
    judged(world)
    sweep_now(world)
    shadow_over(world[1])
    assert world[1].analysis.auto_apply_decreases is True
    weekly(world)
    told_not_applied(world)
    opted_in(world)
    weekly(world)
    auto_approved_and_merged(world)


def test_a_dev_decrease_is_not_applied_though_the_namespace_opted_in(on_instance):
    world = on_instance("nonprod", "dev")
    reco = swept_and_opted_in(world)
    assert reco.direction == "decrease" and world[1].analysis.auto_apply_decreases is True
    assert world[1].analysis.rightsizing_environments == frozenset({"rnd"})
    weekly(world)
    told_not_applied(world)


def test_a_prod_decrease_is_advice_only_and_not_applied_though_the_namespace_opted_in(on_instance):
    """prod is unchanged by decision 30: its instance ships no analysis.yaml and no rightsizing policy."""
    world = on_instance("prod", "prod")
    reco = swept_and_opted_in(world)
    assert reco.direction == "decrease" and reco.proposed_size["adviceOnly"] is True
    assert world[1].analysis.auto_apply_decreases is False
    weekly(world)
    told_not_applied(world)


def test_a_recommendation_that_raises_a_key_is_not_applied(on_instance):
    world = on_instance("nonprod", "rnd")
    reco = swept_and_opted_in(world, RAISES_MEMORY)
    assert reco.direction == "mixed" and world[1].analysis.auto_apply_decreases is True
    weekly(world)
    told_not_applied(world)


def test_a_recommendation_with_a_risk_verdict_is_not_applied(on_instance):
    world = on_instance("nonprod", "rnd")
    reco = swept_and_opted_in(world, TIGHT_MEMORY)
    assert reco.direction == "increase" and world[1].analysis.auto_apply_decreases is True
    assert any(v["kind"] == "risk" for v in reco.evidence["verdicts"])
    weekly(world)
    told_not_applied(world)


def test_a_decrease_below_what_the_pods_request_now_waits_for_approver_platform(on_instance):
    """Since the sweep the pods grew to 6 cores, above the 5 the recommendation proposes. The loop still opens it, and
    quotaBelowRequested gives it an approver of approver-platform, which stops the policy: nothing is delivered."""
    world = on_instance("nonprod", "rnd")
    swept_and_opted_in(world)
    world[3].objects[QUOTA]["status"]["used"]["requests.cpu"] = "6"
    relist(world[1])
    weekly(world)
    [row] = rightsizing_requests(world[1])
    assert row.plan["facts"]["quotaBelowRequested"] is True and row.status == "pending_approval"
    assert row.requirement["auto"] is None and row.requirement["autoFallback"] == "rules-added-approvers"
    assert [(s["group"], s["count"]) for s in row.requirement["slots"]] == [("approver-platform", 1)]
    run_jobs(world[1])
    with world[1].db.session() as s:
        assert s.get(ChangeRequestRow, row.request_id).status == "pending_approval"
    assert world[3].objects[QUOTA]["spec"]["hard"]["requests.cpu"] == "8", "the live quota is unchanged"


def test_in_its_shadow_period_a_cluster_gets_no_automatic_decrease(on_instance):
    """The shipped shadowDays, 30: from the cluster's first sweep the loop neither opens a request nor tells the team until
    the period is over. Then the same recommendation is applied."""
    world = on_instance("nonprod", "rnd")
    judged(world)
    sweep_now(world)
    opted_in(world)
    assert world[1].analysis.shadow_days == 30 and world[1].analysis.auto_apply_decreases is True
    weekly(world)
    reco = recommendation(world[1])
    assert (reco.state, reco.notified_on) == ("open", None) and rightsizing_requests(world[1]) == []
    shadow_over(world[1])
    weekly(world)
    auto_approved_and_merged(world)


# --------------------------------------------------------------------------- the policy's guards on the plan

def plan(world, quota: dict, *, direction: str = "decrease", risk: bool = False):
    """The plan of cmapi's own rightsizing request, as the loop makes it (Pipeline.plan_rightsizing), with the facts that
    capacity/rightsizing.py facts_of gives it."""
    ctx = world[1]
    files, _ = ctx.pipeline.read_folder("CRC", NAME)
    facts = {"rightsizing": True, "rightsizingDirection": direction, "rightsizingRiskVerdict": risk,
             "recommendationId": str(uuid.uuid4())}
    return ctx.pipeline.plan_rightsizing("CRC", NAME, {"tier": "custom", "quota": quota}, if_match=folder_etag(files),
                                         facts=facts)


@pytest.mark.parametrize("variant, quota, direction, risk, guard", [
    pytest.param("increase", {**DECREASE, "requests.cpu": "12", "requests.memory": "16Gi"}, "increase", False,
                 "decreaseOnly", id="an-increase"),
    pytest.param("raised-key", {**DECREASE, "pods": "60"}, "decrease", False, "decreaseOnly",
                 id="a-raised-key-under-a-decrease-recommendation"),
    pytest.param("risk", DECREASE, "decrease", True, "noRiskVerdict", id="a-risk-verdict"),
    pytest.param("over-half", {**DECREASE, "requests.cpu": "3"}, "decrease", False, "decreaseAtMost50Pct",
                 id="more-than-half"),
    pytest.param("below-requests", DECREASE, "decrease", False, "rules-added-approvers", id="below-what-pods-request"),
])
def test_the_shipped_policy_approves_only_a_risk_free_decrease_of_at_most_half(on_instance, variant, quota, direction, risk,
                                                                                guard):
    """The policy's guards read the plan's own change as well as the recommendation's facts, so they hold even where the
    loop's own checks would not. Each variant is decided beside the decrease that the policy approves."""
    world = on_instance("nonprod", "rnd")
    world[3].objects[QUOTA]["status"]["used"].update({"requests.cpu": "2", "requests.memory": "4Gi"})
    relist(world[1])
    control = plan(world, DECREASE).requirement
    assert (control.auto, control.slots, control.auto_fallback) == (POLICY, (), None), control
    if variant == "below-requests":
        world[3].objects[QUOTA]["status"]["used"]["requests.cpu"] = "6"
        relist(world[1])
    req = plan(world, quota, direction=direction, risk=risk).requirement
    assert (req.auto, req.auto_fallback) == (None, guard), req
    assert req.slots, "a person decides it"


def test_a_persons_qa_decrease_still_needs_approver_qa(on_instance):
    """match.reason rightsizing covers cmapi's own request only: a person's change to the same quota keeps qa's rule. A guard
    against widening the policy; it passes before the change too."""
    world = on_instance("staging", "qa")
    client, keys = world[0], world[5]
    etag = client.get(f"/api/v1/clusters/CRC/namespaces/{NAME}", headers=auth(keys, "ola", **OLA)).json()["etag"]
    world[3].objects[QUOTA]["status"]["used"].update({"requests.cpu": "2", "requests.memory": "4Gi"})
    relist(world[1])
    r = client.patch(f"/api/v1/clusters/CRC/namespaces/{NAME}?dryRun=true", json={"tier": "custom", "quota": DECREASE},
                     headers={**auth(keys, "ola", **OLA), "If-Match": etag})
    assert r.status_code == 200, r.text
    approval = r.json()["approval"]
    assert approval["auto"] is None and [(s["group"], s["count"]) for s in approval["slots"]] == [("approver-qa", 1)]


def test_a_decrease_that_cuts_another_quota_key_by_more_than_half_keeps_a_person(on_instance):
    """The review of #1000 (Codex, High). From medium (16 cores, 32 GiB, 100 pods, 500 GiB of storage, 30 claims) a custom
    quota of 8 cores, 16 GiB and 100 pods lowers each sizable key by at most 50%, and the custom tier's defaults take storage
    to 200 GiB: 60%. "At most 50%" holds for every key of the quota, so a person decides it."""
    world = on_instance("nonprod", "rnd", tier="medium")
    world[3].objects[QUOTA]["status"]["used"].update({"requests.cpu": "2", "requests.memory": "4Gi"})
    relist(world[1])
    p = plan(world, {"requests.cpu": "8", "requests.memory": "16Gi", "pods": "100"})
    hard = next(yaml.safe_load(v) for k, v in p.files.items() if k.endswith(f"resourcequota-{NAME}-quota.yaml"))["spec"]["hard"]
    assert (hard["requests.storage"], hard["requests.cpu"], hard["requests.memory"]) == ("200Gi", "8", "16Gi")
    assert p.facts["quotaIncreasePct"] <= 0 and p.facts["quotaDecreasePct"] == 60.0, p.facts
    assert (p.requirement.auto, p.requirement.auto_fallback) == (None, "decreaseAtMost50Pct"), p.requirement
    assert p.requirement.total >= 1, "a person decides it"


@pytest.mark.parametrize("evidence", [None, {}, {"verdicts": []}, {"verdicts": None}, {"verdicts": [{}]},
                                      {"verdicts": [{"kind": "risk"}]}, {"verdicts": [{"kind": "waste"}, {"kind": "info"}]},
                                      {"verdicts": ["waste"]}, ["waste"]],
                         ids=["none", "empty", "no-verdicts", "null-verdicts", "a-verdict-of-no-kind", "risk",
                              "a-verdict-of-another-kind", "a-verdict-not-a-mapping", "evidence-not-a-mapping"])
def test_a_recommendation_is_risk_free_only_on_waste_verdicts_it_names(evidence):
    """The review of #1000 (Codex, Medium). Missing or empty evidence is no proof of "no risk verdict": neither the loop's
    check nor the policy's noRiskVerdict (facts_of) takes it as one."""
    assert risk_free(SimpleNamespace(evidence={"verdicts": [{"kind": "waste"}, {"kind": "waste"}]}))
    assert not risk_free(SimpleNamespace(evidence=evidence))


RQ_FILE = f"clusters/CRC/namespaces/{NAME}/resourcequota-{NAME}-quota.yaml"


def rendered_hard(p) -> dict:
    return yaml.safe_load(p.files[RQ_FILE])["spec"]["hard"]


def test_a_decrease_that_raises_another_quota_key_back_to_the_catalog_keeps_a_person(on_instance):
    """Found by the coordinator on #1000, the mirror of C1. Git holds small with requests.storage at 100Gi, under the
    catalog's 200Gi (an older catalog, or a hand edit). The loop's custom quota of 5 cores and 8 GiB lowers every sizable key
    and renders storage at the default: a raise that quotaIncreasePct, over the sizable keys, does not see. quotaRaisedKeys
    does, and decreaseOnly stops the policy."""
    world = on_instance("nonprod", "rnd")
    git = world[2]
    quota = yaml.safe_load(git.branches["main"][RQ_FILE])
    quota["spec"]["hard"]["requests.storage"] = "100Gi"
    git.tamper("main", RQ_FILE, yaml.safe_dump(quota, sort_keys=False))
    world[3].objects[QUOTA]["status"]["used"].update({"requests.cpu": "2", "requests.memory": "4Gi"})
    relist(world[1])
    p = plan(world, DECREASE)
    assert rendered_hard(p)["requests.storage"] == "200Gi" and p.facts["quotaIncreasePct"] <= 0
    assert (p.requirement.auto, p.requirement.auto_fallback) == (None, "decreaseOnly"), p.requirement
    assert p.requirement.total >= 1, "a person decides it"
    assert p.facts["quotaRaisedKeys"] == ["requests.storage"], p.facts


def test_a_custom_namespaces_approved_storage_is_kept_by_its_rightsizing_plan(on_instance):
    """The case the coordinator asked to establish: a custom namespace with requests.storage approved at 100Gi, under the
    defaults' 200Gi. Its rightsizing plan merges the sizes over the approved values (Pipeline._plan_namespace, #214), so
    storage stays at 100Gi, nothing is raised, and the policy approves the decrease. It passes before the fix too."""
    custom = {**NS, "tier": "custom", "quota": {"requests.cpu": "8", "requests.memory": "16Gi", "pods": "50",
                                                "requests.storage": "100Gi"}}
    world = on_instance("nonprod", "rnd", body=custom)
    world[3].objects[QUOTA]["status"]["used"].update({"requests.cpu": "2", "requests.memory": "4Gi"})
    relist(world[1])
    assert yaml.safe_load(world[2].branches["main"][RQ_FILE])["spec"]["hard"]["requests.storage"] == "100Gi"
    p = plan(world, DECREASE)
    assert rendered_hard(p)["requests.storage"] == "100Gi"
    assert (p.requirement.auto, p.requirement.slots) == (POLICY, ()), p.requirement
    assert p.facts["quotaRaisedKeys"] == [], p.facts
