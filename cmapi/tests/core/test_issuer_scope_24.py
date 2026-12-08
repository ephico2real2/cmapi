"""#24's boundary review, finding A: the cluster holds the token issuer to the ServiceAccounts that Git declares.

RBAC alone lets the issuer mint for every ServiceAccount of a namespace that holds its RoleBinding. The renderer lists the
declared ServiceAccounts on the Namespace (cmapi.net/token-serviceaccounts), and the baseline's ValidatingAdmissionPolicy
cmapi-issuer-declared-only refuses the issuer any other name and any workload token over cmapi's ceiling. These tests hold
the two halves, the renderer and the baseline file, to one another. The policy's own behaviour is run in the API server's own
admission CEL code (issuerpolicy/main.go, k8s.io/apiserver v0.35.1) on the bodies cmapi's client sends, and proven on a
cluster by deploy/kind-test.sh, "the issuer's policy". No database.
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
import yaml

from cmapi.core.clients.kube import KubeClient
from cmapi.core.cluster_tokens import ISSUER_IDENTITY, MAX_WORKLOAD_TOKEN_SECONDS, TOKEN_ACCOUNTS_ANNOTATION
from cmapi.core.plugins import PluginSwitch
from conftest import EX
from test_limitrange_split import renderer, spec
from test_policygen import BASE

BASELINE = EX / "baseline/cmapi-issuer-rbac.yaml"


def namespace_annotations(service_accounts: tuple[str, ...] | list[str] = (), **kw) -> dict[str, str]:
    """The Namespace the renderer writes for a folder whose serviceaccounts.yaml declares `service_accounts`: since story #23
    the list is read from that file (core/access.py, declared_service_accounts), which the access plugins write."""
    namespace = spec(tier="small", **kw).namespace
    declared = "---\n".join(yaml.safe_dump({"apiVersion": "v1", "kind": "ServiceAccount",
                                            "metadata": {"name": n, "namespace": namespace}}) for n in service_accounts)
    files = renderer().render(spec(tier="small", **kw), previous={BASE + "serviceaccounts.yaml": declared} if declared else {})
    return yaml.safe_load(files[BASE + "namespace.yaml"])["metadata"]["annotations"]


def test_the_namespace_lists_exactly_the_declared_service_accounts_sorted():
    assert namespace_annotations(service_accounts=["zeta", "ci-deployer"])[TOKEN_ACCOUNTS_ANNOTATION] == "ci-deployer,zeta"


def test_a_namespace_with_no_service_account_carries_the_empty_list_not_a_missing_key():
    """An absent key would leave whatever another writer put on the live namespace in force: server-side apply keeps a field
    it does not own, and the confirming read compares only the keys the plan writes."""
    assert namespace_annotations()[TOKEN_ACCOUNTS_ANNOTATION] == ""


def test_a_request_cannot_set_the_list():
    sent = {TOKEN_ACCOUNTS_ANNOTATION: "default,builder"}
    assert namespace_annotations(annotations=sent)[TOKEN_ACCOUNTS_ANNOTATION] == ""
    assert namespace_annotations(annotations=sent, service_accounts=["ci-deployer"])[TOKEN_ACCOUNTS_ANNOTATION] == "ci-deployer"


def test_the_baseline_narrows_the_issuer_before_it_grants_it():
    docs = list(yaml.safe_load_all(BASELINE.read_text()))
    kinds = [d["kind"] for d in docs]
    policy = next(d for d in docs if d["kind"] == "ValidatingAdmissionPolicy")
    binding = next(d for d in docs if d["kind"] == "ValidatingAdmissionPolicyBinding")
    # The baselines apply the file one document at a time and stop at the first refusal (deploy/kind-import/apply-in-order.sh):
    # the ClusterRole is created only once the policy and its binding were.
    assert kinds.index("ValidatingAdmissionPolicy") < kinds.index("ValidatingAdmissionPolicyBinding") < kinds.index("ClusterRole")
    spec_ = policy["spec"]
    assert spec_["failurePolicy"] == "Fail"
    assert spec_["matchConstraints"]["resourceRules"] == [{"apiGroups": [""], "apiVersions": ["v1"], "operations": ["CREATE"],
                                                           "resources": ["serviceaccounts/token"]}]
    # The issuer alone: a policy that matched every caller would stand between the kubelet and each pod's token.
    assert [c["expression"] for c in spec_["matchConditions"]] == [f'request.userInfo.username == "{ISSUER_IDENTITY}"']
    assert binding["spec"] == {"policyName": policy["metadata"]["name"], "validationActions": ["Deny"]}
    assert "paramKind" not in spec_ and "paramRef" not in binding["spec"]


def test_the_baseline_policy_reads_the_renderers_annotation_and_cmapis_ceiling():
    policy = next(d for d in yaml.safe_load_all(BASELINE.read_text()) if d["kind"] == "ValidatingAdmissionPolicy")
    variables = {v["name"]: " ".join(v["expression"].split()) for v in policy["spec"]["variables"]}
    assert variables["declared"] == (f'"{TOKEN_ACCOUNTS_ANNOTATION}" in variables.annotations && request.name in '
                                     f'variables.annotations["{TOKEN_ACCOUNTS_ANNOTATION}"].split(",")')
    names, lifetime = policy["spec"]["validations"]
    assert names["expression"] == "variables.ownRenewal || variables.declared"
    # Unbound only: the API server extends a Pod-bound token asked for 3607 seconds up to a year, past the seconds this caps
    # (pkg/registry/core/serviceaccount/storage/token.go, "Only perform the extension when token is pod-bound"; #895 review).
    # Unset reaches CEL as a null key, so the test is for null too: test_the_policy_in_the_api_servers_own_cel runs it.
    assert " ".join(lifetime["expression"].split()) == (
        "variables.ownRenewal || ((!has(object.spec.boundObjectRef) || object.spec.boundObjectRef == null) && "
        f"has(object.spec.expirationSeconds) && object.spec.expirationSeconds <= {MAX_WORKLOAD_TOKEN_SECONDS})")
    # 403 Forbidden, as RBAC answers, which the route reads as token-issuer-not-bound; the default reason is 422 Invalid.
    assert {v["reason"] for v in (names, lifetime)} == {"Forbidden"}


# --------------------------------------------------------------------- the policy, in the API server's own CEL (#895's review)
EVALUATOR = Path(__file__).resolve().parent / "issuerpolicy"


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


def test_every_object_of_the_baseline_carries_the_label_the_rollback_checks():
    """deploy/crc-rollback.sh deletes the issuer's cluster-wide objects only when they carry app.kubernetes.io/part-of: cmapi, as
    cmapi's namespaces do (#895 review, finding 6): an object of the same name that another writer made stays."""
    docs = list(yaml.safe_load_all(BASELINE.read_text()))
    assert docs and all(d["metadata"]["labels"] == {"app.kubernetes.io/part-of": "cmapi"} for d in docs)


