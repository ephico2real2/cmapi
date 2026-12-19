"""#1051: a delete's prune removes the Namespace that the delete was planned for, and no other.

The delete's plan records the UID of the live Namespace. In apply mode the prune sends that UID as the delete's
precondition (DeleteOptions.preconditions: "Must be fulfilled before a deletion is carried out. If not possible, a 409
Conflict status will be returned", https://kubernetes.io/docs/reference/kubernetes-api/common-definitions/delete-options/,
fetched 2026-12-17). A namespace that someone deleted and made again under the same name has another UID: it is not the
one the delete was approved for, so it stays.
"""
from __future__ import annotations

from sqlalchemy import text

from cmapi.core.db.repo import RequestRepo
from test_flow import AMY, NS, OLA, OPAL, auth, run_jobs

NAME = "payments-dev"
KEY = ("Namespace", "", NAME)


def delete_awaiting_prune(world) -> str:
    """A namespace created and synced, then its delete approved and merged: the request waits for the prune confirmation."""
    client, ctx, git, kube, validator, keys = world
    h = auth(keys, "ola", **OLA)
    client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=h)
    run_jobs(ctx)
    etag = client.get(f"/api/v1/clusters/CRC/namespaces/{NAME}", headers=h).json()["etag"]
    r = client.delete(f"/api/v1/clusters/CRC/namespaces/{NAME}", headers={**auth(keys, "ola", **OLA), "If-Match": etag})
    assert r.status_code == 202, r.text
    rid = r.json()["requestId"]
    client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "amy", **AMY))
    run_jobs(ctx)
    assert view(world, rid)["status"] == "awaiting_prune"
    return rid


def view(world, rid: str) -> dict:
    client, ctx, git, kube, validator, keys = world
    return client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "ola", **OLA)).json()


