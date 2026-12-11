"""Story #24: ServiceAccount token issuance (the sa-tokens plugin), against docs/reviews/2026-12-02-issue-24/BOUNDARY.md.

The criteria of #24 that these tests hold:
1. Only authorized callers issue a token for the requested ServiceAccount and cluster, and the issuance is audited without the
   token value.
2. Errors and responses do not leak cluster credentials.

The fake cluster's TokenRequest answer holds PLACEHOLDER, a fixed text that is not a JWT, so no log, fixture or sample carries
anything shaped like a token. The issuer's own credential is a synthetic, unsigned JWT that names the issuer as its subject,
because cmapi checks that subject before it sends the credential; it authenticates to nothing.
"""
from __future__ import annotations

import base64
import json
import shutil
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import MagicMock, Mock, call, patch

import httpx
import pytest
import structlog
import yaml
from fastapi import Response
from sqlalchemy import select

from cmapi.core.clients.kube import IssuedToken, KubeClient, KubeError, ServiceAccountMissing
from cmapi.core.cluster_tokens import CLOCK_SKEW, ISSUER_IDENTITY, READER_IDENTITY, TOKEN_ACCOUNTS_ANNOTATION
from cmapi.core.db.models import AuditEventRow, ChangeRequestRow
from cmapi.core.errors import Problem
from cmapi.plugins.sa_tokens import router as sa
from conftest import build_world

NS, SA, CLUSTER = "payments-dev", "ci-deployer", "CRC"
URL = f"/api/v1/clusters/{CLUSTER}/namespaces/{NS}/serviceaccounts/{SA}/tokens"
PLACEHOLDER = "fake-sa-token-for-the-recorded-sample"
API_SERVER_AUDIENCE = "https://kubernetes.default.svc"
REQUESTER = dict(roles=["cmapi-requester"], groups=["/cmapi/app-cmapi-rbac-requester"])


def synthetic_jwt(subject: str, lifetime: int = 7 * 86400, **claims: Any) -> str:
    now = int(datetime.now(timezone.utc).timestamp())
    body = json.dumps({"sub": subject, "iat": now, "exp": now + lifetime, **claims}).encode()
    return "stub." + base64.urlsafe_b64encode(body).decode().rstrip("=") + ".synthetic-signature"


ISSUER_CREDENTIAL = synthetic_jwt(ISSUER_IDENTITY)


def issuer_import(token: str = ISSUER_CREDENTIAL, cluster_id: str = CLUSTER) -> dict[str, Any]:
    """A token-issuer import as the registry's sources give it (registry._secret): labels, annotations, decoded data."""
    return {"name": f"cmapi-issuer-{cluster_id.lower()}", "labels": {"cmapi.net/secret-type": "token-issuer",
                                                                    "cmapi.net/cluster-id": cluster_id},
            "annotations": {"cmapi.net/managed-by": "cluster-baseline"}, "data": {"token": token}, "undecodable": []}


