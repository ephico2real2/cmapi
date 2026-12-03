"""Story #15, the first acceptance criterion: all six documented import checks pass before a credential is accepted, and a
rejection names the failed check without exposing the credential.

docs/02, "Cluster connections and auto-import": 1 discover, 2 parse, 3 TLS mode, 4 connect, 5 identity, 6 capability. One import
Secret for each way a check refuses, each with its own token, through the real ClusterRegistry and the API's three cluster reads
(GET /api/v1/clusters, /clusters/{id} and /clusters/{id}/health). A cluster whose checks all pass is the only one read."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import AUDIENCE, DB_URL, ISSUER, UNLIMITED, FakeGit, FakeKube, FakeValidator
from fastapi.testclient import TestClient

from cmapi.core.auth import Authenticator, Jwks
from cmapi.core.clients.kube import ClusterUnreachable, KubeError
from cmapi.core.context import build_context
from cmapi.core.ratelimit import RateLimiter
from cmapi.core.registry import ImportSource
from cmapi.main import create_app
from cmapi.settings import Settings

VIEWER = dict(roles=["cmapi-viewer"], groups=["/cmapi/app-cmapi-rbac-viewer"])


def token(cid: str) -> str:
    return f"eyJhbGciOiJSUzI1NiJ9.secret-reader-token-of-{cid.lower()}.0123456789abcdef"


def secret(cid: str, name: str | None = None, **data: str) -> dict:
    base = {"apiUrl": f"https://{cid.lower().replace('_', '-')}.example:6443", "token": token(cid)}
    return {"name": name or f"cmapi-cluster-{cid.lower().replace('_', '-')}",
            "labels": {"cmapi.net/secret-type": "cluster", "cmapi.net/cluster-id": cid}, "annotations": {},
            "data": {k: v for k, v in {**base, **data}.items() if v is not None}}


class Imports(ImportSource):
    """Each check's refusal, one Secret (two for the duplicate) per cluster."""

    def list(self):
        return [secret("C_DUP", "cmapi-cluster-c-dup-a"), secret("C_DUP", "cmapi-cluster-c-dup-b"),  # 1 discover
                secret("C_PARSE", token=None),                                                       # 2 parse
                secret("C_USERINFO", apiUrl="https://reader:hunter2-password@c.example:6443"),       # 2 parse
                secret("C_TLS", insecure="true"),                                                    # 3 TLS mode
                secret("C_CONNECT"), secret("C_AUTH"),                                               # 4 connect
                secret("C_IDENTITY"),                                                                # 5 identity
                secret("C_CAPABILITY"),                                                              # 6 capability
                secret("C_OK")]


def clients() -> dict[str, FakeKube]:
    """A FakeKube per cluster, each failing at its check. The errors echo the token, as a proxy that echoes the request can."""
    kubes = {cid: FakeKube(cluster_id=cid) for cid in ("C_CONNECT", "C_AUTH", "C_IDENTITY", "C_CAPABILITY", "C_OK")}

    def unreachable():
        raise ClusterUnreachable(f"C_CONNECT: ConnectError: proxy refused Authorization: Bearer {token('C_CONNECT')}")

    def refused():
        raise KubeError(401, "/version", f'{{"message":"Unauthorized","token":"{token("C_AUTH")}"}}')

    kubes["C_CONNECT"].version = unreachable
    kubes["C_AUTH"].version = refused
    kubes["C_IDENTITY"].identity = "system:serviceaccount:kube-system:default"
    kubes["C_CAPABILITY"].forbidden_kinds = {"Namespace"}
    return kubes


