"""#983: the worker's own ServiceAccount, apply mode's deliverer for a cluster with no deliverer Secret, writes the hub alone.

Before, `_deliverer` (jobs/watch_sync.py) built the client of CMAPI_KUBE_API_URL with the pod's own token for every cluster in
apply mode with no /etc/cmapi/deliverer/<clusterId>. That client reaches the cluster the worker runs on ("pods may reference
kubernetes.default.svc as a DNS name for the local API server", Kubernetes, "Accessing the Kubernetes API from a Pod"), so a
second cluster's create was applied on the hub, by the apply before the merge (jobs/apply.py) and again by watch_sync after
it, and its delete removed the hub's namespace of the same name (prune). A cluster is named
by the uid of its kube-system namespace (KEP-2149, ClusterId: "A recommended option that meets these broad restrictions is a
cluster's kube-system.uuid"): the hub client is used only when the cluster's own reader reads the hub's uid, a reader that is
not connected or does not answer is a wait, and a hub client built for a refusal is closed.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_hub_deliverer_writes_only_the_hub.py -q -W ignore
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from conftest import FakeWrites
from test_flow import AMY, NS, OLA, OPAL, auth
from test_live_reads_15 import _config, put, two_clusters
from test_review_d_delivery import run_until_merged

from cmapi.core.clients.kube import ClusterUnreachable
from cmapi.core.clients.trust import Trust
from cmapi.core.db.models import JobRow
from cmapi.core.db.repo import RequestRepo, utcnow
from cmapi.jobs.watch_sync import _deliverer      # cmapi.jobs.watch_sync is also the job function's name

HUB_UID = "3c1b6f0e-5d7a-4f43-9a51-0d2f7c9e1a01"
SPOKE_UID = "9e4d2a7b-1f60-4c8e-b3d5-6a0c8f2e7b14"
KUBE_SYSTEM = ("get", "Namespace", None, "kube-system")
REFUSED = "no deliverer credential for {}: the worker's own ServiceAccount writes only the hub"


def _no_deliverer_secret(cluster_id: str) -> None:
    # The cases are about a cluster with no deliverer Secret; one mounted on this machine would take the other branch.
    assert not Path(f"/etc/cmapi/deliverer/{cluster_id}/token").exists()


def kube_system(uid: str) -> dict:
    return {"kind": "Namespace", "metadata": {"name": "kube-system", "uid": uid}}


# --------------------------------------------------------------------------- `_deliverer` alone


class Cluster:
    """A cluster's API server as one client sees it: its answer for the kube-system namespace, each call, and close. It has no
    apply and no delete, so a write through it fails the test."""

    def __init__(self, answer: dict | None, *, down: bool = False, verified: bool = True):
        self.answer, self.down, self.calls, self.closed, self.verified = answer, down, [], False, verified

    def get_object(self, kind, namespace, name):
        self.calls.append(("get", kind, namespace, name))
        if self.down:
            raise ClusterUnreachable("connection timed out")
        return self.answer

    def close(self):
        self.closed = True


def _ctx(tmp_path, monkeypatch, reader: Cluster | None, hub: Cluster, status: str = "connected"):
    """`_deliverer`'s context for a cluster with no deliverer Secret: the worker's own token, the cluster's registry entry with
    its reader, and the hub client the worker would build. Returns it with the list of hub clients built."""
    token = tmp_path / "token"
    token.write_text("worker-token-0123456789")
    built: list[tuple] = []
    monkeypatch.setattr("cmapi.core.clients.kube.KubeClient", lambda *a, **kw: built.append(a) or hub)
    settings = SimpleNamespace(kube_token_file=token, kube_ca_file=tmp_path / "no-ca.crt",
                               kube_api_url="https://kubernetes.default.svc")
    registry = SimpleNamespace(get=lambda cid: SimpleNamespace(client=reader, status=status))
    return SimpleNamespace(deliverer_factory=None, settings=settings, registry=registry), built


def test_the_hub_itself_is_written_with_the_workers_own_identity(tmp_path, monkeypatch):
    """The positive control: a cluster whose reader reads the hub's kube-system uid is the hub, and gets the hub client, open.
    The hub client's one call is a namespace get, which the deliverer's ClusterRole grants (templates/rbac.yaml)."""
    _no_deliverer_secret("CRC")
    reader, hub = Cluster(kube_system(HUB_UID)), Cluster(kube_system(HUB_UID))
    ctx, built = _ctx(tmp_path, monkeypatch, reader, hub)
    assert _deliverer(ctx, "CRC") is hub
    assert built == [("CRC", "https://kubernetes.default.svc", "worker-token-0123456789", None)]
    assert not hub.closed and hub.calls == [KUBE_SYSTEM] and reader.calls == [KUBE_SYSTEM]


def test_another_cluster_is_never_written_with_the_hubs_identity(tmp_path, monkeypatch):
    """The issue's proof: before, the spoke got the hub client, so its request was written on the hub."""
    _no_deliverer_secret("SPOKE")
    hub = Cluster(kube_system(HUB_UID))
    ctx, built = _ctx(tmp_path, monkeypatch, Cluster(kube_system(SPOKE_UID)), hub)
    with pytest.raises(RuntimeError, match="^" + REFUSED.format("SPOKE")) as refused:
        _deliverer(ctx, "SPOKE")
    assert "/etc/cmapi/deliverer/SPOKE" in str(refused.value)
    assert HUB_UID not in str(refused.value)           # the hub's id stays in the worker's log, out of the request's events
    assert len(built) == 1 and hub.closed and hub.calls == [KUBE_SYSTEM]


