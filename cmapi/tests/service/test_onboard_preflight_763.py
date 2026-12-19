"""#763: cluster-onboard's preflight checks the Thanos retention and the root Application (Part of #26, criterion 3).

docs/02, "Onboarding becomes shorter", step 2: "preflight: the Thanos Route answers, retention is at least 15 days, and the
root Application exists and is Synced". The run goes through the API and the worker's jobs, as test_operations_26.py does.

The fake Thanos is the cluster's own: the reader's KubeClient (the suite's FakeKube) answers the thanos-querier Route and
GET /api/v1/query on it, and the instance reads usage through the production ThanosQuerier (capacity.yaml usage.source thanos).
It holds the three series CRC's Thanos Querier answered for the retention gauge on 2026-12-01 (OpenShift 4.22.14): the
platform Prometheus at 1296000 seconds, the user-workload Prometheus and the Thanos Ruler at 86400, with the platform's value
set by each test. The decisions and sources: docs/reviews/2026-12-01-issue-763/README.md.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_onboard_preflight_763.py -q -W ignore
"""
from __future__ import annotations

import math
import re

import httpx
import pytest

from cmapi.capacity.retention import RETENTION_QUERY, platform_retention_seconds
from cmapi.capacity.thanos import ROUTE_PATH
from cmapi.capacity.usage import MetricsUnavailable, usage_source
from cmapi.core.clients.kube import KubeError
from cmapi.core.sync import DeliveryConfig
from test_operations_26 import drive, get, rows_of, start

DAY = 86400
APP_PATH = "/apis/argoproj.io/v1alpha1/namespaces/openshift-gitops/applications/cluster-configs-crc"


def series(job: str, namespace: str, pod: str, seconds: float | str) -> dict:
    return {"metric": {"__name__": "prometheus_tsdb_retention_limit_seconds", "job": job, "namespace": namespace, "pod": pod,
                       "service": job}, "value": [1796161671.109, str(seconds)]}


def crc_series(platform: list[float | str]) -> list[dict]:
    """What CRC's Querier answered, with one platform replica per value of `platform` (two on a cluster with two)."""
    return ([series("prometheus-k8s", "openshift-monitoring", f"prometheus-k8s-{i}", s) for i, s in enumerate(platform)]
            + [series("prometheus-user-workload", "openshift-user-workload-monitoring", "prometheus-user-workload-0", DAY),
               series("thanos-ruler", "openshift-user-workload-monitoring", "thanos-ruler-user-workload-0", DAY)])


class FakeThanos:
    """The Thanos Querier behind the Route: an instant query of one metric with equality matchers, as RETENTION_QUERY is."""

    def __init__(self, held: list[dict]):
        self.held, self.queries = held, []

    def answer(self, url: str, params, timeout: float) -> httpx.Response:
        assert url == "https://thanos-querier-openshift-monitoring.apps.test/api/v1/query", url
        assert params["partial_response"] == "false" and params["dedup"] == "true"
        query = params["query"]
        self.queries.append(query)
        name, matchers = re.fullmatch(r'(\w+)\{(.*)\}', query).groups()
        want = dict(re.findall(r'(\w+)="([^"]*)"', matchers))
        found = [s for s in self.held if s["metric"]["__name__"] == name
                 and all(s["metric"].get(k) == v for k, v in want.items())]
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": found}})


def cluster(world, monkeypatch, *, platform: list[float | str] | None = None, app: dict | None = None,
            app_error: int | None = None, mode: str = "argocd", **delivery) -> FakeThanos | None:
    """CRC as the run sees it. `platform`: the instance reads usage from Thanos, whose platform Prometheus replicas report
    these retentions (None: usage.source none). `app`: the root Application's status (None: there is none). `mode` and
    `delivery`: integrations.yaml's delivery block."""
    client, ctx, git, kube, validator, keys = world
    monkeypatch.setattr(ctx, "delivery", DeliveryConfig(mode=mode, **delivery))
    thanos = None
    if platform is not None:
        thanos = FakeThanos(crc_series(platform))
        monkeypatch.setattr(ctx, "usage", usage_source({"usage": {"source": "thanos"}}, ctx.registry))
        monkeypatch.setattr(kube, "monitoring_get", thanos.answer, raising=False)
        monkeypatch.setattr(kube, "redact", lambda text: text, raising=False)

    def get_path(path, params=None):
        if path == ROUTE_PATH:
            return {"spec": {"host": "thanos-querier-openshift-monitoring.apps.test"}}
        if path == APP_PATH:
            if app_error:
                raise KubeError(app_error, path, "forbidden")
            return None if app is None else {"metadata": {"name": "cluster-configs-crc", "namespace": "openshift-gitops"},
                                             "status": app}
        raise AssertionError(f"preflight read {path}")

    monkeypatch.setattr(kube, "get", get_path, raising=False)
    return thanos


