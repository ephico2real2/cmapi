"""Run the local walk with HTTP replies and kubectl output supplied here. No cluster or Keycloak."""
import datetime
import re
import runpy
import subprocess
from datetime import date, timedelta
from unittest.mock import Mock

import httpx
import pytest

from cmapi.core.errors import Problem


@pytest.fixture
def demo(ex, monkeypatch):
    monkeypatch.setattr(httpx, "post", Mock(return_value=httpx.Response(200, json={"access_token": "demo"})))
    health = {"instance": "local", "cluster": {"id": "local", "flavour": "kind"}, "issuer": "local"}
    monkeypatch.setattr(httpx, "get", Mock(return_value=httpx.Response(200, json=health)))
    monkeypatch.setattr(subprocess, "run", Mock(return_value=Mock(stdout="kubectl")))

    def run(*, dry_run=None, prune=None):
        creates = []
        approval = {"auto": "auto", "autoFallback": None, "slots": [], "reasons": []}
        requester = {"requester": {"username": "ola", "employeeId": "1001"}, "automated": False}
        request = {"requestId": "req", "status": "synced", "events": [], "approval": approval, "requester": requester}
        refused = httpx.Response(403, json=Problem.forbidden("Missing permission").body())

        def respond(method, url, json, params, **kwargs):
            path = url.split("/api/v1")[1]
            if path == "/me":
                return httpx.Response(200, json={"roles": [], "identity": {"employeeId": None}, "access": {"permissions": []}})
            if path == "/tiers":
                return httpx.Response(200, json={"catalogHash": "hash", "environments": {"dev": {"tiers": [], "custom": False}}})
            if path.endswith("/namespaces"):
                if json["namespace"] == "payments-dev":
                    creates.append(json)
                    if params.get("dryRun") and dry_run is not None:
                        return dry_run
                elif params.get("dryRun") and json["namespace"] not in ("ledger-dev", "payments-ci2"):
                    return refused
            if (path.endswith(":approve") and not json) or path.endswith("/agent-sandbox"):
                return refused
            if path.endswith(":extend") and json["days"] == 40:
                return httpx.Response(422, json=Problem.unprocessable("expiration-limit", "Too long").body())
            if params.get("dryRun"):
                return httpx.Response(200, json={**request, "changes": [], "capacity": {}, "planHash": "hash"})
            if path in ("/requests", "/quotas"):
                page = {"total": 0, "nextCursor": None, "from": 0, "to": 0}
                return httpx.Response(200, json={"items": [], "page": page, "facets": {}})
            if method == "DELETE":
                request["status"] = "awaiting_prune"
            if path == "/admin/prune:confirm":
                assert json == {"namespace": "payments-ci-dev"}
                return prune
            if path == "/admin/git-log":
                return httpx.Response(200, json={"log": []})
            return httpx.Response(200, json=request)

        monkeypatch.setattr(httpx, "request", respond)
        runpy.run_path(str(ex / "local/demo.py"), run_name="__main__")
        return creates

    return run


@pytest.mark.parametrize("today,status,state", [
    (date(2032, 2, 29), 200, "synced"),
    (date(2040, 12, 31), 202, "awaiting_prune"),
])
def test_demo_plans_and_submits_the_same_future_date_and_shows_prune_events(demo, monkeypatch, capsys, today, status, state):
    class Today(date):
        @classmethod
        def today(cls):
            return today

    monkeypatch.setattr(datetime, "date", Today)
    event = {"at": "now", "status": state, "by": "opal", "note": "prune event"}
    plan, submit = demo(prune=httpx.Response(status, json={"status": state, "events": [event]}))
    expiry = (today + timedelta(days=30)).isoformat()
    assert plan["expiresAt"] == submit["expiresAt"] == expiry
    output = capsys.readouterr().out
    assert f"expires {expiry}" in output
    assert "bot-user deletes it -> 403 forbidden: Missing permission" in output
    assert f"opal confirms the prune -> {status} {state}" in output and "prune event" in output
    assert "14. cluster-configs" in output


