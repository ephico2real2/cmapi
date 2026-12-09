"""Review of PR #947 (#924), reviewer 2: what check_plan checks before the first write, and what the request's note keeps.

1. The PR path cuts the note of a request it ends to 240 characters (jobs/apply.py `_stop`), and `_not_written` named the
   object before the code. The kind and the name come from Git: a Pod's name may be 253 characters (a DNS subdomain), so the
   note of such a refusal held no `kind-not-written`.
2. check_plan checked each write's kind, not its apiVersion. The client writes a kind to the path RESOURCES names
   (core/clients/kube.py `apply`), and the API server refuses an apply patch of another version than the endpoint's:
   "Incorrect version specified in apply patch. Specified patch version: %s, expected: %s" (kubernetes,
   staging/src/k8s.io/apimachinery/pkg/util/managedfields/internal/structuredmerge.go, `Apply`, fetched 2026-12-04). The
   renderer keeps rolebindings.yaml as Git holds it, so a RoleBinding of rbac.authorization.k8s.io/v1beta1 passed
   check_plan, the apply started, the Namespace was written, and the request ended sync_failed with the plan applied in part.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_apply_kind_scope_947_r2.py -q -W ignore
"""
from __future__ import annotations


import pytest
import yaml

from cmapi.core.clients.kube import RESOURCES, KubeError
from cmapi.core.sync import ApplyDelivery, check_plan
from conftest import deliverer_mock
from test_apply_kind_scope_924 import NS_DOC, POD, a_change_after, notes
from test_flow import run_jobs
from test_review_d_delivery import status

LONG = "w" * 240                                # a valid Pod name: a DNS subdomain is at most 253 characters
NOTE_CUT = 240                                  # jobs/apply.py _stop: the note of the move, before an apply started


def binding(api_version):
    return {"apiVersion": api_version, "kind": "RoleBinding", "metadata": {"name": "ci-view", "namespace": "payments-dev"},
            "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "view"},
            "subjects": [{"kind": "ServiceAccount", "name": "ci", "namespace": "payments-dev"}]}


# ---------------------------------------------------------------------------------------------- 1. the code survives the cut

@pytest.mark.parametrize(("kind", "name"), [("Pod", LONG), ("P" * 300, "web")], ids=["long-name", "long-kind"])
def test_the_code_survives_the_note_cut_of_the_pr_path(kind, name):
    removal = {"extra.yaml": yaml.safe_dump({"apiVersion": "v1", "kind": kind, "metadata": {"name": name}})}
    with pytest.raises(ValueError) as refused:
        check_plan("payments-dev", {"namespace.yaml": yaml.safe_dump(NS_DOC)}, {}, removal)
    assert "kind-not-written" in str(refused.value)[:NOTE_CUT], str(refused.value)


def test_a_pod_with_a_long_name_ends_the_pr_with_the_code_in_its_note(world):
    client, ctx, git, kube, validator, keys = world
    pod = {**POD, "metadata": {**POD["metadata"], "name": LONG}}
    rid = a_change_after(world, "pr", "serviceaccounts.yaml", yaml.safe_dump(pod, sort_keys=False))
    run_jobs(ctx)
    v = status(client, keys, rid)
    assert v["status"] == "failed", notes(v)
    ended = next(e["note"] for e in v["events"] if (e["note"] or "").startswith("nothing applied"))
    assert "kind-not-written" in ended, ended


# ---------------------------------------------------------------------------------------------- 2. the apiVersion of a write

@pytest.mark.parametrize("api_version", ["rbac.authorization.k8s.io/v1beta1", "v1", "example.io/v1", None])
def test_a_write_of_another_api_version_than_the_path_refuses_the_whole_apply(api_version):
    client = deliverer_mock()
    files = {"namespace.yaml": yaml.safe_dump(NS_DOC), "rolebindings.yaml": yaml.safe_dump(binding(api_version))}
    with pytest.raises(ValueError, match="nothing applied: RoleBinding/ci-view: apiVersion"):
        ApplyDelivery(client).apply_folder(files, "payments-dev")
    client.apply.assert_not_called()


def test_a_namespace_of_another_api_version_refuses_the_whole_apply():
    client = deliverer_mock()
    with pytest.raises(ValueError, match="nothing applied: Namespace/payments-dev: apiVersion"):
        ApplyDelivery(client).apply_folder({"namespace.yaml": yaml.safe_dump({**NS_DOC, "apiVersion": "v2"})}, "payments-dev")
    client.apply.assert_not_called()


def test_each_written_kind_at_its_own_version_is_applied():
    client = deliverer_mock()
    docs = [NS_DOC, binding("rbac.authorization.k8s.io/v1"),
            *({"apiVersion": "v1", "kind": k, "metadata": {"name": "x"}} for k in ("ResourceQuota", "LimitRange", "ServiceAccount"))]
    assert ApplyDelivery(client).apply_folder({"all.yaml": yaml.safe_dump_all(docs)}, "payments-dev") == 5


def test_a_kept_binding_of_an_old_version_ends_the_pr_with_nothing_applied(world, monkeypatch):
    """The cluster here refuses as the API server does (structuredmerge.go, Apply): a patch whose apiVersion is not the
    endpoint's. Before the fix the apply started, wrote the Namespace, and ended sync_failed holding the namespace."""
    client, ctx, git, kube, validator, keys = world
    applied = kube.apply

    def api_server_apply(doc, field_manager="cmapi-deliverer"):
        path = RESOURCES[doc["kind"]][0].split("/")
        expected = path[2] if path[1] == "api" else f"{path[2]}/{path[3]}"
        if doc.get("apiVersion") != expected:
            raise KubeError(400, "/".join(path), "Incorrect version specified in apply patch. Specified patch version: "
                                                 f"{doc.get('apiVersion')}, expected: {expected}")
        return applied(doc, field_manager)

    monkeypatch.setattr(kube, "apply", api_server_apply)
    rid = a_change_after(world, "pr", "rolebindings.yaml", yaml.safe_dump(binding("rbac.authorization.k8s.io/v1beta1")))
    before = len(kube.applied)
    run_jobs(ctx)
    v = status(client, keys, rid)
    assert kube.applied[before:] == [], "applied in part"
    assert v["status"] == "failed", notes(v)
    assert not any(e["event"] == "apply_started" for e in v["events"]), notes(v)
    assert any("RoleBinding/ci-view: apiVersion" in (e["note"] or "") for e in v["events"]), notes(v)