def synced(sync: str = "Synced", health: str = "Healthy") -> dict:
    return {"sync": {"status": sync, "revision": "0123456789abcdef"}, "health": {"status": health}}


def preflight_of(world) -> dict:
    op_id = start(world, "cluster-onboard", {"cluster-id": "CRC"}).json()["operationId"]
    drive(world[1])
    return rows_of(get(world, op_id), "preflight")[0]


# --------------------------------------------------------------------------- the issue's proof


def test_seven_days_of_retention_fails_preflight_with_that_finding(world, monkeypatch):
    thanos = cluster(world, monkeypatch, platform=[7 * DAY, 7 * DAY], app=synced())
    row = preflight_of(world)
    assert row["phase"] == "Failed", row
    assert row["outputs"]["findings"] == [
        "platform Prometheus keeps 7 days, less than 15 days: set prometheusK8s.retention to 15d or more in "
        "openshift-monitoring/cluster-monitoring-config"]
    assert row["outputs"]["retentionDays"] == 7 and "keeps 7 days" in row["outputs"]["note"]
    assert thanos.queries == [RETENTION_QUERY]


def test_one_second_short_of_fifteen_days_fails(world, monkeypatch):
    """The bound is the seconds, not a rounded number of days."""
    cluster(world, monkeypatch, platform=[15 * DAY - 1], app=synced())
    row = preflight_of(world)
    assert row["phase"] == "Failed", row
    assert row["outputs"]["findings"][0].startswith("platform Prometheus keeps 1295999 seconds, less than 15 days"), row


def test_fifteen_days_and_a_synced_root_application_pass(world, monkeypatch):
    """CRC's own answer: the platform at 15 days, the user-workload Prometheus and the Thanos Ruler at one day. Only the
    platform counts, so preflight passes, and every check is listed as passed: nothing is "not checked"."""
    cluster(world, monkeypatch, platform=[15 * DAY, 15 * DAY], app=synced())
    row = preflight_of(world)
    assert row["phase"] == "Succeeded", row
    out = row["outputs"]
    assert out["checks"] == ["import connected", "no import finding", "Thanos answers; platform Prometheus keeps 15 days",
                             "root Application openshift-gitops/cluster-configs-crc is Synced (health Healthy)"]
    assert out["notApplicable"] == {} and "notChecked" not in out and out["retentionDays"] == 15
    assert out["rootApplication"] == {"namespace": "openshift-gitops", "name": "cluster-configs-crc", "sync": "Synced",
                                      "health": "Healthy"}


def test_an_out_of_sync_root_application_fails_preflight(world, monkeypatch):
    cluster(world, monkeypatch, platform=[15 * DAY], app=synced("OutOfSync"))
    row = preflight_of(world)
    assert row["phase"] == "Failed", row
    assert row["outputs"]["findings"] == [
        "root Application openshift-gitops/cluster-configs-crc is OutOfSync (health Healthy), not Synced"]


def test_a_missing_root_application_fails_preflight(world, monkeypatch):
    cluster(world, monkeypatch, platform=[15 * DAY], app=None)
    row = preflight_of(world)
    assert row["phase"] == "Failed", row
    assert row["outputs"]["findings"] == ["root Application openshift-gitops/cluster-configs-crc does not exist"]


# --------------------------------------------------------------------------- fail closed


def test_a_retention_that_cannot_be_read_fails_preflight(world, monkeypatch):
    """No platform series: the user-workload Prometheus's one day is not the platform's, and nothing is assumed."""
    cluster(world, monkeypatch, platform=[], app=synced())
    row = preflight_of(world)
    assert row["phase"] == "Failed", row
    [finding] = row["outputs"]["findings"]
    assert finding.startswith("the Thanos retention cannot be read: CRC: the Thanos Querier has no "
                              "prometheus_tsdb_retention_limit_seconds of job prometheus-k8s"), finding


def test_a_root_application_the_reader_may_not_read_fails_preflight(world, monkeypatch):
    cluster(world, monkeypatch, platform=[15 * DAY], app_error=403)
    row = preflight_of(world)
    assert row["phase"] == "Failed", row
    assert row["outputs"]["findings"] == [
        "root Application openshift-gitops/cluster-configs-crc cannot be read. Check the reader Role and RoleBinding "
        "in openshift-gitops for get on applications.argoproj.io named cluster-configs-crc"]


def test_both_findings_are_named_together(world, monkeypatch):
    cluster(world, monkeypatch, platform=[DAY], app=synced("Unknown", "Missing"))
    row = preflight_of(world)
    assert row["phase"] == "Failed" and len(row["outputs"]["findings"]) == 2, row
    assert row["outputs"]["checks"] == ["import connected", "no import finding"]


