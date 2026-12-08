"""Exercise the recurring job against stub Kubernetes APIs. No database, cluster or listening socket."""
import base64
import json
from math import ceil
import shutil
import subprocess
from copy import copy, deepcopy
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
import yaml

from cmapi.core.clients.kube import KubeClient
from cmapi.core.config import ConfigError, load_instance
from cmapi.core.registry import ClusterPolicy, ClusterRegistry, HubImportSource, READER_IDENTITY, load_policies

ROOT = Path(__file__).resolve().parents[3]
START = 1_800_000_000
RENEWAL_CASES = json.loads((ROOT / "deploy/tests/token-renewal-cases.json").read_text())


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def encoded(value):
    return base64.b64encode(value.encode()).decode()


def jwt(iat, exp, subject=READER_IDENTITY, signature="synthetic-signature"):
    body = json.dumps({"sub": subject, "iat": iat, "exp": exp}).encode()
    return "stub." + base64.urlsafe_b64encode(body).decode().rstrip("=") + "." + signature


@pytest.mark.parametrize("value,seconds", [("7d", 604800), ("168h", 604800), ("90m", 5400), ("600s", 600)])
def test_duration(value, seconds):
    from cmapi.core.cluster_tokens import duration_seconds
    assert duration_seconds(value) == seconds


@pytest.mark.parametrize("value", [1, True, "1", "1w", "-1h", "3.5h", "1 d", "2hours", None])
def test_duration_refusals(value):
    from cmapi.core.cluster_tokens import duration_seconds
    with pytest.raises(ValueError):
        duration_seconds(value)


@pytest.mark.parametrize("values", [
    *[pytest.param(case["values"], id=case["name"]) for case in RENEWAL_CASES if "error" in case],
    {"duration": "599s"}, {"duration": "1h", "renewBefore": "4m"},
    {"duration": "1h", "renewBefore": "1h"}, {"duration": "1h", "renewBefore": "30m"},
    {"renewBefore": "1h", "renewBeforePercentage": 20}, {"renewBeforePercentage": True},
    {"renewBeforePercentage": 0}, {"renewBeforePercentage": 100}, {"renewBeforePercentage": 50.5},
    {"unexpected": 1}, None,
])
@pytest.mark.parametrize("scope", ["instance", "cluster"])
def test_startup_refuses_invalid_policy(tmp_path, values, scope):
    config = tmp_path / "config"
    shutil.copytree(ROOT / "examples/local/config", config)
    if scope == "instance":
        path = config / "instance.yaml"
        raw = yaml.safe_load(path.read_text())
        raw["instance"]["clusterTokens"] = values
        path.write_text(yaml.safe_dump(raw))
        with pytest.raises(ConfigError, match="clusterTokens"):
            load_instance(config, config / "metadata-keys.yaml")
    else:
        path = config / "clusters.yaml"
        path.write_text(yaml.safe_dump({"clusters": {"TEST": {"environment": "rnd", "clusterTokens": values}}}))
        with pytest.raises(ConfigError, match="TEST.clusterTokens"):
            load_policies(path, {"rnd"})


def test_cluster_inheritance(tmp_path):
    from cmapi.core.cluster_tokens import TokenPolicy
    path = tmp_path / "clusters.yaml"
    path.write_text("clusters:\n  A1: {environment: rnd}\n  B1: {environment: rnd, clusterTokens: {renewBefore: 15m}}")
    policy = TokenPolicy().override({"duration": "1h", "renewBeforePercentage": 30})
    clusters = load_policies(path, {"rnd"}, policy)
    assert clusters["A1"].cluster_tokens == policy
    assert clusters["B1"].cluster_tokens.window(3600) == 900
    assert clusters["B1"].cluster_tokens.duration == 3600