# Each refused cluster: (the check, its status, a part of its finding).
REFUSED = {
    "C_DUP": ("1 discover", "invalid-secret", "duplicate cluster ID in ['cmapi-cluster-c-dup-a', 'cmapi-cluster-c-dup-b']"),
    "C_PARSE": ("2 parse", "invalid-secret", "missing field token"),
    "C_USERINFO": ("2 parse", "invalid-secret", "userinfo in apiUrl"),
    "C_TLS": ("3 TLS mode", "invalid-secret", "insecure is not allowed for environment <none>"),
    "C_CONNECT": ("4 connect", "unreachable", "ConnectError"),
    "C_AUTH": ("4 connect", "auth_failed", "401 on /version"),
    "C_IDENTITY": ("5 identity", "wrong-identity", "token is system:serviceaccount:kube-system:default"),
    "C_CAPABILITY": ("6 capability", "forbidden", "missing grant: list namespaces"),
}


@pytest.fixture
def imported(test_config: Path, fresh_db, keys, monkeypatch):
    kubes = clients()
    monkeypatch.setenv("CMAPI_DATABASE_URL", DB_URL)
    s = Settings(config_dir=test_config, database_url=DB_URL, git_provider="gitea", git_url="https://git.test/api/v1",
                 git_token="t", cursor_key="k", link_key="l", metrics_port=0, imports_dir=None,
                 kube_token_file=Path("/nonexistent"), kube_ca_file=Path("/nonexistent"))
    import cmapi.core.context as context_mod
    monkeypatch.setattr(context_mod, "make_provider", lambda *a, **k: FakeGit())
    monkeypatch.setattr(context_mod, "CliValidator", lambda *a, **k: FakeValidator())
    ctx = build_context(s, start_registry=False, import_source=Imports())
    built: list[str] = []

    def factory(cid, *a, **k):
        built.append(cid)
        return kubes[cid]
    ctx.registry.client_factory = factory
    ctx.registry.start_caches = False
    ctx.registry.refresh()
    ctx.auth = Authenticator(ISSUER, AUDIENCE, Jwks(ISSUER, "https://keycloak.test/certs", fetch=lambda url: [keys.jwk]))
    ctx.limiter = RateLimiter(limits=dict(UNLIMITED))
    try:
        with TestClient(create_app(s, ctx)) as client:
            yield client, ctx, built
    finally:
        ctx.registry.stop()


def test_each_check_refuses_with_its_finding_and_never_the_credential(capsys, imported, keys):
    client, ctx, built = imported
    head = {"Authorization": f"Bearer {keys.token('vera', **VIEWER)}"}
    listed = client.get("/api/v1/clusters", headers=head)
    assert listed.status_code == 200
    views = {v["clusterId"]: v for v in listed.json()["items"]}
    texts = [listed.text]
    for cid, (check, status, finding) in REFUSED.items():
        one = client.get(f"/api/v1/clusters/{cid}", headers=head)
        health = client.get(f"/api/v1/clusters/{cid}/health", headers=head)
        texts += [one.text, health.text]
        assert one.json() == views[cid]
        assert views[cid]["status"] == status, (check, views[cid])
        assert any(finding in f for f in views[cid]["findings"]), (check, views[cid]["findings"])
        assert all(d["fix"] for d in views[cid]["findingDetails"]), check
        assert health.json()["healthy"] is False and health.json()["watches"] == [], check
        r = client.get(f"/api/v1/clusters/{cid}/clusterroles", headers=head)
        texts.append(r.text)
        assert r.status_code == 503 and r.json()["code"] == "cluster-unreachable", "a refused cluster is never read"
    assert views["C_OK"]["status"] == "connected" and views["C_OK"]["findings"] == []
    # The parse and TLS refusals come before any client: their token is never sent anywhere.
    assert not {"C_DUP", "C_PARSE", "C_USERINFO", "C_TLS"} & set(built)
    captured = capsys.readouterr()
    logs = captured.out + captured.err
    for cid in [*REFUSED, "C_OK"]:
        for text in (*texts, logs, json.dumps(ctx.registry.status_map())):
            assert token(cid) not in text, f"{cid}'s token is exposed"
    assert "hunter2-password" not in "".join(texts) + logs
