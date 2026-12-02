"""#754: in delivery.mode apply, an object that a change drops from a manifest file that stays is deleted, and the object the
file keeps stays. Before the fix both apply paths pruned only the files a plan removes (whole paths), so the dropped object
stayed live, and the full-plan read of #751 then held the request unconfirmed until syncTimeout.

The folder file here is token-issuer-rolebinding.yaml, holding the token issuer's RoleBinding and a second one added to it by
hand in Git. The next change renders that file with the token issuer's binding alone: the file stays and one object leaves it.
Both apply paths are run: the PR path (jobs/apply.py, apply before the merge) and the merged path (jobs/watch_sync.py, a PR a
person merged).

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_apply_object_prune_754.py -q -W ignore
"""
from __future__ import annotations

import pytest
import yaml

from test_flow import NS, OLA, auth, run_jobs
from test_review_d_delivery import run_until_merged, status

FILE = "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml"
HAND_ADDED = {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
              "metadata": {"name": "legacy-view", "namespace": "payments-dev", "labels": {"cmapi.net/managed": "true"}},
              "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "view"},
              "subjects": [{"kind": "ServiceAccount", "name": "default", "namespace": "payments-dev"}]}
KEPT = ("RoleBinding", "payments-dev", "cmapi-issuer")
DROPPED = ("RoleBinding", "payments-dev", "legacy-view")


def notes(view):
    return [(e["event"], e["note"]) for e in view["events"]][-3:]


@pytest.mark.parametrize("path", ["pr", "merged"])
def test_apply_deletes_an_object_dropped_from_a_file_that_stays(world, path):
    client, ctx, git, kube, validator, keys = world
    h = auth(keys, "ola", **OLA)
    created = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=h).json()["requestId"]
    run_jobs(ctx)
    assert status(client, keys, created)["status"] == "synced", notes(status(client, keys, created))

    # A second object added by hand to a file cmapi writes, and on the cluster: the file holds two objects.
    git.tamper("main", FILE, git.branches["main"][FILE] + "---\n" + yaml.safe_dump(HAND_ADDED, sort_keys=False))
    kube.apply(HAND_ADDED)
    assert len(list(yaml.safe_load_all(git.branches["main"][FILE]))) == 2

    etag = client.get("/api/v1/clusters/CRC/namespaces/payments-dev", headers=h).json()["etag"]
    r = client.patch("/api/v1/clusters/CRC/namespaces/payments-dev", json={"tier": "medium"},
                     headers={**auth(keys, "ola", **OLA), "If-Match": etag})
    assert r.status_code == 202 and r.json()["status"] == "approved", r.text
    assert r.json()["files"][FILE] == "changed", "the file stays in the plan, with one object fewer"
    rid = r.json()["requestId"]

    if path == "merged":
        assert run_until_merged(ctx) == "watch_sync"
    run_jobs(ctx)

    v = status(client, keys, rid)
    assert v["status"] == "synced", notes(v)
    assert kube.get_object("Namespace", None, "payments-dev") is not None
    assert kube._k(*KEPT) in kube.objects, "the object the file keeps must stay"
    assert kube._k(*DROPPED) not in kube.objects, "the object dropped from the file must be deleted"
    assert len(list(yaml.safe_load_all(git.branches["main"][FILE]))) == 1
