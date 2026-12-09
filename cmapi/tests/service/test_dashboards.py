"""The eight dashboards of docs/01 are deployable (#16, criterion 1; #28, "eight dashboards accounted for").

The plain YAML (deploy/manifests/environments/crc/55-perses-datasource.yaml and 56-perses-dashboards.yaml) holds the eight
PersesDashboards and their PersesDatasource in namespace cmapi; each object is valid against the CRD that the Cluster Observability
Operator serves; each query reads a metric that cmapi exports or that the platform exports, in cmapi's namespace; a panel whose
metric is not built says so and names #1061; and docs/17's table says the same as the dashboards. Static: no cluster, no database.
The conversion itself (percli migrate and lint against a Perses server) is CI's: python dashboards/convert.py --check.
"""
from __future__ import annotations

import copy
import importlib
import importlib.util
import json
import os
import pkgutil
import re
import shutil
import subprocess
from pathlib import Path

import jsonschema
import pytest
import yaml
from prometheus_client import REGISTRY

import cmapi
import cmapi.core.kpi as kpi_mod

ROOT = Path(__file__).resolve().parents[3]
CRC = ROOT / "deploy/manifests/environments/crc"
DATASOURCE = CRC / "55-perses-datasource.yaml"
DASHBOARDS = CRC / "56-perses-dashboards.yaml"
SOURCES = ROOT / "dashboards"
CRDS = ROOT / "dashboards/crds"
CHART_FILES = ROOT / "helm/cmapi-instance/files/dashboards"
DOC = ROOT / "docs/17-kpis.md"
NAMESPACE = "cmapi"
ISSUE = "#1061"
# docs/01, "Dashboards": the eight, in its order.
EIGHT = {
    "cmapi-service-health": "Service health",
    "cmapi-change-flow": "Change flow",
    "cmapi-approvals": "Approvals",
    "cmapi-capacity-placement": "Capacity and placement",
    "cmapi-namespace-efficiency": "Namespace efficiency",
    "cmapi-fleet-dependencies": "Fleet dependencies",
    "cmapi-access": "Access",
    "cmapi-system-resources": "System resources",
}
# What the platform exports, read through the hub's Thanos Querier (docs/01: "Two figures come from the platform rather than from
# cmapi"). Each from its primary source, read 2026-12-09.
PLATFORM = {
    # Prometheus, "Jobs and instances": "up{job="<job-name>", instance="<instance-id>"}: 1 if the instance is healthy".
    "up": "Prometheus",
    # kube-state-metrics, docs/metrics/workload/pod-metrics.md and deployment-metrics.md.
    "kube_pod_container_status_restarts_total": "kube-state-metrics",
    "kube_pod_container_status_last_terminated_reason": "kube-state-metrics",
    "kube_deployment_status_replicas_ready": "kube-state-metrics",
    "kube_deployment_spec_replicas": "kube-state-metrics",
    # Kubernetes metrics reference, kubelet (/metrics): "Number of used bytes in the volume", "Capacity in bytes of the volume".
    "kubelet_volume_stats_used_bytes": "kubelet",
    "kubelet_volume_stats_capacity_bytes": "kubelet",
}


def load(path: Path) -> list[dict]:
    return [d for d in yaml.safe_load_all(path.read_text()) if d]


def dashboards() -> list[dict]:
    return [d for d in load(DASHBOARDS) if d["kind"] == "PersesDashboard"]


def panels_in_order(config: dict) -> list[dict]:
    """The panels as the layouts place them: the order a person reads them, and the order of the Grafana source."""
    return [config["panels"][item["content"]["$ref"].rsplit("/", 1)[1]] for layout in config["layouts"] for item in layout["spec"]["items"]]


def queries(panel: dict) -> list[str]:
    return [q["spec"]["plugin"]["spec"]["query"] for q in panel["spec"].get("queries") or []]


def variable_matchers(config: dict) -> list[str]:
    return [m for v in config.get("variables") or [] for m in (v["spec"]["plugin"]["spec"].get("matchers") or [])]


# ------------------------------------------------------------------------------------------------- the objects and the CRD

