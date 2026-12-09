"""#756: apply mode writes in the request's own namespace only.

The renderer keeps each ResourceQuota and LimitRange that is not cmapi's own as Git holds it (core/render/manifests.py,
D9), so the plan can hold a document that a person wrote. KubeClient.apply takes the namespace of a write from the
document, and the deliverer may write in every managed namespace: a kept LimitRange that names another team's namespace
was server-side applied there. Now every document is checked before the first write (core/sync.py scoped_documents), and
each is written in the request's namespace. A kept document that names no namespace is the request's, as the read takes it
and as `kubectl apply -n` does. Both apply paths are run on PostgreSQL: the PR path (jobs/apply.py) and the merged path
(jobs/watch_sync.py).

Reviewer 2's tests of PR #755 (docs/reviews/2026-11-30-issue-754/reviewer-2-fable.md, B8), with the no-namespace case
changed by the coordinator's ruling: written into the request's namespace, not refused.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_apply_write_scope_756.py -q -W ignore
"""
from __future__ import annotations

import re

import pytest
import yaml

from cmapi.core.sync import ApplyDelivery
from conftest import deliverer_mock, sent_paths
from test_flow import NS, OLA, auth, run_jobs
from test_review_d_delivery import run_until_merged, status

FOLDER = "clusters/CRC/namespaces/payments-dev/"
OTHER_TEAM = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "other-team", "labels": {"cmapi.net/managed": "true"}}}


def limits(name, namespace=None):
    return {"apiVersion": "v1", "kind": "LimitRange", "metadata": {"name": name, **({"namespace": namespace} if namespace else {})},
            "spec": {"limits": [{"type": "Container", "max": {"cpu": "64"}}]}}


def change_with_a_kept_limit_range(world, path, kept):
    """payments-dev synced; a LimitRange added by hand to its folder on main, which the renderer keeps (D9); then a change of
    the tier, delivered through the PR path or the merged path. The change's request view."""
    client, ctx, git, kube, validator, keys = world
    h = auth(keys, "ola", **OLA)
    created = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=h).json()["requestId"]
    run_jobs(ctx)
    assert status(client, keys, created)["status"] == "synced"

    git.tamper("main", FOLDER + f"limitrange-{kept['metadata']['name']}.yaml", yaml.safe_dump(kept, sort_keys=False))
    etag = client.get("/api/v1/clusters/CRC/namespaces/payments-dev", headers=h).json()["etag"]
    r = client.patch("/api/v1/clusters/CRC/namespaces/payments-dev", json={"tier": "medium"},
                     headers={**auth(keys, "ola", **OLA), "If-Match": etag})
    assert r.status_code == 202 and r.json()["status"] == "approved", r.text
    if path == "merged":
        assert run_until_merged(ctx) == "watch_sync"
    return r.json()["requestId"]


@pytest.mark.parametrize(("path", "ends"), [("pr", "failed"), ("merged", "sync_failed")])
def test_a_kept_object_that_names_another_namespace_is_never_written_there(world, path, ends):
    client, ctx, git, kube, validator, keys = world
    kube.apply(OTHER_TEAM)
    rid = change_with_a_kept_limit_range(world, path, limits("their-limits", "other-team"))
    before = len(kube.applied)
    run_jobs(ctx)

    assert kube._k("LimitRange", "other-team", "their-limits") not in kube.objects, "a write in another team's namespace"
    assert kube.applied[before:] == [], "refused whole, before the first write"
    v = status(client, keys, rid)
    # The PR path refuses before apply_started, so its PR ends with nothing applied; after the merge the request is sync_failed.
    assert v["status"] == ends, [(e["event"], e["note"]) for e in v["events"]][-3:]
    assert any("nothing applied: LimitRange/their-limits names namespace other-team, not the request's payments-dev"
               in (e["note"] or "") for e in v["events"]), [(e["event"], e["note"]) for e in v["events"]][-3:]
    if path == "pr":
        assert not any(e["event"] == "apply_started" for e in v["events"]), "refused before the apply started"


@pytest.mark.parametrize("path", ["pr", "merged"])
def test_a_kept_object_that_names_no_namespace_is_written_in_the_request_namespace(world, path):
    client, ctx, git, kube, validator, keys = world
    rid = change_with_a_kept_limit_range(world, path, limits("team-limits"))
    run_jobs(ctx)

    live = kube.objects.get(kube._k("LimitRange", "payments-dev", "team-limits"))
    assert live is not None, f"not written in payments-dev; applied {kube.applied}"
    assert live["metadata"]["namespace"] == "payments-dev", "the body names the namespace of the URL"
    v = status(client, keys, rid)
    assert v["status"] == "synced", [(e["event"], e["note"]) for e in v["events"]][-3:]


