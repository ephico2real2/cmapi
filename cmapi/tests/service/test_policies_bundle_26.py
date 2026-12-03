"""Story #26, criterion 2: "Policies show bundle versions and failing resources". GET /api/v1/policies is the bundle: for each
cluster its version against the render, and for each policy its version, its readiness on each cluster and the resources it
fails, from the watch of the cluster's ValidatingPolicies and policy reports (docs/01, "Policy reports (Kyverno)": "GET
/api/v1/policies?clusterId= (bundle and readiness)").

The fake CRC and its Kyverno reports are test_policies_302.py's: the kyverno fixture puts the dev bundle live and current, a
fail of the prefix policy on orders-dev, a warn of the pattern policy on payments-dev, an error on a Pod of orders-dev, and
results on a namespace that cmapi does not manage.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_policies_bundle_26.py -q -W ignore
"""
from __future__ import annotations

import pytest

from test_flow import auth
from test_policies_302 import BOT_RND, RESULTS, get, kyverno, ns_report, pick, put_ns, result, sync  # noqa: F401  (kyverno is a fixture)

BUNDLE = "/api/v1/policies"


def _policy(body, name):
    return next(p for p in body["policies"] if p["name"] == name)


def test_each_policy_has_its_version_its_readiness_and_the_resources_it_fails(kyverno):
    client, ctx, git, kube, validator, keys = kyverno
    body = get(client, keys, BUNDLE)
    assert [p["name"] for p in body["policies"]] == sorted(ctx.bundle.for_environment("dev"))
    prefix = _policy(body, pick(ctx, "prefix"))
    assert prefix["digest"] == ctx.bundle.for_environment("dev")[prefix["name"]].digest and prefix["digest"]
    assert prefix["clusters"] == [{"clusterId": "CRC", "live": True, "current": True, "ready": True, "actions": ["Audit", "Warn"]}]
    # The failing resources: the Namespace orders-dev and the Pod web-0 in it. team-sandbox is not managed: never listed.
    assert [(f["namespace"], f["resource"]["kind"], f["resource"]["name"], f["result"]) for f in prefix["failing"]] == [
        ("orders-dev", "Namespace", "orders-dev", "fail"), ("orders-dev", "Pod", "web-0", "error")]
    assert prefix["failingTotal"] == 2 and prefix["counts"] == {"pass": 1, "fail": 1, "warn": 0, "error": 1, "skip": 0}
    assert _policy(body, pick(ctx, "pattern"))["failing"][0]["result"] == "warn"
    assert _policy(body, pick(ctx, "max"))["failing"] == [] and _policy(body, pick(ctx, "max"))["failingTotal"] == 0


def test_each_cluster_has_its_bundle_version_against_the_render(kyverno):
    client, ctx, git, kube, validator, keys = kyverno
    [cl] = get(client, keys, BUNDLE)["clusters"]
    assert cl["hashState"] == "current" and cl["hashes"]["live"] == cl["hashes"]["rendered"] == ctx.bundle.rendered_hash("dev")
    expected = len(ctx.bundle.for_environment("dev"))
    assert (cl["bundle"]["expected"], cl["bundle"]["current"], cl["bundle"]["ready"]) == (expected, expected, expected)
    assert get(client, keys, BUNDLE)["policy"]["environments"] == {"dev": "audit", "rnd": "audit"}


def test_a_policy_of_another_version_or_missing_on_the_cluster_says_so(kyverno):
    """The version of a policy on the cluster is its digest: another digest is not current, an absent policy is not live, and
    neither has counts or failing resources from that cluster."""
    client, ctx, git, kube, validator, keys = kyverno
    changed, gone = pick(ctx, "pattern"), pick(ctx, "prefix")
    kube.objects.pop(("ValidatingPolicy", "", gone))
    kube.objects[("ValidatingPolicy", "", changed)]["metadata"]["annotations"]["cmapi.net/policy-digest"] = "0" * 64
    sync(ctx)
    body = get(client, keys, BUNDLE)
    assert _policy(body, changed)["clusters"][0] == {"clusterId": "CRC", "live": True, "current": False, "ready": True,
                                                     "actions": ["Audit", "Warn"]}
    missing = _policy(body, gone)
    assert missing["clusters"][0] == {"clusterId": "CRC", "live": False, "current": None, "ready": None, "actions": []}
    assert missing["counts"] is None and missing["failingTotal"] is None and missing["failing"] == []
    [cl] = body["clusters"]
    assert cl["hashState"] == "drift" and cl["state"] == "drift"


def test_kyverno_not_installed_is_null_never_false_or_zero(world):
    """CRC as measured: no Kyverno. Each policy's place on the cluster is unknown, not absent, and it has no counts."""
    client, ctx, git, kube, validator, keys = world
    ctx.registry.clusters["CRC"].reports.sync()
    body = get(client, keys, BUNDLE)
    [cl] = body["clusters"]
    assert cl["state"] == "not-installed" and cl["bundle"] is None
    for p in body["policies"]:
        assert p["clusters"] == [{"clusterId": "CRC", "live": None, "current": None, "ready": None, "actions": []}]
        assert p["counts"] is None and p["failingTotal"] is None and p["failing"] == []