def crd_schema(kind: str) -> dict:
    """The served version's openAPIV3Schema of the operator's CRD (perses-operator v0.4.0, what COO 1.5.3 runs), strict: an
    object with properties takes no other field, as the API server's strict field validation refuses an unknown field
    (`oc apply --validate=strict`; oc's own default is ignore, which drops the field silently)."""
    crd = next(d for d in load(CRDS / f"perses.dev_{kind.lower()}s.yaml") if d.get("kind") == "CustomResourceDefinition")
    version = next(v for v in crd["spec"]["versions"] if v["storage"])
    assert version["name"] == "v1alpha2" and not version.get("deprecated"), "the storage version moved: check the operator's CRD"

    def strict(node):
        if isinstance(node, dict):
            if "properties" in node and "additionalProperties" not in node and not node.get("x-kubernetes-preserve-unknown-fields"):
                node["additionalProperties"] = False
            for value in node.values():
                strict(value)
        elif isinstance(node, list):
            for value in node:
                strict(value)
        return node

    return strict(copy.deepcopy(version["schema"]["openAPIV3Schema"]))


def schema_errors(obj: dict) -> list[str]:
    validator = jsonschema.Draft7Validator(crd_schema(obj["kind"]))
    return sorted(f"{'/'.join(map(str, e.absolute_path))}: {e.message}" for e in validator.iter_errors(obj))


def test_the_eight_dashboards_and_their_datasource_are_in_the_instance_namespace():
    (ds,) = load(DATASOURCE)
    boards = dashboards()
    assert [d["metadata"]["name"] for d in boards] == list(EIGHT), "docs/01's eight, in its order"
    assert [d["spec"]["config"]["display"]["name"] for d in boards] == [f"cmapi: {title}" for title in EIGHT.values()]
    for obj in [ds, *boards]:
        assert obj["apiVersion"] == "perses.dev/v1alpha2"
        assert obj["metadata"]["namespace"] == NAMESPACE and obj["metadata"]["labels"] == {"app.kubernetes.io/part-of": "cmapi"}
    assert ds["kind"] == "PersesDatasource" and ds["spec"]["config"]["default"] is True
    plugin = ds["spec"]["config"]["plugin"]
    assert plugin["kind"] == "PrometheusDatasource" and plugin["spec"]["proxy"]["kind"] == "HTTPProxy"
    proxy = plugin["spec"]["proxy"]["spec"]
    assert proxy["url"] == "https://thanos-querier.openshift-monitoring.svc.cluster.local:9091"
    # perses-operator writes the client's TLS settings into a Perses secret named <name>-secret, which the proxy must name.
    assert proxy["secret"] == ds["metadata"]["name"] + "-secret"
    assert ds["spec"]["client"]["tls"] == {"enable": True, "caCert": {"type": "file", "certPath": "/ca/service-ca.crt"}}


def test_each_query_reads_the_namespace_default_datasource():
    """None names a datasource, so each reads the namespace's default: cmapi-thanos, before any global one."""
    for d in dashboards():
        for panel in d["spec"]["config"]["panels"].values():
            for q in panel["spec"].get("queries") or []:
                assert q["spec"]["plugin"]["spec"]["datasource"] == {"kind": "PrometheusDatasource"}, d["metadata"]["name"]


@pytest.mark.parametrize("path", [DATASOURCE, DASHBOARDS], ids=lambda p: p.name)
def test_each_object_is_valid_against_the_operators_crd(path):
    for obj in load(path):
        assert schema_errors(obj) == [], obj["metadata"]["name"]


@pytest.mark.parametrize("mutate,error", [
    pytest.param(lambda o: o["spec"]["config"].update(panelz={}), "Additional properties", id="an unknown field"),
    pytest.param(lambda o: o["spec"]["config"].pop("layouts"), "'layouts' is a required property", id="no layouts"),
    pytest.param(lambda o: o["spec"]["config"].update(duration="an hour"), "does not match", id="a duration Perses cannot read"),
    pytest.param(lambda o: next(iter(o["spec"]["config"]["panels"].values()))["spec"]["plugin"].pop("kind"),
                 "'kind' is a required property", id="a panel with no plugin kind"),
])
def test_the_crd_check_can_fail(mutate, error):
    obj = copy.deepcopy(dashboards()[0])
    mutate(obj)
    assert any(error in e for e in schema_errors(obj))


# ------------------------------------------------------------------------------------------------- each query's metrics

def exposition_names(family) -> set[str]:
    """The series names a family puts on /metrics (prometheus_client: a counter's samples end _total, a histogram's _bucket, _sum
    and _count), whether or not a label set has a sample yet."""
    by_type = {"counter": ["_total"], "histogram": ["_bucket", "_sum", "_count"], "summary": ["", "_sum", "_count"], "info": ["_info"]}
    return {family.name + suffix for suffix in by_type.get(family.type, [""])} | {s.name for s in family.samples}


