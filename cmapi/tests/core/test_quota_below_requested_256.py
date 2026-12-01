"""#256: TierCatalog.compare and the fact quotaBelowRequested, with the use the pods request now.

A key whose new hard is below what the pods request now is below_used. A key that the change lowers and whose use could
not be read is unknown_lowered and counts as below: an approval fact that cannot be read must not open the gate it guards.
"""
from __future__ import annotations

import pytest

from cmapi.core.tiers import TierCatalog
from conftest import EX

ENVS = {"rnd", "dev", "qa", "uat", "prod"}


@pytest.fixture(scope="module")
def cat() -> TierCatalog:
    return TierCatalog.load(EX / "config" / "tiers.yaml", ENVS)


def down(cat, used):
    return cat.compare("prod", "large", cat.quota_for("prod", "large"), "small", cat.quota_for("prod", "small"), used)


def test_a_decrease_above_the_use_is_not_below(cat):
    ch = down(cat, {"requests.cpu": "1", "requests.memory": "1Gi", "pods": "3"})
    assert ch.below_used == [] and ch.unknown_lowered == []
    assert ch.facts()["quotaBelowRequested"] is False


def test_a_decrease_below_the_use_is_below(cat):
    ch = down(cat, {"requests.cpu": "12", "requests.memory": "1Gi", "pods": "3"})
    assert ch.below_used == ["requests.cpu"] and ch.facts()["quotaBelowRequested"] is True


def test_a_decrease_whose_use_is_unknown_counts_as_below(cat):
    ch = down(cat, None)
    assert ch.below_used == [] and set(ch.unknown_lowered) == set(cat.sizable)
    assert ch.facts()["quotaBelowRequested"] is True


def test_a_key_the_use_does_not_report_is_unknown(cat):
    ch = down(cat, {"requests.cpu": "1", "requests.memory": "1Gi"})
    assert ch.unknown_lowered == ["pods"] and ch.facts()["quotaBelowRequested"] is True


def test_a_raise_whose_use_is_unknown_is_not_below(cat):
    ch = cat.compare("prod", "small", cat.quota_for("prod", "small"), "large", cat.quota_for("prod", "large"), None)
    assert ch.unknown_lowered == [] and ch.facts()["quotaBelowRequested"] is False


def test_the_same_quota_whose_use_is_unknown_is_not_below(cat):
    small = cat.quota_for("prod", "small")
    assert cat.compare("prod", "small", small, "small", small, None).facts()["quotaBelowRequested"] is False


@pytest.mark.parametrize("target", ["500m", "750m", None])
def test_only_a_lowered_bound_can_be_below_requested(cat, target):
    old = {"requests.cpu": "0.5"}
    new = {"requests.cpu": target} if target is not None else {}
    for used in ({"requests.cpu": "1"}, None):
        change = cat.compare("dev", "small", old, "small", new, used)
        assert change.facts()["quotaBelowRequested"] is False


def _decision(cat, thresholds, used, defaults=None):
    """An rnd-style change that needs no approval and matches an auto-approval policy, lowered from 20 pods to 10."""
    from cmapi.core.approvals import ApprovalRules

    rules = ApprovalRules({"defaults": defaults or {}, "environments": {"dev": {"change": 0}}, "thresholds": thresholds,
                           "autoApproval": {"enabled": True, "policies": [{"name": "updates",
                                            "match": {"actions": ["update"]}}]}})
    change = cat.compare("dev", "small", {"pods": "20"}, "small", {"pods": "10"}, used)
    assert change.facts()["quotaBelowRequested"] is True
    return rules.decide({**change.facts(), "action": "update", "environment": "dev", "plugin": "namespaces",
                         "capacity": "fits", "capacityFresh": True})


# The use is known and above the target, or could not be read: one fact, one answer (fail closed is in the fact).
USES = [{"pods": "15"}, None]


@pytest.mark.parametrize("used", USES)
def test_a_file_without_the_rule_does_not_open_the_gate(cat, used):
    """Before #256 the fact was always false, so a file without the threshold never answered it: one approver of
    defaults.group, as for beyondTier, and no auto-approval."""
    decision = _decision(cat, [], used)
    assert decision.auto is None and decision.auto_fallback == "rules-added-approvers"
    assert [(s.group, s.count, s.reason) for s in decision.slots] == [("approver-platform", 1, "Quota below what pods request")]
    assert "quota below what pods request, and no rule reads quotaBelowRequested: +1 approver-platform" in decision.reasons
    other = _decision(cat, [], used, defaults={"group": "approver-sre"})
    assert [(s.group, s.count) for s in other.slots] == [("approver-sre", 1)]
    # a rule that is false for this request reads nothing: the gate stays shut
    prod_only = _decision(cat, [{"when": 'quotaBelowRequested and environment == "prod"', "add": 2}], used)
    assert [(s.group, s.count) for s in prod_only.slots] == [("approver-platform", 1)]