def test_the_grant_is_still_one_clusterrole_never_bound_cluster_wide():
    docs = list(yaml.safe_load_all(BASELINE.read_text()))
    issuer = next(d for d in docs if d["kind"] == "ClusterRole" and d["metadata"]["name"] == "cmapi-issuer")
    assert issuer["rules"] == [{"apiGroups": [""], "resources": ["serviceaccounts/token"], "verbs": ["create"]}]
    assert not any(d["kind"] == "ClusterRoleBinding" for d in docs)


# ------------------------------------------------------------------------------------------------ finding B: the prod profile


def test_the_shipped_prod_profile_issues_no_token_in_prod():
    """docs/02's example made real in the profile a prod instance deploys: sa-tokens is mounted and takes no write in prod.
    The switch itself is unchanged: a site that wants issuance in prod removes the override."""
    raw = yaml.safe_load((EX / "instances/prod/plugins.yaml").read_text())
    switch = PluginSwitch(raw, "prod", {"prod"})
    assert switch.is_enabled("sa-tokens") and not switch.offers("sa-tokens", "prod")
    assert switch.disabled_environments("sa-tokens") == ["prod"]
    assert all(switch.offers(name, "prod") for name in ("namespaces", "adoption", "capacity"))


def test_the_switch_keeps_no_rule_of_its_own_about_prod():
    """Reviewer 1's fix made the switch refuse prod whatever the file says. An override is the file's to give and to take
    (core/plugins.py: "Without it every built-in plugin is enabled and nothing is overridden")."""
    assert PluginSwitch({"enabled": ["sa-tokens"]}, "prod", {"prod"}).offers("sa-tokens", "prod")
    assert PluginSwitch(None, "prod", {"prod"}).disabled_environments("sa-tokens") == []
