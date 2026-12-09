"""POST /api/v1/webhooks/argocd: a cluster's Argo CD Notifications makes the worker read a merged request's cluster now
(docs/02, "Optional integrations"; core/argocd_webhook.py has the sources).

The request is a create of payments-dev merged in gitops mode, nothing applied yet, so its watch_sync waits a poll interval
(300 s here). A notification is posted as Argo CD's webhook service sends one: the template's JSON body and the configured
header `Authorization: Bearer <token>` (argoproj/notifications-engine, pkg/services/webhook.go: "retryReq.Header.Set(header.Name,
header.Value)"). Each cluster's token is a file of the mounted Secret cmapi-argocd-webhook.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_argocd_webhook_26.py -q -W ignore
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from cmapi.core.db.models import JobRow, RequestEventRow, WebhookDeliveryRow
from cmapi.core.db.repo import utcnow
from cmapi.core.sync import application_name
from test_flow import NS, OLA, auth
from test_git_webhook_783 import run_due

URL = "/api/v1/webhooks/argocd"
CRC_TOKEN = "crc-token-0123456789abcdef0123456789abcdef"
KIND_TOKEN = "kind-token-0123456789abcdef0123456789abcde"


@pytest.fixture
def hooked(world, monkeypatch, tmp_path):
    """The world in gitops mode, a 300-second poll, and Secret cmapi-argocd-webhook mounted with a token for CRC and one for
    KIND_CMAPI_TEST, beside the volume's own `..data` entry that is never a token."""
    client, ctx, git, kube, validator, keys = world
    tokens = tmp_path / "argocd-webhook"
    tokens.mkdir()
    (tokens / "CRC").write_text(CRC_TOKEN + "\n")
    (tokens / "KIND_CMAPI_TEST").write_text(KIND_TOKEN)
    (tokens / "..data").write_text(CRC_TOKEN)
    monkeypatch.setattr(ctx.settings, "argocd_webhook_tokens_dir", tokens)
    monkeypatch.setattr(ctx, "delivery", dataclasses.replace(ctx.delivery, mode="gitops", poll_seconds=300,
                                                             sync_timeout_seconds=3600, signal="none"))
    return world


def merged(client, ctx, keys) -> str:
    rid = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA)).json()["requestId"]
    for _ in range(8):
        run_due(ctx)
        if watch_jobs(ctx, rid):
            break
    [job] = watch_jobs(ctx, rid)
    assert job.done_at is None and job.run_after > utcnow() + timedelta(seconds=200), "the read waits a poll interval"
    return rid


def watch_jobs(ctx, rid):
    with ctx.db.session() as s:
        rows = list(s.scalars(select(JobRow).where(JobRow.kind == "watch_sync", JobRow.request_id == rid)))
        s.expunge_all()
        return rows


def events(ctx, rid):
    with ctx.db.session() as s:
        return [e.note for e in s.scalars(select(RequestEventRow).where(
            RequestEventRow.request_id == rid, RequestEventRow.event == "argocd_webhook").order_by(RequestEventRow.id))]


def note(ctx, application, cluster="CRC", finished="2026-12-02T10:00:00Z", **extra) -> bytes:
    return json.dumps({"clusterId": cluster, "application": application, "revision": "0a1b2c3d4e5f60718293a4b5c6d7e8f901234567",
                       "phase": "Succeeded", "finishedAt": finished, "syncStatus": "Synced", "healthStatus": "Healthy",
                       **extra}).encode()


def post(client, body: bytes, token: str | None = CRC_TOKEN, scheme: str = "Bearer"):
    headers = {"Content-Type": "application/json", "User-Agent": "Go-http-client/1.1"}
    if token is not None:
        headers["Authorization"] = f"{scheme} {token}"
    return client.post(URL, content=body, headers=headers)


def app_of(ctx, ns="payments-dev"):
    return application_name(ctx.delivery.argocd_root_application, "CRC", ns)


