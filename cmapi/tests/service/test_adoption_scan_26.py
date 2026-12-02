"""POST /api/v1/clusters/{clusterId}/adoption:scan (story #26; docs/02, "Adoption plugin": "Plan every candidate on the cluster;
dryRun=true by default, so a scan never opens PRs unless asked"). An admin operation of #252: adoption:write.

The cluster holds the owner's sample abc-rnd (test_adoption_26.py), a second candidate xyz-rnd, and plain-rnd, which does not
carry the opt-in label and so is never adopted.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_adoption_scan_26.py -q -W ignore
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from test_adoption_26 import owner_sample
from test_flow import OLA, OPAL, auth

URL = "/api/v1/clusters/CRC/adoption:scan"


@pytest.fixture
def cluster(world):
    client, ctx, git, kube, validator, keys = world
    owner_sample(kube)
    for name, labels in (("xyz-rnd", {"cmapi.net/adopt": "true"}), ("plain-rnd", {})):
        kube.objects[("Namespace", "", name)] = {
            "apiVersion": "v1", "kind": "Namespace",
            "metadata": {"name": name, "uid": f"uid-{name}", "resourceVersion": "7", "labels": labels},
            "status": {"phase": "Active"}}
    return world


def scan(client, keys, *, query="", body=None, who=("opal", OPAL), key: str | None = "new"):
    headers = auth(keys, who[0], **who[1])
    if key is None:
        headers.pop("Idempotency-Key")
    elif key != "new":
        headers["Idempotency-Key"] = key
    return client.post(URL + query, json=body or {"justification": "Bring the platform's namespaces under cmapi"},
                       headers=headers)


def requests(ctx) -> list[tuple[str, str, str]]:
    with ctx.db.session() as s:
        return [tuple(r) for r in s.execute(text("SELECT namespace, plugin, status FROM change_requests ORDER BY namespace"))]


def test_a_scan_is_a_dry_run_by_default_and_opens_nothing(cluster):
    client, ctx, git, kube, validator, keys = cluster
    r = scan(client, keys)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["clusterId"], body["dryRun"], body["candidates"], body["notScanned"]) == ("CRC", True, 2, [])
    assert [(i["namespace"], i["outcome"]) for i in body["items"]] == [("abc-rnd", "planned"), ("xyz-rnd", "planned")]
    sample = body["items"][0]
    assert sample["planHash"] and sample["findings"] > 0 and sample["approval"]["slots"] and sample["requestId"] is None
    assert requests(ctx) == [] and git.prs == {}, "a dry run opens no request and no pull request"


def test_dry_run_false_opens_one_adoption_request_per_candidate_once(cluster):
    client, ctx, git, kube, validator, keys = cluster
    key = str(uuid.uuid4())
    r = scan(client, keys, query="?dryRun=false", key=key)
    assert r.status_code == 202, r.text
    items = r.json()["items"]
    assert [(i["namespace"], i["outcome"], i["status"]) for i in items] == [
        ("abc-rnd", "requested", "pending_approval"), ("xyz-rnd", "requested", "pending_approval")]
    assert requests(ctx) == [("abc-rnd", "adoption", "pending_approval"), ("xyz-rnd", "adoption", "pending_approval")]
    # The same scan again, with its key: each request it opened, none opened twice.
    again = scan(client, keys, query="?dryRun=false", key=key)
    assert again.status_code == 202 and [i["requestId"] for i in again.json()["items"]] == [i["requestId"] for i in items]
    assert len(requests(ctx)) == 2
    # A new scan with another key: both namespaces are held by their open requests now, so each is refused, never doubled.
    other = scan(client, keys, query="?dryRun=false")
    assert {i["problem"]["code"] for i in other.json()["items"]} == {"change-pending"} and len(requests(ctx)) == 2
    with ctx.db.session() as s:
        audit = s.execute(text("SELECT detail FROM audit_events WHERE action = 'adoption.scan' ORDER BY id")).scalars().all()
    assert audit[0]["requested"] == [i["requestId"] for i in items]


def test_dry_run_false_needs_an_idempotency_key(cluster):
    client, ctx, git, kube, validator, keys = cluster
    r = scan(client, keys, query="?dryRun=false", key=None)
    assert r.status_code == 400 and r.json()["code"] == "idempotency-key-required" and requests(ctx) == []


def test_a_name_that_is_not_a_candidate_is_refused_and_the_others_go_on(cluster):
    client, ctx, git, kube, validator, keys = cluster
    body = scan(client, keys, body={"namespaces": ["plain-rnd", "xyz-rnd", "gone-rnd"]}).json()
    rows = {i["namespace"]: i for i in body["items"]}
    assert rows["plain-rnd"]["outcome"] == "refused" and rows["plain-rnd"]["problem"]["code"] == "namespace-not-adoptable"
    assert rows["gone-rnd"]["problem"]["code"] == "object-not-found"
    assert rows["xyz-rnd"]["outcome"] == "planned" and body["candidates"] == 3


def test_one_call_plans_at_most_the_cap_and_names_the_rest(cluster, monkeypatch):
    from cmapi.plugins.adoption import router
    client, ctx, git, kube, validator, keys = cluster
    monkeypatch.setattr(router, "SCAN_MAX", 1)
    body = scan(client, keys).json()
    assert [i["namespace"] for i in body["items"]] == ["abc-rnd"] and body["notScanned"] == ["xyz-rnd"]


def test_a_requester_with_namespaces_write_cannot_scan(cluster):
    """One adoption is self-service (namespaces:write); the scan of a cluster is an admin operation (adoption:write, #252)."""
    client, ctx, git, kube, validator, keys = cluster
    r = scan(client, keys, who=("ola", OLA))
    assert r.status_code == 403 and r.json()["code"] == "forbidden" and "adoption:write" in r.json()["detail"]


def test_a_repeated_dry_run_is_refused(cluster):
    client, ctx, git, kube, validator, keys = cluster
    r = scan(client, keys, query="?dryRun=true&dryRun=false")
    assert r.status_code == 422 and r.json()["code"] == "validation-failed" and requests(ctx) == []