class Endpoints:
    def __init__(self, tmp_path, monkeypatch, values, lifetime):
        from cmapi.core.cluster_tokens import TokenPolicy
        self.module = import_module("cmapi.jobs.token_renew")
        self.policy = TokenPolicy().override(values)
        self.defaults = TokenPolicy()
        self.lifetime = lifetime
        self.now = START
        self.old = jwt(START, START + lifetime)
        self.doc = {"metadata": {"name": "import-test", "resourceVersion": "1",
                                 "labels": {"cmapi.net/cluster-id": "TEST", "cmapi.net/secret-type": "cluster"},
                                 "annotations": {"cmapi.net/token-expires-at": stamp(START + lifetime),
                                                 "cmapi.net/managed-by": "cluster-baseline", "keep": "this"}},
                    "data": {"apiUrl": encoded("https://reader.invalid"), "token": encoded(self.old),
                             "extra": encoded("untouched"), "tlsServerName": encoded("cluster.invalid")}}
        self.requests, self.patches, self.grants = [], [], []
        self.trust_modes = []
        self.before_patch = None
        self.status = 201
        self.subject = READER_IDENTITY
        self.reported_skew = 0
        self.logs = Mock()
        self.hub_token = tmp_path / "hub-token"
        self.hub_token.write_text("fixture-hub-first")
        self.source = HubImportSource("https://hub.invalid", self.hub_token, tmp_path / "no-ca", "cmapi-imports")
        self.source.client.close()
        self.source.client = httpx.Client(base_url="https://hub.invalid", transport=httpx.MockTransport(self.hub))
        policy = ClusterPolicy("TEST", "rnd", "TEST", cluster_tokens=self.policy)
        self.registry = ClusterRegistry({"TEST": policy}, self.source, client_factory=self.client, start_caches=False)
        monkeypatch.setattr(self.module, "time", lambda: self.now)
        monkeypatch.setattr(self.module, "log", self.logs)

    def transport(self, req):
        assert req.extensions.get("sni_hostname") == "cluster.invalid"
        return self.spoke(req)

    def client(self, cid, url, token, trust, *, insecure):
        assert cid == "TEST" and url == "https://reader.invalid"
        assert trust.server_name == "cluster.invalid"
        assert insecure == (trust.source == "insecure")
        self.trust_modes.append(trust.source)
        client = KubeClient(cid, url, token, trust)
        client._client.close()
        client._client = httpx.Client(base_url=url, headers=client._client.headers, event_hooks=client._client.event_hooks,
                                      transport=httpx.MockTransport(self.transport))
        return client

    def spoke(self, req):
        assert req.method == "POST" and req.url.path == "/api/v1/namespaces/cmapi-system/serviceaccounts/cmapi-reader/token"
        assert req.headers["Authorization"] == "Bearer " + base64.b64decode(self.doc["data"]["token"]).decode()
        body = json.loads(req.content)
        assert body == {"apiVersion": "authentication.k8s.io/v1", "kind": "TokenRequest",
                        "spec": {"expirationSeconds": self.policy.duration}}
        self.requests.append(body)
        exp = self.now + self.lifetime
        token = jwt(self.now, exp, self.subject, f"synthetic-grant-{len(self.requests)}")
        self.grants.append(token)
        if self.status != 201:
            return httpx.Response(self.status, text=self.old + token)
        return httpx.Response(201, json={"status": {"token": token, "expirationTimestamp": stamp(exp + self.reported_skew)}})

    def hub(self, req):
        assert req.headers["Authorization"] == "Bearer " + self.hub_token.read_text()
        path = "/api/v1/namespaces/cmapi-imports/secrets"
        if req.method == "GET":
            assert req.url.path == path
            if req.url.params["labelSelector"] == "cmapi.net/secret-type=token-issuer":
                return httpx.Response(200, json={"items": []})     # the issuer imports of #24: none in these cases
            assert req.url.params["labelSelector"] == "cmapi.net/secret-type=cluster"
            return httpx.Response(200, json={"items": [self.doc]})
        assert req.method == "PATCH" and req.url.path == path + "/import-test"
        assert req.headers["content-type"] == "application/merge-patch+json"
        patch = json.loads(req.content)
        self.patches.append(patch)
        if self.before_patch:
            self.before_patch()
            self.before_patch = None
        meta = self.doc["metadata"]
        if meta["resourceVersion"] != patch["metadata"]["resourceVersion"]:
            return httpx.Response(409, text=self.old + self.grants[-1])
        self.doc["data"].update(patch["data"])
        meta["annotations"].update(patch["metadata"]["annotations"])
        meta["resourceVersion"] = str(int(meta["resourceVersion"]) + 1)
        return httpx.Response(200, json=self.doc)

    def scan(self):
        return self.module.renew_imports(self.registry, self.defaults)

    def no_credentials_logged(self):
        for call in self.logs.mock_calls:
            for token in [self.old, *self.grants]:
                assert token not in str(call) and encoded(token) not in str(call)


@pytest.fixture
def endpoints(tmp_path, monkeypatch):
    opened = []
    def make(values=None, lifetime=3600):
        api = Endpoints(tmp_path, monkeypatch, values or {}, lifetime)
        opened.append(api.source.client)
        return api
    yield make
    for client in opened:
        client.close()