def test_a_notification_moves_the_waiting_read_once_and_a_retry_does_nothing(hooked):
    client, ctx, git, kube, validator, keys = hooked
    rid = merged(client, ctx, keys)
    body = note(ctx, app_of(ctx))
    first = post(client, body)
    assert first.status_code == 200, first.text
    assert first.json()["outcome"] == "queued" and first.json()["requestIds"] == [rid]
    assert first.json()["deliveryId"] == "sha256:" + hashlib.sha256(body).hexdigest()
    [job] = watch_jobs(ctx, rid)
    assert job.run_after <= utcnow(), "the waiting read is due now"
    assert run_due(ctx) == ["watch_sync"], "the read ran, found nothing applied, and waits again"
    [job] = watch_jobs(ctx, rid)
    waiting_until = job.run_after
    assert waiting_until > utcnow() + timedelta(seconds=200)

    # Argo CD's retry sends the same request again: the side effects first, then the answer's word.
    again = post(client, body)
    [job] = watch_jobs(ctx, rid)
    assert job.run_after == waiting_until, "a duplicate does not move the read"
    assert len(events(ctx, rid)) == 1 and run_due(ctx) == []
    assert again.status_code == 200 and again.json()["outcome"] == "duplicate" and again.json()["requestIds"] == [rid]

    # A later sync of the same Application is a new notification: it moves the read again.
    later = post(client, note(ctx, app_of(ctx), finished="2026-12-02T10:05:00Z"))
    assert later.json()["outcome"] == "queued" and len(events(ctx, rid)) == 2
    assert events(ctx, rid)[0].startswith(f"Argo CD notified {app_of(ctx)} Succeeded Synced Healthy at 0a1b2c3d")


def test_another_application_or_cluster_moves_nothing(hooked, monkeypatch):
    client, ctx, git, kube, validator, keys = hooked
    rid = merged(client, ctx, keys)
    monkeypatch.setattr(ctx, "delivery", dataclasses.replace(ctx.delivery, argocd_root_application="ns-{namespace}"))
    r = post(client, note(ctx, app_of(ctx, "other-dev")))
    assert r.json()["outcome"] == "ignored" and r.json()["requestIds"] == []
    r = post(client, note(ctx, "cluster-configs-kind-cmapi-test", cluster="KIND_CMAPI_TEST"), token=KIND_TOKEN)
    assert r.status_code == 200 and r.json()["outcome"] == "ignored"
    [job] = watch_jobs(ctx, rid)
    assert job.run_after > utcnow() + timedelta(seconds=200) and events(ctx, rid) == []


@pytest.mark.parametrize("token, scheme", [(None, "Bearer"), ("wrong-token", "Bearer"), (CRC_TOKEN, "Basic"), ("", "Bearer")])
def test_a_missing_or_wrong_token_is_401_with_a_bearer_challenge_and_does_nothing(hooked, token, scheme):
    client, ctx, git, kube, validator, keys = hooked
    rid = merged(client, ctx, keys)
    r = post(client, note(ctx, app_of(ctx)), token=token, scheme=scheme)
    assert r.status_code == 401 and r.json()["code"] == "webhook-token-invalid", r.text
    assert r.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'
    with ctx.db.session() as s:
        assert s.scalar(select(func.count()).select_from(WebhookDeliveryRow)) == 0
    assert watch_jobs(ctx, rid)[0].run_after > utcnow() + timedelta(seconds=200)


def test_a_clusters_token_cannot_speak_for_another_cluster(hooked):
    """KIND's token, with a body that names CRC: refused, and CRC's read stays where it was."""
    client, ctx, git, kube, validator, keys = hooked
    rid = merged(client, ctx, keys)
    r = post(client, note(ctx, app_of(ctx)), token=KIND_TOKEN)
    assert r.status_code == 401 and "KIND_CMAPI_TEST" in r.json()["detail"]
    assert watch_jobs(ctx, rid)[0].run_after > utcnow() + timedelta(seconds=200) and events(ctx, rid) == []


def test_the_volumes_own_entries_and_a_path_are_never_a_token(hooked):
    """`..data` holds CRC's token in this test: it is not a cluster ID, so it is never read as one. Only the file named CRC is."""
    client, ctx, git, kube, validator, keys = hooked
    (ctx.settings.argocd_webhook_tokens_dir / "CRC").unlink()
    r = post(client, note(ctx, app_of(ctx)))
    assert r.status_code == 401


def test_a_key_that_names_no_cluster_is_never_a_token(hooked):
    """#891, review of PR #1031: a key that a Secret allows and that is no cluster ID (`ocp-gf1`, a label value) identifies no
    cluster, so a notification sent with its token is 401, as for any unknown token. Before, it authenticated as `ocp-gf1`, a
    cluster that the registry refuses and no path finds, and was answered 200. CRC's key beside it still authenticates."""
    client, ctx, git, kube, validator, keys = hooked
    token = "ocp-gf1-token-0123456789abcdef0123456789ab"
    (ctx.settings.argocd_webhook_tokens_dir / "ocp-gf1").write_text(token)
    r = post(client, note(ctx, "cluster-configs-ocp-gf1", cluster="ocp-gf1"), token=token)
    assert (r.status_code, r.json().get("code")) == (401, "webhook-token-invalid"), r.text
    r = post(client, note(ctx, app_of(ctx)))
    assert r.status_code == 200, r.text


