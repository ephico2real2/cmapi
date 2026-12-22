"""#1223: a plan now reaches the approval rules on a cluster over its capacity limit (a label change, a lowering, a raise of
a resource that still fits). Before #1223 every such plan was refused, so no rule file answers `capacity == "exceeded"`:
the shipped files add an approver for `capacity == "warn"` only, and a cluster over its limit asked less than one near it.
As for quotaBelowRequested and beyondTier, the engine adds one approver of defaults.group when no rule that reads
`capacity` answers it; a rule that does, `add: 0` too, is the site's policy and stands.
"""
from __future__ import annotations

from cmapi.core.approvals import ApprovalRules
from test_approvals import facts, rules  # noqa: F401 - a fixture

CHANGE = dict(action="update", environment="dev", namespace="payments-dev")


def test_a_cluster_over_its_limit_asks_what_a_cluster_near_it_asks(rules):  # noqa: F811
    fits, warn, over = (rules.decide(facts(**CHANGE, capacity=c)) for c in ("fits", "warn", "exceeded"))
    assert warn.total == fits.total + 1
    assert over.total == warn.total and over.auto is None, over
    assert any("over its capacity limit" in r for r in over.reasons), over.reasons


def test_a_rule_that_answers_exceeded_is_the_sites_policy():
    raw = {"environments": {"dev": {"change": 1}}, "thresholds": [{"when": 'capacity == "exceeded"', "add": 0}]}
    assert ApprovalRules(raw, {"dev"}).decide(facts(**CHANGE, capacity="exceeded")).total == 1
    raw["thresholds"] = [{"when": 'capacity in ["warn", "exceeded"]', "add": 1}]
    assert ApprovalRules(raw, {"dev"}).decide(facts(**CHANGE, capacity="exceeded")).total == 2
