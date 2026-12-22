"""#1189: a quota quantity that cmapi cannot read belongs to one resource of one namespace. The other resource and the other
namespaces are judged as before, and the unread one is never taken for "no quota"."""
from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from cmapi.capacity.advice import quota_changed, recommend_cluster
from cmapi.capacity.recommend import Proposal, propose
from cmapi.capacity.sweep import quota_now, run_sweep
from cmapi.capacity.usage import NamespaceUsage, PromUsage
from cmapi.capacity.verdicts import MAX_FACTOR, AnalysisSettings, Sizing, judge
from cmapi.core.db.models import RecommendationRow
from cmapi.core.reports import quota_efficiency
from cmapi.plugins.capacity.router import namespace_analysis, namespace_usage
from conftest import FakeKube
from test_capacity_analysis_27_29 import NAME, WASTEFUL, headers, judged, open_reco, sweep_now
from test_usage_verdicts_310 import FLEET, NOW, ONE, managed, relist
from usage_fake import FakeMetrics, GiB

KEYS = {"cpu": "requests.cpu", "memory": "requests.memory"}
LARGEST = str(2**63 - 1)                        # the largest quantity that cmapi reads (capacity_ledger.LARGEST, #1174)
EXTREME = "9" * 30 + "e999970"                  # reviewer 1's F1: qty reads it, and a subtraction of it overflowed Decimal
ANALYSIS = AnalysisSettings({}, {"dev"})


def second_quota(kube, ns: str, hard: dict, used: dict | None = None, **spec) -> None:
    kube.objects["ResourceQuota", ns, "second"] = {
        "kind": "ResourceQuota", "metadata": {"name": "second", "namespace": ns}, "spec": {"hard": hard, **spec},
        "status": {"used": used or {}}}


def sentence(key: str, quotas: str = "orders-quota") -> str:
    return f"cmapi cannot read the quantity of {key} in ResourceQuota {quotas}."


# ---- no database

@pytest.fixture
def cluster():
    """One cluster with two namespaces of 8 cores and 16 GiB, half of it requested and little of it used."""
    kube = FakeKube()
    for ns in (NAME, "orders"):
        managed(kube, ns, ("4", "8"), ("6Gi", "16Gi"))
    cache = SimpleNamespace(all=lambda kind: kube.list(kind)["items"], namespace=lambda ns: kube.objects["Namespace", "", ns])
    return SimpleNamespace(cluster_id="CRC", environment="dev", cache=cache, kube=kube)


def usage_source():
    return PromUsage(FakeMetrics({NAME: WASTEFUL, "orders": WASTEFUL}))


def context(cluster):
    """The app context of a direct call of a route, with no stored sweep."""
    ctx = Mock(usage=usage_source(), analysis=ANALYSIS)
    ctx.registry.clusters = {"CRC": cluster}
    ctx.cfg.allowed_environments = {"dev"}
    session = MagicMock()
    session.scalars.return_value.first.return_value = None
    ctx.db.session.return_value = nullcontext(session)
    return ctx


@pytest.mark.parametrize("section,resource,value", [
    ("hard", "cpu", "12x"),
    ("hard", "cpu", "9223372036854775808"),     # one above the largest quantity that cmapi reads
    ("hard", "cpu", "1e999999"),                # past the nano-units that the ledger counts in
    ("hard", "cpu", "1e306"),                   # a finite number of cores, and no float holds its millicores
    ("hard", "memory", "1e400"),                # a Decimal holds it, and no float does
    ("used", "memory", "1e2147483647"),
    ("used", "cpu", "12x"),
])
def test_an_unread_resource_is_not_judged_and_the_other_one_is(cluster, section, resource, value):
    # The readable quota beside it would give orders a plausible figure and a verdict.
    key, other = KEYS[resource], "memory" if resource == "cpu" else "cpu"
    second_quota(cluster.kube, "orders", {key: value if section == "hard" else "9"}, {key: value} if section == "used" else {})
    sweep, = run_sweep([cluster], usage_source(), ANALYSIS, Mock(), now=NOW)
    verdicts = {ns: {v.resource: v for v in vs} for ns, vs in sweep.verdicts.items()}
    assert sweep.status == "complete"
    assert verdicts["orders"][resource].verdict == "insufficient-data"
    assert verdicts["orders"][resource].reason == sentence(key, "second")        # the quota at fault, and no other
    assert verdicts["orders"][other] == verdicts[NAME][other]
    assert {v.verdict for v in verdicts[NAME].values()} == {"requests-oversized"}


