"""#1211, reviewer 1: the refusal of an unread quota in Git stops only a plan that sizes from it.

A change that sends no quota, tier or limits keeps an adopted quota as Git holds it (D9, quotas_kept) and reads none of its
values. Kubernetes keeps a decimal quantity above 2^63-1 ("1e400" is stored as "10e399", core/capacity_ledger.LARGEST), so
an adopted quota can hold one. A label change of that namespace is not refused for it; a quota change is.
"""
import pytest
import yaml

from test_catalog_drift_710 import LABEL, ONE, OWN, QUOTA_FILE, created, patch
from test_flow import OLA, auth


def adopted_quota(git, **hard):
    """Git's <ns>-quota without the tier hash, as an adoption writes it (rendered_quota is False), with these hard values."""
    main = git.branches["main"]
    quota = yaml.safe_load(main[QUOTA_FILE])
    quota["metadata"]["annotations"].pop("cmapi.net/tier-hash")
    quota["metadata"]["annotations"]["argocd.argoproj.io/sync-options"] = "Prune=confirm"
    quota["spec"]["hard"].update(hard)
    main[QUOTA_FILE] = yaml.safe_dump(quota, sort_keys=False)
    git._sha("main")


@pytest.mark.parametrize("value", ["1e400", "9223372036854775808", "12x"])
def test_label_change_keeps_an_adopted_quota_it_does_not_read(world, value):
    created(world)
    adopted_quota(world[2], **{"requests.cpu": value})
    response = patch(world, LABEL, dry_run=True)
    assert response.status_code == 200, response.text
    assert QUOTA_FILE not in response.json()["changes"]


def test_quota_change_of_an_adopted_quota_is_still_refused(world):
    created(world)
    adopted_quota(world[2], **{"requests.cpu": "1e400"})
    response = patch(world, {"tier": "large"}, dry_run=True)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "folder-quota-unreadable"
    assert OWN in response.json()["detail"]


def test_a_null_hard_is_an_empty_one(world):
    """`hard: null` is how YAML writes a map left out; Kubernetes reads it as no hard limits, as cmapi read it before #1211."""
    client, ctx, git, kube, validator, keys = world
    created(world)
    main = git.branches["main"]
    quota = yaml.safe_load(main[QUOTA_FILE])
    quota["spec"]["hard"] = None
    main[QUOTA_FILE] = yaml.safe_dump(quota, sort_keys=False)
    git._sha("main")
    response = patch(world, LABEL, dry_run=True)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("quota", [{"spec": None}, {"spec": {"hard": None}}, {}])
def test_a_null_spec_or_hard_holds_no_limits(quota):
    from cmapi.core.pipeline import quota_hard_and_unread
    assert quota_hard_and_unread(quota) == ({}, [])


@pytest.mark.parametrize("value", ["1e400", "12x"])
def test_sizes_merged_over_an_unread_quota_are_refused(world, value):
    """PATCH .../quota merges the sizes over Git's quota (binding_hard) before it knows the quota changes: refused there."""
    client, ctx, git, kube, validator, keys = world
    created(world)
    adopted_quota(git, **{"requests.cpu": value})
    tag = client.get(ONE, headers=auth(keys, "ola", **OLA)).json()["etag"]
    response = client.patch(f"{ONE}/quota?dryRun=true", json={"hard": {"pods": "60"}},
                            headers={**auth(keys, "ola", **OLA), "If-Match": tag})
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "folder-quota-unreadable"


def test_another_managed_quota_that_the_change_does_not_size(world):
    """The current folder is sized from the namespace's own quota alone: another quota that cmapi manages is kept as Git
    holds it and counted from the live cluster (capacity_ledger.quota_facts), so its value refuses no change of a label."""
    client, ctx, git, kube, validator, keys = world
    created(world)
    main = git.branches["main"]
    other = yaml.safe_load(main[QUOTA_FILE])
    other["metadata"]["name"] = "payments-dev-objects"
    other["metadata"]["annotations"].pop("cmapi.net/tier-hash")
    other["spec"]["hard"] = {"requests.cpu": "1e400"}
    path = QUOTA_FILE.replace(OWN, "payments-dev-objects")
    main[path] = yaml.safe_dump(other, sort_keys=False)
    git._sha("main")
    response = patch(world, LABEL, dry_run=True)
    assert response.status_code == 200, response.text
    assert path not in response.json()["changes"]