@pytest.mark.parametrize("used", USES)
@pytest.mark.parametrize("threshold,slots,auto", [
    ({"when": "quotaBelowRequested", "add": 1}, [("approver-platform", 1)], None),                    # the shipped rule
    ({"when": "quotaBelowRequested", "group": "approver-platform", "add": 2}, [("approver-platform", 2)], None),
    ({"when": "quotaBelowRequested", "group": "approver-dev", "add": 1}, [("approver-dev", 1)], None),
    ({"when": "quotaBelowRequested", "add": 0}, [], "auto:updates"),         # "a rule that answers and adds no approver"
])
def test_a_rule_that_reads_the_fact_is_the_sites_answer(cat, used, threshold, slots, auto):
    """approval-rules.yaml is the site's policy: its rule stands with its own group and count, and nothing is added to it."""
    decision = _decision(cat, [threshold], used)
    assert [(s.group, s.count) for s in decision.slots] == slots
    assert decision.auto == auto
    assert not any("no rule reads quotaBelowRequested" in line for line in decision.reasons)


@pytest.mark.parametrize("key,short,old,tighter,used", [
    ("requests.cpu", "cpu", "2", "500m", "750m"),
    ("requests.memory", "memory", "4Gi", "1Gi", "1536Mi"),
])
def test_tighter_alias_in_the_target_is_a_decrease(cat, key, short, old, tighter, used):
    change = cat.compare("dev", "small", {key: old}, "small", {short: tighter, key: old}, {key: used})
    assert change.below_used == [key]


@pytest.mark.parametrize("old,new,expected", [
    ({"requests.cpu": "2", "pods": "20"}, {"requests.cpu": "1", "pods": "20"}, ["requests.cpu"]),
    ({"requests.cpu": "2", "pods": "20"}, {"requests.cpu": "2", "pods": "30"}, []),          # kept and raised
    ({"requests.cpu": "2", "pods": "20"}, {"pods": "20"}, []),                               # a bound removed
    ({}, {"requests.cpu": "1", "pods": "20"}, []),                                           # a first quota (docs/01, #710)
    ({"services.nodeports": "0"}, {"requests.cpu": "1", "pods": "20"}, []),                  # ... beside a quota of other keys
    ({"pods": "20"}, {"requests.cpu": "1", "pods": "20"}, ["requests.cpu"]),                 # an adopted quota gains a bound
    ({"pods": "20"}, {"cpu": "1", "pods": "20"}, ["requests.cpu"]),                          # ... by its short name
    ({"requests.memory": "4Gi"}, {"requests.memory": "4Gi", "memory": "1Gi"}, ["requests.memory"]),   # a tighter short name
    ({"cpu": "500m", "requests.cpu": "2"}, {"requests.cpu": "1"}, []),                       # the short name bound 500m
])
def test_lowered_names_the_sizable_bounds_that_a_change_lowers(cat, old, new, expected):
    """Only such a change reads the pods' use (Pipeline._use_if_lowered), and compare judges the same keys."""
    assert cat.lowered(old, new) == expected
    change = cat.compare("dev", "small", old, "small", new, None)
    assert change.unknown_lowered == expected and change.facts()["quotaBelowRequested"] is bool(expected)


@pytest.mark.parametrize("used,below,unknown", [
    ({"requests.cpu": "3", "pods": "5"}, ["requests.cpu"], []),     # the pods request 3 cores: a first bound of 2 is below
    ({"requests.cpu": "1500m", "pods": "5"}, [], []),               # they fit under it
    ({"pods": "5"}, [], ["requests.cpu"]),                          # a quota reports no use of a key it does not bound
    (None, [], ["requests.cpu"]),
])
def test_a_first_bound_on_a_key_that_git_left_unbounded_is_judged_against_the_use(cat, used, below, unknown):
    """An adopted quota that bounds pods only, moved to a quota with requests.cpu: 2. No bound is no limit, not 0, so the
    new bound can refuse new pods. The delta and the percent keep counting the absent key as 0."""
    change = cat.compare("dev", "small", {"pods": "20"}, "small", {"requests.cpu": "2", "pods": "20"}, used)
    assert (change.below_used, change.unknown_lowered) == (below, unknown)
    assert change.facts()["quotaBelowRequested"] is bool(below or unknown)
    assert change.delta["requests.cpu"] == 2 and change.increase_pct["requests.cpu"] == 100.0