def test_an_unread_memory_quota_hides_no_cpu_risk(cluster):
    objects = cluster.kube.objects
    objects["ResourceQuota", "orders", "orders-quota"]["spec"]["hard"]["requests.memory"] = "12x"
    sweep, = run_sweep([cluster], PromUsage(FakeMetrics({"orders": FLEET["alpha-tight"]})), ANALYSIS, Mock(), now=NOW)
    assert [(v.resource, v.verdict) for v in sweep.verdicts["orders"]] == [("cpu", "quota-tight"),
                                                                           ("memory", "insufficient-data")]


def test_an_unread_pods_value_changes_no_verdict(cluster):
    second_quota(cluster.kube, "orders", {"pods": "12x"})
    sweep, = run_sweep([cluster], usage_source(), ANALYSIS, Mock(), now=NOW)
    assert sweep.verdicts["orders"] == sweep.verdicts[NAME]


@pytest.mark.parametrize("value", ["12x", "9223372036854775808", "1e301", EXTREME])
def test_a_pods_value_that_cmapi_cannot_read_is_named_with_its_quota(cluster, value):
    """Reviewer 1's F1: pods had no limit of their own, so EXTREME reached the tier match of a recommendation, where its
    subtraction raised decimal.Overflow and stopped the sweep of every cluster after it."""
    second_quota(cluster.kube, "orders", {"pods": value})
    now = quota_now(cluster.cache)["orders"]
    assert (now.pods, now.unread) == (None, {"pods": sentence("pods", "second")})


@pytest.mark.parametrize("key,value", [("requests.cpu", "12x"), ("requests.cpu", "1.7e305"), ("requests.memory", "1.7e308"),
                                       ("pods", "12x"), ("pods", "1e301"), ("pods", EXTREME)])
def test_a_namespace_with_an_unread_quantity_gets_no_advice_and_the_others_do(cluster, key, value):
    second_quota(cluster.kube, "orders", {key: value})
    second_quota(cluster.kube, NAME, {"pods": "2e1"})                # the smallest pods value, kept as its text
    tiers = Mock()
    tiers.match.return_value = None
    tiers.bounds.return_value = SimpleNamespace(min={}, step={})
    later = SimpleNamespace(cluster_id="Z1", environment="dev", cache=cluster.cache)
    session = MagicMock()
    done = run_sweep([cluster, later], usage_source(), ANALYSIS, session, now=NOW,
                     after=lambda s, sweep, st: recommend_cluster(s, sweep, st, ANALYSIS, tiers, now=NOW))
    assert [d.cluster_id for d in done] == ["CRC", "Z1"]
    made = [c.args[0] for c in session.add.call_args_list if isinstance(c.args[0], RecommendationRow)]
    assert [(r.cluster_id, r.namespace, r.proposed_size["quota"]["pods"]) for r in made] == [("CRC", NAME, "2e1"),
                                                                                              ("Z1", NAME, "2e1")]


def test_the_largest_quantity_that_is_read_overflows_nowhere(cluster):
    for key in KEYS.values():
        cluster.kube.objects["ResourceQuota", "orders", "orders-quota"]["status"]["used"][key] = LARGEST
    sweep, = run_sweep([cluster], usage_source(), ANALYSIS, Mock(), now=NOW)
    quota = sweep.inputs["orders"]
    assert quota.unread == {} and quota.requests == {"cpu": float(2**63 - 1), "memory": float(2**63 - 1)}
    p = propose("dev", Sizing(MAX_FACTOR, MAX_FACTOR), sweep.verdicts["orders"], sweep.usage["orders"], quota.requests,
                quota.quotas, quota.pods, quota_changed_recently=False)
    assert isinstance(p, Proposal) and p.direction == "increase"