def test_a_legacy_key_counts_for_ambiguity_and_identifies_no_cluster(tmp_path):
    """Second review of PR #1031: during a rename the Secret can hold the old key (`old-name`, a key the release before #891
    read as a cluster) beside the new one with the same token. That token was refused as two clusters' and stays refused;
    a legacy key alone turns nothing on and authenticates no one, and a cluster ID's own token is unaffected."""
    from cmapi.core.argocd_webhook import Unauthorized, authenticate, tokens

    legacy = tmp_path / "old-name"
    legacy.write_bytes(b"sample")
    assert tokens(tmp_path) == {}, "a legacy key alone: the receiver stays off"
    (tmp_path / "QA").write_bytes(b"another")
    with pytest.raises(Unauthorized):
        authenticate(tokens(tmp_path), "Bearer sample")
    (tmp_path / "CRC").write_bytes(b"sample")
    with pytest.raises(Unauthorized):
        authenticate(tokens(tmp_path), "Bearer sample")
    assert authenticate(tokens(tmp_path), "Bearer another") == "QA"
    legacy.unlink()
    assert authenticate(tokens(tmp_path), "Bearer sample") == "CRC"


def test_a_key_that_891_read_as_a_cluster_id_counts_for_ambiguity_and_identifies_no_cluster(tmp_path):
    """#1030: `QA_` was a cluster ID from #891 until the pattern required a last letter or digit. Renaming the cluster to `QA`
    by adding the new key first leaves both keys with one token, which stays refused as two clusters', as LEGACY_KEY does for
    the keys read before #891. `QA_` alone authenticates no one, and turns nothing on."""
    from cmapi.core.argocd_webhook import Unauthorized, authenticate, tokens

    (tmp_path / "QA_").write_bytes(b"sample")
    assert tokens(tmp_path) == {}, "a key that is no cluster ID alone: the receiver stays off"
    (tmp_path / "QA").write_bytes(b"sample")
    with pytest.raises(Unauthorized):
        authenticate(tokens(tmp_path), "Bearer sample")
    (tmp_path / "QA_").write_bytes(b"stale")
    with pytest.raises(Unauthorized):
        authenticate(tokens(tmp_path), "Bearer stale")
    assert authenticate(tokens(tmp_path), "Bearer sample") == "QA"


def test_the_body_is_checked_only_after_the_token(hooked):
    client, ctx, git, kube, validator, keys = hooked
    assert post(client, b"not json", token="wrong").status_code == 401, "an unauthenticated caller never reaches the parser"
    r = post(client, b"not json")
    assert r.status_code == 422 and r.json()["code"] == "validation-failed"
    r = post(client, json.dumps({"clusterId": "CRC"}).encode())
    assert r.status_code == 422 and [e["field"] for e in r.json()["errors"]] == ["application"]


def test_two_clusters_given_one_token_are_both_refused(hooked):
    client, ctx, git, kube, validator, keys = hooked
    (ctx.settings.argocd_webhook_tokens_dir / "KIND_CMAPI_TEST").write_text(CRC_TOKEN)
    assert post(client, note(ctx, app_of(ctx))).status_code == 401


def test_with_no_secret_mounted_the_receiver_is_off(world, monkeypatch, tmp_path):
    """Unset, or the optional Secret absent: the manifests' volume is then an empty folder, which is off too, not a 401."""
    client, ctx, git, kube, validator, keys = world
    assert ctx.settings.argocd_webhook_tokens_dir is None
    r = post(client, b"{}")
    assert r.status_code == 404 and r.json()["code"] == "webhook-not-configured"
    monkeypatch.setattr(ctx.settings, "argocd_webhook_tokens_dir", tmp_path)
    assert post(client, b"{}").json()["code"] == "webhook-not-configured"


def test_a_partial_token_directory_never_authenticates(tmp_path):
    from cmapi.core.argocd_webhook import tokens
    (tmp_path / "A1").write_text("sample")
    (tmp_path / "B1").symlink_to(tmp_path / "missing")
    assert tokens(tmp_path) == {}


