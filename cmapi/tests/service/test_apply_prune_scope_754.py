"""#754, review of PR #755: apply mode's prune deletes in the request's own namespace only, and exactly the object named.

The previous folder is whatever Git main held, and a person can write to it. The deliverer's ClusterRole lets it delete in
every namespace, and its admission policy admits every cmapi-managed one (deploy/manifests/environments/crc/deliverer), so
the namespace and the name of a delete must come from the request, never from a document of the folder. A removed object
that names another namespace, a cluster-scoped kind, or a name that is not one URL path segment refuses the whole prune
before the first delete. Both apply paths are run on PostgreSQL: the PR path (jobs/apply.py) and the merged path
(jobs/watch_sync.py).

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_apply_prune_scope_754.py -q -W ignore
"""
from __future__ import annotations

from unittest.mock import Mock

import pytest
import yaml

from cmapi.core.clients.kube import KubeClient
from cmapi.core.sync import ApplyDelivery
from test_flow import NS, OLA, auth, run_jobs
from test_review_d_delivery import run_until_merged, status

FILE = "clusters/CRC/namespaces/payments-dev/token-issuer-rolebinding.yaml"
OTHER_TEAM = {"apiVersion": "v1", "kind": "Namespace",
              "metadata": {"name": "other-team", "labels": {"cmapi.net/managed": "true"}}}


def binding(name, namespace):
    return {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
            "metadata": {"name": name, "namespace": namespace, "labels": {"cmapi.net/managed": "true"}},
            "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "view"},
            "subjects": [{"kind": "ServiceAccount", "name": "default", "namespace": namespace}]}


def account(name, namespace=None):
    return {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": name, **({"namespace": namespace} if namespace else {})}}


# Since #924 every removal is checked before the first write (core/sync.py check_plan): the PR path ends failed with nothing
# applied, as a refused write does, where it applied the plan and then ended sync_failed.
@pytest.mark.parametrize(("path", "ends"), [("pr", "failed"), ("merged", "sync_failed")])
def test_a_removed_object_that_names_another_namespace_is_never_deleted_there(world, path, ends):
    client, ctx, git, kube, validator, keys = world
    h = auth(keys, "ola", **OLA)
    created = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=h).json()["requestId"]
    run_jobs(ctx)
    assert status(client, keys, created)["status"] == "synced"

    # Another team's managed namespace holds a RoleBinding. A document added by hand to payments-dev's folder names it,
    # beside one of payments-dev's own; the next change renders the file without either.
    theirs, ours = binding("their-view", "other-team"), binding("legacy-view", "payments-dev")
    for obj in (OTHER_TEAM, theirs, ours):
        kube.apply(obj)
    git.tamper("main", FILE, git.branches["main"][FILE] + "".join("---\n" + yaml.safe_dump(d, sort_keys=False) for d in (theirs, ours)))

    etag = client.get("/api/v1/clusters/CRC/namespaces/payments-dev", headers=h).json()["etag"]
    r = client.patch("/api/v1/clusters/CRC/namespaces/payments-dev", json={"tier": "medium"},
                     headers={**auth(keys, "ola", **OLA), "If-Match": etag})
    assert r.status_code == 202 and r.json()["status"] == "approved", r.text
    rid = r.json()["requestId"]
    if path == "merged":
        assert run_until_merged(ctx) == "watch_sync"
    before = len(kube.applied)
    run_jobs(ctx)

    assert kube._k("RoleBinding", "other-team", "their-view") in kube.objects, "a delete in another team's namespace"
    assert kube._k("RoleBinding", "payments-dev", "legacy-view") in kube.objects, "refused whole: nothing is deleted"
    assert kube.applied[before:] == [], "refused whole, before the first write"
    v = status(client, keys, rid)
    assert v["status"] == ends, [(e["event"], e["note"]) for e in v["events"]][-3:]
    assert any("nothing applied or pruned: RoleBinding/their-view names namespace other-team, not the request's payments-dev"
               in (e["note"] or "") for e in v["events"]), [(e["event"], e["note"]) for e in v["events"]][-3:]


@pytest.mark.parametrize(("candidate", "reason"), [
    (account("kept", "other-team"), "names namespace other-team"),
    ({**account("worker-1"), "kind": "Node"}, "Node/worker-1: kind-not-written"),
    # httpx resolves dot segments (RFC 3986, 5.2.4): serviceaccounts/.. is the Namespace itself, and
    # serviceaccounts/../../other-team/serviceaccounts/x is another namespace's object.
    (account(".."), "not one URL path segment"),
    (account("."), "not one URL path segment"),
    (account("../../other-team/serviceaccounts/x"), "not one URL path segment"),
    (account("a%2Fb"), "not one URL path segment"),
    (account(404), "not one URL path segment"),
])
def test_an_unsafe_removal_refuses_the_whole_prune_before_the_first_delete(candidate, reason):
    client = Mock()
    kept = account("kept", "payments-dev")
    previous = {"accounts.yaml": yaml.safe_dump_all([account("gone"), candidate, kept])}
    with pytest.raises(ValueError, match=reason):
        ApplyDelivery(client).prune_objects("payments-dev", {"accounts.yaml": yaml.safe_dump(kept)}, previous)
    client.delete.assert_not_called()


def test_a_prune_deletes_each_removed_object_once_in_the_request_namespace():
    client = Mock()
    previous = {"one.yaml": yaml.safe_dump(account("old")), "two.yaml": yaml.safe_dump(account("old", "payments-dev"))}
    assert ApplyDelivery(client).prune_objects("payments-dev", {}, previous) == 1
    client.delete.assert_called_once_with("ServiceAccount", "payments-dev", "old")


@pytest.mark.parametrize(("name", "sent"), [("review#1", "review%231"), ("a?b=c", "a%3Fb%3Dc"), ("legacy-view", "legacy-view")])
def test_a_delete_sends_the_whole_name_as_one_path_segment(name, sent):
    """httpx reads '#' as the start of a fragment and '?' as the start of a query, so review#1 was sent as review: another
    object, which the plan may still hold."""
    client = Mock()
    client._request.return_value.status_code = 200
    KubeClient.delete(client, "RoleBinding", "payments-dev", name)
    client._request.assert_called_once_with(
        "DELETE", f"/apis/rbac.authorization.k8s.io/v1/namespaces/payments-dev/rolebindings/{sent}")