def test_the_live_reads_keep_what_was_measured_and_name_the_unread_quantity(cluster):
    cluster.kube.objects["ResourceQuota", "orders", "orders-quota"]["status"]["used"]["requests.cpu"] = "1e400"
    ctx = context(cluster)
    good, data = namespace_usage("CRC", NAME, c=ctx), namespace_usage("CRC", "orders", c=ctx)
    assert good["problems"] == []
    assert data["problems"] == [{"code": "quantity-unreadable", "detail": sentence("requests.cpu")}]
    assert (data["state"], data["reason"], data["memory"]) == ("ok", None, good["memory"])
    assert data["cpu"] == {**good["cpu"], "quota": None, "quotaUsed": None}
    live = namespace_analysis("CRC", "orders", live=True, c=ctx)
    cpu, memory = (v["reason"] for v in live["verdicts"])
    assert cpu == sentence("requests.cpu")
    assert "kube_resourcequota history of requests.memory" in memory         # a live read has no quota history


def test_the_live_analysis_of_an_unread_quota_still_shows_the_stored_recommendation(cluster, monkeypatch):
    """As main does: the live read judges again and stores nothing, so the advice of the last sweep stays in view."""
    monkeypatch.setattr("cmapi.plugins.capacity.router.RecommendationRepo", lambda session: Mock(latest=lambda *where: "stored"))
    monkeypatch.setattr("cmapi.plugins.capacity.router.recommendation_view", lambda row: {"id": row})
    cluster.kube.objects["ResourceQuota", "orders", "orders-quota"]["spec"]["hard"]["requests.cpu"] = "12x"
    live = namespace_analysis("CRC", "orders", live=True, c=context(cluster))
    assert live["recommendation"] == {"id": "stored"}
    assert [v["reason"] for v in live["verdicts"] if v["resource"] == "cpu"] == [sentence("requests.cpu")]


@pytest.mark.parametrize("state", ["insufficient-data", "unavailable"])
def test_a_namespace_with_no_usage_still_names_the_unread_quantity(state):
    """Reviewer 1's F3: the reason was the usage's alone, so the quantity went unnamed for as long as usage was missing."""
    why, no_usage = sentence("requests.cpu"), "Thanos has 50% of the window's steps."
    cpu, memory = judge("dev", ANALYSIS.of("dev"), NamespaceUsage(state, no_usage, 0.5), {}, {}, {"cpu": why})
    assert (cpu.verdict, cpu.reason, cpu.evidence.get("quotaUnread")) == ("insufficient-data", f"{no_usage} {why}", True)
    assert (memory.verdict, memory.reason, "quotaUnread" in memory.evidence) == ("insufficient-data", no_usage, False)


def test_quota_efficiency_is_not_measured_on_one_resource_of_two(monkeypatch):
    """The report takes the higher of CPU and memory: with one unread, the other may not be the higher one."""
    cpu = {"environment": "dev", "peak": 2.0, "quota": 8.0}
    figures = {("CRC", "no-memory-quota"): (date(2026, 12, 19), {"cpu": cpu, "memory": {"peak": 1.0, "quota": None}}),
               ("CRC", "unread"): (date(2026, 12, 19), {"cpu": cpu, "memory": {"quotaUnread": True}})}
    monkeypatch.setattr("cmapi.core.reports.latest_sweep_figures", lambda *args: figures)
    found = quota_efficiency(None, {"CRC": "dev"}, ["dev"])
    assert [(r["namespace"], r["efficiency"]) for r in found.rows] == [("no-memory-quota", 0.25), ("unread", None)]
    assert found.measured == [0.25]


