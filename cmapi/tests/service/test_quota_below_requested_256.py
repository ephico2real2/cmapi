"""#256: the fact quotaBelowRequested reads what the namespace's pods request now.

docs/01, "Quota changes on existing namespaces": "A decrease below what pods already request is refused unless
approver-platform approve, because new pods would be rejected at admission." The rule is `when: quotaBelowRequested`
(approval-rules.yaml). Before the fix Pipeline never passed the use to TierCatalog.compare, so the fact was always false and
the rule never fired. The use is the live ResourceQuota's status.used, from the cluster's watch cache. A use that cannot be
read (no live quota, a stale watch) counts as below for a key that the change lowers: fail closed.

payments-dev holds requests.cpu 16 in Git and on the cluster (a tier rendered by an older catalog), and a label change
renders the tier's 8 again: a lowering of 8 CPUs.
"""
from __future__ import annotations

import yaml

from test_catalog_drift_710 import BASE, LABEL, NAME, OWN, QUOTA_FILE, created, patch, rendered_by_an_older_catalog, stored_facts

RULE = "threshold quotaBelowRequested"


def lowered_with_use(world, cpu_used: str | None) -> None:
    """Git and the cluster hold 16 CPUs; the pods request `cpu_used` now (None: the live quota is gone). The watch has
    listed what the cluster holds."""
    client, ctx, git, kube, validator, keys = world
    created(world)
    rendered_by_an_older_catalog(world, {"requests.cpu": "16"})
    if cpu_used is None:
        kube.delete("ResourceQuota", NAME, OWN)
    else:
        kube.objects[("ResourceQuota", NAME, OWN)]["status"]["used"]["requests.cpu"] = cpu_used
    cache = ctx.registry.cache("CRC")
    cache._list("Namespace")
    cache._list("ResourceQuota")


def reasons(body: dict) -> list[str]:
    return body["approval"]["reasons"]


def test_a_lowering_below_what_the_pods_request_needs_the_rules_approval(world):
    lowered_with_use(world, "12")
    plan = patch(world, LABEL, dry_run=True)
    assert plan.status_code == 200, plan.text
    assert yaml.safe_load(plan.json()["files"][QUOTA_FILE])["spec"]["hard"]["requests.cpu"] == "8"
    assert any(RULE in r for r in reasons(plan.json())), reasons(plan.json())
    r = patch(world, LABEL, dry_run=False)
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "pending_approval", r.json()
    assert stored_facts(world, r.json()["requestId"])["quotaBelowRequested"] is True


def test_a_lowering_above_what_the_pods_request_adds_nothing(world):
    lowered_with_use(world, "2")
    plan = patch(world, LABEL, dry_run=True)
    assert plan.status_code == 200, plan.text
    assert not any(RULE in x for x in reasons(plan.json())), reasons(plan.json())
    r = patch(world, LABEL, dry_run=False)
    assert r.status_code == 202, r.text
    assert stored_facts(world, r.json()["requestId"])["quotaBelowRequested"] is False


def test_a_lowering_whose_use_cannot_be_read_counts_as_below(world):
    """The live namespace has no <ns>-quota (deleted by hand, or not synced): what its pods request is not known."""
    lowered_with_use(world, None)
    plan = patch(world, LABEL, dry_run=True)
    assert plan.status_code == 200, plan.text
    assert any(RULE in r for r in reasons(plan.json())), reasons(plan.json())


def test_a_lowering_on_a_stale_watch_counts_as_below(world):
    """The quota watch had no good read for longer than its relist window: its status.used is not current."""
    client, ctx, git, kube, validator, keys = world
    lowered_with_use(world, "2")
    ctx.registry.cache("CRC").state["ResourceQuota"].last_good = 1.0
    plan = patch(world, LABEL, dry_run=True)
    assert plan.status_code == 200, plan.text
    assert any(RULE in r for r in reasons(plan.json())), reasons(plan.json())


def test_a_revert_that_lowers_below_what_the_pods_request_carries_the_fact(world):
    """Pipeline.restore_facts, the facts of :revert, reads the same use (the folder Git holds now, against the one restored)."""
    client, ctx, git, kube, validator, keys = world
    lowered_with_use(world, "12")
    current = {p: c for p, c in git.branches["main"].items() if p.startswith(BASE)}
    rq = yaml.safe_load(current[QUOTA_FILE])
    rq["spec"]["hard"]["requests.cpu"] = "4"
    restored = {**current, QUOTA_FILE: yaml.safe_dump(rq, sort_keys=False)}
    _, facts, *_ = ctx.pipeline.restore_facts("CRC", "dev", NAME, current, restored)
    assert facts["quotaBelowRequested"] is True, facts
    kube.objects[("ResourceQuota", NAME, OWN)]["status"]["used"]["requests.cpu"] = "3"
    ctx.registry.cache("CRC")._list("ResourceQuota")
    _, facts, *_ = ctx.pipeline.restore_facts("CRC", "dev", NAME, current, restored)
    assert facts["quotaBelowRequested"] is False, facts