@pytest.mark.parametrize("case", [pytest.param(case, id=case["name"]) for case in RENEWAL_CASES if "deadline" in case])
def test_renews_exactly_when_due(endpoints, case):
    from cmapi.core.cluster_tokens import ReaderGrant
    values, lifetime = case["values"], case["lifetime"]
    api = endpoints(values, lifetime)
    deadline = ReaderGrant(START, START + lifetime).renewal_time(api.policy)
    assert deadline - START == pytest.approx(case["deadline"])
    original = deepcopy(api.doc)
    api.now = ceil(deadline) - 1
    assert not api.scan() and not api.requests
    api.now += 1
    api.hub_token.write_text("fixture-hub-rotated")
    assert not api.scan()
    [patch] = api.patches
    token = encoded(api.grants[0])
    expiry = stamp(api.now + lifetime)
    assert patch == {"metadata": {"resourceVersion": "1", "annotations": {"cmapi.net/token-expires-at": expiry}},
                     "data": {"token": token}}
    original["metadata"]["resourceVersion"] = "2"
    original["metadata"]["annotations"]["cmapi.net/token-expires-at"] = expiry
    original["data"]["token"] = token
    assert api.doc == original
    api.logs.info.assert_called_with("cluster_token_renewed", cluster_id="TEST", identity=READER_IDENTITY, expires_at=expiry)
    assert not api.scan() and len(api.requests) == 1
    assert api.trust_modes == ["trusted"]
    api.no_credentials_logged()


@pytest.mark.parametrize("failure", ["issuer", "subject", "expiry", "expired", "insecure"])
def test_failure_preserves_import(endpoints, failure):
    api = endpoints()
    api.now += 3000
    if failure == "issuer":
        api.status = 403
    elif failure == "subject":
        api.subject = "system:serviceaccount:cmapi-system:other"
    elif failure == "expiry":
        api.reported_skew = 1
    elif failure == "insecure":
        api.doc["data"]["insecure"] = encoded("true")
    else:
        api.now = START + api.lifetime
    original = deepcopy(api.doc)
    from cmapi.core.observability import CLUSTER_TOKEN_RENEWALS
    failures = CLUSTER_TOKEN_RENEWALS.labels("TEST", "failure")
    before = failures._value.get()
    assert api.scan() and not api.patches and api.doc == original
    assert failures._value.get() == before + 1
    assert api.logs.warning.call_args.args == ("cluster_token_renew_failed",)
    if failure in ("expired", "insecure"):
        assert not api.requests
    api.no_credentials_logged()


@pytest.mark.parametrize("manual", [True, False], ids=["manual-renewal", "metadata-update"])
def test_conflict_discards_grant_and_rereads(endpoints, manual):
    api = endpoints()
    api.now += 3000
    replacement = jwt(api.now, api.now + 3600, signature="manual")
    def concurrent_write():
        meta = api.doc["metadata"]
        meta["resourceVersion"] = "2"
        meta["annotations"]["other-writer"] = "preserved"
        if manual:
            meta["annotations"]["cmapi.net/token-expires-at"] = stamp(api.now + 3600)
            api.doc["data"]["token"] = encoded(replacement)
    api.before_patch = concurrent_write
    assert api.scan()
    assert api.logs.warning.call_args.kwargs["http_status"] == 409
    assert not api.scan()
    assert api.doc["metadata"]["annotations"]["other-writer"] == "preserved"
    assert api.doc["data"]["token"] != encoded(api.grants[0])
    if manual:
        assert len(api.patches) == 1 and api.doc["data"]["token"] == encoded(replacement)
    else:
        assert api.patches[1]["metadata"]["resourceVersion"] == "2"
        assert api.doc["data"]["token"] == encoded(api.grants[1])
    api.no_credentials_logged()


def test_legacy_and_external_imports(endpoints):
    api = endpoints()
    api.now += 3000
    ann = api.doc["metadata"]["annotations"]
    expiry = ann.pop("cmapi.net/token-expires-at")
    ann.pop("cmapi.net/managed-by")
    assert not api.scan() and not api.requests
    api.logs.info.assert_called_once_with("cluster_token_renew_skipped", cluster_id="TEST", reason="missing expiry annotation")
    ann.update({"cmapi.net/token-expires-at": expiry, "cmapi.net/managed-by": "other"})
    assert not api.scan() and not api.requests and not api.patches