def test_the_scope_is_the_callers_environments_and_the_filters(kyverno):
    """A caller with objects:read in rnd only sees no dev cluster and no dev policy; clusterId and env narrow the rest."""
    client, ctx, git, kube, validator, keys = kyverno
    rnd_only = get(client, keys, BUNDLE, who=BOT_RND, user="bot")
    assert rnd_only["clusters"] == [] and rnd_only["policies"] == []
    assert get(client, keys, f"{BUNDLE}?clusterId=OTHER")["clusters"] == []
    assert [c["clusterId"] for c in get(client, keys, f"{BUNDLE}?env=dev")["clusters"]] == ["CRC"]
    assert get(client, keys, f"{BUNDLE}?env=rnd")["policies"] == []


def test_the_failing_list_stops_at_20_and_the_total_counts_every_one(kyverno):
    client, ctx, git, kube, validator, keys = kyverno
    for i in range(25):
        put_ns(kube, f"bulk{i:02d}-dev")
        ns_report(kube, f"bulk{i:02d}-dev", [result(pick(ctx, "max"), "fail", f"bulk {i}")])
    sync(ctx)
    p = _policy(get(client, keys, BUNDLE), pick(ctx, "max"))
    assert len(p["failing"]) == 20 and p["failingTotal"] == 25
    assert [f["namespace"] for f in p["failing"]] == [f"bulk{i:02d}-dev" for i in range(20)]


def test_a_caller_without_objects_read_is_refused(kyverno):
    client, ctx, git, kube, validator, keys = kyverno
    r = client.get(BUNDLE, headers=auth(keys, "nobody", roles=[], groups=[]))
    assert r.status_code == 403 and r.json()["code"] == "forbidden"


def test_report_readiness_requires_the_policy_inventory(kyverno):
    client, ctx, git, kube, validator, keys = kyverno
    reports = ctx.registry.clusters["CRC"].reports
    reports.watch.state["ValidatingPolicy"].last_good = None
    body = get(client, keys, BUNDLE)
    assert body["clusters"][0]["counts"] is None
    assert all(p["counts"] is None and p["failingTotal"] is None for p in body["policies"])


def test_registry_replaces_a_report_cache_for_another_policy_set(kyverno):
    client, ctx, git, kube, validator, keys = kyverno
    reports = ctx.registry.clusters["CRC"].reports
    reports.bundle.pop(pick(ctx, "max"))
    assert get(client, keys, BUNDLE)["clusters"][0]["state"] == "loading"
    ctx.registry.refresh()
    new = ctx.registry.clusters["CRC"].reports
    assert new is not reports and new.bundle.keys() == ctx.bundle.for_environment("dev").keys()


def test_missing_policy_readiness_keeps_the_total_unknown(kyverno):
    client, ctx, git, kube, validator, keys = kyverno
    name = pick(ctx, "prefix")
    kube.objects[("ValidatingPolicy", "", name)].pop("status")
    sync(ctx)
    view = get(client, keys, BUNDLE)
    assert _policy(view, name)["clusters"][0]["ready"] is None
    assert view["clusters"][0]["bundle"]["ready"] is None
    legacy = get(client, keys, RESULTS)["clusters"][0]["bundle"]
    assert legacy["ready"] == legacy["live"] - 1


def test_absent_policy_api_is_a_known_empty_inventory(kyverno):
    from cmapi.core.clients.policyreports import POLICIES_GROUP
    client, ctx, git, kube, validator, keys = kyverno
    kube.served_groups.remove(POLICIES_GROUP)
    sync(ctx)
    view = get(client, keys, BUNDLE)
    assert view["clusters"][0]["state"] == "drift"
    assert view["clusters"][0]["bundle"]["live"] == 0
    assert all(p["clusters"][0]["live"] is False and p["counts"] is None for p in view["policies"])


def test_policy_without_a_render_digest_has_unknown_current_total(kyverno, monkeypatch):
    from dataclasses import replace
    client, ctx, git, kube, validator, keys = kyverno
    name = pick(ctx, "prefix")
    monkeypatch.setattr(ctx.bundle, "policies", [replace(p, digest=None) if p.name == name else p for p in ctx.bundle.policies])
    view = get(client, keys, BUNDLE)
    assert _policy(view, name)["clusters"][0]["current"] is None
    assert view["clusters"][0]["bundle"]["current"] is None
    legacy = get(client, keys, RESULTS)["clusters"][0]["bundle"]
    assert legacy["current"] == legacy["live"]


def test_retired_report_cache_cannot_start_a_watch_after_probe(kyverno, monkeypatch):
    client, ctx, git, kube, validator, keys = kyverno
    from cmapi.core.clients.policyreports import ReportCache
    cache = ReportCache(kube, ctx.bundle.for_environment("dev"))

    def retire_while_probing():
        cache.installed = cache.policies_served = True
        cache.stop()

    monkeypatch.setattr(cache, "probe", retire_while_probing)
    monkeypatch.setattr(cache, "_ensure_watch", lambda: pytest.fail("retired cache started a watch"))
    cache._loop()
    assert cache.watch is None
