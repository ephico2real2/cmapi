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
    assert re.search(rf"\bKYVERNO_VER={re.escape(pin)}(?=\s|$)", (ex / "local/run.sh").read_text())
    install = (ex / "local/INSTALL.md").read_text()
    assert f"| Kyverno CLI | {pin.removeprefix('v')}," in install
    assert f"download/{pin}/kyverno-cli_{pin}_" in install


def stub(path, body=""):
    path.write_text(f'#!/bin/sh\necho "{path.name} $*" >> "$CMAPI_STACK/calls.log"\n{body}\n')
    path.chmod(0o755)


@pytest.fixture
def run_sh(ex, tmp_path):
    # Copy the script so run_demo writes its transcript here.
    script = tmp_path / "run.sh"
    script.write_text((ex / "local/run.sh").read_text())
    (tmp_path / "git").mkdir()
    (tmp_path / "git/old").touch()
    (tmp_path / "bin").mkdir()
    (tmp_path / "venv/bin").mkdir(parents=True)
    stub(tmp_path / "bin/java", "echo 'Unable to locate a Java Runtime.' >&2\nexit 1")
    stub(tmp_path / "bin/kyverno", 'test "$1" = version && echo "Version: v1.20.0"')
    stub(tmp_path / "bin/kubectl")
    stub(tmp_path / "bin/pkill")
    stub(tmp_path / "bin/sleep", "exec /bin/sleep 0.1")
    stub(tmp_path / "bin/curl", 'test -f "$CMAPI_STACK/uvicorn.pid"')
    stub(tmp_path / "venv/bin/python", """
if [ "$2" = uvicorn ]; then
    echo $$ > "$CMAPI_STACK/uvicorn.pid"
fi
""")

    def run(command, timeout=60, **options):
        env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "CMAPI_STACK": str(tmp_path),
               "CLUSTER": "kind", **options}
        result = subprocess.run(["bash", str(script), command], env=env, capture_output=True, text=True, timeout=timeout)
        return result, (tmp_path / "calls.log").read_text().splitlines()

    return run


def test_run_sh_runs_keycloak_in_a_container_when_java_does_not_run(run_sh, tmp_path):
    """macOS has /usr/bin/java with no JDK installed. That stub fails, so the Keycloak tarball could not start."""
    stub(tmp_path / "bin/curl", "exit 1")
    result, _ = run_sh("status")
    assert result.returncode == 0, result.stderr
    assert re.search(r"^keycloak +docker ", result.stdout, re.M), result.stdout


DELETE = "kubectl delete ns -l cmapi.net/managed=true --wait=true"


@pytest.mark.parametrize("cluster,options,delete", [
    ("kind", {}, True),
    ("existing", {}, False),
    ("existing", {"CMAPI_RESET": "yes"}, True),
])
def test_run_sh_demo_starts_from_fresh_data(run_sh, tmp_path, cluster, options, delete):
    """The demo reuses fixed names and the API keeps requests in memory."""
    result, calls = run_sh("demo", CLUSTER=cluster, **options)
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "git/old").exists()
    assert not any(call.startswith("pkill ") for call in calls)
    starts = [i for i, call in enumerate(calls) if call.startswith("python -m uvicorn ")]
    assert len(starts) == 1
    assert starts[0] < calls.index("python demo.py")
    assert (tmp_path / "run/cmapi.pid").read_text() == (tmp_path / "uvicorn.pid").read_text()
    if delete:
        assert calls.index(DELETE) < starts[0]
    else:
        assert not any(call.startswith("kubectl delete ") for call in calls)


def test_run_sh_demo_stops_for_another_api(run_sh, tmp_path):
    stub(tmp_path / "bin/curl", "exit 0")
    result, calls = run_sh("demo")
    assert result.returncode != 0
    assert "another API is running on :8000; stop it first" in result.stderr
    assert (tmp_path / "git/old").exists()
    assert not any(call.startswith(("pkill ", "kubectl delete ", "python ")) for call in calls)


