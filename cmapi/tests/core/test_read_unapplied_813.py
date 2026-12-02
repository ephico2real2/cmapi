"""#813: the read that shows a cluster holds none of a plan that main does not hold yet. A rebuild after a restore uses it in
apply mode, where a create or a change is applied before its merge (core/rebuild.py, check_not_applied).

    cd cmapi && PYTHONPATH=src:tests/core python -m pytest tests/core/test_read_unapplied_813.py -q

The decision and its sources: docs/reviews/2026-12-01-issue-813/README.md.
"""
from __future__ import annotations

import copy

from cmapi.core.plan_read import Unreadable, read_unapplied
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