@pytest.mark.parametrize("label", ["ocp-gf1", "OCP-GF1", "OCP.GF1"])
def test_an_import_whose_label_is_no_cluster_id_is_never_renewed(endpoints, label):
    """#891, review of PR #1031: the registry refuses such an import before any client is made, and renewal, which lists the
    hub on its own, must not send its token either. The import is otherwise renewable: due, baseline-managed, a valid grant."""
    api = endpoints()
    api.doc["metadata"]["labels"]["cmapi.net/cluster-id"] = label
    built = []
    api.registry.client_factory = lambda cid, *args, **kwargs: built.append(cid)
    api.now += 3000                                                 # due, as in test_failure_preserves_import
    assert api.scan() is False
    assert built == [] and not api.requests and not api.patches
    api.logs.info.assert_called_once_with("cluster_token_renew_skipped", cluster_id=label, reason="label is no cluster ID")


def test_renewal_dispatch_requires_a_cluster_id_for_both_identities(monkeypatch):
    """Both dispatch sites, the reader's and the token issuer's (#24), skip a label that is no cluster ID, and still renew a
    cluster ID beside it: the issuer over its cluster's one reader import (reviewer 1's test, PR #1031)."""
    from unittest.mock import call

    from cmapi.core.cluster_tokens import TokenPolicy

    job = import_module("cmapi.jobs.token_renew")

    def item(cid, name):
        return {"name": name, "labels": {"cmapi.net/cluster-id": cid},
                "annotations": {"cmapi.net/managed-by": "cluster-baseline", "cmapi.net/token-expires-at": "2030-01-01T00:00:00Z"}}

    source = Mock(spec=HubImportSource)
    reader, issuer = item("CRC", "valid-reader"), item("CRC", "valid-issuer")
    source.list.return_value = [item("ocp-gf1", "refused-reader"), reader]
    source.issuer_imports.return_value = [item("ocp-gf1", "refused-issuer"), issuer]
    reg, defaults = SimpleNamespace(source=source), TokenPolicy()
    renew = Mock()
    monkeypatch.setattr(job, "_renew", renew)
    assert job.renew_imports(reg, defaults) is False
    assert renew.call_args_list == [call(reg, source, "CRC", reader, defaults),
                                    call(reg, source, "CRC", issuer, defaults, account=job.ISSUER, connection=reader)]


def test_recurring_job_backs_off_and_recovers(endpoints, monkeypatch):
    from cmapi.jobs import HANDLERS, RECURRING
    api = endpoints()
    api.now += 3000
    ctx = SimpleNamespace(registry=api.registry, cfg=SimpleNamespace(cluster_tokens=api.defaults))
    repo = Mock()
    monkeypatch.setattr(api.module, "JobRepo", lambda session: repo)
    job = SimpleNamespace(attempts=1)
    api.status = 503
    for attempt, delay in enumerate([5, 10, 20, 40, 60, 60], 1):
        job.attempts = attempt
        HANDLERS["token_renew"](ctx, None, job)
        assert repo.retry.call_args.args[2] == delay
    api.status = 201
    HANDLERS["token_renew"](ctx, None, job)
    repo.done.assert_called_once_with(job)
    repo.enqueue.assert_called_once_with("token_renew", delay=60, payload={"every": 60})
    assert RECURRING["token_renew"] == 60
    api.no_credentials_logged()


@pytest.mark.parametrize("mode", ["insecure", "caData"])
def test_request_uses_cluster_trust(endpoints, mode):
    from test_crc_reader_import_398 import CA
    api = endpoints()
    api.now += 3000
    if mode == "insecure":
        api.registry.insecure_environments = {"rnd"}
        api.doc["data"]["insecure"] = encoded("true")
    else:
        api.doc["data"]["caData"] = encoded(CA)
    assert not api.scan() and len(api.patches) == 1
    assert api.trust_modes == [mode]


def test_expiry_alert_uses_actual_grant(endpoints):
    from cmapi.core.observability import CLUSTER_TOKEN_EXPIRY, CLUSTER_TOKEN_LIFETIME
    api = endpoints()
    # A certificate/connection problem must not suppress the expiry alert.
    api.doc["data"]["apiUrl"] = encoded("http://invalid")
    api.registry.refresh()
    assert CLUSTER_TOKEN_LIFETIME.labels("TEST")._value.get() == 3600
    assert CLUSTER_TOKEN_EXPIRY.labels("TEST")._value.get() is not None
    del api.doc["metadata"]["annotations"]["cmapi.net/token-expires-at"]
    api.registry.refresh()
    assert not [s for m in CLUSTER_TOKEN_LIFETIME.collect() for s in m.samples if s.labels == {"cluster_id": "TEST"}]


