"""POST /api/v1/admin/reload and the watch of the config files (core/reload.py): the instance's rules reload with no restart, all
or nothing; a file that is not valid keeps the running configuration; a change to a file that needs a restart is refused.

Each test runs the app on its own copy of the suite's configuration folder, which it then edits as an update of the mounted
ConfigMap would.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_reload_26.py -q -W ignore
"""
from __future__ import annotations

import shutil

import pytest
import yaml
from prometheus_client import REGISTRY
from sqlalchemy import text

from conftest import build_world
from test_flow import OLA, auth

URL = "/api/v1/admin/reload"
ADMIN = dict(roles=["cmapi-admin"], groups=["/cmapi/app-cmapi-rbac-admin"])


@pytest.fixture
def own(test_config, fresh_db, keys, monkeypatch, tmp_path):
    d = tmp_path / "config"
    shutil.copytree(test_config, d)
    with build_world(d, keys, monkeypatch) as w:
        yield (*w, d)


def reload(client, keys, who=("ada", ADMIN)):
    return client.post(URL, json={}, headers=auth(keys, who[0], **who[1]))


def edit(path, fn):
    doc = yaml.safe_load(path.read_text())
    fn(doc)
    path.write_text(yaml.safe_dump(doc, sort_keys=False))


def small_description(client, keys) -> str:
    body = client.get("/api/v1/tiers/small?environment=dev", headers=auth(keys, "ola", **OLA)).json()
    return body["environments"]["dev"]["description"]


def failed(file: str) -> float | None:
    return REGISTRY.get_sample_value("cmapi_config_reload_failed", {"file": file})


def test_a_changed_tier_catalog_reloads_and_the_api_serves_it(own):
    client, ctx, git, kube, validator, keys, d = own
    before_hash, before_pipeline = ctx.cfg.tiers.catalog_hash, ctx.pipeline
    edit(d / "tiers.yaml", lambda t: t["tiers"]["small"].update(description="Reloaded sandbox"))
    r = reload(client, keys)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["outcome"] == "reloaded" and body["changed"] == ["tiers.yaml"] and body["othersWithinSeconds"] == 30
    assert small_description(client, keys) == "Reloaded sandbox"
    assert ctx.cfg.tiers.catalog_hash != before_hash, "the catalog's hash is the new catalog's"
    assert ctx.pipeline is not before_pipeline and ctx.pipeline.cfg is ctx.cfg, "the pipeline plans with the new rules"
    assert reload(client, keys).json()["outcome"] == "unchanged"
    with ctx.db.session() as s:
        details = s.execute(text("SELECT detail FROM audit_events WHERE action = 'config.reload' ORDER BY id")).scalars().all()
    assert [x["outcome"] for x in details] == ["reloaded", "unchanged"]


def test_a_file_that_is_not_valid_keeps_the_running_configuration(own):
    client, ctx, git, kube, validator, keys, d = own
    running, rules = ctx.cfg, (d / "approval-rules.yaml").read_text()
    edit(d / "tiers.yaml", lambda t: t["tiers"]["small"].update(description="Never served"))
    edit(d / "approval-rules.yaml", lambda a: a.update(environments={}))
    r = reload(client, keys)
    assert r.status_code == 422 and r.json()["code"] == "config-invalid", r.text
    assert any(p.startswith("approval-rules.yaml") for p in r.json()["problems"])
    assert ctx.cfg is running and small_description(client, keys) != "Never served", "nothing of the new files runs"
    assert failed("approval-rules.yaml") == 1
    # The file is corrected: the reload takes the tier change, and the failure clears.
    (d / "approval-rules.yaml").write_text(rules)
    r = reload(client, keys)
    assert r.status_code == 200 and r.json()["changed"] == ["tiers.yaml"], r.text
    assert small_description(client, keys) == "Never served" and failed("approval-rules.yaml") == 0


def test_rules_that_name_a_guard_this_build_lacks_are_refused_and_the_running_rules_stay(own):
    """A release that adds a policy guard (#996: decreaseOnly, noRiskVerdict, decreaseAtMost50Pct) ships it in the image and
    names it in approval-rules.yaml, and the ConfigMap is applied before the Deployments (deploy/manifests/README.md). The
    pods of the image before it then read rules whose guard they do not have: the watch's reload refuses them and they go on
    deciding with the rules they started with. A process that starts on such rules does not start (ApprovalRules), so a
    guard's name is never dropped in silence and a policy never runs with fewer guards than its file names."""
    from cmapi.core.approvals import ApprovalRules
    client, ctx, git, kube, validator, keys, d = own
    running = ctx.cfg

    def from_a_later_release(a):
        a["autoApproval"]["policies"].append({"name": "later", "match": {"plugin": "namespaces", "actions": ["update"]},
                                              "guards": ["guardOfALaterRelease"]})
    edit(d / "approval-rules.yaml", from_a_later_release)
    r = reload(client, keys)
    assert r.status_code == 422 and r.json()["code"] == "config-invalid", r.text
    assert any("unknown guard guardOfALaterRelease" in p for p in r.json()["problems"]), r.json()["problems"]
    assert ctx.cfg is running and failed("approval-rules.yaml") == 1, "the running rules stay, and the metric says so"
    ctx.reloader.watch_once()                                # the other pods' path: refused again, and still running
    assert ctx.cfg is running
    with pytest.raises(ValueError, match="policy later: unknown guard guardOfALaterRelease"):
        ApprovalRules(yaml.safe_load((d / "approval-rules.yaml").read_text()), set(ctx.cfg.allowed_environments))