@pytest.fixture(scope="module")
def exported(tmp_path_factory) -> set[str]:
    """Every series name cmapi's processes export. Each module declares its metrics at import, and a process loads its plugins by
    name at start (core/plugins.py), so every module of the package is imported: what any enabled plugin can add is here. Then
    the two collectors of core/kpi.py, read with cgroup files in the kernel's format so that each of their families is there."""
    for module in pkgutil.walk_packages(cmapi.__path__, "cmapi."):
        importlib.import_module(module.name)
    cgroup = tmp_path_factory.mktemp("cgroup")
    for name, text in {"memory.current": "1\n", "memory.max": "2\n", "cpu.max": "100000 100000\n",
                       "cpu.stat": "usage_usec 1\nnr_periods 2\nnr_throttled 1\nthrottled_usec 1\n"}.items():
        (cgroup / name).write_text(text)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(kpi_mod, "CGROUP", cgroup)
        families = [*REGISTRY.collect(), *kpi_mod.CgroupCollector().collect(), *kpi_mod.NamespacesCollector().collect()]
    return {name for family in families for name in exposition_names(family)}


SELECTOR = re.compile(r"([A-Za-z_:][A-Za-z0-9_:]*)\{([^}]*)\}")
KEYWORDS = {"and", "or", "unless", "bool", "offset", "by", "without", "on", "ignoring", "group_left", "group_right"}


def selectors(expr: str) -> list[tuple[str, str]]:
    """(metric, matchers) of each selector of a PromQL expression, and a failure for a metric named without matchers: each
    selector must name the instance's namespace, so it is written with braces."""
    rest = SELECTOR.sub(" S ", expr)
    rest = re.sub(r"\b(by|without|on|ignoring|group_left|group_right)\s*\([^)]*\)", " ", rest)
    rest = re.sub(r"\[[^\]]*\]", " ", rest)
    rest = re.sub(r'"[^"]*"', " ", rest)
    rest = re.sub(r"\b[A-Za-z_][A-Za-z0-9_]*\s*\(", "(", rest)       # functions and aggregations
    bare = [w for w in re.findall(r"\b[A-Za-z_:][A-Za-z0-9_:]*\b", rest) if w not in KEYWORDS and w != "S"]
    assert not bare, f"a metric with no selector, so no namespace: {bare} in {expr}"
    return SELECTOR.findall(expr)


def metrics_of(expr: str) -> list[str]:
    found = []
    for metric, matchers in selectors(expr):
        assert re.search(rf'(^|,)\s*namespace="{NAMESPACE}"\s*(,|$)', matchers), f"{metric} does not name namespace {NAMESPACE}: {expr}"
        found.append(metric)
    return found


@pytest.mark.parametrize("name", list(EIGHT))
def test_each_query_reads_a_metric_cmapi_or_the_platform_exports(name, exported):
    config = next(d for d in dashboards() if d["metadata"]["name"] == name)["spec"]["config"]
    exprs = [e for panel in config["panels"].values() for e in queries(panel)] + variable_matchers(config)
    assert exprs
    unknown = sorted({m for e in exprs for m in metrics_of(e)} - exported - set(PLATFORM))
    assert not unknown, f"{name} reads metrics nothing exports: {unknown}"


@pytest.mark.parametrize("expr,why", [
    pytest.param('sum(cmapi_db_connections{namespace="cmapi"})', "nothing exports", id="a designed metric that is not built"),
    pytest.param('sum(rate(cmapi_http_requests_total[5m]))', "no selector", id="a metric with no namespace"),
    pytest.param('sum(rate(cmapi_http_requests_total{status="500"}[5m]))', "does not name namespace", id="a selector of every instance"),
    pytest.param('cmapi_process_cpu_usage_seconds{namespace="cmapi"}', "nothing exports", id="a counter without _total"),
])
def test_the_metric_check_can_fail(expr, why, exported):
    with pytest.raises(AssertionError, match=why):
        unknown = set(metrics_of(expr)) - exported - set(PLATFORM)
        assert not unknown, f"nothing exports {unknown}"


def promtool() -> str:
    """promtool from PATH. Skipped without it; CMAPI_REQUIRE_PROMTOOL=1 (the service job, which installs the release by its
    SHA-256) fails instead."""
    found = shutil.which("promtool")
    if found is None:
        if os.environ.get("CMAPI_REQUIRE_PROMTOOL") == "1":
            pytest.fail("CMAPI_REQUIRE_PROMTOOL=1 and no promtool on PATH")
        pytest.skip("no promtool on PATH")
    return found


