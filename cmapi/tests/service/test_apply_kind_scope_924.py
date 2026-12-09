"""#924: apply mode writes and prunes only the kinds that cmapi writes to a namespace's folder.

`_outside` (core/sync.py) took every namespaced kind of the client's table, RESOURCES, as a kind cmapi writes. That table also
holds the kinds cmapi only reads: Pod, PersistentVolumeClaim and PolicyReport for the capacity and policy views. A Pod, a PVC
or a PolicyReport that a person wrote into a namespace's folder was server-side applied by the deliverer, and one the next
change drops from the folder was deleted. Now each write and each removal of a plan is checked against WRITTEN_KINDS
(core/render/manifests.py), the kinds the renderer and the access plugins write, before the first write: the problem type
`kind-not-written`. Both apply paths are run on PostgreSQL: the PR path (jobs/apply.py) and the merged path
(jobs/watch_sync.py).

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_apply_kind_scope_924.py -q -W ignore
"""
from __future__ import annotations


import pytest
import yaml

from cmapi.core.clients.kube import RESOURCES
from cmapi.core.sync import ApplyDelivery
from conftest import deliverer_mock
from test_deliverer_grants_only_what_the_worker_calls import granted_verbs
from test_flow import NS, OLA, auth, run_jobs
from test_review_d_delivery import run_until_merged, status
from test_serviceaccounts_23 import BASE, deliver, sa_world, with_sa  # noqa: F401 (sa_world is a fixture)

FOLDER = "clusters/CRC/namespaces/payments-dev/"
NS_DOC = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "payments-dev"}}
POD = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "web", "namespace": "payments-dev"},
       "spec": {"containers": [{"name": "web", "image": "registry.example/web:1"}]}}