def test_manifests_scope_the_grants_and_render_the_policy():
    chart = ROOT / "deploy/helm/cmapi"
    digest = "sha256:" + "a" * 64
    proc = subprocess.run(["helm", "template", "cmapi", str(chart), "-n", "cmapi", "-f", str(ROOT / "deploy/environments/crc.yaml"),
                           "--set", f"cmapi.digest={digest}", "--set", f"cmapi_portal.digest={digest}", "--set", "trustedCA.certificates=fixture",
                           "--set", "reader.installRenewalRole=true", "--set", "instance.clusterTokens.duration=1h",
                           "--set", "instance.clusterTokens.renewBefore=10m",
                           "--set", "clusters.CRC.clusterTokens.renewBeforePercentage=30"],
                          check=True, capture_output=True, text=True)
    chart_docs = [doc for doc in yaml.safe_load_all(proc.stdout) if doc]

    def load(path):
        return list(yaml.safe_load_all((ROOT / path).read_text()))

    for docs in (chart_docs, load("deploy/manifests/environments/crc/reader/00-cmapi-reader.yaml"),
                 load("deploy/kind-import/reader.yaml"), load("examples/baseline/cmapi-reader-rbac.yaml")):
        role, binding = [d for d in docs if d["metadata"]["name"] == "cmapi-reader-renew"]
        assert role["metadata"]["namespace"] == binding["metadata"]["namespace"] == "cmapi-system"
        assert role["rules"] == [{"apiGroups": [""], "resourceNames": ["cmapi-reader"],
                                  "resources": ["serviceaccounts/token"], "verbs": ["create"]}]
        assert binding["roleRef"]["kind"] == "Role" and binding["roleRef"]["name"] == "cmapi-reader-renew"
        assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "cmapi-reader", "namespace": "cmapi-system"}]
    for docs in (chart_docs, load("deploy/manifests/components/cmapi/10-imports-reader.yaml")):
        role, binding = [d for d in docs if d["metadata"]["name"] == "cmapi-imports-renewer"]
        assert role["metadata"]["namespace"] == binding["metadata"]["namespace"] == "cmapi-imports"
        assert role["rules"] == [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["patch"]}]
        assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "cmapi-worker", "namespace": "cmapi"}]
    for docs in (chart_docs, load("deploy/manifests/environments/crc/50-monitoring.yaml")):
        rule = next(doc for doc in docs if doc["kind"] == "PrometheusRule")
        alert = next(r for g in rule["spec"]["groups"] for r in g["rules"] if r.get("alert") == "CmapiClusterTokenExpiring")
        assert " ".join(alert["expr"].split()) == ('cmapi_cluster_token_expiry_seconds{namespace="cmapi"} <= '
                                                   '0.1 * cmapi_cluster_token_lifetime_seconds{namespace="cmapi"}')
    config = next(doc["data"] for doc in chart_docs if doc["kind"] == "ConfigMap" and "instance.yaml" in doc["data"])
    assert yaml.safe_load(config["instance.yaml"])["instance"]["clusterTokens"] == {"duration": "1h", "renewBefore": "10m"}
    assert yaml.safe_load(config["clusters.yaml"])["clusters"]["CRC"]["clusterTokens"] == {"renewBeforePercentage": 30}


def test_unreadable_claims_do_not_interrupt_registry_discovery(endpoints, monkeypatch):
    from cmapi.core import cluster_tokens
    api = endpoints()
    api.doc["data"]["apiUrl"] = encoded("http://invalid")
    # Simulate the JSON decoder's depth limit without constructing a pathological document.
    decoder = Mock(side_effect=RecursionError)
    monkeypatch.setattr(cluster_tokens, "json", SimpleNamespace(loads=decoder))
    api.registry.refresh()
    assert api.registry.get("TEST").status == "invalid-secret"
    decoder.assert_called_once()


