"""PR 771 decision boundaries that can be tested without a running cluster or database."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cmapi.capacity.usage import NoUsage
from cmapi.core.approvals import ApprovalRules
from cmapi.core.clients.kube import WatchCache
from cmapi.core.metadata import MetadataKeys
from cmapi.core.models import ExpirationRow, NamespaceCreate
from cmapi.core.pipeline import EXPIRY_REQUESTER, Pipeline, Plan, folder_etag
from cmapi.core.ports import CapacityResult
from conftest import EXAMPLES


@pytest.mark.parametrize("spec", [{"scopes": ["BestEffort"]},
                                  {"scopeSelector": {"matchExpressions": [{"scopeName": "Terminating",
                                                                           "operator": "Exists"}]}}])
def test_scoped_status_cannot_measure_an_unscoped_target(spec):
    cache = WatchCache(Mock())
    for kind, meta, fields in [
        ("Namespace", {"name": "billing"}, {}),
        ("ResourceQuota", {"name": "billing-quota", "namespace": "billing"},
         {"spec": spec, "status": {"used": {"requests.memory": "1Gi"}}}),
    ]:
        cache._event(kind, {"type": "ADDED", "object": {"metadata": meta, **fields}})
    pipeline = Pipeline.__new__(Pipeline)
    pipeline.registry = Mock()
    pipeline.registry.cache.return_value = cache
    assert pipeline.quota_used("CRC", "billing", {"metadata": {"name": "billing-quota"}}) is None


def test_team_expiry_delete_counts_prior_auto_approvals():
    rules = ApprovalRules.load(EXAMPLES / "instances/nonprod/approval-rules.yaml")
    rules.max_per_team = 1
    facts = dict(action="delete", environment="dev", plugin="namespaces", team="billing", reason="expired",
                 noticesSentAtLeast2=True, noOpenRequest=True, notProtected=True, noticesSent=2)
    pipe = Pipeline.__new__(Pipeline)
    pipe.cfg = SimpleNamespace(name="nonprod", allowed_environments={"dev"}, approvals=rules)
    pipe.auto_paused = lambda session: False
    # The submit numbers past the bot branches (#797) and the day's PRs (#855).
    pipe.git = Mock(list_branches=Mock(return_value={}), pr_branches=Mock(return_value=set()))
    plan = Plan("CRC", "ns", "dev", "delete", "namespaces", None, {}, {}, {}, rules.decide(facts),
                CapacityResult("fits", True, None, {}), facts, Mock(), [], "head", reason="expired")
    assert plan.requirement.auto == "auto:expired-namespace"
    repo = Mock()
    repo.auto_approvals_today.return_value = 1
    row = pipe.submit(EXPIRY_REQUESTER, plan, repo, Mock(), idempotency_key=None, body_fingerprint="test",
                      justification="expiry")
    assert row.team == "billing"
    assert row.requirement["autoFallback"] == "team-allowance"
    assert row.requirement["auto"] is None


@pytest.mark.parametrize("model,field", [(NamespaceCreate, "placement_id"), (ExpirationRow, "team")])
def test_public_team_field_names_the_configuration(model, field):
    assert "teamKey" in model.model_fields[field].description


def test_legacy_team_value_counts_after_configuring_another_label():
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session

    from cmapi.core.db.repo import RequestRepo

    keys = MetadataKeys.load(EXAMPLES / "cluster-configs/policies/metadata-keys.company.yaml")
    # The pre-upgrade row's team came from cmapi.net/team. Exercise the repository query
    # using the three columns it reads, including JSON ->> extraction, without a DB server.
    with Session(create_engine("sqlite://")) as session:
        session.execute(text("create table change_requests (team text, created_at timestamp, requirement json)"))
        session.execute(text("insert into change_requests values (:team, CURRENT_TIMESTAMP, :req)"),
                        [{"team": "abc", "req": '{"auto":"auto:create"}'},
                         {"team": "abc", "req": '{"auto":"none-required"}'},
                         {"team": "other", "req": '{"auto":"auto:create"}'}])
        assert RequestRepo(session).auto_approvals_today(keys.team_of({"company.net/mnemonic": "abc"})) == 1


def test_company_team_matches_placement_hold():
    from cmapi.core.errors import Problem

    keys = MetadataKeys.load(EXAMPLES / "cluster-configs/policies/metadata-keys.company.yaml")
    pipe = Pipeline.__new__(Pipeline)
    pipe.capacity = Mock()
    pipe.capacity.placement.return_value = SimpleNamespace(cluster_id="CRC", env="dev", team="abc", cpu=2, memory=0)
    body = {"placementId": "pl-test"}
    team = keys.team_of({"cmapi.net/team": "old", "company.net/mnemonic": "abc"})
    assert pipe._placement(body, "create", "CRC", "dev", team, {"requests.cpu": "500m"}) == "pl-test"
    with pytest.raises(Problem, match="another target"):
        pipe._placement(body, "create", "CRC", "dev", "old", {})


# ---- reviewer 2: the pods' use is read only for a change that lowers a bound (the PR head failed CI's service job here)
def _existing(tier: str):
    """test_review_479_expiry's planner (stand-ins for Git, the cluster and the validator), with one namespace in Git."""
    from test_review_479_expiry import BODY, OLA, planner
    from cmapi.core.pipeline import folder_etag

    pipe = planner()
    first = pipe.plan_namespace(OLA, "CRC", {**BODY, "tier": tier}, action="create")
    stored = {p: t for p, t in first.files.items() if t is not None}
    pipe.git.read_folder.return_value = stored, "base"
    pipe.usage = NoUsage()
    return pipe, OLA, BODY["namespace"], folder_etag(stored)