@pytest.mark.parametrize("answer", [None, {"kind": "Namespace", "metadata": {"name": "kube-system"}},
                                    {"kind": "Namespace", "metadata": "kube-system"}, kube_system("")],
                         ids=["not-found", "no-uid", "metadata-not-an-object", "empty-uid"])
def test_a_reader_that_shows_no_cluster_id_is_refused(tmp_path, monkeypatch, answer):
    """No uid proves nothing, so the hub client is not used, and the hub's own uid never matches an absent one."""
    hub = Cluster(kube_system(HUB_UID))
    ctx, _ = _ctx(tmp_path, monkeypatch, Cluster(answer), hub)
    with pytest.raises(RuntimeError, match="^" + REFUSED.format("SPOKE")):
        _deliverer(ctx, "SPOKE")
    assert hub.closed


def test_a_hub_that_shows_no_cluster_id_is_refused(tmp_path, monkeypatch):
    """Two absent uids are not the same cluster."""
    hub = Cluster(None)
    ctx, _ = _ctx(tmp_path, monkeypatch, Cluster(None), hub)
    with pytest.raises(RuntimeError, match="^" + REFUSED.format("SPOKE")):
        _deliverer(ctx, "SPOKE")
    assert hub.closed


def test_a_cluster_whose_reader_is_not_connected_waits_and_builds_no_hub_client(tmp_path, monkeypatch):
    """ClusterUnreachable is watch_sync's wait (and prune's, _cannot_read): never a write, and no hub client to close."""
    hub = Cluster(kube_system(HUB_UID))
    ctx, built = _ctx(tmp_path, monkeypatch, None, hub, status="unreachable")
    with pytest.raises(ClusterUnreachable, match="^SPOKE is unreachable: the worker's own ServiceAccount writes only the hub"):
        _deliverer(ctx, "SPOKE")
    assert built == [] and hub.calls == []


def test_a_reader_that_does_not_answer_waits_and_builds_no_hub_client(tmp_path, monkeypatch):
    hub = Cluster(kube_system(HUB_UID))
    ctx, built = _ctx(tmp_path, monkeypatch, Cluster(kube_system(SPOKE_UID), down=True), hub)
    with pytest.raises(ClusterUnreachable):
        _deliverer(ctx, "SPOKE")
    assert built == [] and hub.calls == []


def test_a_hub_that_does_not_answer_is_closed(tmp_path, monkeypatch):
    hub = Cluster(kube_system(HUB_UID), down=True)
    ctx, built = _ctx(tmp_path, monkeypatch, Cluster(kube_system(HUB_UID)), hub)
    with pytest.raises(ClusterUnreachable):
        _deliverer(ctx, "CRC")
    assert len(built) == 1 and hub.closed