@pytest.mark.parametrize("step,status,code,detail", [
    ("dry_run", 422, "expiration-in-past", "The expiry must be after today"),
    ("prune", 412, "precondition-failed", "The namespace was replaced"),
    ("prune", 503, "cluster-unreachable", "Cannot tell that the namespace is gone"),
])
def test_demo_prints_the_problem_and_stops_cleanly(demo, capsys, step, status, code, detail):
    response = httpx.Response(status, json=Problem(status, code, detail).body())
    with pytest.raises(SystemExit) as stopped:
        demo(**{step: response})
    assert stopped.value.code == 1
    output = capsys.readouterr().out
    assert f"{status} {code}" in output and detail in output
    assert "14. cluster-configs" not in output


def test_demo_prints_a_plain_text_http_error(demo, monkeypatch, capsys):
    monkeypatch.setattr(httpx, "get", Mock(return_value=httpx.Response(502, text="API offline")))
    with pytest.raises(SystemExit) as stopped:
        demo()
    assert stopped.value.code == 1
    assert "GET /healthz -> 502 Bad Gateway: API offline" in capsys.readouterr().out


def test_run_sh_downloads_the_kyverno_that_the_image_pins(ex):
    """run.sh puts its kyverno on PATH for the unit tests, and they require the image's version (test_policygen.py)."""
    pin = re.search(r"^ARG KYVERNO_VERSION=(\S+)$", (ex.parent / "cmapi/Containerfile").read_text(), re.M).group(1)
    assert f"KYVERNO_VER={pin} " in (ex / "local/run.sh").read_text()
    install = (ex / "local/INSTALL.md").read_text()
    assert f"| Kyverno CLI | {pin.removeprefix('v')}," in install
    assert f"download/{pin}/kyverno-cli_{pin}_" in install


def test_run_sh_runs_keycloak_in_a_container_when_java_does_not_run(ex, tmp_path):
    """macOS has /usr/bin/java with no JDK installed. That stub fails, so the Keycloak tarball could not start."""
    stub = tmp_path / "bin/java"
    stub.parent.mkdir()
    stub.write_text("#!/bin/sh\necho 'Unable to locate a Java Runtime.' >&2\nexit 1\n")
    stub.chmod(0o755)
    env = {"PATH": f"{stub.parent}:/usr/bin:/bin", "HOME": str(tmp_path), "CMAPI_STACK": str(tmp_path / "stack"),
           "CLUSTER": "kind"}
    out = subprocess.run(["bash", str(ex / "local/run.sh"), "status"], env=env, capture_output=True, text=True,
                         timeout=60).stdout
    assert re.search(r"^keycloak +docker ", out, re.M), out


def test_run_sh_demo_starts_from_fresh_data(ex, tmp_path):
    """`./run.sh demo` after `./run.sh` met payments-dev from the last run: 409 namespace-exists at step 4."""
    stubs, stack, log = tmp_path / "bin", tmp_path / "stack", tmp_path / "calls.log"
    (stack / "venv/bin").mkdir(parents=True)
    stubs.mkdir()
    for name in ("kubectl", "pkill", "curl", "sleep"):
        (stubs / name).write_text(f'#!/bin/sh\necho "{name} $*" >> {log}\n')
    (stack / "venv/bin/python").write_text(f'#!/bin/sh\necho "python $*" >> {log}\n')
    for f in [*stubs.iterdir(), stack / "venv/bin/python"]:
        f.chmod(0o755)
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(tmp_path), "CMAPI_STACK": str(stack), "CLUSTER": "kind",
           "KEYCLOAK": "docker"}
    script = tmp_path / "local/run.sh"           # a copy, so that run_demo's transcript.txt is written here
    script.parent.mkdir()
    script.write_text((ex / "local/run.sh").read_text())
    subprocess.run(["bash", str(script), "demo"], env=env, capture_output=True, text=True, timeout=60, check=True)
    calls = log.read_text().splitlines()
    reset = calls.index("kubectl delete ns -l cmapi.net/managed=true --wait=true")
    assert calls.index("pkill -f uvicorn app:app") < reset < calls.index("python demo.py")