def test_the_error_share_is_0_under_healthy_traffic_and_absent_with_none(tmp_path):
    """A 5xx label set exists only once a process has answered one (prometheus_client creates a labelled child on its first
    inc), so a numerator with no 0 drew nothing for a healthy instance. The shipped query, evaluated by promtool: 0 under
    traffic with no error, nothing with no traffic (0/0 is not a share) or no series, and the share with errors."""
    board = next(d for d in dashboards() if d["metadata"]["name"] == "cmapi-service-health")
    panel = next(p for p in board["spec"]["config"]["panels"].values()
                 if p["spec"]["display"]["name"] == "Server errors (share of requests)")
    (expr,) = queries(panel)
    ok, err = ('cmapi_http_requests_total{namespace="cmapi", method="GET", route="/x", status="%s"}' % s for s in ("200", "503"))
    cases = [
        ("traffic, no 5xx yet", [(ok, "0+10x10")], [{"labels": "{}", "value": 0}]),
        ("no traffic since a 5xx", [(ok, "10+0x10"), (err, "1+0x10")], []),
        ("no series", [('up{namespace="cmapi"}', "1x10")], []),
        ("1 in 10 a 5xx", [(ok, "0+9x10"), (err, "0+1x10")], [{"labels": "{}", "value": 0.1}]),
    ]
    path = tmp_path / "error-share.yaml"
    path.write_text(yaml.safe_dump({"rule_files": [], "tests": [
        {"name": name, "interval": "1m", "input_series": [{"series": s, "values": v} for s, v in series],
         "promql_expr_test": [{"expr": expr, "eval_time": "10m", "exp_samples": expected}]}
        for name, series, expected in cases]}))
    done = subprocess.run([promtool(), "test", "rules", str(path)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, f"{expr}\n{done.stdout}{done.stderr}"


def test_the_metric_check_reads_what_the_code_exports(exported):
    """The oracle itself: the names it gives are the series names on /metrics."""
    assert {"cmapi_http_requests_total", "cmapi_http_request_duration_seconds_bucket", "cmapi_process_cpu_usage_seconds_total",
            "cmapi_namespaces", "cmapi_worker_last_loop_timestamp_seconds", "cmapi_placement_backtest_breaches"} <= exported
    assert not {"cmapi_http_requests_total_total", "cmapi_process_cpu_usage_seconds", "cmapi_db_connections"} & exported


# ------------------------------------------------------------------------------------------------- not built, and docs/17

def not_built(panel: dict) -> list[tuple[str, list[str]]]:
    """The figures a "Not built yet" panel lists: (figure, the metrics it names)."""
    text = panel["spec"]["plugin"]["spec"]["text"]
    return [(m.group(1), re.findall(r"`(cmapi_[a-z0-9_]+)`", m.group(2))) for m in re.finditer(r"^- ([^:\n]+): (.*)$", text, re.M)]


def test_a_panel_that_waits_for_a_metric_says_so_and_names_its_issue(exported):
    """A missing figure is a text panel, never a query that draws nothing or 0 (docs/01: unavailable is not zero). When the
    metric is built, the panel must become a query: a "not built" metric that cmapi exports fails here."""
    for d in dashboards():
        texts = [p for p in d["spec"]["config"]["panels"].values() if p["spec"]["plugin"]["kind"] == "Markdown"]
        assert len(texts) == 1, f"{d['metadata']['name']}: one Not built yet panel"
        (panel,) = texts
        assert panel["spec"]["display"]["name"] == "Not built yet" and ISSUE in panel["spec"]["plugin"]["spec"]["text"]
        items = not_built(panel)
        assert items, d["metadata"]["name"]
        built = sorted({m for _, metrics in items for m in metrics} & exported)
        assert not built, f"{d['metadata']['name']} lists as not built what cmapi exports: {built}"


def table() -> list[tuple[str, str, str, str]]:
    """docs/17's table, as the dashboards say it: dashboard, panel, metrics, status."""
    rows = []
    for d in dashboards():
        board = EIGHT[d["metadata"]["name"]]
        for panel in panels_in_order(d["spec"]["config"]):
            if panel["spec"]["plugin"]["kind"] == "Markdown":
                for figure, metrics in not_built(panel):
                    rows.append((board, figure, ", ".join(f"`{m}`" for m in metrics) or "no metric", f"not built ({ISSUE})"))
                continue
            metrics = list(dict.fromkeys(m for e in queries(panel) for m in metrics_of(e)))
            ours = [m for m in metrics if m not in PLATFORM]
            status = "built" if not set(metrics) & set(PLATFORM) else "platform" if not ours else "built and platform"
            rows.append((board, panel["spec"]["display"]["name"], ", ".join(f"`{m}`" for m in metrics), status))
    return rows


def documented() -> list[tuple[str, ...]]:
    section = DOC.read_text().split("\n## The dashboards\n", 1)
    assert len(section) == 2, "docs/17 has no section The dashboards"
    body = section[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| ([^|]+) \| ([^|]+) \| ([^|]+) \| ([^|]+) \|$", body, re.M)
    return [tuple(c.strip() for c in r) for r in rows if r[0].strip() not in ("Dashboard", "---")]


def test_docs_17_lists_each_panel_with_its_metric_and_status():
    want = table()
    expected = "\n".join(f"| {' | '.join(r)} |" for r in want)
    assert documented() == want, f"docs/17, The dashboards, should read:\n{expected}"


# ------------------------------------------------------------------------------------------------- the source and the chart

def grafana_panels(source: dict) -> list[dict]:
    return [p for panel in source["panels"] for p in (panel.get("panels", []) if panel["type"] == "row" else [panel])]


def test_the_plain_yaml_is_the_conversion_of_the_grafana_sources():
    """The same dashboards, panels, titles and queries, in the same order. CI's dashboards/convert.py --check proves the whole
    conversion against a Perses server; this keeps an edit of one side without the other out of the service suite too."""
    sources = [json.loads(p.read_text()) for p in sorted(SOURCES.glob("*.json"))]
    boards = dashboards()
    assert [s["uid"] for s in sources] == [d["metadata"]["name"] for d in boards]
    for source, board in zip(sources, boards):
        config = board["spec"]["config"]
        assert source["title"] == config["display"]["name"]
        converted = panels_in_order(config)
        assert [p["title"] for p in grafana_panels(source)] == [p["spec"]["display"]["name"] for p in converted]
        assert [[t["expr"] for t in p.get("targets", [])] for p in grafana_panels(source)] == [queries(p) for p in converted]


def converter():
    spec = importlib.util.spec_from_file_location("dashboards_convert", ROOT / "dashboards/convert.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeEngine:
    """podman as convert.py calls it: what each verb does is set per case, and every call is recorded."""

    def __init__(self, run=None, rm=0):
        self.calls, self.on_run, self.rm_code = [], run, rm

    def __call__(self, cmd, **_):
        self.calls.append(cmd[1])
        if cmd[1] == "run" and self.on_run:
            raise self.on_run
        code = self.rm_code if cmd[1] == "rm" else 0
        return subprocess.CompletedProcess(cmd, code, stdout="", stderr="no such engine state" if code else "")


@pytest.mark.parametrize("rm", [0, 125], ids=["removed", "the removal fails too"])
def test_the_converter_removes_a_container_whose_start_was_cut_short(monkeypatch, rm):
    """`run -d` can create the container and then be interrupted: the removal must follow it, as it follows a failed wait, and
    a removal that fails then must not hide the interruption."""
    convert = converter()
    engine = FakeEngine(run=KeyboardInterrupt(), rm=rm)
    monkeypatch.setattr(convert.subprocess, "run", engine)
    with pytest.raises(KeyboardInterrupt):
        with convert.Perses("podman"):
            pass
    assert engine.calls == ["pull", "run", "rm"]


def test_the_converter_fails_when_it_cannot_remove_its_container(monkeypatch):
    """A container left behind is a failure of the run, not a success with a leftover."""
    convert = converter()
    engine = FakeEngine(rm=125)
    monkeypatch.setattr(convert.subprocess, "run", engine)
    with pytest.raises(convert.ConversionError, match="rm -f"):
        with convert.Perses("podman"):
            pass
    assert engine.calls == ["pull", "run", "exec", "rm"]


def test_the_chart_renders_the_same_dashboards():
    """helm/cmapi-instance/files/dashboards/ holds each dashboard's spec.config, as templates/dashboards.yaml reads it
    (helm/tests/compare-plain.py renders the chart against the plain YAML)."""
    assert sorted(p.stem for p in CHART_FILES.glob("*.yaml")) == sorted(EIGHT)
    for d in dashboards():
        assert yaml.safe_load((CHART_FILES / f"{d['metadata']['name']}.yaml").read_text()) == d["spec"]["config"]
