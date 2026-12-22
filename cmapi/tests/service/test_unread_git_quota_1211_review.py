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


@pytest.mark.parametrize("spec", [
    {"hard": {"requests.cpu": "12x"}},
    {"hard": ["pods"]},
    None,
])
def test_rerender_does_not_compare_a_kept_quota(spec):
    """Codex's review of the review, finding 1: a quota that the plan keeps, moved only from the old file layout, is not
    compared with the live use by the tiers-rerender step (ops._below_use)."""
    from types import SimpleNamespace

    from cmapi.ops import _below_use
    from test_catalog_drift_710 import BASE, NAME
    from test_review_479_expiry import planner

    pipe = planner()
    quota = {
        "apiVersion": "v1",
        "kind": "ResourceQuota",
        "metadata": {"name": OWN, "namespace": NAME},
        "spec": spec,
    }
    text = yaml.safe_dump(quota)
    plan = SimpleNamespace(
        prev={BASE + "resourcequota.yaml": text},
        files={QUOTA_FILE: text},
        env="dev",
        spec=SimpleNamespace(tier="custom"),
    )
    pipe.registry.cache.return_value.all.return_value = [{
        "metadata": quota["metadata"],
        "status": {"used": {"requests.cpu": "1"}},
    }]

    assert _below_use(pipe, plan, "CRC", NAME) == []


@pytest.mark.parametrize("spec", [
    ["invalid"],
    {"hard": ["pods"]},
])
def test_label_change_skips_overrides_of_a_kept_custom_quota(world, spec):
    """Codex's finding 2: a custom namespace whose quotas a label change keeps reads no override from them."""
    from test_catalog_drift_710 import BASE

    created(world)
    git = world[2]
    adopted_quota(git)
    main = git.branches["main"]
    path = BASE + "namespace.yaml"
    namespace = yaml.safe_load(main[path])
    namespace["metadata"]["labels"]["cmapi.net/tier"] = "custom"
    main[path] = yaml.safe_dump(namespace, sort_keys=False)

    quota = yaml.safe_load(main[QUOTA_FILE])
    quota["metadata"]["annotations"]["cmapi.net/beyond-tier"] = "pods"
    quota["spec"] = spec
    main[QUOTA_FILE] = yaml.safe_dump(quota, sort_keys=False)
    git._sha("main")

    response = patch(world, LABEL, dry_run=True)
    assert response.status_code == 200, response.text
    assert QUOTA_FILE not in response.json()["changes"]


@pytest.mark.parametrize("hard", [["pods"], {"requests.cpu": "1e400"}])
def test_restore_without_a_ledger_reads_another_managed_quota_as_it_can(world, monkeypatch, hard):
    """Codex's finding 3: with no ledger, restore_facts estimates the namespace's commitment from every managed quota in
    Git's current folder (_live_committed). quota_facts indexed a list `hard` (TypeError). It now reads a spec.hard that
    is not a mapping as no quota, as it reads an unread quantity as unknown, and the estimate goes on: submit checks the
    capacity again, and with a ledger nothing reads this quota at all, so a revert is not refused for it."""
    from cmapi.core.capacity_ledger import quota_facts
    from test_catalog_drift_710 import BASE, NAME
    from test_one_limit_1174 import restored_with, second_quota

    ctx = world[1]
    current, restored = restored_with(world, {"requests.memory": "32Gi"})
    other = yaml.safe_load(second_quota({}, managed=True))
    other["spec"]["hard"] = hard
    current[BASE + "resourcequota-second.yaml"] = yaml.safe_dump(other, sort_keys=False)

    cache = ctx.registry.cache("CRC")
    monkeypatch.setattr(ctx.registry, "quota_watch", lambda cluster_id: (cache, None))

    cap, facts, *_ = ctx.pipeline.restore_facts("CRC", "dev", NAME, current, restored)
    assert facts["capacity"] == cap.status
    assert (quota_facts(other) is None) == isinstance(hard, list)