@pytest.mark.parametrize(("path", "ends"), [("pr", "failed"), ("merged", "sync_failed")])
def test_a_kept_object_with_an_empty_name_refuses_the_apply_before_the_first_write(world, path, ends):
    """Reviewer 2 of #759: `name: ""` with a generateName passed the preflight, and both paths wrote five objects before it.
    On the wire it is a PATCH of the collection path (.../limitranges/), which the API server reads without the trailing "/"."""
    client, ctx, git, kube, validator, keys = world
    kept = limits("")
    kept["metadata"]["generateName"] = "team-limits-"
    rid = change_with_a_kept_limit_range(world, path, kept)
    before = len(kube.applied)
    run_jobs(ctx)

    assert kube.applied[before:] == [], "refused whole, before the first write"
    v = status(client, keys, rid)
    assert v["status"] == ends, [(e["event"], e["note"]) for e in v["events"]][-3:]
    assert any("nothing applied: LimitRange name '' is not one URL path segment" in (e["note"] or "") for e in v["events"])
    if path == "pr":
        assert not any(e["event"] == "apply_started" for e in v["events"]), "refused before the apply started"


def test_a_document_that_names_no_namespace_is_written_with_the_request_namespace():
    client = deliverer_mock()
    files = {"namespace.yaml": yaml.safe_dump({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "payments-dev"}}),
             "limits.yaml": yaml.safe_dump_all([limits("ours", "payments-dev"), limits("nowhere")])}
    assert ApplyDelivery(client).apply_folder(files, "payments-dev") == 3
    written = [c.args[0] for c in client.apply.call_args_list]
    assert [(d["kind"], d["metadata"].get("namespace"), d["metadata"]["name"]) for d in written] == [
        ("Namespace", None, "payments-dev"), ("LimitRange", "payments-dev", "ours"), ("LimitRange", "payments-dev", "nowhere")]


@pytest.mark.parametrize("metadata", [{"name": "nowhere"}, {"name": "nowhere", "namespace": ""},
                                      {"name": "nowhere", "namespace": None}])
def test_each_unset_namespace_is_written_in_the_request_namespace(metadata):
    """Unset as the API server reads it (checkName: len(objNamespace) > 0), and null; any other value is compared."""
    client = deliverer_mock()
    ApplyDelivery(client).apply_folder({"limits.yaml": yaml.safe_dump({**limits("x"), "metadata": metadata})}, "payments-dev")
    assert client.apply.call_args.args[0]["metadata"] == {"name": "nowhere", "namespace": "payments-dev"}


@pytest.mark.parametrize(("candidate", "reason"), [
    (limits("theirs", "other-team"), "names namespace other-team"),
    ({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "other-team"}}, "Namespace/other-team is not the request's"),
    ({**limits("worker-1"), "kind": "Node"}, "Node/worker-1: kind-not-written"),
    ({**limits("settings"), "kind": "ConfigMap"}, "ConfigMap/settings: kind-not-written"),
    (limits("..", "payments-dev"), "not one URL path segment"),
    (limits("a/b", "payments-dev"), "not one URL path segment"),
    # Reviewers of #759: a lookalike spelling, a List, a cluster-scoped kind, a generated or empty name, a malformed identity.
    *((limits("theirs", ns), f"names namespace {ns}, not") for ns in ("Payments-dev", "payments-dev ", "payments\u2010dev")),
    ({"apiVersion": "v1", "kind": "List", "metadata": {"resourceVersion": ""}, "items": [limits("theirs", "other-team")]},
     "List/None: kind-not-written"),
    *(({**limits("x"), "kind": kind}, f"{kind}/x: kind-not-written")
      for kind in ("ClusterRole", "ClusterRoleBinding", "CustomResourceDefinition", "PriorityClass")),
    ({"apiVersion": "v1", "kind": "LimitRange", "metadata": {"generateName": "team-limits-"}}, "name None is not one URL"),
    ({"apiVersion": "v1", "kind": "LimitRange", "metadata": {"name": "", "generateName": "team-limits-"}},
     "name '' is not one URL path segment"),
    *(({**limits("x"), "metadata": {"name": "theirs", "namespace": value}}, re.escape(f"names namespace {shown}, not"))
      for value, shown in ((False, False), (0, 0), ([], "a list"), ({}, "a dict"))),      # a block by its type (#1048)
    ({**limits("x"), "metadata": ["theirs"]}, "LimitRange metadata must be an object"),
])
def test_an_unsafe_document_refuses_the_whole_apply_before_the_first_write(candidate, reason):
    client = deliverer_mock()
    files = {"namespace.yaml": yaml.safe_dump({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "payments-dev"}}),
             "limits.yaml": yaml.safe_dump_all([limits("ours", "payments-dev"), candidate])}
    with pytest.raises(ValueError, match=reason):
        ApplyDelivery(client).apply_folder(files, "payments-dev")
    client.apply.assert_not_called()


def test_a_removal_of_a_kind_with_no_api_path_is_refused_by_name():
    """A file the renderer drops can hold any kind; RESOURCES[kind] raised KeyError, a job failure retried to its limit."""
    client = deliverer_mock()
    previous = {"settings.yaml": yaml.safe_dump({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "settings"}})}
    with pytest.raises(ValueError, match="nothing pruned: ConfigMap/settings: kind-not-written"):
        ApplyDelivery(client).prune_objects("payments-dev", {}, previous)
    client.delete.assert_not_called()


def test_an_apply_sends_the_whole_name_as_one_path_segment(monkeypatch):
    assert sent_paths(monkeypatch, lambda client: client.apply(limits("review#1", "payments-dev"))) == [
        "/api/v1/namespaces/payments-dev/limitranges/review%231"]