class FakeIssuer(KubeClient):
    """The cluster's TokenRequest API as the issuer meets it, on the suite's FakeKube: the API server's NotFound for a
    ServiceAccount it does not hold (looked up before admission, token.go), 403 where the namespace has no RoleBinding
    cmapi-issuer or its annotation does not list the ServiceAccount (the baseline's policy cmapi-issuer-declared-only), and
    `max_seconds` as an API server's --service-account-max-token-expiration. `calls` holds what was asked, never a token."""

    def __init__(self, kube, *, max_seconds: int | None = None):
        self.kube, self.max_seconds = kube, max_seconds
        self.calls: list[tuple[str, str, int, list[str] | None]] = []
        self.status: int | None = None
        self.issued = PLACEHOLDER

    def close(self):
        pass

    def request_token(self, namespace, name, expiration_seconds, audiences=None):
        path = f"/api/v1/namespaces/{namespace}/serviceaccounts/{name}/token"
        self.calls.append((namespace, name, expiration_seconds, audiences))
        if self.status is not None:
            raise KubeError(self.status, path, "TokenRequest failed")
        if ("RoleBinding", namespace, "cmapi-issuer") not in self.kube.objects:
            raise KubeError(403, path, "TokenRequest failed")
        if ("ServiceAccount", namespace, name) not in self.kube.objects:
            raise ServiceAccountMissing(path)
        listed = (self.kube.objects[("Namespace", "", namespace)]["metadata"].get("annotations") or {}).get(TOKEN_ACCOUNTS_ANNOTATION, "")
        if name not in listed.split(","):
            raise KubeError(403, path, "TokenRequest failed")
        granted = min(expiration_seconds, self.max_seconds or expiration_seconds)
        expires = (datetime.now(timezone.utc) + timedelta(seconds=granted)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return IssuedToken(self.issued, expires, list(audiences or [API_SERVER_AUDIENCE]))


def declare_service_account(git, kube, ns: str = NS, sa: str = SA, *, on_cluster: bool = True, bound: bool = True,
                            listed: bool = True) -> None:
    """A managed namespace whose folder in Git declares the ServiceAccount, as the renderer writes it, and the live objects:
    the namespace with the issuer's list, the ServiceAccount and the issuer's RoleBinding, as Argo CD or the deliverer would
    apply them. `listed=False`: a namespace delivered before the list existed."""
    base = f"clusters/{CLUSTER}/namespaces/{ns}/"
    annotations = {TOKEN_ACCOUNTS_ANNOTATION: sa}
    git.branches["main"][base + "namespace.yaml"] = yaml.safe_dump(
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns, "labels": {"cmapi.net/managed": "true"},
                                                               "annotations": annotations}})
    git.branches["main"][base + "serviceaccounts.yaml"] = yaml.safe_dump(
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": sa, "namespace": ns}})
    git._sha("main")
    kube.objects[("Namespace", "", ns)] = {"kind": "Namespace", "metadata": {"name": ns, "labels": {"cmapi.net/managed": "true"},
                                                                             "annotations": annotations if listed else {}}}
    if on_cluster:
        kube.objects[("ServiceAccount", ns, sa)] = {"kind": "ServiceAccount", "metadata": {"name": sa, "namespace": ns}}
    if bound:
        kube.objects[("RoleBinding", ns, "cmapi-issuer")] = {"kind": "RoleBinding", "metadata": {"name": "cmapi-issuer", "namespace": ns}}


def install_issuer(ctx, client_for_issuer) -> None:
    """The issuer import on the hub, and the client the registry builds for the issuer's credential. The reader's client is
    the suite's FakeKube, as before."""
    ctx.registry.source.issuers[:] = [issuer_import()]
    reader_factory = ctx.registry.client_factory

    def factory(cid, url, token, trust, *, insecure=False):
        return client_for_issuer if token == ISSUER_CREDENTIAL else reader_factory(cid, url, token, trust, insecure=insecure)

    ctx.registry.client_factory = factory


@pytest.fixture
def issuing(world):
    """The world with a managed namespace, its ServiceAccount and the cluster's token issuer: (client, ctx, git, kube, issuer, keys)."""
    client, ctx, git, kube, _validator, keys = world
    declare_service_account(git, kube)
    ctx.registry.cache(CLUSTER)._list("Namespace")
    issuer = FakeIssuer(kube)
    install_issuer(ctx, issuer)
    return client, ctx, git, kube, issuer, keys


def headers(keys, who: str = "ola", **role) -> dict[str, str]:
    return {"Authorization": f"Bearer {keys.token(who, **(role or REQUESTER))}"}


@contextmanager
def captured_log(monkeypatch) -> Iterator[StringIO]:
    """The plugin's log lines as JSON, as the service writes them."""
    out = StringIO()
    monkeypatch.setattr("cmapi.plugins.sa_tokens.router.log",
                        structlog.wrap_logger(structlog.PrintLogger(file=out), processors=[structlog.processors.JSONRenderer()]))
    yield out


def audit_rows(ctx) -> list[AuditEventRow]:
    with ctx.db.session() as s:
        rows = list(s.scalars(select(AuditEventRow).order_by(AuditEventRow.id)))
        s.expunge_all()
        return rows


# ---------------------------------------------------------------------------------------------- criterion 1: who and what


def test_a_requester_gets_a_one_hour_token_and_the_audit_row_has_everything_but_the_token(issuing, monkeypatch):
    client, ctx, _git, _kube, issuer, keys = issuing
    with captured_log(monkeypatch) as log:
        r = client.post(URL, json={}, headers=headers(keys))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["token"] == PLACEHOLDER and body["clusterId"] == CLUSTER
    assert (body["namespace"], body["serviceAccount"], body["audiences"]) == (NS, SA, [API_SERVER_AUDIENCE])
    expires = datetime.fromisoformat(body["expiresAt"].replace("Z", "+00:00"))
    assert timedelta(minutes=59) < expires - datetime.now(timezone.utc) <= timedelta(hours=1)
    assert r.headers["cache-control"] == "no-store"
    assert issuer.calls == [(NS, SA, 3600, None)]          # no audiences sent: the API server's own apply

    [row] = audit_rows(ctx)
    assert (row.action, row.target, row.actor_username) == ("serviceaccount.token", f"{CLUSTER}/{NS}/{SA}", "ola")
    assert row.detail == {"clusterId": CLUSTER, "namespace": NS, "serviceAccount": SA, "requestedSeconds": 3600,
                          "expiresAt": body["expiresAt"], "audiences": [API_SERVER_AUDIENCE],
                          "credentialId": None}
    [line] = [json.loads(x) for x in log.getvalue().splitlines()]
    assert line["event"] == "sa_token_issued" and line["serviceAccount"] == SA and line["caller"] == "ola"
    for text in (json.dumps(row.detail), row.target, log.getvalue()):
        assert PLACEHOLDER not in text and ISSUER_CREDENTIAL not in text


def test_the_lifetime_and_audiences_asked_for_are_sent_and_the_granted_expiry_is_what_is_returned(issuing):
    client, ctx, _git, _kube, issuer, keys = issuing
    issuer.max_seconds = 1200                                # the API server shortens a longer request
    asked = {"expirationSeconds": 86400, "audiences": ["https://vault.ephico2real.com", "ci"]}
    r = client.post(URL, json=asked, headers=headers(keys))
    assert r.status_code == 200, r.text
    assert issuer.calls == [(NS, SA, 86400, ["https://vault.ephico2real.com", "ci"])]
    assert r.json()["audiences"] == ["https://vault.ephico2real.com", "ci"]
    expires = datetime.fromisoformat(r.json()["expiresAt"].replace("Z", "+00:00"))
    assert expires - datetime.now(timezone.utc) <= timedelta(seconds=1200)
    [row] = audit_rows(ctx)
    assert row.detail["requestedSeconds"] == 86400 and row.detail["audiences"] == asked["audiences"]


@pytest.mark.parametrize("body", [{"expirationSeconds": 599}, {"expirationSeconds": 86401}, {"expirationSeconds": "3600s"},
                                  {"audiences": []}, {"audiences": ["a"] * 2}, {"audiences": [f"a{i}" for i in range(11)]},
                                  {"audiences": ["has space"]}, {"audiences": ["x" * 254]}, {"boundObjectRef": {"kind": "Pod"}}],
                         ids=["under-10-minutes", "over-a-day", "not-an-integer", "no-audience", "repeated-audience",
                              "eleven-audiences", "audience-with-space", "audience-too-long", "bound-object"])
def test_a_lifetime_or_audiences_outside_the_bounds_are_refused_before_the_cluster(issuing, body):
    client, ctx, _git, _kube, issuer, keys = issuing
    r = client.post(URL, json=body, headers=headers(keys))
    assert r.status_code == 422 and r.json()["code"] == "validation-failed", r.text
    assert issuer.calls == [] and audit_rows(ctx) == []


@pytest.mark.parametrize("role,status,code", [
    (dict(roles=["cmapi-viewer"]), 403, "forbidden"),
    (dict(roles=["cmapi-onboarding"]), 403, "forbidden"),
    (dict(roles=["cmapi-automation"]), 403, "forbidden"),
    (dict(roles=["cmapi-approver"]), 403, "forbidden"),
    (dict(roles=["cmapi-bot-rnd"]), 403, "environment-forbidden"),     # requester's permissions, in rnd only; CRC is dev
], ids=["viewer", "onboarding", "bot", "approver", "requester-of-another-environment"])
def test_only_a_role_with_serviceaccounts_token_in_the_cluster_environment_issues(issuing, role, status, code):
    client, ctx, _git, _kube, issuer, keys = issuing
    r = client.post(URL, json={}, headers=headers(keys, "eve", **role))
    assert (r.status_code, r.json()["code"]) == (status, code), r.text
    assert issuer.calls == [] and audit_rows(ctx) == []


@pytest.mark.parametrize("role", [dict(roles=["cmapi-operator"]), dict(roles=["cmapi-admin"])], ids=["operator", "admin"])
def test_an_operator_and_an_admin_issue_too(issuing, role):
    client, _ctx, _git, _kube, _issuer, keys = issuing
    assert client.post(URL, json={}, headers=headers(keys, "opal", **role)).status_code == 200


def test_no_token_is_401_and_nothing_is_asked_of_the_cluster(issuing):
    client, ctx, _git, _kube, issuer, _keys = issuing
    r = client.post(URL, json={})
    assert r.status_code == 401 and r.json()["code"] == "unauthenticated"
    assert issuer.calls == [] and audit_rows(ctx) == []


def test_only_a_service_account_that_cmapi_manages_gets_a_token(issuing):
    """A ServiceAccount on the cluster that the namespace's folder does not declare (default, builder, another operator's) is
    refused before the issuer is asked, though the cluster's grant would let the issuer mint it."""
    client, ctx, _git, kube, issuer, keys = issuing
    kube.objects[("ServiceAccount", NS, "builder")] = {"kind": "ServiceAccount", "metadata": {"name": "builder", "namespace": NS}}
    r = client.post(URL.replace(SA, "builder"), json={}, headers=headers(keys))
    assert r.status_code == 422 and r.json()["code"] == "serviceaccount-not-managed", r.text
    assert issuer.calls == [] and audit_rows(ctx) == []


def test_a_namespace_that_cmapi_does_not_manage_or_that_is_not_there_is_refused(issuing):
    client, ctx, _git, kube, issuer, keys = issuing
    kube.add_unmanaged_namespace("other-team")
    ctx.registry.cache(CLUSTER)._list("Namespace")
    r = client.post(URL.replace(NS, "other-team"), json={}, headers=headers(keys))
    assert r.status_code == 422 and r.json()["code"] == "namespace-not-managed", r.text
    r = client.post(URL.replace(NS, "missing-dev"), json={}, headers=headers(keys))
    assert r.status_code == 404 and r.json()["code"] == "object-not-found", r.text
    r = client.post(URL.replace(NS, "Not_A_Name"), json={}, headers=headers(keys))
    assert r.status_code == 404 and r.json()["code"] == "object-not-found", r.text
    r = client.post(URL.replace(SA, "Not_A_Name"), json={}, headers=headers(keys))
    assert r.status_code == 422 and r.json()["code"] == "validation-failed", r.text
    assert issuer.calls == [] and audit_rows(ctx) == []


def test_a_service_account_in_git_but_not_on_the_cluster_is_404(issuing):
    client, ctx, _git, kube, issuer, keys = issuing
    del kube.objects[("ServiceAccount", NS, SA)]
    r = client.post(URL, json={}, headers=headers(keys))
    assert r.status_code == 404 and r.json()["code"] == "object-not-found", r.text
    assert len(issuer.calls) == 1 and audit_rows(ctx) == []


def test_a_403_of_the_cluster_names_what_to_check_and_guesses_no_cause(issuing):
    """The cluster's 403 has more than one cause (no RoleBinding, the policy, another admission rule), and its body is never
    read: the answer names the status and what to check, as reviewer 1 asked."""
    client, ctx, _git, kube, issuer, keys = issuing
    del kube.objects[("RoleBinding", NS, "cmapi-issuer")]
    r = client.post(URL, json={}, headers=headers(keys))
    assert r.status_code == 422 and r.json()["code"] == "token-issuer-not-bound", r.text
    detail = r.json()["detail"]
    assert "HTTP 403" in detail and "RoleBinding cmapi-issuer" in detail and "baseline policy" in detail
    assert "yet" not in detail and "next change" not in detail
    assert len(issuer.calls) == 1 and audit_rows(ctx) == []


def test_a_service_account_the_live_namespace_does_not_list_is_refused_before_the_issuer_is_read(issuing):
    """Finding A: the cluster's policy lets the issuer mint only for the names on the Namespace's list. A namespace delivered
    before the list existed, or a ServiceAccount whose delivery has not arrived, is told so from the live namespace, and the
    issuer's credential is neither read nor sent."""
    client, ctx, git, kube, issuer, keys = issuing
    declare_service_account(git, kube, listed=False)
    ctx.registry.cache(CLUSTER)._list("Namespace")
    ctx.registry.source.issuers[:] = []                     # were the issuer read, the answer would be token-issuer-not-imported
    r = client.post(URL, json={}, headers=headers(keys))
    assert r.status_code == 422 and r.json()["code"] == "token-issuer-not-bound", r.text
    assert TOKEN_ACCOUNTS_ANNOTATION in r.json()["detail"] and "next change" in r.json()["detail"]
    assert issuer.calls == [] and audit_rows(ctx) == []


def test_a_listed_name_is_matched_whole(issuing):
    client, ctx, _git, kube, issuer, keys = issuing
    kube.objects[("Namespace", "", NS)]["metadata"]["annotations"][TOKEN_ACCOUNTS_ANNOTATION] = f"{SA}-two,x{SA}"
    ctx.registry.cache(CLUSTER)._list("Namespace")
    r = client.post(URL, json={}, headers=headers(keys))
    assert r.status_code == 422 and r.json()["code"] == "token-issuer-not-bound", r.text
    assert issuer.calls == []


def test_a_service_account_declared_outside_serviceaccounts_yaml_is_not_managed(issuing):
    """The renderer reads the namespace's ServiceAccounts from serviceaccounts.yaml alone (core/access.py,
    declared_service_accounts) and removes any other file at the folder's next change; the route reads the same file."""
    client, ctx, git, kube, issuer, keys = issuing
    git.branches["main"][f"clusters/{CLUSTER}/namespaces/{NS}/extra.yaml"] = yaml.safe_dump(
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": "builder", "namespace": NS}})
    git._sha("main")
    kube.objects[("ServiceAccount", NS, "builder")] = {"kind": "ServiceAccount", "metadata": {"name": "builder", "namespace": NS}}
    r = client.post(URL.replace(SA, "builder"), json={}, headers=headers(keys))
    assert r.status_code == 422 and r.json()["code"] == "serviceaccount-not-managed", r.text
    assert issuer.calls == [] and audit_rows(ctx) == []


# ------------------------------------------------------------------------- finding C: the granted expiry is the request's


def granting(issuer, monkeypatch, remaining: int, audiences: list[str] | None = None) -> None:
    """A cluster whose answer says the token expires `remaining` seconds from now, whatever was asked."""
    def request_token(*_args):
        expires = datetime.now(timezone.utc) + timedelta(seconds=remaining)
        return IssuedToken(PLACEHOLDER, expires.isoformat(), [API_SERVER_AUDIENCE] if audiences is None else audiences)
    monkeypatch.setattr(issuer, "request_token", request_token)


@pytest.mark.parametrize("remaining", [-60, 0, 3600 + CLOCK_SKEW + 30, 7200, 86400 * 365],
                         ids=["expired", "expires-now", "past-the-skew", "twice-the-request", "a-year"])
def test_a_granted_expiry_outside_the_request_is_withheld(issuing, monkeypatch, remaining):
    client, ctx, _git, _kube, issuer, keys = issuing
    granting(issuer, monkeypatch, remaining)
    with captured_log(monkeypatch) as log:
        r = client.post(URL, headers=headers(keys), json={"expirationSeconds": 3600})
    assert r.status_code == 503 and r.json()["code"] == "token-issuer-unavailable" and r.headers["retry-after"], r.text
    assert PLACEHOLDER not in r.text + log.getvalue() and audit_rows(ctx) == []
    assert json.loads(log.getvalue())["reason"] == "granted expiry outside the request"


@pytest.mark.parametrize("remaining", [600, 3600, 3600 + CLOCK_SKEW - 5], ids=["shortened", "as-asked", "cluster-clock-ahead"])
def test_a_grant_inside_the_request_is_returned_also_when_the_cluster_clock_runs_ahead(issuing, monkeypatch, remaining):
    """The API server stamps the expiry from its own clock (token.go: nowTime plus the seconds). A cluster a few seconds
    ahead of cmapi answers a little over `now + seconds` here: that is the request's grant, not a longer one."""
    client, ctx, _git, _kube, issuer, keys = issuing
    granting(issuer, monkeypatch, remaining)
    r = client.post(URL, headers=headers(keys), json={"expirationSeconds": 3600})
    assert r.status_code == 200 and r.json()["token"] == PLACEHOLDER, r.text
    assert len(audit_rows(ctx)) == 1


def test_an_answer_with_no_audience_is_withheld(issuing, monkeypatch):
    client, ctx, _git, _kube, issuer, keys = issuing
    granting(issuer, monkeypatch, 3600, audiences=[])
    r = client.post(URL, headers=headers(keys), json={})
    assert r.status_code == 503 and r.json()["code"] == "token-issuer-unavailable", r.text
    assert audit_rows(ctx) == []


# ------------------------------------------------------------- finding E: the issuer's credential needs a verified cluster


def test_a_cluster_read_without_tls_verification_never_gets_the_issuer_credential(issuing, monkeypatch):
    from cmapi.core.clients.trust import Trust
    client, ctx, _git, _kube, issuer, keys = issuing
    url, _ = ctx.registry.connection(CLUSTER)
    monkeypatch.setattr(ctx.registry, "connection", lambda cid: (url, Trust("insecure")))
    built: list[str] = []
    factory = ctx.registry.client_factory

    def recording(cid, url, token, trust, **kw):
        if token == ISSUER_CREDENTIAL:                      # a client that would hold the issuer's credential
            built.append(cid)
        return factory(cid, url, token, trust, **kw)

    monkeypatch.setattr(ctx.registry, "client_factory", recording)
    with captured_log(monkeypatch) as log:
        r = client.post(URL, json={}, headers=headers(keys))
    assert r.status_code == 503 and r.json()["code"] == "token-issuer-unavailable", r.text
    assert "verified TLS" in r.json()["detail"] and json.loads(log.getvalue())["reason"] == "cluster TLS is not verified"
    assert built == [] and issuer.calls == [] and audit_rows(ctx) == []


@pytest.mark.parametrize("imports,why", [
    ([], "none"),
    ([issuer_import(), issuer_import()], "two"),
    ([issuer_import(synthetic_jwt(READER_IDENTITY))], "the reader's token"),
    ([issuer_import(ISSUER_CREDENTIAL + "\n")], "a token with a newline"),
    ([issuer_import("not-a-jwt")], "not a JWT"),
], ids=["none", "two", "reader", "newline", "not-jwt"])
def test_without_one_good_issuer_import_nothing_is_sent_to_the_cluster(issuing, imports, why):
    """The reader can never stand in for the issuer: an import that holds another subject's token is refused before it is
    sent anywhere (docs/02: "A future sa-tokens implementation needs a separate issuer identity")."""
    client, ctx, _git, _kube, issuer, keys = issuing
    ctx.registry.source.issuers[:] = imports
    r = client.post(URL, json={}, headers=headers(keys))
    assert r.status_code == 422 and r.json()["code"] == "token-issuer-not-imported", (why, r.text)
    assert issuer.calls == [] and audit_rows(ctx) == []


def test_each_call_issues_a_new_token_and_nothing_is_kept_for_a_replay(issuing):
    """docs/01: "sa-tokens responses are never kept in the idempotency cache". An Idempotency-Key is not read: the same key
    twice is two issuances, two audit rows, and no change request."""
    client, ctx, _git, _kube, issuer, keys = issuing
    same = {**headers(keys), "Idempotency-Key": "0d5f3c1e-7a44-4f0b-9b55-3f1a2c8e6d10"}
    assert client.post(URL, json={}, headers=same).status_code == 200
    assert client.post(URL, json={}, headers=same).status_code == 200
    assert len(issuer.calls) == 2 and len(audit_rows(ctx)) == 2
    with ctx.db.session() as s:
        assert s.scalars(select(ChangeRequestRow)).first() is None


def test_a_dry_run_is_refused_and_issues_nothing(issuing):
    client, ctx, _git, _kube, issuer, keys = issuing
    r = client.post(URL + "?dryRun=true", json={}, headers=headers(keys))
    assert r.status_code == 400 and r.json()["code"] == "dry-run-not-supported", r.text
    assert issuer.calls == [] and audit_rows(ctx) == []


def test_no_audit_row_no_token(issuing, monkeypatch):
    """A token leaves cmapi only after its audit row is committed: when the row cannot be written the answer is 500, without
    the token, which nobody then holds."""
    from sqlalchemy.exc import OperationalError

    client, ctx, _git, _kube, issuer, keys = issuing

    def refuse(*_a, **_k):
        raise OperationalError("INSERT INTO audit_events", {}, Exception("the database went away"))

    monkeypatch.setattr("cmapi.plugins.sa_tokens.router.AuditRepo.record", refuse)
    with captured_log(monkeypatch) as log:
        r = client.post(URL, json={}, headers=headers(keys))
    assert r.status_code == 500 and r.json()["code"] == "internal-error", r.text
    assert len(issuer.calls) == 1 and PLACEHOLDER not in r.text and PLACEHOLDER not in log.getvalue()
    assert json.loads(log.getvalue())["reason"] == "audit write failed"


def test_the_cluster_refusing_the_issuer_or_not_answering_is_503(issuing):
    client, ctx, _git, _kube, issuer, keys = issuing
    issuer.status = 401
    r = client.post(URL, json={}, headers=headers(keys))
    assert r.status_code == 503 and r.json()["code"] == "token-issuer-unavailable" and r.headers["retry-after"], r.text
    assert audit_rows(ctx) == []


@pytest.fixture
def plugin_off(test_config: Path, tmp_path: Path, fresh_db, keys, monkeypatch):
    config = tmp_path / "config"
    shutil.copytree(test_config, config)
    (config / "plugins.yaml").write_text("enabled: [namespaces, sa-tokens]\noverrides:\n  nonprod:\n    dev:\n      disabled: [sa-tokens]\n")
    with build_world(config, keys, monkeypatch) as w:
        yield w


def test_plugins_yaml_turns_issuance_off_in_an_environment(plugin_off):
    """docs/02's own example: `disabled: [sa-tokens]` in an environment answers 422 plugin-disabled there."""
    client, ctx, git, kube, _validator, keys = plugin_off
    declare_service_account(git, kube)
    ctx.registry.cache(CLUSTER)._list("Namespace")
    issuer = FakeIssuer(kube)
    install_issuer(ctx, issuer)
    r = client.post(URL, json={}, headers=headers(keys))
    assert r.status_code == 422 and r.json()["code"] == "plugin-disabled" and r.json()["plugin"] == "sa-tokens", r.text
    assert issuer.calls == []


@pytest.fixture
def writes_off(test_config: Path, tmp_path: Path, fresh_db, keys, monkeypatch):
    config = tmp_path / "config"
    shutil.copytree(test_config, config)
    (config / "clusters.yaml").write_text((config / "clusters.yaml").read_text().replace(
        "    environment: dev\n", "    environment: dev\n    writes: false\n"))
    with build_world(config, keys, monkeypatch) as w:
        yield w


def test_a_cluster_that_takes_no_writes_issues_no_token(writes_off):
    client, _ctx, _git, _kube, _validator, keys = writes_off
    r = client.post(URL, json={}, headers=headers(keys))
    assert r.status_code == 422 and r.json()["code"] == "cluster-not-writable", r.text


# ------------------------------------------------------------------------------- criterion 2: no cluster credential leaks


def echoing_cluster(answer):
    """A cluster, or a proxy in front of it, that writes the request's Authorization header into each answer."""
    def handle(request: httpx.Request) -> httpx.Response:
        return answer(request.headers["Authorization"].removeprefix("Bearer "))
    return handle


ECHOES = {
    "403 Status echoing the token": (lambda tok: httpx.Response(403, json={"kind": "Status", "message": f"forbidden: {tok}"}),
                                     422, "token-issuer-not-bound"),
    "401 echoing the token": (lambda tok: httpx.Response(401, text=f"Unauthorized {tok}"), 503, "token-issuer-unavailable"),
    "500 echoing the token": (lambda tok: httpx.Response(500, text=f"proxy error for Bearer {tok}"), 503, "token-issuer-unavailable"),
    "404 page echoing the token": (lambda tok: httpx.Response(404, text=f"<html>{tok}</html>"), 503, "token-issuer-unavailable"),
    "200 login page echoing the token": (lambda tok: httpx.Response(200, text=f"<html>{tok}</html>",
                                                                   headers={"content-type": f"text/html; x={tok}"}),
                                         503, "token-issuer-unavailable"),
    "201 without the token": (lambda tok: httpx.Response(201, json={"spec": {"note": tok}, "status": {}}), 503,
                              "token-issuer-unavailable"),
}


@pytest.mark.parametrize("name", list(ECHOES))
def test_no_answer_of_the_cluster_puts_the_issuer_credential_in_a_response_or_a_log(issuing, monkeypatch, name):
    """The real KubeClient, behind a cluster that echoes the credential: the problem and the log name the status only."""
    client, ctx, _git, _kube, _issuer, keys = issuing
    answer, status, code = ECHOES[name]
    real = KubeClient(CLUSTER, "https://fake.cluster:6443", ISSUER_CREDENTIAL)
    real._client.close()
    real._client = httpx.Client(base_url="https://fake.cluster:6443", headers=real._client.headers,
                                transport=httpx.MockTransport(echoing_cluster(answer)))
    install_issuer(ctx, real)
    with captured_log(monkeypatch) as log:
        r = client.post(URL, json={}, headers=headers(keys))
    assert (r.status_code, r.json()["code"]) == (status, code), r.text
    for text in (r.text, json.dumps(dict(r.headers)), log.getvalue()):
        assert ISSUER_CREDENTIAL not in text and base64.b64encode(ISSUER_CREDENTIAL.encode()).decode() not in text
    assert audit_rows(ctx) == []


def test_a_transport_failure_names_no_text_of_the_connection(issuing, monkeypatch):
    client, ctx, _git, _kube, _issuer, keys = issuing

    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused while sending {request.headers['Authorization']}")

    real = KubeClient(CLUSTER, "https://fake.cluster:6443", ISSUER_CREDENTIAL)
    real._client.close()
    real._client = httpx.Client(base_url="https://fake.cluster:6443", headers=real._client.headers,
                                transport=httpx.MockTransport(fail))
    install_issuer(ctx, real)
    with captured_log(monkeypatch) as log:
        r = client.post(URL, json={}, headers=headers(keys))
    assert (r.status_code, r.json()["code"]) == (503, "cluster-unreachable"), r.text
    assert ISSUER_CREDENTIAL not in r.text + log.getvalue()


def test_the_real_client_sends_the_spec_and_reads_the_answer(issuing):
    """KubeClient.request_token against a TokenRequest answer of the API server's shape: the path, the spec without
    `audiences` when none are asked for, and the token, the expiry and the audiences read back."""
    client, ctx, _git, _kube, _issuer, keys = issuing
    sent: list[dict[str, Any]] = []

    def cluster(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/api/v1/namespaces/{NS}/serviceaccounts/{SA}/token"
        assert request.headers["Authorization"] == f"Bearer {ISSUER_CREDENTIAL}"
        spec = json.loads(request.content)["spec"]
        sent.append(spec)
        expires = (datetime.now(timezone.utc) + timedelta(seconds=spec["expirationSeconds"])).strftime("%Y-%m-%dT%H:%M:%SZ")
        return httpx.Response(201, json={"kind": "TokenRequest", "spec": {**spec, "audiences": spec.get("audiences", [API_SERVER_AUDIENCE])},
                                         "status": {"token": PLACEHOLDER, "expirationTimestamp": expires}})

    def real() -> KubeClient:
        # The route closes its issuer client after each call, as it must: each call gets a new one, as from the registry.
        made = KubeClient(CLUSTER, "https://fake.cluster:6443", ISSUER_CREDENTIAL)
        made._client.close()
        made._client = httpx.Client(base_url="https://fake.cluster:6443", headers=made._client.headers,
                                    transport=httpx.MockTransport(cluster))
        return made

    install_issuer(ctx, real())
    r = client.post(URL, json={"expirationSeconds": 900}, headers=headers(keys))
    assert r.status_code == 200 and r.json()["token"] == PLACEHOLDER and r.json()["audiences"] == [API_SERVER_AUDIENCE], r.text
    install_issuer(ctx, real())
    r = client.post(URL, json={"audiences": ["ci"]}, headers=headers(keys))
    assert r.status_code == 200 and r.json()["audiences"] == ["ci"], r.text
    assert sent == [{"expirationSeconds": 900}, {"expirationSeconds": 3600, "audiences": ["ci"]}]


def test_the_issued_token_repr_hides_the_token():
    assert PLACEHOLDER not in repr(IssuedToken(PLACEHOLDER, "2026-12-02T18:00:00Z", ["ci"]))


def test_the_audit_names_the_token_by_its_jti_only():
    from cmapi.plugins.sa_tokens.router import _credential_id
    assert _credential_id(synthetic_jwt("system:serviceaccount:payments-dev:ci-deployer", jti="7ee52be0-9045-4653")) \
        == "7ee52be0-9045-4653"
    assert _credential_id(PLACEHOLDER) is None and _credential_id("a.!!!.b") is None
    assert _credential_id(synthetic_jwt("x", jti="has space")) is None


# ------------------------------------------------------------------------------------------- the issuer import on the hub


def test_discovery_never_reads_an_issuer_import_as_a_cluster(tmp_path):
    from cmapi.core.registry import DirImportSource
    reader = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "cmapi-cluster-crc", "labels": {"cmapi.net/cluster-id": CLUSTER}},
              "stringData": {"apiUrl": "https://fake.cluster:6443", "token": "fixture"}}
    issuer = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "cmapi-issuer-crc", "labels": {
        "cmapi.net/cluster-id": CLUSTER, "cmapi.net/secret-type": "token-issuer"}}, "stringData": {"token": "fixture"}}
    (tmp_path / "imports.yaml").write_text(yaml.safe_dump_all([reader, issuer]))
    source = DirImportSource(tmp_path)
    assert [s["name"] for s in source.list()] == ["cmapi-cluster-crc"]
    assert [s["name"] for s in source.issuer_imports(CLUSTER)] == ["cmapi-issuer-crc"]
    assert source.issuer_imports("OTHER") == []