@pytest.mark.parametrize("failure", ["timestamp", "spoke-header", "hub-header", "transport", "hub-transport"])
def test_credential_responses_have_private_diagnostics(endpoints, monkeypatch, failure):
    api = endpoints()
    api.now += 3000
    marker = "private-fixture-value"
    original = api.spoke

    def response(req):
        if failure == "timestamp":
            body = original(req).json()
            body["status"]["expirationTimestamp"] = marker
            return httpx.Response(201, json=body)
        if failure in ("transport", "hub-transport"):
            raise httpx.ReadError(marker)
        return httpx.Response(200, content=b"invalid JSON", headers={"Content-Type": marker})

    if failure.startswith("hub-"):
        monkeypatch.setattr(api.source.client, "request", lambda *a, **kw: response(None))
    else:
        monkeypatch.setattr(api, "spoke", response)
    with pytest.raises((ValueError, RuntimeError)) as error:
        secret = api.source.list()[0]
        api.module._renew(api.registry, api.source, "TEST", secret, api.defaults)
    diagnostic = error.value
    while diagnostic is not None:
        assert marker not in str(diagnostic)
        diagnostic = diagnostic.__cause__ or diagnostic.__context__
    assert not api.patches


def test_two_scans_and_relist_share_a_versioned_import(endpoints, monkeypatch):
    api = endpoints()
    api.now += 3000
    monkeypatch.setattr(api.registry, "_probe", lambda client, trust: ("connected", [], "fixture"))

    def other_worker_and_relist():
        api.before_patch = None
        api.registry.refresh()
        # Each replica has its own registry and HTTP client. Only the simulated API servers share state.
        with httpx.Client(base_url="https://hub.invalid", transport=httpx.MockTransport(api.hub)) as hub_client:
            source = copy(api.source)
            source.client = hub_client
            replica = ClusterRegistry(api.registry.policies, source, client_factory=api.client, start_caches=False)
            assert not api.module.renew_imports(replica, api.defaults)
        api.registry.refresh()

    api.before_patch = other_worker_and_relist
    try:
        assert api.scan()  # the first worker lost the version race
        assert len(api.grants) == 2
        assert [p["metadata"]["resourceVersion"] for p in api.patches] == ["1", "1"]
        assert api.doc["data"]["token"] == encoded(api.grants[1])
        assert api.registry.get("TEST").client._client.headers["Authorization"] == "Bearer " + api.grants[1]
        assert not api.scan() and len(api.patches) == 2
    finally:
        api.registry.stop()


def test_managed_namespace_binding_cannot_expand_the_readers_token_grant():
    """The reader never issues a workload's token (#398's F2, kept by #24): the reserved cmapi-token-issuer, which folders
    delivered before #24 bind to the reader, stays empty, and the issuer's grant goes to the issuer's own ServiceAccount."""
    docs = list(yaml.safe_load_all((ROOT / "examples/baseline/cmapi-reader-rbac.yaml").read_text()))
    issuer_docs = list(yaml.safe_load_all((ROOT / "examples/baseline/cmapi-issuer-rbac.yaml").read_text()))
    binding = yaml.safe_load((ROOT / "examples/cluster-configs/clusters/OCP_GF15/namespaces/payments-dev/"
                             "token-issuer-rolebinding.yaml").read_text())
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "cmapi-issuer", "namespace": "cmapi-system"}]
    assert binding["roleRef"] == {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "cmapi-issuer"}
    reserved = next(d for d in docs if d["kind"] == "ClusterRole" and d["metadata"]["name"] == "cmapi-token-issuer")
    assert reserved["rules"] == []  # The reserved plugin binding grants no access in a workload namespace.
    issuer = next(d for d in issuer_docs if d["kind"] == "ClusterRole" and d["metadata"]["name"] == "cmapi-issuer")
    assert issuer["rules"] == [{"apiGroups": [""], "resources": ["serviceaccounts/token"], "verbs": ["create"]}]
    assert not any(d["kind"] == "ClusterRoleBinding" for d in issuer_docs)  # never cluster-wide
    reader = {"kind": "ServiceAccount", "name": "cmapi-reader", "namespace": "cmapi-system"}
    assert not any(reader in (d.get("subjects") or []) and d["roleRef"]["name"].startswith("cmapi-issuer")
                   for d in docs + issuer_docs if d["kind"] in ("RoleBinding", "ClusterRoleBinding"))


def test_documented_baseline_installs_renewal_and_keeps_recovery_commands():
    design = (ROOT / "docs/02-technical-design-v2.md").read_text()
    crc = (ROOT / "docs/13-crc-deployment.md").read_text()
    block = design.split("**What the baseline creates on every cluster.", 1)[1].split("```yaml", 1)[1].split("```", 1)[0]
    def renewal_objects(source):
        return [d for d in yaml.safe_load_all(source) if d and d["metadata"]["name"] == "cmapi-reader-renew"]
    baseline = renewal_objects((ROOT / "examples/baseline/cmapi-reader-rbac.yaml").read_text())
    assert len(baseline) == 2
    assert renewal_objects(block) == baseline
    assert "cmapi is read-only on the hub" not in design
    for guide in (design, crc):
        assert all(term in guide for term in ("deploy/crc-reader-import.sh", "deploy/kind-import/up.sh <checkout>",
                                              "cluster_token_renew_failed", "CmapiClusterTokenExpiring"))


