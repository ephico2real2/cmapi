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


def test_the_generator_replaces_only_its_own_output(sdk, tmp_path):
    """A mistyped --out must not take a directory with it (as deploy/render.sh: only an empty folder or an earlier render)."""
    python, _ = sdk
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "notes.txt").write_text("keep")
    refused = generate(python, foreign)
    assert refused.returncode != 0 and "not an earlier generation" in refused.stderr, refused.stdout + refused.stderr
    assert (foreign / "notes.txt").read_text() == "keep"
    assert [p.name for p in tmp_path.iterdir()] == ["foreign"], "the refusal left a working folder behind"

    earlier = tmp_path / "earlier"
    earlier.mkdir()
    (earlier / "pyproject.toml").write_text("# Generated by cmapi-sdk/generate.py from the cmapi API contract, info.version 0.0.0.\n")
    (earlier / "stale.py").write_text("")
    again = generate(python, earlier)
    assert again.returncode == 0, again.stdout + again.stderr
    assert not (earlier / "stale.py").exists() and (earlier / "cmapi_sdk/commands.json").is_file()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["earlier", "foreign"]


def test_the_cli_keeps_the_token_to_itself_and_a_redirect_is_not_done(sdk):
    """Against a server that echoes the request and answers a redirect: the token is never printed, the write exits 1, and the
    Idempotency-Key the CLI made is the one the server got, the first time and on the retry with it."""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from uuid import UUID, uuid4

    token = uuid4().hex          # made here: never a real token
    keys: list[str | None] = []

    class Echo(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            keys.append(self.headers.get("Idempotency-Key"))
            echo = self.headers["Authorization"].encode()
            self.send_response(307)
            self.send_header("Location", "/elsewhere")
            self.send_header("X-Echo", self.headers["Authorization"])
            self.send_header("Content-Length", str(len(echo)))
            self.end_headers()
            self.wfile.write(echo)

    with HTTPServer(("127.0.0.1", 0), Echo) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            first = cli(sdk, "--include", "operations-start", "--body", "-", url=url, token=token, stdin='{"template": "reconcile"}')
            retry = cli(sdk, "--include", "operations-start", "--body", "-", "--idempotency-key", str(keys[0]),
                        url=url, token=token, stdin='{"template": "reconcile"}')
        finally:
            server.shutdown()
            thread.join(10)
    for done in (first, retry):
        assert done.returncode == 1 and done.stdout == "", done.stdout + done.stderr
        assert token not in done.stderr and "x-echo: bearer [redacted]" in done.stderr.lower(), done.stderr
    assert UUID(keys[0]).version == 4 and keys == [keys[0], keys[0]]
    assert f"Idempotency-Key: {keys[0]}" in first.stderr

    # A token goes over https only, or to this machine: refused before any request, and never repeated in a usage error.
    plain = cli(sdk, "core-me", url="http://cmapi.example.invalid", token=token)
    assert plain.returncode != 0 and "https only" in plain.stderr and token not in plain.stderr
    misplaced = cli(sdk, "core-me", "--token", token, url="https://cmapi.example.invalid")
    assert misplaced.returncode == 2 and token not in misplaced.stderr, misplaced.stderr
    # No answer is a line on stderr and exit 1, not a traceback.
    nobody = cli(sdk, "core-version", url="http://127.0.0.1:1")
    assert nobody.returncode == 1 and "Traceback" not in nobody.stderr and "no answer from" in nobody.stderr, nobody.stderr


def test_the_sdk_clients_repr_holds_no_token(sdk):
    python, out = sdk
    program = (
        "from uuid import uuid4\n"
        "from cmapi_sdk import AuthenticatedClient\n"
        "token = uuid4().hex\n"
        "client = AuthenticatedClient(base_url='https://cmapi.example.invalid', token=token)\n"
        "assert token not in repr(client), repr(client)\n"
        "with client:\n"
        "    assert token not in repr(client), repr(client)\n"
    )
    done = subprocess.run([python, "-c", program], env={**os.environ, "PYTHONPATH": str(out)}, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr.replace("\n", " ")[:400]
