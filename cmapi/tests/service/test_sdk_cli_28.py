"""The SDK and the CLI generated from the API contract are versioned with it (#28, the story's second criterion).

cmapi-sdk/generate.py runs on the generator's own hashed set, named by CMAPI_SDK_PYTHON (the service job makes it from
cmapi-sdk/requirements.txt; CMAPI_REQUIRE_SDK=1 there fails rather than skips without it). From the committed contract it must
make an SDK whose version is the contract's and cmapi's, that carries the contract it came from byte for byte, with one
command for each operation; the same contract must give the same files again, and the wheel must build. Then the CLI, in that
other interpreter, calls this app over a real socket: a read with no token, a read with one, a dry run that sends a body, a
problem with exit 1, and a write that gets an Idempotency-Key of its own.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import socket
import subprocess
import threading
import time

import pytest
import uvicorn

ROOT = pathlib.Path(__file__).resolve().parents[3]
CONTRACT = ROOT / "cmapi/contract/openapi.json"
OLA = dict(roles=["cmapi-requester"], groups=["/cmapi/app-cmapi-rbac-requester"])
NS = {"namespace": "payments-dev", "tier": "small", "labels": {"cmapi.net/team": "payments", "cmapi.net/cost-center": "cc-4410"},
      "annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"}, "justification": "Payments service dev namespace"}


def generator_python() -> str:
    python = os.environ.get("CMAPI_SDK_PYTHON")
    if python:
        return python
    if os.environ.get("CMAPI_REQUIRE_SDK") == "1":
        pytest.fail("CMAPI_REQUIRE_SDK=1 and no CMAPI_SDK_PYTHON: the generator's interpreter (cmapi-sdk/README.md)")
    pytest.skip("no CMAPI_SDK_PYTHON: the generator's interpreter (cmapi-sdk/README.md)")


def generate(python: str, out: pathlib.Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run([python, str(ROOT / "cmapi-sdk/generate.py"), "--out", str(out), *extra],
                          capture_output=True, text=True, timeout=600)


def tree_digest(folder: pathlib.Path) -> dict[str, str]:
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}


@pytest.fixture(scope="module")
def sdk(tmp_path_factory) -> tuple[str, pathlib.Path]:
    python = generator_python()
    out = tmp_path_factory.mktemp("sdk") / "cmapi-sdk"
    done = generate(python, out)
    assert done.returncode == 0, done.stdout + done.stderr
    return python, out


def cli(sdk: tuple[str, pathlib.Path], *args: str, url: str | None = None, token: str | None = None,
        stdin: str | None = None) -> subprocess.CompletedProcess:
    python, out = sdk
    env = {k: v for k, v in os.environ.items() if not k.startswith("CMAPI_")}
    env["PYTHONPATH"] = str(out)
    if url:
        env["CMAPI_URL"] = url
    if token:
        env["CMAPI_TOKEN"] = token
    return subprocess.run([python, "-m", "cmapi_sdk.cli", *args], capture_output=True, text=True, env=env, input=stdin,
                          timeout=120)


def test_the_sdk_is_the_contracts_version_and_carries_it(sdk):
    _, out = sdk
    spec = json.loads(CONTRACT.read_text())
    cmapi_version = re.search(r'^version = "([^"]+)"$', (ROOT / "cmapi/pyproject.toml").read_text(), re.M).group(1)
    sdk_version = re.search(r'^version = "([^"]+)"$', (out / "pyproject.toml").read_text(), re.M).group(1)
    assert sdk_version == spec["info"]["version"] == cmapi_version
    assert (out / "cmapi_sdk/openapi.json").read_bytes() == CONTRACT.read_bytes()
    assert cli(sdk, "--version").stdout.strip() == f"cmapi-sdk {cmapi_version}"


def test_every_operation_is_a_command_that_calls_its_generated_function(sdk):
    _, out = sdk
    spec = json.loads(CONTRACT.read_text())
    operations = {o["operationId"]: (m.upper(), p) for p, item in spec["paths"].items() for m, o in item.items()
                  if m in ("get", "put", "post", "patch", "delete")}
    table = json.loads((out / "cmapi_sdk/commands.json").read_text())
    assert {e["operationId"]: (e["method"], e["path"]) for e in table} == operations
    listed = cli(sdk, "commands").stdout.splitlines()
    assert sorted(line.split()[0] for line in listed) == sorted(op.replace("_", "-") for op in operations)
    for entry in table:
        source = (out / (entry["module"].replace(".", "/") + ".py")).read_text()
        assert f'"method": "{entry["method"].lower()}"' in source, entry


def test_the_same_contract_gives_the_same_sdk_and_its_wheel_builds(sdk, tmp_path):
    python, out = sdk
    again = tmp_path / "again"
    done = generate(python, again, "--wheel", str(tmp_path / "wheels"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert tree_digest(again) == tree_digest(out)
    version = json.loads(CONTRACT.read_text())["info"]["version"]
    assert [p.name for p in (tmp_path / "wheels").glob("*.whl")] == [f"cmapi_sdk-{version}-py3-none-any.whl"]


def test_a_contract_whose_version_is_not_cmapis_is_refused(sdk, tmp_path):
    python, _ = sdk
    spec = json.loads(CONTRACT.read_text())
    spec["info"]["version"] = "9.9.9"
    other = tmp_path / "openapi.json"
    other.write_text(json.dumps(spec))
    done = generate(python, tmp_path / "out", "--contract", str(other))
    assert done.returncode != 0 and "the contract is version 9.9.9" in done.stderr


@pytest.fixture
def served(world):
    """The app of `world` on a real socket, so the CLI in its own interpreter reaches it. TestClient already ran the lifespan."""
    client, *_ , keys = world
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(client.app, host="127.0.0.1", port=port, lifespan="off", log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "uvicorn did not start"
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}", keys
    finally:
        server.should_exit = True
        thread.join(10)


def test_the_cli_calls_the_api(sdk, served, tmp_path):
    url, keys = served
    version = cli(sdk, "core-version", url=url)
    assert version.returncode == 0, version.stderr
    assert json.loads(version.stdout)["version"] == json.loads(CONTRACT.read_text())["info"]["version"]

    token = keys.token("ola", **OLA)
    me = cli(sdk, "core-me", url=url, token=token)
    assert me.returncode == 0 and json.loads(me.stdout)["username"] == "ola", me.stderr

    body = tmp_path / "ns.json"
    body.write_text(json.dumps(NS))
    plan = cli(sdk, "namespaces-create-namespace", "--cluster-id", "CRC", "--dry-run", "true", "--body", str(body),
               url=url, token=token)
    assert plan.returncode == 0, plan.stderr
    answer = json.loads(plan.stdout)
    assert answer["planHash"] and any("payments-dev" in path for path in answer["files"]), answer
    assert "Idempotency-Key: " in plan.stderr          # a write's own key, printed so a retry can send it again

    missing = cli(sdk, "requests-get-request", "--request-id", "REQ-19700101-0001", url=url, token=token)
    assert missing.returncode == 1 and missing.stdout == ""
    assert json.loads(missing.stderr)["status"] == 404

    unauthenticated = cli(sdk, "core-me", url=url)
    assert unauthenticated.returncode == 1 and json.loads(unauthenticated.stderr)["code"] == "unauthenticated"

    stdin = cli(sdk, "namespaces-create-namespace", "--cluster-id", "CRC", "--dry-run", "true", "--body", "-",
                "--idempotency-key", "cli-test-key", url=url, token=token, stdin=json.dumps(NS))
    assert stdin.returncode == 0 and "Idempotency-Key: " not in stdin.stderr, stdin.stderr