@pytest.mark.parametrize("before", ["24h", "3599s"])
def test_shorter_grant_uses_20_percent_instead_of_absolute_window(endpoints, before):
    api = endpoints({"duration": "7d", "renewBefore": before}, lifetime=3600)
    api.now += 60
    assert not api.scan() and not api.requests
    api.now = START + 2879
    assert not api.scan() and not api.requests
    api.now += 1
    assert not api.scan() and len(api.patches) == 1
    api.now += 60
    assert not api.scan() and len(api.requests) == 1


@pytest.mark.parametrize("mode,success", [
    ("caData", True), ("trusted", True), ("wrong-ca", False), ("wrong-name", False),
    ("insecure-allowed", True), ("insecure-denied", False),
])
def test_renewal_post_negotiates_cluster_tls(endpoints, tmp_path, monkeypatch, mode, success):
    import http.client
    import socket
    import ssl
    from concurrent.futures import ThreadPoolExecutor

    import httpcore
    from cryptography import x509
    from httpcore._backends.sync import SyncStream
    from test_cluster_trust_434 import CA

    api = endpoints()
    api.now += 3000
    api.registry.client_factory = KubeClient
    monkeypatch.setenv("NO_PROXY", "*")
    authority = CA(tmp_path, "issuer")
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(*authority.server_files(tmp_path, [x509.DNSName("cluster.invalid")]))
    server_names = []
    server.set_servername_callback(lambda sock, name, ctx: server_names.append(name))

    data = api.doc["data"]
    if mode in ("caData", "wrong-name"):
        data["caData"] = encoded(authority.pem)
    elif mode == "trusted":
        api.registry.trusted_ca_file = str(authority.path)
    elif mode == "wrong-ca":
        api.registry.trusted_ca_file = str(authority.path)
        data["caData"] = encoded(CA(tmp_path, "unrelated").pem)
    else:
        data["insecure"] = encoded("true")
        if mode == "insecure-allowed":
            api.registry.insecure_environments = {"rnd"}
    if mode == "wrong-name":
        data["tlsServerName"] = encoded("another.invalid")

    posts = []
    def serve(peer):
        with peer:
            try:
                conn = server.wrap_socket(peer, server_side=True)
            except ssl.SSLError:
                return  # the client rejected the certificate
            with conn, conn.makefile("rb") as stream:
                method, path, _ = stream.readline().decode().split()
                headers = http.client.parse_headers(stream)
                body = stream.read(int(headers["Content-Length"]))
                request = httpx.Request(method, "https://reader.invalid" + path, headers=headers.items(), content=body)
                response = api.spoke(request)
                posts.append(path)
                conn.sendall(b"HTTP/1.1 201 Created\r\nConnection: close\r\nContent-Length: "
                             + str(len(response.content)).encode() + b"\r\n\r\n" + response.content)

    # Replace only TCP dialing. httpcore negotiates TLS using the production context and SNI.
    with ThreadPoolExecutor(max_workers=1) as executor:
        connections = []
        def connect(backend, host, port, **kwargs):
            assert (host, port) == ("reader.invalid", 443)
            client, peer = socket.socketpair()
            peer.settimeout(5)
            connections.append(executor.submit(serve, peer))
            return SyncStream(client)

        monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect)
        failed = api.scan()
        for connection in connections:
            connection.result(timeout=6)
    assert failed is (not success), api.logs.mock_calls
    expected_name = "another.invalid" if mode == "wrong-name" else "cluster.invalid"
    assert server_names == ([] if mode == "insecure-denied" else [expected_name])
    assert len(posts) == len(api.patches) == int(success)


def test_short_default_grant_uses_the_documented_ten_minute_floor(endpoints):
    api = endpoints(lifetime=1200)
    api.now += 599
    assert not api.scan() and not api.requests
    api.now += 1
    assert not api.scan() and len(api.patches) == 1
    for guide in ("docs/02-technical-design-v2.md", "docs/13-crc-deployment.md"):
        text = (ROOT / guide).read_text()
        assert "at least ten minutes before expiry" in text