def confirm_prune(world) -> None:
    client, ctx, git, kube, validator, keys = world
    r = client.post("/api/v1/admin/prune:confirm", json={"namespace": NAME}, headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text


def replace_namespace(kube) -> tuple[str, str]:
    """Someone deletes the namespace and makes it again from the same manifest: the same name and labels, cmapi's managed
    label included, and a new UID. Returns (the old UID, the new UID)."""
    old = kube.objects[KEY]
    kube.delete("Namespace", None, NAME)
    new = kube.apply({"apiVersion": "v1", "kind": "Namespace",
                      "metadata": {"name": NAME, "labels": dict(old["metadata"]["labels"])}})
    assert new["metadata"]["uid"] != old["metadata"]["uid"]
    return old["metadata"]["uid"], new["metadata"]["uid"]


def notes(world, rid: str) -> str:
    return " | ".join(e["note"] or "" for e in view(world, rid)["events"])


def test_the_delete_plan_records_the_uid_and_the_prune_deletes_that_namespace(world):
    client, ctx, git, kube, validator, keys = world
    rid = delete_awaiting_prune(world)
    uid = kube.objects[KEY]["metadata"]["uid"]
    with ctx.db.session() as s:
        assert RequestRepo(s).get(rid).plan["facts"].get("namespaceUid") == uid
    confirm_prune(world)
    run_jobs(ctx)
    final = view(world, rid)
    assert final["status"] == "synced", [(e["event"], e["note"]) for e in final["events"]]
    assert KEY not in kube.objects


def test_a_namespace_replaced_before_the_prune_is_confirmed_is_not_deleted(world):
    client, ctx, git, kube, validator, keys = world
    rid = delete_awaiting_prune(world)
    old, new = replace_namespace(kube)
    confirm_prune(world)
    run_jobs(ctx, limit=5)
    assert KEY in kube.objects, "the prune deleted a namespace that the delete was not planned for"
    assert kube.objects[KEY]["metadata"]["uid"] == new
    final = view(world, rid)
    assert final["status"] == "sync_failed", [(e["event"], e["note"]) for e in final["events"]]
    said = notes(world, rid)
    assert old in said and new in said and "nothing deleted" in said, said


def test_a_namespace_replaced_between_the_prune_read_and_its_delete_is_refused_by_the_api_server(world):
    """The prune reads the namespace, then deletes it: a replacement made in between passes the read. The UID sent as the
    delete's precondition makes the API server refuse it (409), and the request says so."""
    client, ctx, git, kube, validator, keys = world
    rid = delete_awaiting_prune(world)
    old = kube.objects[KEY]["metadata"]["uid"]
    send = kube.delete
    replaced: list[str] = []

    def delete_after_a_replacement(kind, namespace, name, **options):
        kube.delete = send                      # replace_namespace's own delete, and any later one, go straight through
        replaced.append(replace_namespace(kube)[1])
        return send(kind, namespace, name, **options)

    kube.delete = delete_after_a_replacement
    confirm_prune(world)
    run_jobs(ctx, limit=5)
    assert replaced, "the prune sent no delete"
    assert KEY in kube.objects and kube.objects[KEY]["metadata"]["uid"] == replaced[0], \
        "the prune deleted the namespace made after its read"
    final = view(world, rid)
    assert final["status"] == "sync_failed", [(e["event"], e["note"]) for e in final["events"]]
    said = notes(world, rid)
    assert old in said and "409" in said and "nothing deleted" in said, said


def test_a_delete_planned_without_a_uid_is_refused_and_says_what_a_person_does(world):
    """A delete planned before #1051 holds no UID: cmapi cannot tell whether the namespace is the one the delete was approved
    for, so it deletes nothing and leaves the decision to a person."""
    client, ctx, git, kube, validator, keys = world
    rid = delete_awaiting_prune(world)
    with ctx.db.session() as s:
        row = RequestRepo(s).get(rid)
        row.plan = {**row.plan, "facts": {k: v for k, v in row.plan["facts"].items() if k != "namespaceUid"}}
    confirm_prune(world)
    run_jobs(ctx, limit=5)
    assert KEY in kube.objects, "the prune deleted a namespace whose UID its delete never recorded"
    final = view(world, rid)
    assert final["status"] == "sync_failed", [(e["event"], e["note"]) for e in final["events"]]
    said = notes(world, rid)
    assert "no UID" in said and "nothing deleted" in said and ":retry" in said and ":revert" in said, said
    # What the note tells a person: remove the namespace by hand, then :retry reads its absence and ends the delete.
    kube.delete("Namespace", None, NAME)
    r = client.post(f"/api/v1/requests/{rid}:retry", headers=auth(keys, "opal", **OPAL))
    assert r.status_code in (200, 202), r.text
    run_jobs(ctx)
    assert view(world, rid)["status"] == "synced"


def test_the_revert_of_a_create_records_the_uid_and_its_prune_deletes_that_namespace(world):
    """The revert of a create is a delete too, planned by the worker (jobs/open_pr.py): it records the UID as any delete."""
    client, ctx, git, kube, validator, keys = world
    rid = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA)).json()["requestId"]
    run_jobs(ctx)
    uid = kube.objects[KEY]["metadata"]["uid"]
    with ctx.db.session() as s:                 # :revert is offered on a request that failed to sync
        s.execute(text("update change_requests set status='sync_failed' where request_id=:r"), {"r": rid})
    r = client.post(f"/api/v1/requests/{rid}:revert", headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text
    run_jobs(ctx)
    with ctx.db.session() as s:
        revert_id = s.execute(text("select request_id from change_requests where request_id<>:r"), {"r": rid}).scalar_one()
        assert RequestRepo(s).get(revert_id).plan["facts"].get("namespaceUid") == uid
    if view(world, revert_id)["status"] == "pending_approval":
        client.post(f"/api/v1/requests/{revert_id}:approve", json={}, headers=auth(keys, "amy", **AMY))
        run_jobs(ctx)
    assert view(world, revert_id)["status"] == "awaiting_prune"
    confirm_prune(world)
    run_jobs(ctx)
    final = view(world, revert_id)
    assert final["status"] == "synced", [(e["event"], e["note"]) for e in final["events"]]
    assert KEY not in kube.objects
