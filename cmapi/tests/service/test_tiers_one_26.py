"""GET /api/v1/tiers/{tier} and /tiers/{tier}/namespaces (docs/02, "Tiers", "API"): one resolved tier, and the namespaces on a
tier with the hash each was rendered from against the catalog's, which the tiers-rerender operation (story #26, criterion 3)
renders again.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_tiers_one_26.py -q -W ignore
"""
from __future__ import annotations

from test_flow import OLA, auth
from test_operations_26 import created, outdated

BOT_RND = dict(roles=["cmapi-bot-rnd"], groups=[])           # objects:read in rnd only, not CRC's dev


def get(world, path, who=("ola", OLA)):
    client, ctx, git, kube, validator, keys = world
    return client.get(path, headers=auth(keys, who[0], **who[1]))


def test_one_tier_is_resolved_in_each_environment_that_offers_it(world):
    client, ctx, git, kube, validator, keys = world
    r = get(world, "/api/v1/tiers/small")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "small" and body["catalogHash"] == ctx.cfg.tiers.catalog_hash
    for env in ctx.cfg.tiers.environments():
        assert body["environments"][env] == ctx.cfg.tiers.resolve(env, "small").as_dict()
    only = get(world, "/api/v1/tiers/small?environment=dev").json()
    assert list(only["environments"]) == ["dev"]


def test_an_unknown_tier_is_404_and_an_unserved_environment_422(world):
    r = get(world, "/api/v1/tiers/xlarge")
    assert r.status_code == 404 and r.json()["code"] == "tier-not-found" and "small" in r.json()["detail"]
    assert get(world, "/api/v1/tiers/xlarge/namespaces").json()["code"] == "tier-not-found"
    r = get(world, "/api/v1/tiers/small?environment=prod")
    assert r.status_code == 422 and r.json()["code"] == "environment-not-served"


def test_the_namespaces_on_a_tier_with_their_rendered_and_current_hash(world):
    client, ctx, git, kube, validator, keys = world
    created(world, "orders-dev")
    created(world, "payments-dev")
    outdated(world, "payments-dev", "4")
    current = ctx.cfg.tiers.resolve("dev", "small").hash
    body = get(world, "/api/v1/tiers/small/namespaces").json()
    rows = {r["name"]: r for r in body["items"]}
    assert rows["orders-dev"]["state"] == "current" and rows["orders-dev"]["renderedHash"] == current
    assert rows["payments-dev"] == {"name": "payments-dev", "clusterId": "CRC", "env": "dev", "team": "payments",
                                    "renderedHash": "0123456789ab", "currentHash": current, "state": "outdated",
                                    "openRequest": None}
    assert body["facets"] == {"current": 1, "outdated": 1} and body["page"]["total"] == 2
    only = get(world, "/api/v1/tiers/small/namespaces?state=outdated").json()
    assert [r["name"] for r in only["items"]] == ["payments-dev"] and only["facets"] == {"current": 1, "outdated": 1}
    assert get(world, "/api/v1/tiers/medium/namespaces").json()["items"] == []
    assert get(world, "/api/v1/tiers/small/namespaces?state=stale").json()["code"] == "validation-failed"


def test_the_namespaces_are_scoped_to_the_callers_environments(world):
    created(world, "orders-dev")
    r = get(world, "/api/v1/tiers/small/namespaces", who=("bot", BOT_RND))
    assert r.status_code == 200 and r.json()["items"] == []


def test_no_applicable_quota_has_no_rerender_state(world):
    client, ctx, git, kube, validator, keys = world
    created(world, "orders-dev")
    kube.objects.pop(("ResourceQuota", "orders-dev", "orders-dev-quota"))
    cache = ctx.registry.cache("CRC")
    cache._list("Namespace")
    cache._list("ResourceQuota")
    url = "/api/v1/tiers/small/namespaces"
    [row] = get(world, url).json()["items"]
    assert row["renderedHash"] is None and row["state"] is None
    assert get(world, url + "?state=outdated").json()["items"] == []
    cache.state["Namespace"].last_good = None
    assert get(world, url).status_code == 503


def test_rerender_waits_for_the_first_quota_list(world):
    from types import SimpleNamespace
    import pytest
    from cmapi.ops import select_outdated

    _, ctx, *_ = world
    ctx.registry.cache("CRC").state["ResourceQuota"].last_good = None
    step = SimpleNamespace(ctx=ctx, parameters={"tier": "small", "environments": ["dev"]})
    with pytest.raises(RuntimeError, match="CRC has not listed"):
        select_outdated(step)