def test_public_renewal_events_and_metrics_exclude_credentials(endpoints, monkeypatch):
    from io import StringIO

    import structlog
    from prometheus_client import generate_latest

    api = endpoints()
    api.now += 3000
    output = StringIO()
    logger = structlog.wrap_logger(structlog.PrintLogger(file=output), processors=[structlog.processors.JSONRenderer()])
    monkeypatch.setattr(api.module, "log", logger)
    api.status = 403
    assert api.scan()
    api.status = 201
    assert not api.scan()

    events = [json.loads(line) for line in output.getvalue().splitlines()]
    assert [e["event"] for e in events] == ["cluster_token_renew_failed", "cluster_token_renewed"]
    metrics = generate_latest().decode()
    assert 'cmapi_cluster_token_renewals_total{cluster_id="TEST",outcome="success"}' in metrics
    for credential in [api.old, *api.grants, api.hub_token.read_text()]:
        assert credential not in output.getvalue() + metrics
        assert encoded(credential) not in output.getvalue() + metrics


def test_relist_keeps_legacy_reader_connected_during_renewal_scan(endpoints, monkeypatch):
    api = endpoints()
    api.doc["metadata"].pop("annotations")
    api.doc["data"]["token"] = encoded("legacy-fixture")
    responses = {"/version": {"gitVersion": "fixture"},
                 "/apis/user.openshift.io/v1/users/~": {"metadata": {"name": READER_IDENTITY}},
                 "/api/v1/namespaces": {"items": []}}
    checked = []
    def probe(req):
        assert req.method == "GET" and req.headers["Authorization"] == "Bearer legacy-fixture"
        checked.append(req.url.path)
        return httpx.Response(200, json=responses[req.url.path])

    monkeypatch.setattr(api, "spoke", probe)
    try:
        api.registry.refresh()
        assert api.registry.get("TEST").status == "connected"
        assert checked == list(responses)
        assert not api.scan() and not api.patches
        assert api.doc["data"]["token"] == encoded("legacy-fixture")
        api.logs.info.assert_called_once_with("cluster_token_renew_skipped", cluster_id="TEST", reason="missing expiry annotation")
    finally:
        api.registry.stop()


@pytest.mark.parametrize("ahead,renewed", [(2, True), (60, True), (61, False)])
def test_cluster_clock_ahead_of_the_worker_still_renews(endpoints, ahead, renewed):
    """A cluster whose clock runs ahead stamps `iat` after the worker's own time (F-fable-1)."""
    api = endpoints()
    api.now += 3000
    issue = api.spoke
    def issue_on_cluster_clock(req):
        api.now += ahead
        try:
            return issue(req)
        finally:
            api.now -= ahead
    api.spoke = issue_on_cluster_clock
    assert api.scan() is not renewed
    assert len(api.patches) == (1 if renewed else 0)
    if renewed:
        assert api.doc["data"]["token"] == encoded(api.grants[0])
    api.no_credentials_logged()


def test_a_due_issuer_import_is_not_renewed_over_unverified_tls(monkeypatch):
    """#24's boundary review, finding E: the issuer's credential, old and new, never crosses a connection that authenticates
    no server, though instance.clusterTLS lets the cluster's environment be read that way. No client is built."""
    from cmapi.core.clients.trust import Trust
    job = import_module("cmapi.jobs.token_renew")
    registry, source = Mock(), Mock()
    registry.policies = {}
    registry.import_trust.return_value = (Trust("insecure"), [])
    grant = Mock(issued=0, expires=200)
    grant.renewal_time.return_value = 50
    monkeypatch.setattr(job.ReaderGrant, "parse", lambda *args: grant)
    monkeypatch.setattr(job, "time", lambda: 100)
    secret = {"resourceVersion": "1", "name": "fixture", "data": {"token": "placeholder"},
              "annotations": {"cmapi.net/token-expires-at": "1970-01-01T00:03:20Z"}}
    connection = {"data": {"apiUrl": "https://cluster.invalid"}}
    with pytest.raises(job.RenewalError, match="verified cluster TLS"):
        job._renew(registry, source, "fixture", secret, Mock(), account=job.ISSUER, connection=connection)
    registry.client_factory.assert_not_called()
    source.patch_token.assert_not_called()
    # The reader's renewal keeps the mode its environment allows: the same call for the reader builds its client.
    registry.client_factory.return_value.request_token.side_effect = job.RenewalError("stop here")
    with pytest.raises(job.RenewalError, match="stop here"):
        job._renew(registry, source, "fixture", secret, Mock(), connection={**secret, "data": {**secret["data"], **connection["data"]}})
    registry.client_factory.assert_called_once()
