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


@pytest.mark.parametrize("hard", [
    ["requests.cpu"],
    [],
    {"requests.cpu": "1e400"},
])
def test_restore_refuses_an_unread_managed_quota_without_a_ledger(world, monkeypatch, hard):
    """Codex's finding 3 (codex-review-3.md, 1): with no ledger, a revert estimates the namespace's commitment from every
    managed quota in Git now (_live_committed). One that cmapi cannot read, which may still bind live, would leave its bound
    out of the estimate that submit keeps: the revert is refused instead, naming the file."""
    from cmapi.core.errors import Problem
    from test_catalog_drift_710 import BASE, NAME
    from test_one_limit_1174 import restored_with, second_quota

    ctx = world[1]
    current, restored = restored_with(world, {"requests.cpu": "32"})
    path = BASE + "resourcequota-second.yaml"
    other = yaml.safe_load(second_quota({}, managed=True))
    other["spec"]["hard"] = hard
    current[path] = yaml.safe_dump(other, sort_keys=False)

    cache = ctx.registry.cache("CRC")
    monkeypatch.setattr(ctx.registry, "quota_watch", lambda cluster_id: (cache, None))

    with pytest.raises(Problem) as refused:
        ctx.pipeline.restore_facts("CRC", "dev", NAME, current, restored)

    assert (refused.value.status, refused.value.code) == (409, "folder-quota-unreadable")
    assert refused.value.extra["paths"] == [path]
    assert "second" in refused.value.detail


@pytest.mark.parametrize("spec", [
    ["invalid"],
    {"hard": ["requests.cpu"]},
    {"hard": []},
    {"hard": False},
    {"hard": 0},
])
def test_malformed_managed_quota_keeps_capacity_unknown(world, spec):
    """Codex's codex-review-3.md, 2: a managed quota whose spec or spec.hard is not a mapping is unknown, as an unread
    quantity is, never absent: the capacity check answers unknown until it is readable again."""
    from cmapi.core.capacity_ledger import recount
    from test_quota_list_bad_row_1159_1167 import load, seed

    _, ctx, _, kube, _, _ = world
    seed(kube, "orders", {"requests.cpu": "100"}, {})
    load(ctx)
    cache, ledger = ctx.registry.quota_watch("CRC")
    assert ledger.namespace_committed("orders")["cpu"] == 100

    key = ("ResourceQuota", "orders", "q")
    bad = {**kube.objects[key], "spec": spec}
    cache._event("ResourceQuota", {"type": "MODIFIED", "object": bad})

    cap = ctx.pipeline.capacity.check("CRC", "dev", 1, 0)
    assert (cap.status, cap.fresh) == ("unknown", False)
    assert ledger.totals().uncounted == 1
    assert ledger.totals() == recount(cache.all("ResourceQuota"))

    cache._event("ResourceQuota", {"type": "MODIFIED", "object": kube.objects[key]})
    assert ledger.totals().uncounted == 0
    assert ledger.namespace_committed("orders")["cpu"] == 100


@pytest.mark.parametrize("spec,field", [
    (["invalid"], "spec"),
    ({"hard": ["requests.cpu"]}, "spec.hard"),
    ({"hard": []}, "spec.hard"),
])
def test_malformed_managed_quota_marks_its_list_row(world, spec, field):
    """Codex's codex-review-3.md, 2: the quota list names the field that is not a mapping, and the page does not fail."""
    from test_quota_list_bad_row_1159_1167 import load, rows_of, seed

    client, ctx, _, kube, _, keys = world
    seed(kube, "orders", {}, {})
    kube.objects["ResourceQuota", "orders", "q"]["spec"] = spec
    load(ctx)

    response = rows_of(client, auth(keys, "ola", **OLA))
    row = next(r for r in response.json()["items"] if r["name"] == "orders")
    assert row["used"] == 0.0
    assert row["problems"][0]["code"] == "quantity-unreadable"
    assert field in row["problems"][0]["detail"]
