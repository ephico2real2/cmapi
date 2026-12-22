"""#1211: a quota that cmapi cannot read in Git blocks a change, even one of a label alone."""
import pytest
import yaml

from cmapi.capacity.rightsizing import stale_reason
from cmapi.core.errors import Problem
from cmapi.worker import Worker
from test_capacity_rules_27_29 import _folder, _reco, _Tiers
from test_catalog_drift_710 import LABEL, NAME, ONE, OWN, QUOTA_FILE, created, patch
from test_flow import OLA, OPAL, auth
from test_revert_sizing import lowered_then_sync_failed, view
from test_review_479_expiry import OLA as REQUESTER, planner


def change_git_quota(git, key, value):
    main = git.branches["main"]
    quota = yaml.safe_load(main[QUOTA_FILE])
    if key == "spec.hard":
        quota["spec"]["hard"] = value
    else:
        quota["spec"]["hard"][key] = value
    main[QUOTA_FILE] = yaml.safe_dump(quota, sort_keys=False)
    git._sha("main")


@pytest.mark.parametrize("key,value", [
    ("requests.cpu", "12x"),
    ("pods", "1e1000000"),
    ("requests.storage", [1]),
    ("requests.cpu", "1e400"),
    ("requests.cpu", "1e5000"),
    ("requests.cpu", "1e999999"),
    ("spec.hard", ["pods"]),
    ("requests.cpu", "9223372036854775808"),  # previously accepted as a lowering
])
def test_label_change_refuses_unread_git_quota(world, key, value):
    created(world)
    change_git_quota(world[2], key, value)
    response = patch(world, LABEL, dry_run=True)
    assert response.status_code == 409, response.text
    problem = response.json()
    assert problem["code"] == "folder-quota-unreadable"
    assert problem["paths"] == [QUOTA_FILE]
    assert all(part in problem["detail"] for part in (QUOTA_FILE, key, OWN))


def test_revert_refuses_unread_current_quota_with_readable_restore(world):
    client, ctx, git, _, _, keys = world
    rid = lowered_then_sync_failed(world)
    change_git_quota(git, "requests.cpu", "12x")
    assert client.post(f"/api/v1/requests/{rid}:revert", headers=auth(keys, "opal", **OPAL)).status_code == 200
    assert Worker(ctx, "w").run_one()
    after = view(world, rid)
    assert after["status"] == "sync_failed"
    assert not any(e["event"] == "revert_opened" for e in after["events"])
    assert any(e["event"] == "error" and "requests.cpu" in e["note"] and QUOTA_FILE in e["note"]
               for e in after["events"]), after["events"]


def test_get_namespace_still_returns_the_etag(world):
    client, _, git, _, _, keys = world
    created(world)
    change_git_quota(git, "requests.cpu", "12x")
    response = client.get(ONE, headers=auth(keys, "ola", **OLA))
    assert response.status_code == 200, response.text
    assert response.json()["etag"]


def test_recommendation_is_stale_when_hard_is_not_a_mapping():
    files = _folder()
    path = "clusters/CRC/payments-dev/resourcequota.yaml"
    quota = yaml.safe_load(files[path])
    quota["spec"]["hard"] = ["pods"]
    files[path] = yaml.safe_dump(quota)
    reason = stale_reason(_reco(), files, _Tiers(), "dev")
    assert "spec.hard" in reason and path in reason


def test_rebuild_names_the_current_file_even_with_several_documents():
    path = "clusters/CRC/namespaces/payments-dev/namespace.yaml"
    current = {path: "---\n".join(_folder(pods="12x").values())}
    with pytest.raises(Problem) as refused:
        planner().check_rebuilt(REQUESTER, "CRC", "dev", NAME, action="update", request_id="req", files=_folder(),
                                prev=current, base_sha="base")
    assert (refused.value.status, refused.value.code) == (409, "folder-quota-unreadable")
    assert path in refused.value.detail and "pods" in refused.value.detail
