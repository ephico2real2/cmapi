"""#813: the read that shows a cluster holds none of a plan that main does not hold yet. A rebuild after a restore uses it in
apply mode, where a create or a change is applied before its merge (core/rebuild.py, check_not_applied).

    cd cmapi && PYTHONPATH=src:tests/core python -m pytest tests/core/test_read_unapplied_813.py -q

The decision and its sources: docs/reviews/2026-12-01-issue-813/README.md.
"""
from __future__ import annotations

import copy

from cmapi.core.plan_read import Unreadable, read_plan, read_unapplied
from test_read_plan_751 import CPU, NAMESPACE, NS, QUOTA, folder, served

BIGGER = copy.deepcopy(QUOTA)
BIGGER["spec"]["hard"]["requests.cpu"] = "4"
RELABELLED = copy.deepcopy(NAMESPACE)
RELABELLED["metadata"]["labels"]["cmapi.net/tier"] = "medium"


def strs(found):
    return [str(d) for d in found.differences]


def test_a_create_that_was_never_applied_reads_as_nothing_held():
    assert read_unapplied(served().get, NS, folder(NAMESPACE, QUOTA, CPU), {}).ok


def test_a_create_applied_in_part_or_in_full_is_held():
    files = folder(NAMESPACE, QUOTA, CPU)
    # Only the Namespace: read_plan alone leaves a Namespace that a folder drops to a delete's prune.
    assert strs(read_unapplied(served(NAMESPACE).get, NS, files, {})) == ["Namespace/payments-dev: plan absent, live 'present'"]
    full = read_unapplied(served(NAMESPACE, QUOTA, CPU).get, NS, files, {})
    assert [d.object for d in full.differences] == ["Namespace/payments-dev", "LimitRange/payments-dev-limits-cpu",
                                                    "ResourceQuota/payments-dev-quota"]


def test_a_change_that_was_never_applied_reads_as_nothing_held():
    main = folder(NAMESPACE, QUOTA, CPU)
    assert read_unapplied(served(NAMESPACE, QUOTA, CPU).get, NS, folder(RELABELLED, BIGGER, CPU), main).ok


def test_a_change_applied_in_part_names_what_the_cluster_holds_of_it():
    main = folder(NAMESPACE, QUOTA, CPU)
    found = read_unapplied(served(NAMESPACE, BIGGER, CPU).get, NS, folder(RELABELLED, BIGGER, CPU), main)
    assert strs(found) == ["ResourceQuota/payments-dev-quota spec.hard.requests.cpu: plan '2', live '4'"]
    found = read_unapplied(served(RELABELLED, QUOTA, CPU).get, NS, folder(RELABELLED, BIGGER, CPU), main)
    assert strs(found) == ["Namespace/payments-dev label cmapi.net/tier: plan absent, live 'medium'"]


def test_an_object_the_change_removes_that_is_gone_is_held():
    main = folder(NAMESPACE, QUOTA, CPU)
    found = read_unapplied(served(NAMESPACE, QUOTA).get, NS, folder(NAMESPACE, QUOTA), main)
    assert strs(found) == ["LimitRange/payments-dev-limits-cpu: plan 'present', live absent"]


def test_an_object_that_cannot_be_read_is_never_taken_as_absent():
    def get(kind, ns, name):
        raise Unreadable("403 forbidden")

    found = read_unapplied(get, NS, folder(NAMESPACE, QUOTA), {})
    assert not found.ok and all("cannot read" in str(d) for d in found.differences)
    assert found.differences[0].object == "Namespace/payments-dev"


def stamped(doc, request_id, tier_hash, **labels):
    """`doc` with the metadata the renderer writes on each ResourceQuota and LimitRange (core/tiers.py, render)."""
    out = copy.deepcopy(doc)
    out["metadata"]["labels"] = {"cmapi.net/managed": "true", **labels}
    out["metadata"]["annotations"] = {"cmapi.net/request-id": request_id, "cmapi.net/tier-hash": tier_hash}
    return out


def test_an_apply_that_stopped_after_an_object_whose_values_did_not_change_is_held():
    """The catalog changed the tier's CPU limit and not its quota. The change renders the quota with the same spec.hard and
    a new tier hash and request ID, and its apply wrote the quota and failed on the LimitRange (sync_failed). The cluster
    holds the quota's new annotations, which main lacks, and nothing else of the change (PR #822 review)."""
    wider = copy.deepcopy(CPU)
    wider["spec"]["limits"][0]["max"]["cpu"] = "8"
    main = folder(NAMESPACE, stamped(QUOTA, "req-1", "hash-1"), stamped(CPU, "req-1", "hash-1"))
    change = folder(NAMESPACE, stamped(QUOTA, "req-2", "hash-2"), stamped(wider, "req-2", "hash-2"))
    cluster = served(NAMESPACE, stamped(QUOTA, "req-2", "hash-2"), stamped(CPU, "req-1", "hash-1"))
    assert strs(read_unapplied(cluster.get, NS, change, main)) == [
        "ResourceQuota/payments-dev-quota annotation cmapi.net/request-id: plan 'req-1', live 'req-2'",
        "ResourceQuota/payments-dev-quota annotation cmapi.net/tier-hash: plan 'hash-1', live 'hash-2'"]
    # Controls: the cluster that main describes holds none of it, and the read that ends a request (#751) still leaves
    # the labels and annotations of these objects out.
    as_main = served(NAMESPACE, stamped(QUOTA, "req-1", "hash-1"), stamped(CPU, "req-1", "hash-1"))
    assert read_unapplied(as_main.get, NS, change, main).ok
    assert read_plan(cluster.get, NS, main, change).ok


def test_a_label_the_change_adds_to_an_object_is_held_when_the_cluster_has_it():
    main = folder(NAMESPACE, stamped(QUOTA, "req-1", "hash-1"))
    change = folder(NAMESPACE, stamped(QUOTA, "req-1", "hash-1", **{"cmapi.net/tier": "medium"}))
    cluster = served(NAMESPACE, stamped(QUOTA, "req-1", "hash-1", **{"cmapi.net/tier": "medium"}))
    assert strs(read_unapplied(cluster.get, NS, change, main)) == [
        "ResourceQuota/payments-dev-quota label cmapi.net/tier: plan absent, live 'medium'"]