def test_a_reader_that_verifies_no_server_proves_no_hub(tmp_path, monkeypatch):
    """A reader in the insecure mode authenticates no server, and the hub's uid is no secret: whoever answers on that
    connection can say it. Refused before any read, and no hub client is built."""
    reader, hub = Cluster(kube_system(HUB_UID), verified=False), Cluster(kube_system(HUB_UID))
    ctx, built = _ctx(tmp_path, monkeypatch, reader, hub)
    with pytest.raises(RuntimeError, match="^" + REFUSED.format("SPOKE") + ', and SPOKE is read with insecure: "true"'):
        _deliverer(ctx, "SPOKE")
    assert built == [] and reader.calls == [] and hub.calls == []


def test_a_reader_that_does_not_say_it_is_verified_proves_no_hub(tmp_path, monkeypatch):
    """Fail closed: a reader with no `verified` is not taken as verified."""
    reader, hub = Cluster(kube_system(HUB_UID)), Cluster(kube_system(HUB_UID))
    del reader.verified
    ctx, built = _ctx(tmp_path, monkeypatch, reader, hub)
    with pytest.raises(RuntimeError, match="^" + REFUSED.format("SPOKE")):
        _deliverer(ctx, "SPOKE")
    assert built == [] and reader.calls == []


@pytest.mark.parametrize("cluster", ["SPOKE", "CRC"])
def test_a_reader_with_unverified_tls_never_gets_the_hubs_identity(tmp_path, monkeypatch, cluster):
    """Reviewer 2's case. A reader with insecure: "true" (instance.clusterTLS, #434) authenticates no server, so anyone on its
    path can answer the hub's uid, which is no secret: the hub's identity would then write, and prune, that cluster's requests
    on the hub. Refused before any read and before a hub client exists, the hub itself read so included, as the token issuer
    refuses (sa_tokens)."""
    reader, hub = Cluster(kube_system(HUB_UID), verified=False), Cluster(kube_system(HUB_UID))
    ctx, built = _ctx(tmp_path, monkeypatch, reader, hub)
    with pytest.raises(RuntimeError, match="^" + REFUSED.format(cluster)) as refused:
        _deliverer(ctx, cluster)
    assert 'insecure: "true"' in str(refused.value) and f"/etc/cmapi/deliverer/{cluster}" in str(refused.value)
    assert built == [] and reader.calls == [] and hub.calls == []


@pytest.mark.parametrize("verified", [None, 1, "true"])
def test_a_reader_whose_verification_is_not_true_never_gets_the_hubs_identity(tmp_path, monkeypatch, verified):
    """Reviewer 2's no-trust case, on the client: only the boolean True is verified; anything else is refused, never taken
    as verified."""
    reader, hub = Cluster(kube_system(HUB_UID)), Cluster(kube_system(HUB_UID))
    reader.verified = verified
    ctx, built = _ctx(tmp_path, monkeypatch, reader, hub)
    with pytest.raises(RuntimeError, match="^" + REFUSED.format("CRC")):
        _deliverer(ctx, "CRC")
    assert built == [] and reader.calls == []


def test_the_real_client_says_whether_it_verifies_its_server():
    from cmapi.core.clients.kube import KubeClient
    for made, verified in ((KubeClient("A", "https://a.test", "t"), True),
                           (KubeClient("A", "https://a.test", "t", insecure=True), False),
                           (KubeClient("A", "https://a.test", "t", Trust("insecure")), False)):
        try:
            assert made.verified is verified
        finally:
            made.close()


# --------------------------------------------------------------------------- the write path end to end


class WorkerClient(FakeWrites):
    """The client the worker builds with its own ServiceAccount: the hub's API server, which is CRC's FakeKube, the cluster
    CRC's reader reads too. Closing it is recorded."""

    def __init__(self, hub):
        self.hub, self.closed = hub, False

    def get_object(self, kind, namespace, name):
        return self.hub.get_object(kind, namespace, name)

    def apply(self, doc, field_manager="cmapi-deliverer"):
        return self.hub.apply(doc, field_manager)

    def delete(self, kind, namespace, name, **options):
        return self.hub.delete(kind, namespace, name, **options)

    def close(self):
        self.closed = True