@pytest.mark.parametrize("change", [{"labels": {"cmapi.net/cost-center": "cc-1234"}}, {"tier": "medium"}])
def test_a_change_that_lowers_no_bound_does_not_read_the_pods_use(change):
    """A label change and a raise cannot fall below the use. On the PR head each read the watch cache, logged
    quota_used_unknown on a stale watch, and failed where the cluster is a stand-in (CI: test_review_479_expiry, 2 failed)."""
    pipe, ola, ns, etag = _existing("small")
    pipe.quota_used = Mock(side_effect=AssertionError("the use was read for a change that lowers no bound"))
    plan = pipe.plan_namespace(ola, "CRC", {"namespace": ns, **change}, action="update", if_match=etag)
    assert plan.facts["quotaBelowRequested"] is False
    pipe.registry.cache.return_value.kind_stale.assert_not_called()


@pytest.mark.parametrize("used,below", [({"requests.cpu": "0", "requests.memory": "0", "pods": "0"}, False),
                                        ({"requests.cpu": "12", "requests.memory": "0", "pods": "0"}, True), (None, True)])
def test_a_change_that_lowers_a_bound_reads_the_pods_use_once(used, below):
    pipe, ola, ns, etag = _existing("medium")
    pipe.quota_used = Mock(return_value=used)
    plan = pipe.plan_namespace(ola, "CRC", {"namespace": ns, "tier": "small"}, action="update", if_match=etag)
    assert pipe.quota_used.call_count == 1 and pipe.quota_used.call_args.args[:2] == ("CRC", ns)
    assert plan.facts["quotaBelowRequested"] is below and plan.facts["tierChange"] == "down"


@pytest.mark.parametrize("used,below", [({"pods": "3"}, True), (None, True),
                                        ({"requests.cpu": "12", "requests.memory": "1Gi", "pods": "3"}, True),
                                        ({"requests.cpu": "1", "requests.memory": "1Gi", "pods": "3"}, False)])
def test_an_unbounded_quota_moved_to_a_tier_reads_the_pods_use(used, below):
    """Git's quota bounds pods only, as an adopted one can. A change to small (8 cores) gives CPU and memory their first
    bound: the use is read, 12 cores requested is below, and a use that the live quota does not report fails closed."""
    import yaml

    pipe, ola, ns, _ = _existing("small")
    stored, base = pipe.git.read_folder.return_value
    path = next(p for p, t in stored.items() if yaml.safe_load(t)["kind"] == "ResourceQuota")
    quota = yaml.safe_load(stored[path])
    quota["spec"]["hard"] = {"pods": quota["spec"]["hard"]["pods"]}
    stored = {**stored, path: yaml.safe_dump(quota)}
    pipe.git.read_folder.return_value = stored, base
    pipe.quota_used = Mock(return_value=used)
    plan = pipe.plan_namespace(ola, "CRC", {"namespace": ns, "labels": {"cmapi.net/cost-center": "cc-1234"}},
                               action="update", if_match=folder_etag(stored))
    assert pipe.quota_used.call_count == 1
    assert plan.facts["quotaBelowRequested"] is below