def test_the_hub_source_lists_issuer_imports_by_their_labels(tmp_path):
    from cmapi.core.registry import HubImportSource
    asked: list[str] = []

    def hub(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["labelSelector"])
        cluster_import = {"metadata": {"name": "cmapi-cluster-crc", "labels": {"cmapi.net/secret-type": "cluster",
                                                                                 "cmapi.net/cluster-id": CLUSTER}}, "data": {}}
        return httpx.Response(200, json={"items": [cluster_import, {"metadata": {"name": "cmapi-issuer-crc", "labels": {
            "cmapi.net/secret-type": "token-issuer", "cmapi.net/cluster-id": CLUSTER}}, "data": {}}]})

    (tmp_path / "token").write_text("fixture-hub")
    source = HubImportSource("https://hub.invalid", tmp_path / "token", tmp_path / "no-ca", "cmapi-imports")
    source.client.close()
    source.client = httpx.Client(base_url="https://hub.invalid", transport=httpx.MockTransport(hub))
    # A server that ignored the selector hands back the cluster import too: it is never taken for the issuer's.
    assert [s["name"] for s in source.issuer_imports(CLUSTER)] == ["cmapi-issuer-crc"]
    assert asked == ["cmapi.net/secret-type=token-issuer,cmapi.net/cluster-id=CRC"]
    source.client.close()