def test_cluster_bucket_is_checked_before_parsing(hooked):
    from cmapi.core.ratelimit import Limit, RateLimiter
    client, ctx, git, kube, validator, keys = hooked
    ctx.webhook_limiter = RateLimiter(limits={"write": Limit(1, 1)}, clock=lambda: 0.0)
    assert post(client, b"{}").status_code == 422
    limited = post(client, b"{}")
    assert limited.status_code == 429 and limited.headers["Retry-After"] == "60"
    assert post(client, b"{}", token=KIND_TOKEN).status_code == 422


def test_identifier_fields_are_matched_in_full():
    from cmapi.core.argocd_webhook import parse
    from cmapi.core.errors import Problem
    for field, length in (("clusterId", 63), ("application", 253)):
        payload = {"clusterId": "CRC", "application": "example", field: "a" * (length + 1)}
        with pytest.raises(Problem) as invalid:
            parse(json.dumps(payload).encode())
        assert invalid.value.status == 422


def test_apply_mode_is_outside_the_notification_scope(hooked, monkeypatch):
    client, ctx, git, kube, validator, keys = hooked
    rid = merged(client, ctx, keys)
    monkeypatch.setattr(ctx, "delivery", dataclasses.replace(ctx.delivery, mode="apply"))
    assert post(client, note(ctx, app_of(ctx))).json()["outcome"] == "ignored"
    assert events(ctx, rid) == []


def test_operation_declares_the_cluster_bearer(hooked):
    client, *_ = hooked
    spec = client.get("/openapi.json").json()
    op = spec["paths"][URL]["post"]
    assert op["security"] == [{"ArgoClusterBearer": []}]
    scheme = spec["components"]["securitySchemes"]["ArgoClusterBearer"]
    assert (scheme["type"], scheme["scheme"]) == ("http", "bearer")
    assert "401" in op["responses"] and "429" in op["responses"]


def test_refused_credential_does_not_acquire_the_body(hooked, monkeypatch):
    from starlette.requests import Request
    client, *_ = hooked
    reads = []
    original = Request.body

    async def observe(request):
        reads.append(request.url.path)
        return await original(request)

    monkeypatch.setattr(Request, "body", observe)
    assert post(client, b"{}", token="unknown").status_code == 401
    assert URL not in reads
    assert post(client, b"{}").status_code == 422 and URL in reads


def test_setup_keeps_secret_material_out_of_arguments_and_shared_temp_paths():
    from pathlib import Path
    guide = (Path(__file__).resolve().parents[3] / "docs/13-crc-deployment.md").read_text()
    start = guide.index("CLUSTER=CRC", guide.index("CMAPI_ARGOCD_WEBHOOK_TOKENS_DIR"))
    setup = guide[start:guide.index("# 2.", start)]
    assert '--patch-file="$token_dir/patch.json"' in setup and "--type merge -p " not in setup
    assert "umask 077" in setup and "mktemp -d" in setup and "trap " in setup
    assert '--field-manager="cmapi-webhook-$CLUSTER"' in setup


def test_authentication_compares_every_cluster_with_compare_digest(monkeypatch):
    from cmapi.core import argocd_webhook
    compared = []
    compare = argocd_webhook.hmac.compare_digest

    def observe(sent, known):
        compared.append(known)
        return compare(sent, known)

    monkeypatch.setattr(argocd_webhook.hmac, "compare_digest", observe)
    assert argocd_webhook.authenticate({"A1": b"sample-a", "B1": b"sample-b"}, "Bearer sample-a") == "A1"
    assert compared == [b"sample-a", b"sample-b"]


def test_projected_secret_reads_new_keys_before_public_aliases(tmp_path):
    from cmapi.core.argocd_webhook import tokens
    for name in ("old", "new"):
        directory = tmp_path / (".." + name)
        directory.mkdir()
        (directory / "A1").write_bytes(name.encode())
    (tmp_path / "..new" / "B1").write_bytes(b"new")
    data = tmp_path / "..data"
    data.symlink_to("..old")
    (tmp_path / "A1").symlink_to("..data/A1")
    assert tokens(tmp_path) == {"A1": b"old"}
    pending = tmp_path / "..next"
    pending.symlink_to("..new")
    pending.replace(data)
    assert tokens(tmp_path) == {"A1": b"new", "B1": b"new"}