def test_the_evidence_that_the_sweep_stores_keeps_the_namespace_out_of_the_efficiency(cluster, monkeypatch):
    """The report reads `quotaUnread` from the stored evidence: without it, orders would be measured on CPU alone."""
    cluster.kube.objects["ResourceQuota", "orders", "orders-quota"]["spec"]["hard"]["requests.memory"] = "12x"
    sweep, = run_sweep([cluster], usage_source(), ANALYSIS, Mock(), now=NOW)
    stored = {("CRC", ns): (sweep.day, {v.resource: v.evidence for v in reversed(verdicts)})
              for ns, verdicts in sweep.verdicts.items()}
    monkeypatch.setattr("cmapi.core.reports.latest_sweep_figures", lambda *args: stored)
    rows = {r["namespace"]: r for r in quota_efficiency(None, {"CRC": "dev"}, ["dev"]).rows}
    assert rows["orders"]["cpu"]["ratio"] is not None and rows["orders"]["efficiency"] is None
    assert rows[NAME]["efficiency"] is not None


def test_the_smallest_hard_and_the_largest_use_count_and_a_scoped_quota_does_not(cluster):
    second_quota(cluster.kube, NAME, {"requests.cpu": "7500m", "requests.memory": "32Gi"},
                 {"requests.cpu": "3", "requests.memory": "7Gi"})
    second_quota(cluster.kube, "orders", {"requests.cpu": "12x"}, scopes=["Terminating"])
    now = quota_now(cluster.cache)
    assert now[NAME] == ({"cpu": 4.0, "memory": 7.0 * GiB}, {"cpu": 7.5, "memory": 16.0 * GiB}, "50", {})
    assert now["orders"] == ({"cpu": 4.0, "memory": 6.0 * GiB}, {"cpu": 8.0, "memory": 16.0 * GiB}, "50", {})


@pytest.mark.parametrize("before,after,changed", [
    ("12x", "12x", False), ("12x", "8", True), ("8", "12x", True), ("12x", "13x", True), ("8", "8000m", False), ("8", "9", True),
    # Reviewer 1's F2: above the limit a value is not read, so two spellings of one amount are two texts.
    ("1e301", "10e300", True), ("1e301", "1e301", False), (LARGEST, LARGEST + "000m", False),
    ("9223372036854775808", "9223372036854775808000m", True)])
def test_a_plan_whose_quota_cannot_be_compared_counts_as_a_change(before, after, changed):
    """A change starts the quiet period, in which nothing is recommended: the cautious answer when cmapi cannot tell."""
    def files(cpu):
        return {"quota.yaml": f"kind: ResourceQuota\nmetadata: {{name: q}}\nspec: {{hard: {{requests.cpu: '{cpu}'}}}}"}
    assert quota_changed({"prev": files(before), "files": files(after)}, "update") is changed


def test_a_stored_plan_that_the_yaml_reader_now_refuses_counts_as_a_change():
    """Reviewer 1's O2. A plan is stored with the folder as the reader of its day took it; the reader has since begun to
    refuse some values (#1048, 2026-12-08: `.inf`). Such a plan raised kube_yaml.Refused here, in the sweep of its cluster."""
    def files(cpu):
        return {"quota.yaml": f"kind: ResourceQuota\nmetadata: {{name: q}}\nspec: {{hard: {{requests.cpu: {cpu}}}}}"}
    assert quota_changed({"prev": files(".inf"), "files": files("8")}, "update") is True
    assert quota_changed({"prev": files("8"), "files": files("8")}, "update") is False


# ---- through the API, with the database

@pytest.fixture
def one_bad(world, request):
    metrics = judged(world)
    metrics.namespaces["orders"] = WASTEFUL
    managed(world[3], "orders", ("1", request.param), ("6Gi", "16Gi"))
    relist(world[1])
    return world