@pytest.mark.parametrize("bad_expiry,reason,detail,fields", [
    (None, "different token audiences", "different token audiences", {}),
    ("0001-01-01T00:00:00+01:00", "granted expiry outside the request", "3600 seconds asked for", {"requested_seconds": 3600}),
])
def test_explicit_token_audience_must_match(bad_expiry, reason, detail, fields):
    ctx = MagicMock()
    ctx.registry.cache.return_value.namespace.return_value = {
        "metadata": {
            "labels": {"cmapi.net/managed": "true"},
            "annotations": {sa.TOKEN_ACCOUNTS_ANNOTATION: "ci"},
        }
    }
    ctx.pipeline._read_folder.return_value = (
        {"serviceaccounts.yaml": "kind: ServiceAccount\nmetadata: {name: ci, namespace: demo}"},
        "sha",
    )
    expires = bad_expiry or (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    grant = IssuedToken("placeholder", expires, ["vault", "other"])

    with (
        patch.object(sa, "_issuer_token", return_value="test"),
        patch.object(sa, "_request_token", return_value=grant),
        patch.object(sa, "_credential_id") as credential_id,
        patch.object(sa, "log") as log,
        pytest.raises(Problem) as refused,
    ):
        sa.issue_token(
            "CRC", "demo", "ci", sa.TokenRequestBody(audiences=["vault"]),
            Response(), Mock(), ctx,
        )

    assert (refused.value.status, refused.value.code) == (503, "token-issuer-unavailable")
    assert refused.value.extra == {"retryAfter": 30}
    assert detail in refused.value.detail
    assert log.mock_calls == [call.warning("sa_token_refused", target="CRC/demo/ci", reason=reason, **fields)]
    credential_id.assert_not_called()
    ctx.db.session.assert_not_called()
