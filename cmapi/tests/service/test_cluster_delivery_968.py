"""#968: GET /api/v1/clusters carries each cluster's delivery mode, read from configuration.

Before, the only answer that named the mode was GET .../sync, which reads Argo CD live, needs objects:read, and answers 503
for a cluster that is not connected: the portal's Clusters list made one live read per cluster, and showed "—" for an
unreachable argocd cluster. The mode is configuration (clusters.yaml `delivery`, else integrations.yaml `delivery.mode`), so
the list reads it by the rule the worker delivers by (DeliveryConfig.mode_for) and makes no call for it. The suite's
integrations.yaml sets `delivery.mode: apply`; KIND_B sets `delivery: argocd` in clusters.yaml."""
from __future__ import annotations

import threading

from conftest import FakeKube
from test_live_reads_15 import CLUSTERS, _config, call, ok, two_clusters

from cmapi.core.registry import ClusterPolicy
from cmapi.core.sync import MODES, DeliveryConfig
from cmapi.jobs.delivery import mode_of

ADMIN = dict(roles=["cmapi-admin"], groups=["/cmapi/app-cmapi-rbac-admin"])     # operations:run, for :probe


def _argo_reads(kube: FakeKube, cid: str, made: list[str], monkeypatch) -> None:
    """Record each read of an Argo CD Application: GET .../sync gets the root one, or pages the ones of each namespace."""
    monkeypatch.setattr(kube, "get", lambda path, params=None: made.append(f"{cid} get {path}"))
    monkeypatch.setattr(kube, "pages", lambda kind, namespace=None: iter(made.append(f"{cid} pages {kind}") or ()))


# Every call of the reader's client that goes to the cluster, but `get` and `pages`, which _argo_reads replaces.
CLIENT_CALLS = ("version", "whoami", "served", "list", "get_object", "watch", "request_token", "access_review",
                "monitoring_get", "apply", "delete")


def _request_calls(kube: FakeKube, cid: str, seen: list[str], monkeypatch) -> None:
    """Record each call that a request's handler makes to the cluster. A handler runs on one of the test client's AnyIO
    worker threads; the watches of a connected cluster list and watch on their own threads all the time, and are not
    recorded. `calls` of FakeKube holds only `served` and `list`, so a `version` or a `get_object` would not show there."""
    def recorded(name: str, real):
        def call(*args, **kwargs):
            if threading.current_thread().name.startswith("AnyIO worker"):
                seen.append(f"{cid} {name}")
            return real(*args, **kwargs)
        return call
    for name in CLIENT_CALLS:
        monkeypatch.setattr(kube, name, recorded(name, getattr(kube, name)))


def test_the_list_carries_each_clusters_delivery_mode_without_a_call(test_config, fresh_db, keys, monkeypatch, tmp_path):
    with two_clusters(_config(test_config, tmp_path, kind_b="    delivery: argocd\n"), keys, monkeypatch) as (client, ctx, _, kubes):
        made: list[str] = []
        seen: list[str] = []
        for cid, kube in kubes.items():
            _argo_reads(kube, cid, made, monkeypatch)
            _request_calls(kube, cid, seen, monkeypatch)

        def listed() -> dict[str, tuple[str, dict]]:
            return {c["clusterId"]: (c["status"], c["delivery"]) for c in ok(client, keys, "/api/v1/clusters")["items"]}

        assert listed() == {"CRC": ("connected", {"mode": "apply"}), "KIND_B": ("connected", {"mode": "argocd"})}
        assert made == [], "the list reads no Argo CD Application"
        assert seen == [], "the list makes no call to a connected cluster"
        assert ok(client, keys, "/api/v1/clusters/CRC")["delivery"] == {"mode": "apply"}
        assert made == [] and seen == [], "one cluster's view makes no call to it"
        # The recorder sees the live read that the list does not make: GET .../sync of the argocd cluster gets its root one.
        ok(client, keys, "/api/v1/clusters/KIND_B/sync")
        assert len(made) == 1 and made[0].startswith("KIND_B get ") and made[0].endswith("/applications/cluster-configs-kind-b")
        made.clear()

        kubes["KIND_B"].unreachable = True
        ctx.registry.refresh()                              # KIND_B drops: its GET .../sync answers 503
        kubes["KIND_B"].calls.clear()
        seen.clear()
        assert listed() == {"CRC": ("connected", {"mode": "apply"}), "KIND_B": ("unreachable", {"mode": "argocd"})}
        assert made == [], "the list reads no Argo CD Application"
        assert kubes["KIND_B"].calls == [], "the list makes no call to a cluster that does not answer"
        assert seen == [], "the list makes no call to either cluster"
        # The worker's rule gives the same mode, so the list shows the mode each cluster is delivered with.
        assert {cid: mode_of(ctx, cid) for cid in CLUSTERS} == {"CRC": "apply", "KIND_B": "argocd"}

        # One cluster, and a probe, answer the same ClusterView.
        assert ok(client, keys, "/api/v1/clusters/KIND_B")["delivery"] == {"mode": "argocd"}
        assert seen == []
        probed = client.post("/api/v1/clusters/CRC:probe", headers={"Authorization": f"Bearer {keys.token('ada', **ADMIN)}"})
        assert probed.status_code == 200 and probed.json()["delivery"] == {"mode": "apply"}, probed.text
        assert made == []
        # The recorder sees a handler's calls when there are some: the probe checks CRC's import again, and only CRC's.
        assert "CRC version" in seen and not [c for c in seen if not c.startswith("CRC ")], seen

        # GET .../sync stays the live read of Argo CD's state: still 503 for the cluster that does not answer.
        r = call(client, keys, "/api/v1/clusters/KIND_B/sync")
        assert r.status_code == 503 and r.json()["code"] == "cluster-unreachable", r.text


def test_a_clusters_own_mode_wins_over_the_instances():
    from cmapi.core.models import ClusterDelivery       # here, so that the test above runs, and fails, on the code before #968

    instance = DeliveryConfig(mode="gitops")
    assert instance.mode_for(None) == "gitops"                                    # imported, no clusters.yaml entry
    assert instance.mode_for(ClusterPolicy("A", "dev", "clusters/A")) == "gitops"
    assert instance.mode_for(ClusterPolicy("B", "dev", "clusters/B", delivery="apply")) == "apply"
    # The contract's enum is the set of modes that integrations.yaml and clusters.yaml accept.
    assert sorted(ClusterDelivery.model_json_schema()["properties"]["mode"]["enum"]) == sorted(MODES)