@pytest.mark.parametrize("one_bad", ["2", "12x", "1e2147483647"], indirect=True)
@pytest.mark.parametrize("path", ["/usage", "/analysis?live=true"])
def test_the_reads_of_another_namespace_answer(one_bad, path):
    res = one_bad[0].get(ONE + path, headers=headers(one_bad))
    assert res.status_code == 200, res.text
    data = res.json()
    if path == "/usage":
        assert data["state"] == "ok" and data["cpu"]["quota"] == 8000 and data["cpu"]["quotaUsed"] == 4000
        assert "problems" not in data                           # left out when empty, so a readable quota answers as before
    else:
        assert data["state"] == "live" and data["headline"]["verdict"] == "insufficient-data"
        assert "Thanos" in data["headline"]["reason"]           # a live read has no quota history


@pytest.mark.parametrize("one_bad,quota", [("2", 2000), ("1e999999", None)], indirect=["one_bad"])
def test_the_usage_of_the_namespace_itself_answers(one_bad, quota):
    res = one_bad[0].get(ONE.replace(NAME, "orders") + "/usage", headers=headers(one_bad))
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["state"] == "ok" and data["cpu"]["p95"] is not None
    assert data["cpu"]["quota"] == quota and data["memory"]["quota"] == 16 * GiB
    assert data.get("problems") == (None if quota else [{"code": "quantity-unreadable", "detail": sentence("requests.cpu")}])


@pytest.mark.parametrize("one_bad", ["2", "12x"], indirect=True)
def test_the_usage_sweep_job_judges_the_other_namespaces(one_bad):
    assert sweep_now(one_bad) == ["usage_sweep"]
    data = one_bad[0].get(ONE + "/analysis", headers=headers(one_bad)).json()
    assert data["headline"]["verdict"] == "requests-oversized" and data["recommendation"]["state"] == "open"


@pytest.mark.parametrize("one_bad", ["2", "12x"], indirect=True)
def test_one_bad_cluster_does_not_stop_the_sweep_of_the_next(one_bad):
    ctx = one_bad[1]
    healthy = SimpleNamespace(cluster_id="Z1", environment="dev", cache=SimpleNamespace(all=lambda kind: []))
    with ctx.db.session() as s:
        done = run_sweep([ctx.registry.clusters["CRC"], healthy], ctx.usage, ctx.analysis, s)
        assert [d.cluster_id for d in done] == ["CRC", "Z1"]
        s.rollback()


@pytest.mark.parametrize("key,unread", [("requests.cpu", {"cpu"}), ("requests.memory", {"memory"}), ("pods", set())])
def test_the_stored_and_the_live_analysis_name_the_unread_quantity(world, key, unread):
    metrics = judged(world)
    metrics.namespaces["orders"] = WASTEFUL
    managed(world[3], "orders", ("4", "8"), ("6Gi", "16Gi"))
    second_quota(world[3], "orders", {key: "12x"})
    relist(world[1])
    assert sweep_now(world) == ["usage_sweep"]
    assert open_reco(world)["namespace"] == NAME
    for suffix in ("?live=true", ""):
        res = world[0].get(ONE.replace(NAME, "orders") + "/analysis" + suffix, headers=headers(world))
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["recommendation"] is None
        named = {v["resource"] for v in data["verdicts"] if v["reason"] == sentence(key, "second")}
        assert named == unread


def test_efficiency_does_not_promise_a_live_quota_problem(cluster):
    """Review of PR #1199, reviewer 1's R3. The sweep reads every unscoped quota of a managed namespace; the quota list's
    problem is only for a quota that cmapi manages (quota_facts). So the list can lack what made the efficiency null."""
    from cmapi.core.capacity_ledger import quota_facts
    from cmapi.plugins.reports.router import NamespaceEfficiency
    second_quota(cluster.kube, "orders", {"requests.memory": "1e30"})
    quota = cluster.kube.objects["ResourceQuota", "orders", "second"]
    assert quota_facts(quota) is None
    assert quota_now(cluster.cache)["orders"].unread == {"memory": sentence("requests.memory", "second")}
    description = NamespaceEfficiency.model_fields["efficiency"].description
    assert "could not read" in description
    assert "GET /api/v1/quotas" not in description