@pytest.fixture
def hub_and_spoke(test_config, fresh_db, keys, monkeypatch, tmp_path):
    """CRC is the hub, the cluster the worker runs on; KIND_B is a second cluster. Both are imported and read by their own
    reader, both deliver in apply mode (the suite's integrations.yaml), and neither has a deliverer Secret."""
    config = _config(test_config, tmp_path, kind_b="    simulatedCapacity: {cpu: 64, memory: 256Gi}\n")
    with two_clusters(config, keys, monkeypatch) as (client, ctx, git, kubes):
        put(kubes["CRC"], "Namespace", "kube-system", metadata={"uid": HUB_UID})
        put(kubes["KIND_B"], "Namespace", "kube-system", metadata={"uid": SPOKE_UID})
        token = tmp_path / "worker-token"
        token.write_text("worker-token-0123456789")
        monkeypatch.setattr(ctx.settings, "kube_token_file", token)
        built: list[tuple[str, WorkerClient]] = []

        def worker_client(cluster_id, api_url, token, ca=None):
            assert api_url == "https://kubernetes.default.svc"
            made = WorkerClient(kubes["CRC"])
            built.append((cluster_id, made))
            return made

        monkeypatch.setattr("cmapi.core.clients.kube.KubeClient", worker_client)
        ctx.deliverer_factory = None
        yield SimpleNamespace(client=client, ctx=ctx, git=git, kubes=kubes, built=built)


def drain(ctx, limit: int = 60) -> None:
    """Every job of a request through the worker itself, which records a job that raises and ends its request after five
    attempts. A job that waits or failed is made due at once, as run_jobs does."""
    from cmapi.worker import Worker
    worker = Worker(ctx, "w983", poll_seconds=0)
    for _ in range(limit):
        with ctx.db.session() as s:
            for job in s.scalars(select(JobRow).where(JobRow.done_at.is_(None), JobRow.request_id.is_not(None))):
                job.run_after, job.locked_until = utcnow(), None
        if not worker.run_one():
            return


def submit(w, keys, cluster_id: str) -> str:
    """payments-dev asked for on cluster_id, and approved. An approver approves it: these clusters carry no `region` label, so
    baseline-rnd-namespace's clusterSelector does not auto-approve it."""
    r = w.client.post(f"/api/v1/clusters/{cluster_id}/namespaces", json=NS, headers=auth(keys, "ola", **OLA))
    assert r.status_code == 202, r.text
    rid = r.json()["requestId"]
    if r.json()["status"] == "pending_approval":
        assert w.client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "amy", **AMY)).status_code == 200
    return rid


def create(w, keys, cluster_id: str) -> str:
    rid = submit(w, keys, cluster_id)
    drain(w.ctx)
    return rid