# --------------------------------------------------------------------------- what does not apply


def test_an_instance_without_usage_or_argo_cd_lists_both_as_not_applicable(world, monkeypatch):
    """The suite's instance, as CRC's delivery: usage.source none and delivery mode apply. Neither check applies, each says
    why, and the step passes on the import's checks. The cluster is never read for them."""
    cluster(world, monkeypatch, mode="apply")
    row = preflight_of(world)
    assert row["phase"] == "Succeeded", row
    assert row["outputs"]["notApplicable"] == {
        "thanosRetention": "capacity.yaml usage.source is none: cmapi reads no Thanos Querier",
        "rootApplication": "delivery mode apply: the worker applies CRC's folders, and no Argo CD Application does"}
    assert row["outputs"]["checks"] == ["import connected", "no import finding"]


@pytest.mark.parametrize("delivery, checked", [
    ({"mode": "gitops"}, False),                                       # signal none: the deliverer is not named
    ({"mode": "gitops", "signal": "flux"}, False),
    ({"mode": "gitops", "signal": "argocd"}, True),                    # the Application cmapi reads as signal
    ({"mode": "argocd", "argocd_root_application": "cmapi-{clusterId}-{namespace}"}, False),   # one per namespace
])
def test_the_root_application_is_checked_where_cmapi_reads_one(world, monkeypatch, delivery, checked):
    cluster(world, monkeypatch, platform=[15 * DAY], app=None, **delivery)
    row = preflight_of(world)
    if checked:
        assert row["phase"] == "Failed" and row["outputs"]["findings"] == [
            "root Application openshift-gitops/cluster-configs-crc does not exist"], row
    else:
        assert row["phase"] == "Succeeded" and set(row["outputs"]["notApplicable"]) == {"rootApplication"}, row


# --------------------------------------------------------------------------- the gauge


class Answers:
    def __init__(self, result: list[dict]):
        self.result = result

    def query(self, cluster_id, promql, at=None):
        return self.result


def test_the_shortest_replica_counts_and_zero_is_no_time_limit():
    assert platform_retention_seconds(Answers(crc_series([20 * DAY, 10 * DAY])[:2]), "C") == 10 * DAY
    assert platform_retention_seconds(Answers(crc_series([0])[:1]), "C") == math.inf
    assert platform_retention_seconds(Answers(crc_series([0, 16 * DAY])[:2]), "C") == 16 * DAY


@pytest.mark.parametrize("value", ["NaN", "+Inf", "-1", "fifteen days"])
def test_a_value_that_is_not_seconds_cannot_be_read(value):
    with pytest.raises(MetricsUnavailable, match="not a number of seconds"):
        platform_retention_seconds(Answers(crc_series([value])[:1]), "C")


def test_no_time_limit_passes_preflight(world, monkeypatch):
    """Size-only retention: Prometheus deletes nothing by age (tsdb BeyondTimeRetention: "Time retention is disabled")."""
    cluster(world, monkeypatch, platform=[0], app=synced())
    row = preflight_of(world)
    assert row["phase"] == "Succeeded", row
    assert "Thanos answers; platform Prometheus has no time retention limit" in row["outputs"]["checks"]
    assert row["outputs"]["retentionDays"] is None


def test_a_configured_usage_source_without_a_metrics_reader_is_a_finding(world, monkeypatch):
    """`metrics` is not part of the UsageSource protocol: a source that reads usage but has no reader for the gauge fails
    closed, never "usage.source is none"."""
    class ReaderlessUsage:
        configured = True

    cluster(world, monkeypatch, mode="apply")
    monkeypatch.setattr(world[1], "usage", ReaderlessUsage())
    row = preflight_of(world)
    assert row["phase"] == "Failed", row
    assert row["outputs"]["findings"] == ["the Thanos retention cannot be read: the usage source has no metrics reader"]
    assert "thanosRetention" not in row["outputs"]["notApplicable"]


def test_an_unexpected_read_error_gets_the_templates_retry(world, monkeypatch):
    """A client the registry closed between its snapshot and the read is transient (httpx raises RuntimeError "Cannot send a
    request, as the client has been closed."). It is no finding: the step raises, the template's retry runs it again, and
    the next attempt reads and passes."""
    cluster(world, monkeypatch, platform=[15 * DAY], app=synced())
    answer, calls = world[3].get, []

    def closed_once(path, params=None):
        calls.append(path)
        if len(calls) == 1:
            raise RuntimeError("Cannot send a request, as the client has been closed.")
        return answer(path, params)

    monkeypatch.setattr(world[3], "get", closed_once)
    row = preflight_of(world)
    assert row["phase"] == "Succeeded" and row["attempts"] == 1, row
    assert len(row["outputs"]["checks"]) == 4, row