PVC = {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": "data", "namespace": "payments-dev"},
       "spec": {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Gi"}}}}
REPORT = {"apiVersion": "wgpolicyk8s.io/v1alpha2", "kind": "PolicyReport",
          "metadata": {"name": "cpol-require-team", "namespace": "payments-dev"}, "results": []}
READ_ONLY = [POD, PVC, REPORT]


def notes(view):
    return [(e["event"], e["note"]) for e in view["events"]][-3:]


# ---------------------------------------------------------------------------------------------- the write path itself

@pytest.mark.parametrize("doc", READ_ONLY, ids=lambda d: d["kind"])
def test_a_kind_cmapi_only_reads_refuses_the_whole_apply_before_the_first_write(doc):
    client = deliverer_mock()
    files = {"namespace.yaml": yaml.safe_dump(NS_DOC), "extra.yaml": yaml.safe_dump(doc)}
    with pytest.raises(ValueError, match=f"nothing applied: {doc['kind']}/{doc['metadata']['name']}: kind-not-written"):
        ApplyDelivery(client).apply_folder(files, "payments-dev")
    client.apply.assert_not_called()


def test_a_folder_with_a_pod_a_pvc_and_a_policy_report_writes_nothing():
    client = deliverer_mock()
    files = {"namespace.yaml": yaml.safe_dump(NS_DOC), "workloads.yaml": yaml.safe_dump_all(READ_ONLY)}
    with pytest.raises(ValueError, match="nothing applied: Pod/web: kind-not-written"):
        ApplyDelivery(client).apply_folder(files, "payments-dev")
    client.apply.assert_not_called()


@pytest.mark.parametrize("doc", READ_ONLY, ids=lambda d: d["kind"])
def test_a_removal_of_a_kind_cmapi_only_reads_is_refused_before_the_first_delete(doc):
    client = deliverer_mock()
    previous = {"extra.yaml": yaml.safe_dump(doc)}
    with pytest.raises(ValueError, match=f"nothing pruned: {doc['kind']}/{doc['metadata']['name']}: kind-not-written"):
        ApplyDelivery(client).prune_objects("payments-dev", {}, previous)
    client.delete.assert_not_called()


# ---------------------------------------------------------------------------------------------- both apply paths, end to end

def a_change_after(world, path, file, text):
    """payments-dev synced; `file` of its folder set by hand on main; then a change of the tier, through the PR path or the
    merged path. The change's request ID."""
    client, ctx, git, kube, validator, keys = world
    h = auth(keys, "ola", **OLA)
    created = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=h).json()["requestId"]
    run_jobs(ctx)
    assert status(client, keys, created)["status"] == "synced"
    git.tamper("main", FOLDER + file, text)
    etag = client.get("/api/v1/clusters/CRC/namespaces/payments-dev", headers=h).json()["etag"]
    r = client.patch("/api/v1/clusters/CRC/namespaces/payments-dev", json={"tier": "medium"},
                     headers={**auth(keys, "ola", **OLA), "If-Match": etag})
    assert r.status_code == 202 and r.json()["status"] == "approved", r.text
    if path == "merged":
        assert run_until_merged(ctx) == "watch_sync"
    return r.json()["requestId"]


@pytest.mark.parametrize(("path", "ends"), [("pr", "failed"), ("merged", "sync_failed")])
def test_a_pod_kept_in_a_folder_file_is_never_applied(world, path, ends):
    """serviceaccounts.yaml is the access plugins' file, which a change keeps as Git holds it (core/render/manifests.py): a
    Pod added to it by hand is in the plan, and before #924 the deliverer wrote it."""
    client, ctx, git, kube, validator, keys = world
    rid = a_change_after(world, path, "serviceaccounts.yaml", yaml.safe_dump(POD, sort_keys=False))
    before = len(kube.applied)
    run_jobs(ctx)

    assert kube._k("Pod", "payments-dev", "web") not in kube.objects, "the deliverer wrote a Pod"
    assert kube.applied[before:] == [], "refused whole, before the first write"
    v = status(client, keys, rid)
    assert v["status"] == ends, notes(v)
    assert any("nothing applied: Pod/web: kind-not-written" in (e["note"] or "") for e in v["events"]), notes(v)
    if path == "pr":
        assert not any(e["event"] == "apply_started" for e in v["events"]), "refused before the apply started"


@pytest.mark.parametrize(("path", "ends"), [("pr", "failed"), ("merged", "sync_failed")])
def test_a_pod_whose_file_the_change_drops_is_never_deleted(world, path, ends):
    """A file of the folder that cmapi does not write goes at the next change (core/render/manifests.py), so its Pod is an
    object the plan removes. Before #924 the prune deleted the live Pod; now the plan is refused before its first write."""
    client, ctx, git, kube, validator, keys = world
    kube.apply(POD)
    rid = a_change_after(world, path, "pod.yaml", yaml.safe_dump(POD, sort_keys=False))
    before = len(kube.applied)
    run_jobs(ctx)

    assert kube._k("Pod", "payments-dev", "web") in kube.objects, "the deliverer deleted a Pod"
    assert kube.applied[before:] == [], "refused whole, before the first write"
    v = status(client, keys, rid)
    assert v["status"] == ends, notes(v)
    assert any("nothing applied or pruned: Pod/web: kind-not-written" in (e["note"] or "") for e in v["events"]), notes(v)


# ---------------------------------------------------------------------------------------------- one source of truth

def test_the_written_kinds_are_the_kinds_the_renderers_write_and_the_deliverer_may_write(sa_world):
    """WRITTEN_KINDS against what the renderers wrote to Git, and the deliverer applied, for a namespace with a ServiceAccount
    and a grant; and against the resources that the deliverer's ClusterRole grants create on. A kind added to one and not
    the others fails here."""
    from cmapi.core.render.manifests import WRITTEN_KINDS
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    deliver(client, ctx, keys, "POST", f"{BASE}/serviceaccounts/payments-deployer/grants", {"kind": "ClusterRole", "name": "view"})

    in_git = {d["kind"] for p, t in git.branches["main"].items() if p.startswith(FOLDER) for d in yaml.safe_load_all(t) if d}
    applied = {a.split("/", 1)[0] for a in kube.applied}
    plural = {RESOURCES[k][0].rsplit("/", 1)[1]: k for k in RESOURCES}
    granted = {plural[r] for verb, r in granted_verbs() if verb == "create"}
    assert in_git == applied == granted == WRITTEN_KINDS, (in_git, applied, granted, WRITTEN_KINDS)
