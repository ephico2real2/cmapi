"""#1189: an unreadable quota belongs to one namespace. Its neighbours still get verdicts and advice."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from cmapi.capacity.advice import quota_changed, recommend_cluster
from cmapi.capacity.sweep import run_sweep
from cmapi.capacity.usage import PromUsage
from cmapi.capacity.verdicts import AnalysisSettings
from cmapi.core.db.models import RecommendationRow
from cmapi.core.models import CapacityCheckRequest
from cmapi.plugins.capacity.router import capacity_check, namespace_analysis, namespace_usage
from conftest import FakeKube
from test_capacity_analysis_27_29 import NAME, WASTEFUL, headers, judged, open_reco, sweep_now
from test_usage_verdicts_310 import NOW, ONE, managed, relist
from usage_fake import FakeMetrics, GiB


def assert_unreadable(reason, key):
    assert "cannot read" in reason and "quota" in reason and key in reason


class TestWithoutDatabase:
    @pytest.fixture
    def cluster(self):
        kube = FakeKube()
        for ns in (NAME, "orders"):
            managed(kube, ns, ("4", "8"), ("6Gi", "16Gi"))
        cache = SimpleNamespace(all=lambda kind: kube.list(kind)["items"],
                                namespace=lambda ns: kube.objects["Namespace", "", ns])
        return SimpleNamespace(cluster_id="CRC", environment="dev", cache=cache, kube=kube)

    def test_a_plan_with_unreadable_quota_history_cannot_clear_the_quiet_period(self):
        files = {"quota.yaml": "kind: ResourceQuota\nmetadata: {name: q}\nspec: {hard: {pods: '12x'}}"}
        assert quota_changed({"prev": files, "files": files}, "update")

    @pytest.mark.parametrize("section,key,value", [
        ("hard", "requests.cpu", "12x"),
        ("hard", "requests.cpu", "1e999999"),
        ("hard", "requests.cpu", "1e306"),      # finite cores, infinite millicores
        ("hard", "requests.memory", "1e400"),   # Decimal, but not a finite float
        ("used", "requests.memory", "1e2147483647"),
        ("used", "requests.cpu", "12x"),
        ("hard", "pods", "12x"),
    ])
    def test_bad_value_beside_a_good_one(self, cluster, section, key, value):
        # Dropping the bad value would leave a plausible quota and a waste verdict for orders.
        extra = {"metadata": {"namespace": "orders"}, "spec": {"hard": {key: "9"}}, "status": {"used": {}}}
        extra["spec" if section == "hard" else "status"][section][key] = value
        cluster.kube.objects["ResourceQuota", "orders", "other"] = extra
        usage = PromUsage(FakeMetrics({NAME: WASTEFUL, "orders": WASTEFUL}))
        sweep, = run_sweep([cluster], usage, AnalysisSettings({}, {"dev"}), Mock(), now=NOW)
        assert sweep.status == "complete"
        assert {v.verdict for v in sweep.verdicts[NAME]} == {"requests-oversized"}
        assert {v.verdict for v in sweep.verdicts["orders"]} == {"insufficient-data"}
        for v in sweep.verdicts["orders"]:
            assert_unreadable(v.reason, key)

    def test_live_reads_report_overflow_even_with_good_metrics(self, cluster):
        cluster.kube.objects["ResourceQuota", "orders", "orders-quota"]["status"]["used"]["requests.cpu"] = "1e400"
        ctx = Mock(usage=PromUsage(FakeMetrics({"orders": WASTEFUL})), analysis=AnalysisSettings({}, {"dev"}))
        ctx.registry.clusters = {"CRC": cluster}
        ctx.cfg.allowed_environments = {"dev"}
        session = MagicMock()
        session.scalars.return_value.first.return_value = None   # no stored sweep
        ctx.db.session.return_value = nullcontext(session)
        data = namespace_usage("CRC", "orders", c=ctx)
        assert data["state"] == "insufficient-data"
        assert_unreadable(data["reason"], "requests.cpu")
        assert data["cpu"]["quotaUsed"] is None
        live = namespace_analysis("CRC", "orders", live=True, c=ctx)
        assert live["headline"]["verdict"] == "insufficient-data"
        assert_unreadable(live["headline"]["reason"], "requests.cpu")

    @pytest.mark.parametrize("key,value", [("requests.cpu", "1.7e305"), ("requests.memory", "1.7e308"),
                                           ("requests.cpu", "12x")])
    def test_unreadable_requests_and_buffer_overflow_do_not_stop_advice(self, cluster, key, value):
        objects = cluster.kube.objects
        objects["ResourceQuota", "orders", "orders-quota"]["status"]["used"][key] = value
        objects["ResourceQuota", NAME, "other"] = {"metadata": {"namespace": NAME}, "spec": {"hard": {"pods": "2e1"}}}
        usage = PromUsage(FakeMetrics({NAME: WASTEFUL, "orders": WASTEFUL}))
        analysis = AnalysisSettings({}, {"dev"})
        tiers = Mock()
        tiers.match.return_value = None
        tiers.bounds.return_value = SimpleNamespace(min={}, step={})
        created = []

        def advise(session, sweep, st):
            created.append(recommend_cluster(session, sweep, st, analysis, tiers, now=NOW)["created"])

        later = SimpleNamespace(cluster_id="Z1", environment="dev", cache=cluster.cache)
        session = MagicMock()
        run_sweep([cluster, later], usage, analysis, session, now=NOW, after=advise)
        assert created == [1, 1]
        proposals = [call.args[0] for call in session.add.call_args_list if isinstance(call.args[0], RecommendationRow)]
        assert [(r.namespace, r.proposed_size["quota"]["pods"]) for r in proposals] == [(NAME, "2e1"), (NAME, "2e1")]

    def test_the_capacity_check_cannot_count_an_unreadable_limit_as_zero(self, cluster):
        cluster.kube.objects["ResourceQuota", "orders", "orders-quota"]["spec"]["hard"]["requests.cpu"] = "12x"
        ctx = Mock()
        ctx.registry.clusters = {"CRC": cluster}
        ctx.cfg.allowed_environments = {"dev"}
        ctx.cfg.tiers.quota_for.return_value = {"requests.cpu": "8", "requests.memory": "16Gi"}
        data = capacity_check(CapacityCheckRequest(clusterId="CRC", namespace="orders"), c=ctx)
        assert data["status"] == "unknown" and not data["fresh"]
        assert_unreadable(data["reason"], "requests.cpu")
        ctx.pipeline.capacity.check.assert_not_called()

    def test_readable_quotas_keep_the_smallest_hard_and_largest_use(self, cluster):
        objects = cluster.kube.objects
        objects["ResourceQuota", NAME, "other"] = {
            "metadata": {"namespace": NAME}, "spec": {"hard": {"requests.cpu": "7500m", "requests.memory": "32Gi"}},
            "status": {"used": {"requests.cpu": "3", "requests.memory": "7Gi"}}}
        objects["ResourceQuota", NAME, "scoped"] = {
            "metadata": {"namespace": NAME}, "spec": {"scopes": ["Terminating"], "hard": {"requests.cpu": "12x"}}}
        usage = PromUsage(FakeMetrics({NAME: WASTEFUL}))
        sweep, = run_sweep([cluster], usage, AnalysisSettings({}, {"dev"}), Mock(), now=NOW)
        evidence = {v.resource: (v.evidence["requested"], v.evidence["quota"]) for v in sweep.verdicts[NAME]}
        assert evidence == {"cpu": (4, 7.5), "memory": (7 * GiB, 16 * GiB)}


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
    else:
        assert data["state"] == "live" and "Thanos" in data["headline"]["reason"]


@pytest.mark.parametrize("one_bad,expected", [("2", 2000), ("1e999999", None)], indirect=["one_bad"])
def test_the_usage_of_the_namespace_itself_answers(one_bad, expected):
    res = one_bad[0].get(ONE.replace(NAME, "orders") + "/usage", headers=headers(one_bad))
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["cpu"]["quota"] == expected
    if expected is None:
        assert data["state"] == "insufficient-data"
        assert_unreadable(data["reason"], "requests.cpu")
    else:
        assert data["state"] == "ok"


@pytest.mark.parametrize("one_bad", ["2", "12x"], indirect=True)
def test_the_usage_sweep_job_judges_the_other_namespaces(one_bad):
    assert sweep_now(one_bad) == ["usage_sweep"]
    data = one_bad[0].get(ONE + "/analysis", headers=headers(one_bad)).json()
    assert data["headline"]["verdict"] == "requests-oversized" and data["recommendation"]["state"] == "open"


@pytest.mark.parametrize("one_bad", ["2", "12x"], indirect=True)
def test_one_bad_cluster_does_not_stop_the_sweep_of_the_next(one_bad):
    ctx = one_bad[1]
    bad = ctx.registry.clusters["CRC"]
    healthy = SimpleNamespace(cluster_id="Z1", environment="dev", cache=SimpleNamespace(all=lambda kind: []))
    with ctx.db.session() as s:
        done = run_sweep([bad, healthy], ctx.usage, ctx.analysis, s)
        assert [d.cluster_id for d in done] == ["CRC", "Z1"]
        s.rollback()


@pytest.mark.parametrize("key", ["requests.cpu", "requests.memory", "pods"])
def test_live_and_stored_analysis_explain_why_there_is_no_advice(world, key):
    metrics = judged(world)
    metrics.namespaces["orders"] = WASTEFUL
    managed(world[3], "orders", ("4", "8"), ("6Gi", "16Gi"))
    world[3].objects["ResourceQuota", "orders", "other"] = {
        "kind": "ResourceQuota", "metadata": {"name": "other", "namespace": "orders"},
        "spec": {"hard": {key: "12x"}}}
    relist(world[1])
    assert sweep_now(world) == ["usage_sweep"]
    assert open_reco(world)["namespace"] == NAME
    for suffix in ("?live=true", ""):
        res = world[0].get(ONE.replace(NAME, "orders") + "/analysis" + suffix, headers=headers(world))
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["recommendation"] is None
        assert {v["verdict"] for v in data["verdicts"]} == {"insufficient-data"}
        assert_unreadable(data["headline"]["reason"], key)