def test_a_change_that_needs_a_restart_is_refused_whole(own):
    """clusters.yaml changed beside tiers.yaml: nothing reloads, not even tiers.yaml, and the answer names the file."""
    client, ctx, git, kube, validator, keys, d = own
    running = ctx.cfg
    edit(d / "tiers.yaml", lambda t: t["tiers"]["small"].update(description="Not alone"))
    (d / "clusters.yaml").write_text((d / "clusters.yaml").read_text().replace("region: us-central", "region: us-east"))
    r = reload(client, keys)
    assert r.status_code == 409 and r.json()["code"] == "reload-needs-restart" and r.json()["files"] == ["clusters.yaml"]
    assert ctx.cfg is running and small_description(client, keys) != "Not alone"
    assert failed("clusters.yaml") == 1


def test_the_watch_reloads_a_changed_file_and_logs_a_refusal_once(own, monkeypatch):
    """The worker and every other API replica: no call reaches them, their watch reads the same files."""
    client, ctx, git, kube, validator, keys, d = own
    edit(d / "tiers.yaml", lambda t: t["tiers"]["small"].update(description="Seen by the watch"))
    ctx.reloader.watch_once()
    assert small_description(client, keys) == "Seen by the watch"
    calls = []
    from cmapi.core import reload as mod
    monkeypatch.setattr(mod.log, "warning", lambda event, **kw: calls.append(event))
    (d / "tiers.yaml").write_text("tiers: [not, a, catalog]\n")
    ctx.reloader.watch_once()
    ctx.reloader.watch_once()
    assert calls == ["config_reload_refused"], "a refused set of files is logged once, not at every pass"
    assert small_description(client, keys) == "Seen by the watch"


def test_only_admin_reload_may_reload(own):
    client, ctx, git, kube, validator, keys, d = own
    r = reload(client, keys, who=("ola", OLA))
    assert r.status_code == 403 and "admin:reload" in r.json()["detail"]


def test_a_reload_during_authorization_pins_the_request(own, monkeypatch):
    client, ctx, git, kube, validator, keys, d = own
    old = small_description(client, keys)
    edit(d / "tiers.yaml", lambda t: t["tiers"]["small"].update(description="New generation"))
    require = ctx.cfg.roles.require

    def check_then_reload(*args, **kwargs):
        require(*args, **kwargs)
        ctx.reloader.watch_once()

    monkeypatch.setattr(ctx.cfg.roles, "require", check_then_reload)
    assert small_description(client, keys) == old
    assert small_description(client, keys) == "New generation"


def test_files_switch_after_restart_check(own, monkeypatch):
    from cmapi.core import context
    client, ctx, git, kube, validator, keys, d = own
    edit(d / "tiers.yaml", lambda t: t["tiers"]["small"].update(description="New tier"))
    load = context.load_instance
    name = ctx.cfg.name

    def switch(directory, metadata_keys):
        edit(d / "instance.yaml", lambda x: x["instance"].update(name="next-generation"))
        return load(directory, metadata_keys)

    monkeypatch.setattr(context, "load_instance", switch)
    assert reload(client, keys).status_code == 200
    assert ctx.cfg.name == name
    assert reload(client, keys).status_code == 409


def test_missing_required_file_is_an_invalid_reload(own):
    client, ctx, git, kube, validator, keys, d = own
    running = ctx.cfg
    (d / "authz-roles.yaml").unlink()
    response = reload(client, keys)
    assert response.status_code == 422 and response.json()["code"] == "config-invalid"
    assert ctx.cfg is running


def test_metric_identifies_the_entire_file_set(own):
    client, ctx, git, kube, validator, keys, d = own

    def label():
        from cmapi.core.observability import CONFIG_INFO
        [sample] = CONFIG_INFO.collect()[0].samples
        return sample.labels["hash"]

    (d / "adoption.yaml").write_text("{}\n")
    ctx.reloader.watch_once()
    original = label()
    edit(d / "tiers.yaml", lambda t: t["tiers"]["small"].update(description="New generation"))
    ctx.reloader.watch_once()
    import hashlib
    import json
    assert label() == hashlib.sha256(json.dumps(ctx.reloader.running, sort_keys=True).encode()).hexdigest()
    assert label() != original


def test_watch_clears_failure_on_exact_rollback(own):
    client, ctx, git, kube, validator, keys, d = own
    path = d / "approval-rules.yaml"
    previous = path.read_bytes()
    path.write_text("invalid: [")
    ctx.reloader.watch_once()
    assert failed("approval-rules.yaml") == 1
    path.write_bytes(previous)
    ctx.reloader.watch_once()
    assert failed("approval-rules.yaml") == 0


@pytest.mark.parametrize("kind", ["json", "yaml"])
def test_expiration_reload_updates_the_served_contract(own, kind):
    client, ctx, git, kube, validator, keys, d = own
    url = f"/openapi.{kind}"
    previous = client.get(url)
    edit(d / "expiration.yaml", lambda doc: doc["environments"]["dev"].update(maxLifetimeDays=45))
    assert reload(client, keys).status_code == 200
    fresh = client.get(url, headers={"If-None-Match": previous.headers["etag"]})
    assert fresh.status_code == 200 and fresh.headers["etag"] != previous.headers["etag"]
    schema = yaml.safe_load(fresh.content)["components"]["schemas"]["NamespaceCreate"]
    assert schema["properties"]["expiresAt"]["x-cmapi-expiration"]["environments"]["dev"]["maxLifetimeDays"] == 45