def delete(w, keys, cluster_id: str) -> str:
    path = f"/api/v1/clusters/{cluster_id}/namespaces/payments-dev"
    etag = w.client.get(path, headers=auth(keys, "ola", **OLA)).json()["etag"]
    rid = w.client.delete(path, headers={**auth(keys, "ola", **OLA), "If-Match": etag}).json()["requestId"]
    assert w.client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "amy", **AMY)).status_code == 200
    drain(w.ctx)
    assert status(w, rid) == "awaiting_prune"
    r = w.client.post("/api/v1/admin/prune:confirm", json={"namespace": "payments-dev", "clusterId": cluster_id},
                      headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text
    return rid


def status(w, rid: str) -> str:
    with w.ctx.db.session() as s:
        return RequestRepo(s).get(rid).status


def notes(w, rid: str) -> list[str]:
    with w.ctx.db.session() as s:
        return [f"{e.event}: {e.note}" for e in RequestRepo(s).events(rid)]


def delivered_by_its_own_secret(w, keys, cluster_id: str) -> None:
    """payments-dev delivered on cluster_id by that cluster's own deliverer, as a mounted Secret would, which then goes."""
    w.ctx.deliverer_factory = lambda cid: w.kubes[cid]
    try:
        rid = create(w, keys, cluster_id)
        assert status(w, rid) == "synced", notes(w, rid)
    finally:
        w.ctx.deliverer_factory = None


def test_a_create_on_another_cluster_is_refused_and_nothing_lands_on_the_hub(hub_and_spoke, keys):
    """Before: the apply before the merge (jobs/apply.py) wrote KIND_B's request on CRC with the worker's own identity, then
    waited for a read of KIND_B that never matched. Now that apply is refused before any write: after the worker's five
    attempts the request is failed, with the reason, its PR is closed, and nothing is written anywhere."""
    w = hub_and_spoke
    _no_deliverer_secret("KIND_B")
    rid = create(w, keys, "KIND_B")
    assert w.kubes["CRC"].get_object("Namespace", None, "payments-dev") is None, "KIND_B's request was written on the hub"
    assert w.kubes["CRC"].applied == [] and w.kubes["KIND_B"].applied == []
    assert status(w, rid) == "failed", notes(w, rid)
    assert any(REFUSED.format("KIND_B") in n for n in notes(w, rid)), notes(w, rid)
    assert [pr["state"] for pr in w.git.prs.values()] == ["closed"]
    assert w.built and {cid for cid, _ in w.built} == {"KIND_B"} and all(c.closed for _, c in w.built)


def test_a_merged_change_on_another_cluster_is_never_applied_on_the_hub(hub_and_spoke, keys):
    """The merged path: in apply mode a PR a person merged is applied from main by watch_sync (jobs/watch_sync.py), reached here
    by merging first (run_until_merged). Before: watch_sync applied KIND_B's folder on CRC. Now it is refused: after the
    worker's five attempts the request is sync_failed, and CRC holds nothing."""
    w = hub_and_spoke
    _no_deliverer_secret("KIND_B")
    rid = submit(w, keys, "KIND_B")
    assert run_until_merged(w.ctx, limit=20) == "watch_sync"
    assert status(w, rid) == "merged", notes(w, rid)
    drain(w.ctx)
    assert w.kubes["CRC"].get_object("Namespace", None, "payments-dev") is None, "KIND_B's change was written on the hub"
    assert w.kubes["CRC"].applied == [] and w.kubes["KIND_B"].applied == []
    assert status(w, rid) == "sync_failed", notes(w, rid)
    assert any(REFUSED.format("KIND_B") in n for n in notes(w, rid)), notes(w, rid)
    assert w.built and {cid for cid, _ in w.built} == {"KIND_B"} and all(c.closed for _, c in w.built)


def test_the_hub_still_delivers_and_prunes_with_the_workers_own_identity(hub_and_spoke, keys):
    """The positive control, on the write path: CRC's reader reads the hub, so CRC is written and pruned with the worker's own
    identity, as before #983."""
    w = hub_and_spoke
    _no_deliverer_secret("CRC")
    rid = create(w, keys, "CRC")
    assert status(w, rid) == "synced", notes(w, rid)
    assert w.kubes["CRC"].get_object("Namespace", None, "payments-dev")["metadata"]["labels"]["cmapi.net/managed"] == "true"
    assert "Namespace//payments-dev" in w.kubes["CRC"].applied
    assert w.built and {cid for cid, _ in w.built} == {"CRC"} and not any(c.closed for _, c in w.built)
    gone = delete(w, keys, "CRC")
    drain(w.ctx)
    assert w.kubes["CRC"].get_object("Namespace", None, "payments-dev") is None
    assert status(w, gone) == "synced", notes(w, gone)


def test_a_delete_on_another_cluster_never_removes_the_hubs_namespace(hub_and_spoke, keys):
    """The same name on both clusters, each delivered by its own deliverer; then a delete of KIND_B's with no Secret. Before:
    the prune deleted the namespace on CRC, the hub, after reading it on KIND_B. Now nothing is deleted on either."""
    w = hub_and_spoke
    _no_deliverer_secret("KIND_B")
    delivered_by_its_own_secret(w, keys, "CRC")
    delivered_by_its_own_secret(w, keys, "KIND_B")
    rid = delete(w, keys, "KIND_B")
    drain(w.ctx)
    assert w.kubes["CRC"].get_object("Namespace", None, "payments-dev") is not None, "KIND_B's delete removed the hub's namespace"
    assert w.kubes["KIND_B"].get_object("Namespace", None, "payments-dev") is not None
    assert status(w, rid) == "sync_failed", notes(w, rid)
    assert any(REFUSED.format("KIND_B") in n for n in notes(w, rid)), notes(w, rid)
    assert w.built and all(c.closed for _, c in w.built)


def test_a_reader_gone_before_the_prune_delete_is_a_wait(hub_and_spoke, keys):
    """The prune reads the namespace through the reader's cache, then builds the deliverer. A registry check that clears the
    reader in between (#402) leaves the hub's identity nothing to compare: ClusterUnreachable, which prune takes as its
    bounded wait (_cannot_read), not as a failure, and nothing is deleted."""
    w = hub_and_spoke
    delivered_by_its_own_secret(w, keys, "KIND_B")
    rid = delete(w, keys, "KIND_B")
    st = w.ctx.registry.clusters["KIND_B"]
    st.client, st.status = None, "unreachable"
    drain(w.ctx, limit=3)
    assert w.kubes["KIND_B"].get_object("Namespace", None, "payments-dev") is not None
    assert status(w, rid) == "awaiting_prune", notes(w, rid)
    waits = [n for n in notes(w, rid) if n.startswith("prune_waiting: ClusterUnreachable: KIND_B is unreachable")]
    assert waits, notes(w, rid)
    assert w.built == []
    with w.ctx.db.session() as s:
        job = s.scalars(select(JobRow).where(JobRow.request_id == rid, JobRow.kind == "prune")).one()
        assert job.done_at is None and job.attempts == 0 and "unreachable_since" in job.payload


def test_a_cluster_id_re_pointed_at_the_hub_before_the_delete_keeps_a_namespace_cmapi_does_not_manage(hub_and_spoke, keys):
    """The prune checks `managed` on the reader it took from the cache, then the deliverer asks the registry again. An import
    re-pointed at the hub between the two (the registry publishes the new client) passes the uid check, and the hub's
    payments-dev, a person's namespace that no read ever checked, would be deleted. The identity that deletes reads it first."""
    w = hub_and_spoke
    delivered_by_its_own_secret(w, keys, "KIND_B")
    put(w.kubes["CRC"], "Namespace", "payments-dev", metadata={"labels": {"team": "someone-else"}})
    rid = delete(w, keys, "KIND_B")
    w.ctx.registry.clusters["KIND_B"].client = w.kubes["CRC"]        # the cache, and so prune's reader, is still KIND_B's
    drain(w.ctx)
    assert w.kubes["CRC"].get_object("Namespace", None, "payments-dev") is not None, "the hub's unmanaged namespace was deleted"
    assert status(w, rid) == "sync_failed", notes(w, rid)
    assert any("payments-dev on the cluster is not cmapi-managed; nothing deleted" in n for n in notes(w, rid)), notes(w, rid)
    assert w.built and all(c.closed for _, c in w.built)


def test_an_unverified_reader_that_answers_the_hubs_uid_never_moves_a_write_onto_the_hub(hub_and_spoke, keys):
    """Reviewer 2's case, end to end. KIND_B read with insecure: "true", and whoever sits on that unverified path answers the
    hub's kube-system uid, which is no secret. Before: the uids matched, so KIND_B's request was written on CRC. Now it is
    refused before any read or write."""
    w = hub_and_spoke
    _no_deliverer_secret("KIND_B")
    put(w.kubes["KIND_B"], "Namespace", "kube-system", metadata={"uid": HUB_UID})
    # As the registry imports it: Trust("insecure") on the entry, and a client built with verify=False (ClusterRegistry._check).
    w.ctx.registry.clusters["KIND_B"].trust = Trust("insecure")
    w.kubes["KIND_B"].verified = False
    rid = create(w, keys, "KIND_B")
    assert w.kubes["CRC"].get_object("Namespace", None, "payments-dev") is None, "KIND_B's request was written on the hub"
    assert w.kubes["CRC"].applied == [] and w.kubes["KIND_B"].applied == []
    assert status(w, rid) == "failed", notes(w, rid)
    assert any(REFUSED.format("KIND_B") in n and 'insecure: "true"' in n for n in notes(w, rid)), notes(w, rid)
    assert w.built == []