def test_run_sh_demo_stops_when_namespace_delete_fails(run_sh, tmp_path):
    stub(tmp_path / "bin/kubectl", "exit 1")
    result, calls = run_sh("demo")
    assert DELETE in calls
    assert result.returncode != 0
    assert (tmp_path / "git/old").exists()
    assert "python demo.py" not in calls


@pytest.mark.parametrize("command", ["test", "demo"])
def test_run_sh_replaces_old_kyverno(run_sh, tmp_path, command):
    stub(tmp_path / "bin/kyverno", 'echo "Version: v1.16.2"')
    stub(tmp_path / "bin/curl", "exit 1")
    result, calls = run_sh(command)
    assert "kyverno version" in calls
    assert any("download/v1.20.0/kyverno-cli_v1.20.0_" in call for call in calls)
    assert result.returncode != 0
    assert not any(call.startswith("python ") for call in calls)


@pytest.fixture
def sleeper():
    """A process of this test's own, standing in for Keycloak or an unrelated program."""
    process = subprocess.Popen(["/bin/sleep", "60"])
    yield process
    process.kill()
    process.wait()


@pytest.mark.parametrize("command", ["stop", "down"])
def test_run_sh_stop_still_stops_keycloak_when_another_api_answers(run_sh, tmp_path, sleeper, command):
    """An API that run.sh did not start must not stop `./run.sh stop` or `down` halfway."""
    (tmp_path / "run").mkdir()
    (tmp_path / "run/keycloak.pid").write_text(f"{sleeper.pid}\n")
    stub(tmp_path / "bin/curl", "exit 0")
    stub(tmp_path / "bin/docker")
    stub(tmp_path / "bin/kind")
    result, calls = run_sh(command)
    assert "another API is running on :8000; stop it first" in result.stderr
    assert sleeper.wait(timeout=10) is not None
    assert not (tmp_path / "run/keycloak.pid").exists()
    if command == "down":
        assert any(call.startswith("kind delete cluster --name cmapi-local") for call in calls), calls
        assert not (tmp_path / "git").exists()


def test_run_sh_stop_does_not_kill_a_reused_pid(run_sh, tmp_path, sleeper):
    """A PID left by a crash may belong to another program by now."""
    (tmp_path / "run").mkdir()
    (tmp_path / "run/cmapi.pid").write_text(f"{sleeper.pid}\n")
    stub(tmp_path / "bin/curl", "exit 1")
    stub(tmp_path / "bin/docker")
    result, _ = run_sh("stop")
    assert sleeper.poll() is None
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "run/cmapi.pid").exists()


def test_run_sh_keeps_a_kyverno_that_writes_after_its_version_line(run_sh, tmp_path):
    """The real kyverno writes three lines; grep -q stops reading after the first (offline run, no download)."""
    stub(tmp_path / "bin/kyverno", 'echo "Version: v1.20.0"\n/bin/sleep 0.5\necho "Time: now"')
    stub(tmp_path / "bin/curl", "exit 1")
    result, calls = run_sh("test")
    assert result.returncode == 0, result.stderr
    assert not any("download/" in call for call in calls)


def test_run_sh_demo_does_not_hold_the_callers_pipe(ex, run_sh, tmp_path):
    """`./run.sh demo | sed` must end when run.sh ends, while the API keeps running."""
    stub(tmp_path / "venv/bin/python", """
if [ "$2" = uvicorn ]; then
    echo $$ > "$CMAPI_STACK/uvicorn.pid"
    exec /bin/sleep 30
fi
""")
    try:
        result, _ = run_sh("demo", timeout=10)
    except subprocess.TimeoutExpired:
        pytest.fail("run.sh demo returned, but a process it left still holds its stdout")
    finally:
        pid = tmp_path / "uvicorn.pid"
        if pid.exists():
            subprocess.run(["kill", pid.read_text().strip()])
    assert result.returncode == 0, result.stderr
