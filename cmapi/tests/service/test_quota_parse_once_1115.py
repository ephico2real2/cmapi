"""Quota usage is computed once per admitted object, including the ledger's share of the work."""
from collections import Counter

import cmapi.core.capacity_ledger as ledger
import cmapi.plugins.quotas as quotas
from cmapi.capacity.sweep import row_verdict
from test_flow import OLA, auth

URL = "/api/v1/quotas"


def seed(kube, name, hard, used):
    labels = {"cmapi.net/managed": "true", "cmapi.net/env": "dev", "cmapi.net/team": "payments"}
    kube.objects["Namespace", "", name] = {"metadata": {"name": name, "labels": labels}}
    quota = {"metadata": {"namespace": name, "name": "q", "labels": labels},
             "spec": {"hard": hard}, "status": {"used": used}}
    kube.objects["ResourceQuota", name, "q"] = quota
    return quota


def test_only_admission_parses_quantities(world, monkeypatch):
    client, ctx, _, kube, _, keys = world
    cache = ctx.registry.cache("CRC")
    calls, expected = Counter(), Counter()
    parse = ledger.qty

    def count(value):
        calls[value] += 1
        return parse(value)

    monkeypatch.setattr(ledger, "qty", count)
    monkeypatch.setattr(quotas, "qty", count, raising=False)  # the read-side import on main
    for i in range(5000):
        values = [str(6 * i + n) for n in range(1, 7)]
        resources = ("requests.cpu", "requests.memory", "pods")
        seed(kube, f"team-{i:04}", dict(zip(resources, values[:3])), dict(zip(resources, values[3:])))
        expected.update(values)
    cache._list("Namespace")
    cache._list("ResourceQuota")
    h = auth(keys, "ola", **OLA)
    first = client.get(URL, headers=h)
    assert first.status_code == 200 and first.json()["page"]["total"] == 5000
    assert calls == expected

    calls.clear()
    assert client.get(URL, headers=h).content == first.content
    assert client.get(URL + ":suggest?q=team", headers=h).json()["items"]
    assert not calls

    changed = seed(kube, "team-4999", {"requests.cpu": "2", "requests.memory": "8Gi", "pods": "100"},
                   {"requests.cpu": "250m", "requests.memory": "128Mi", "pods": "900"})
    cache._event("ResourceQuota", {"type": "MODIFIED", "object": changed})
    assert calls == Counter(["2", "8Gi", "100", "250m", "128Mi", "900"])
    calls.clear()
    top = client.get(URL + "?sort=used&limit=1", headers=h).json()["items"][0]
    assert (top["name"], top["used"]) == ("team-4999", 9.0)
    assert not calls


def test_quota_response_bytes(world, monkeypatch):
    client, ctx, _, kube, _, keys = world
    cache = ctx.registry.cache("CRC")
    seed(kube, "pay-api", {"requests.cpu": "1", "requests.memory": "1Gi"},
         {"requests.cpu": "900m", "requests.memory": "972Mi"})
    seed(kube, "repay", {"pods": "10", "requests.cpu": "0", "cpu": "1"}, {"pods": "8", "cpu": "2"})
    seed(kube, "ledger", {}, {})
    del kube.objects["ResourceQuota", "ledger", "q"]
    cache._list("Namespace")
    cache._list("ResourceQuota")
    h = auth(keys, "ola", **OLA)

    def responses():
        bodies = []
        for query in ("?sort=name", "?sort=severity", "?state=near-limit", "?sort=used&limit=1", ":suggest?q=pay"):
            r = client.get(URL + query, headers=h)
            assert r.status_code == 200, r.text
            bodies.append(r.content)
            if query.endswith("limit=1"):
                cursor = r.json()["page"]["nextCursor"]
                assert cursor
                r = client.get(URL + query + "&cursor=" + cursor, headers=h)
                assert r.status_code == 200, r.text
                bodies.append(r.content)
        return bodies

    actual = responses()
    common = {"clusterId": "CRC", "env": "dev", "team": "payments", "app": None, "tier": None, "tierHash": None,
              "tierOutdated": False, "openRequest": None, "expiresAt": None, **row_verdict(None, ctx.usage.configured)}
    empty = ["0", None]
    rows = [{**common, "name": "pay-api", "cpu": ["900m", "1"], "memory": ["972Mi", "1Gi"], "pods": empty,
             "used": 972 / 1024},
            {**common, "name": "repay", "cpu": ["0", "0"], "memory": empty, "pods": ["8", "10"], "used": 0.8},
            {**common, "name": "ledger", "cpu": empty, "memory": empty, "pods": empty, "used": 0.0}]
    monkeypatch.setattr(quotas, "quota_rows", lambda c, who: rows)
    assert actual == responses()


def test_quota_replacement_and_removal(world):
    client, ctx, _, kube, _, keys = world
    cache = ctx.registry.cache("CRC")
    h = auth(keys, "ola", **OLA)

    def usage():
        return client.get(URL, headers=h).json()["items"][0]["used"]

    obj = seed(kube, "pay-api", {"pods": "10"}, {"pods": "8"})
    cache._list("Namespace")
    cache._event("ResourceQuota", {"type": "ADDED", "object": obj})
    assert usage() == 0.8
    cache._event("ResourceQuota", {"type": "DELETED", "object": obj})
    assert usage() == 0.0
    cache._list("ResourceQuota")
    assert usage() == 0.8
    del kube.objects["ResourceQuota", "pay-api", "q"]
    cache._list("ResourceQuota")
    assert usage() == 0.0
