"""Check the load driver at its HTTP boundary."""
import io
import json
import sys
from pathlib import Path

import httpx
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "deploy/loadtest"))
import driver


def test_repo_bootstrap(monkeypatch):
    paths = []

    def respond(request):
        paths.append(request.url.path)
        assert request.method == "POST"
        expected = httpx.BasicAuth("cmapi-bot", "fixture")
        sample = next(expected.auth_flow(httpx.Request("POST", request.url)))
        assert request.headers["Authorization"] == sample.headers["Authorization"]
        assert json.loads(request.content) == {
            "name": "config", "auto_init": True, "private": True, "default_branch": "main",
        }
        return httpx.Response(201)

    monkeypatch.setattr(sys, "stdin", io.StringIO("fixture\n"))
    monkeypatch.setattr(driver, "git_client", lambda **kw: httpx.Client(
        base_url="https://fixture.invalid/api/v1", transport=httpx.MockTransport(respond), **kw))
    driver.create_repo()
    assert paths == ["/api/v1/user/repos"]


@pytest.mark.parametrize("mutation", ["none", "empty", "missing", "renamed", "duplicate", "unhealthy", "recording"])
def test_shipped_alerts(monkeypatch, mutation):
    manifest = (ROOT / "deploy/manifests/environments/crc/50-monitoring.yaml").read_text()
    rule, = (d for d in yaml.safe_load_all(manifest) if d and d["kind"] == "PrometheusRule")
    groups = [{"name": g["name"], "rules": [
        {"name": r["alert"], "type": "alerting", "health": "ok"} for r in g["rules"]
    ]} for g in rule["spec"]["groups"]]
    rules = groups[0]["rules"]
    if mutation == "empty":
        rules.clear()
    elif mutation == "missing":
        rules.pop()
    elif mutation == "renamed":
        rules[0]["name"] = "Unrelated"
    elif mutation == "duplicate":
        rules.append(rules[0])
    elif mutation == "unhealthy":
        rules[0]["health"] = "err"
    elif mutation == "recording":
        rules[0]["type"] = "recording"

    def get(url, **kwargs):
        data = {"groups": groups} if url.endswith("/rules") else {"result": [{"value": [0, "1"]}]}
        return httpx.Response(200, request=httpx.Request("GET", url), json={"data": data})

    monkeypatch.setattr(sys, "stdin", io.StringIO(manifest))
    monkeypatch.setattr(driver.httpx, "get", get)
    if mutation == "none":
        driver.prometheus("fixture")
    else:
        with pytest.raises(RuntimeError, match="rule inventory"):
            driver.prometheus("fixture")
