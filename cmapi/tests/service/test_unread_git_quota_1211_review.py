"""#1211, reviewer 1: the refusal of an unread quota in Git stops only a plan that sizes from it."""
import pytest
import yaml

from test_catalog_drift_710 import LABEL, QUOTA_FILE, created, patch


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
