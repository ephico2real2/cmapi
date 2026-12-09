"""Review of PR #947 (#924), reviewer 1: every kind that apply mode refuses has the code, and the way out is the documented one.

1. `_outside` was asked before `_not_written`, so only a kind of the client's table (Pod, PersistentVolumeClaim, PolicyReport)
   was refused with `kind-not-written`. A Deployment, a ConfigMap or a Role, the kinds a person is likeliest to add, ended the
   request with "cmapi has no API path for Deployment" and no code, so /problems/kind-not-written did not cover them.
2. The action of `kind-not-written` said "send the request again" for every case. Measured: a request whose PR a person merged
   stays sync_failed and holds the namespace (409 change-pending), its :retry was refused again, and after its :revert the
   same change was 422 no-change, since main already holds it. Only a change that differed from main was delivered. #949 made
   the :retry that path's way out (test_apply_retry_949.py), and the merged case below holds the action to it.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_apply_kind_scope_947_review.py -q -W ignore
"""
from __future__ import annotations


import pytest
import yaml

from cmapi.core.problem_docs import ACTIONS
from cmapi.core.sync import ApplyDelivery
from conftest import deliverer_mock
from test_apply_kind_scope_924 import FOLDER, NS_DOC, POD, a_change_after, notes
from test_flow import OLA, OPAL, auth, run_jobs
from test_review_d_delivery import status

URL = "/api/v1/clusters/CRC/namespaces/payments-dev"
NOT_WRITTEN = [("apps/v1", "Deployment"), ("v1", "ConfigMap"), ("rbac.authorization.k8s.io/v1", "Role"), ("v1", "Node"),
               ("v1", "Secret")]


def doc(api_version, kind):
    return {"apiVersion": api_version, "kind": kind, "metadata": {"name": "web", "namespace": "payments-dev"}}


@pytest.mark.parametrize(("api_version", "kind"), NOT_WRITTEN, ids=lambda v: v.rsplit("/", 1)[-1])
def test_every_kind_cmapi_does_not_write_is_refused_with_the_code(api_version, kind):
    client = deliverer_mock()
    text = yaml.safe_dump(doc(api_version, kind))
    with pytest.raises(ValueError, match=f"nothing applied: {kind}/web: kind-not-written"):
        ApplyDelivery(client).apply_folder({"namespace.yaml": yaml.safe_dump(NS_DOC), "extra.yaml": text}, "payments-dev")
    with pytest.raises(ValueError, match=f"nothing pruned: {kind}/web: kind-not-written"):
        ApplyDelivery(client).prune_objects("payments-dev", {}, {"extra.yaml": text})
    client.apply.assert_not_called()
    client.delete.assert_not_called()


def test_a_kind_that_is_no_text_is_refused_and_not_a_crash():
    """`kind: [Pod]` is not hashable: asked of a frozenset first, it must be a refusal, not a TypeError that the job retries."""
    client = deliverer_mock()
    files = {"namespace.yaml": yaml.safe_dump(NS_DOC), "extra.yaml": yaml.safe_dump({**POD, "kind": ["Pod"]})}
    with pytest.raises(ValueError, match="kind-not-written"):
        ApplyDelivery(client).apply_folder(files, "payments-dev")
    client.apply.assert_not_called()


def test_a_deployment_in_a_kept_file_ends_the_request_with_the_code(world):
    client, ctx, git, kube, validator, keys = world
    rid = a_change_after(world, "pr", "serviceaccounts.yaml", yaml.safe_dump(doc("apps/v1", "Deployment"), sort_keys=False))
    run_jobs(ctx)
    v = status(client, keys, rid)
    assert v["status"] == "failed", notes(v)
    assert any("nothing applied: Deployment/web: kind-not-written" in (e["note"] or "") for e in v["events"]), notes(v)


def change(client, keys, tier):
    h = auth(keys, "ola", **OLA)
    return client.patch(URL, json={"tier": tier}, headers={**h, "If-Match": client.get(URL, headers=h).json()["etag"]})


def take_out(git, file):
    del git.branches["main"][FOLDER + file]
    git._sha("main")


def test_the_way_out_of_a_failed_request_is_the_documented_one(world):
    """The PR path: the request ended failed and holds nothing. The object taken out of Git, the same request is delivered."""
    client, ctx, git, kube, validator, keys = world
    kube.apply(POD)
    rid = a_change_after(world, "pr", "pod.yaml", yaml.safe_dump(POD, sort_keys=False))
    run_jobs(ctx)
    assert status(client, keys, rid)["status"] == "failed"
    take_out(git, "pod.yaml")
    again = change(client, keys, "medium")
    assert again.status_code == 202, again.text
    run_jobs(ctx)
    assert status(client, keys, again.json()["requestId"])["status"] == "synced"
    assert kube._k("Pod", "payments-dev", "web") in kube.objects, "the Pod is not cmapi's to delete"
    assert "ended `failed`: take the object out of the folder in Git" in ACTIONS["kind-not-written"]


def test_the_way_out_of_a_merged_request_is_the_documented_one(world):
    """The merged path: sync_failed holds the namespace until it ends. The merge took the dropped pod.yaml out of main, so the
    :retry delivers the plan and leaves the Pod (#949). The action says each of these."""
    client, ctx, git, kube, validator, keys = world
    kube.apply(POD)
    rid = a_change_after(world, "merged", "pod.yaml", yaml.safe_dump(POD, sort_keys=False))
    run_jobs(ctx)
    assert status(client, keys, rid)["status"] == "sync_failed"
    held = change(client, keys, "large")
    assert held.status_code == 409 and held.json()["type"].endswith("/change-pending"), held.text

    assert client.post(f"/api/v1/requests/{rid}:retry", headers=auth(keys, "opal", **OPAL)).status_code == 200
    run_jobs(ctx)
    v = status(client, keys, rid)
    assert v["status"] == "synced", notes(v)
    assert kube._k("Pod", "payments-dev", "web") in kube.objects, "the Pod is not cmapi's to delete"
    assert change(client, keys, "large").status_code == 202, "the namespace is free again"

    action = ACTIONS["kind-not-written"]
    for said in ("holds the namespace", "if main still holds it, then `:retry` the request", "never deleting it",
                 "the note of `applied` names them"):
        assert said in action, said
