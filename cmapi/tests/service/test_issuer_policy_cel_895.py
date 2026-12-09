"""#895's review: the token issuer's admission policy (examples/baseline/cmapi-issuer-rbac.yaml), run in the API server's own
admission CEL code on the TokenRequest bodies cmapi's own client sends.

cmapi/tests/core/issuerpolicy/main.go compiles the policy's variables and validations with k8s.io/apiserver v0.35.1
(plugin/cel, as kube-apiserver 1.35 does) and evaluates them on TokenRequests decoded from JSON. The bodies come from
KubeClient.request_token over a stub transport, so a change to what cmapi sends is tested too. Here, not in tests/core, because
the client needs cmapi's own dependencies, which the reference-code job does not install. No database.
"""
from __future__ import annotations

import atexit
import functools
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import httpx
import pytest

from cmapi.core.clients.kube import KubeClient
from cmapi.core.cluster_tokens import MAX_WORKLOAD_TOKEN_SECONDS

TESTS = Path(__file__).resolve().parents[1]
BASELINE = TESTS.parents[1] / "examples/baseline/cmapi-issuer-rbac.yaml"
EVALUATOR = TESTS / "core/issuerpolicy"


@functools.cache
def evaluator() -> str:
    """issuerpolicy/main.go, built once per run. Skipped without go, failed instead under CMAPI_REQUIRE_GO=1, as CI sets it
    (kube_readers.py does the same)."""
    go = shutil.which("go")
    if not go:
        if os.environ.get("CMAPI_REQUIRE_GO") == "1":
            pytest.fail("CMAPI_REQUIRE_GO=1 and no go on PATH")
        pytest.skip("no go on PATH")
    out = Path(tempfile.mkdtemp(prefix="cmapi-issuerpolicy-"))
    atexit.register(shutil.rmtree, out, ignore_errors=True)
    r = subprocess.run([go, "build", "-o", str(out / "issuerpolicy"), "."], cwd=EVALUATOR, capture_output=True, text=True,
                       timeout=900)
    assert r.returncode == 0, r.stderr
    return str(out / "issuerpolicy")


def admitted(policy: Path, cases: list[dict]) -> list[bool]:
    r = subprocess.run([evaluator(), str(policy)], input=json.dumps(cases), capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def cmapis_bodies() -> list[dict]:
    """The TokenRequest bodies cmapi's own client sends (core/clients/kube.py request_token), as they leave it: an hour with no
    audiences, and with one."""
    sent: list[dict] = []

    def cluster(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(201, json={"spec": {"audiences": ["https://kubernetes.default.svc"]},
                                         "status": {"token": "inert", "expirationTimestamp": "2026-12-08T13:00:00Z"}})

    client = KubeClient("TEST", "https://fake.cluster:6443", "inert")
    client._client.close()
    client._client = httpx.Client(base_url="https://fake.cluster:6443", transport=httpx.MockTransport(cluster))
    client.request_token("team-a", "listed", 3600)
    client.request_token("team-a", "listed", 3600, ["vault"])
    return sent


def test_the_policy_in_the_api_servers_own_cel():
    """cmapi's own requests pass; a bound token, one over a day and an account the Namespace does not list are refused; the
    issuer's own renewal passes. Unset fields reach CEL as null keys ("null does not connote absence in CEL", cel-spec), so
    has() alone would refuse every request cmapi makes: the case that #895's first review fix got wrong."""
    def case(body: dict, namespace: str = "team-a", account: str = "listed") -> dict:
        return {"namespace": namespace, "account": account, "annotation": "listed", "body": body}

    bodies = cmapis_bodies()
    assert [b["spec"] for b in bodies] == [{"expirationSeconds": 3600}, {"expirationSeconds": 3600, "audiences": ["vault"]}]
    tr = {"apiVersion": "authentication.k8s.io/v1", "kind": "TokenRequest"}
    cases = [case(bodies[0]), case(bodies[1]),
             case({**tr, "spec": {"expirationSeconds": 3600, "boundObjectRef": None}}),
             case({**tr, "spec": {"expirationSeconds": 3607, "boundObjectRef": {"kind": "Pod", "apiVersion": "v1", "name": "p"}}}),
             case({**tr, "spec": {"expirationSeconds": MAX_WORKLOAD_TOKEN_SECONDS + 1}}),
             case(bodies[0], account="unlisted"),
             case({**tr, "spec": {"expirationSeconds": 7 * 86400}}, namespace="cmapi-system", account="cmapi-issuer")]
    assert admitted(BASELINE, cases) == [True, True, True, False, False, False, True]


def test_the_cel_check_can_fail(tmp_path):
    """The same run on the rule of #895's first review fix, has() alone, refuses cmapi's own request: the check above is not
    one that passes whatever the policy says."""
    text = BASELINE.read_text()
    fixed = "((!has(object.spec.boundObjectRef) || object.spec.boundObjectRef == null)"
    assert fixed in text
    mutant = tmp_path / "issuer.yaml"
    mutant.write_text(text.replace(fixed, "(!has(object.spec.boundObjectRef)"))
    body = cmapis_bodies()[0]
    assert admitted(mutant, [{"namespace": "team-a", "account": "listed", "annotation": "listed", "body": body}]) == [False]
