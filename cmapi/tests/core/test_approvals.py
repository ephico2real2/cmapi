import pytest

from cmapi.core.approvals import BEYOND_FACTS, ApprovalLedger, ApprovalRules
from cmapi.core.errors import Problem
from cmapi.core.expression import Expression, ExpressionError
from conftest import ALL_ENVS, EX, INSTANCES, person


@pytest.fixture(scope="module")
def rules():
    return ApprovalRules.load(EX / "config/approval-rules.yaml", ALL_ENVS)


def facts(**kw):
    base = {"plugin": "namespaces", "action": "create", "environment": "prod", "namespace": "payments-prod",
            "tier": "medium", "capacity": "fits", "capacityFresh": True, "quotaIncreasePct": 0,
            "clusterLabels": {"region": "us-central"}}
    return {**base, **kw}


# ---- expressions
def test_expression_whitelist():
    assert Expression('action == "delete" and (pods > 20 or pvcs > 10)')({"action": "delete", "pods": 30})
    assert not Expression("quotaIncreasePct > 100")({})                  # missing number: false
    assert Expression('reason != "expired"')({})                         # missing reason is not "expired"
    for bad in ["__import__('os')", "pods.real", "pods + 1 > 2", "unknownFact > 1", "pods[0] > 1"]:
        with pytest.raises(ExpressionError):
            Expression(bad)


@pytest.mark.parametrize("instance,envs", INSTANCES.items())
def test_instance_files_load(instance, envs):
    ApprovalRules.load(EX / f"instances/{instance}/approval-rules.yaml", envs)


# ---- decide
def test_prod_create_needs_one_prod_approver(rules):
    r = rules.decide(facts())
    assert [(s.group, s.count) for s in r.slots] == [("approver-prod", 1)]
    assert r.timeout_hours == 48 and not r.self_approval and r.auto is None


def test_prod_delete_of_old_namespace_adds_platform_leads(rules):
    r = rules.decide(facts(action="delete", namespaceAgeDays=200, pods=3, pvcs=0))
    assert {(s.group, s.count) for s in r.slots} == {("approver-prod", 2), ("approver-platform", 1)}
    assert r.total == 3


def test_quota_increase_and_capacity_warn_add_up(rules):
    r = rules.decide(facts(action="update", quotaIncreasePct=300, capacity="warn"))
    assert {(s.group, s.count) for s in r.slots} == {("approver-prod", 1), ("approver-platform", 2)}


def test_patterns_raise_and_waive(rules):
    r = rules.decide(facts(namespace="critical-ledger"))
    assert [(s.group, s.count) for s in r.slots] == [("approver-platform", 2)]
    r = rules.decide(facts(environment="qa", action="update", namespace="temp-load"))
    assert r.slots == () and r.auto == "none-required"


def test_rnd_small_create_is_auto_approved(rules):
    r = rules.decide(facts(environment="rnd", namespace="payments-rnd", tier="small"))
    assert r.auto == "auto:baseline-rnd-namespace" and r.slots == ()


@pytest.mark.parametrize("override,guard", [
    ({"tier": "large"}, None),                                 # policy does not match: humans, no fallback
    ({"capacity": "warn"}, "rules-added-approvers"),            # the threshold added an approver first
    ({"capacityFresh": False}, "capacity"),
    ({"warnings": ["near quota"]}, "warnings"),
])
def test_auto_approval_guards(rules, override, guard):
    r = rules.decide(facts(**{"environment": "dev", "namespace": "payments-dev", "tier": "small", **override}))
    assert r.auto is None and r.auto_fallback == guard


# ---- values beyond the tier (#211)
def test_a_value_beyond_the_tier_adds_a_platform_approver_on_top_of_the_rule(rules):
    r = rules.decide(facts(tier="custom", beyondTier=True, beyondTierKeys=["limitRange.container.max.cpu"]))
    assert {(s.group, s.count) for s in r.slots} == {("approver-prod", 1), ("approver-platform", 1)}
    assert "Value beyond the tier" in [s.reason for s in r.slots if s.group == "approver-platform"][0]
    plain = rules.decide(facts(tier="custom", beyondTier=False, beyondTierKeys=[]))
    assert [(s.group, s.count) for s in plain.slots] == [("approver-prod", 1)]


def test_network_exposure_adds_one_more(rules):
    f = facts(environment="dev", namespace="payments-dev", tier="custom", beyondTier=True,
              beyondTierKeys=["services.loadbalancers"], networkExposure=True)
    r = rules.decide(f)
    assert [(s.group, s.count) for s in r.slots] == [("approver-platform", 3)]       # dev create, beyond the tier, exposure
    assert [(s.group, s.count, s.reason) for s in rules.added_for(f, BEYOND_FACTS)] == [
        ("approver-platform", 1, "Value beyond the tier"), ("approver-platform", 1, "Network exposure")]
    assert rules.added_for({**f, "beyondTier": False, "networkExposure": False}, BEYOND_FACTS) == []


def test_auto_approval_covers_a_value_beyond_the_tier_only_when_the_policy_says_so(ex):
    import yaml
    raw = yaml.safe_load((ex / "config/approval-rules.yaml").read_text())
    raw["thresholds"] = [t for t in raw["thresholds"] if t["when"] not in ("beyondTier", "networkExposure")]
    f = facts(environment="rnd", namespace="payments-rnd", tier="small", beyondTier=True, beyondTierKeys=["requests.storage"])
    r = ApprovalRules(raw, ALL_ENVS).decide(f)            # no rule reads beyondTier: one approver of defaults.group, no auto-approval
    assert r.auto is None and r.auto_fallback == "beyond-tier" and [(s.group, s.count) for s in r.slots] == [("approver-platform", 2)]
    assert "beyond the tier, and no rule reads beyondTier: +1 approver-platform" in r.reasons
    change = {**f, "action": "update", "tier": "custom"}      # an rnd change needs 0 approvals, and a value beyond the tier still needs 1
    r = ApprovalRules(raw, ALL_ENVS).decide(change)
    assert r.auto is None and [(s.group, s.count, s.reason) for s in r.slots] == [("approver-platform", 1, "Value beyond the tier")]
    assert ApprovalRules(raw, ALL_ENVS).added_for(change, BEYOND_FACTS) == list(r.slots)
    # a rule can say that no extra approval is needed, and a policy can say that it covers such a request: both are explicit
    raw["thresholds"].append({"when": "beyondTier", "add": 0})
    r = ApprovalRules(raw, ALL_ENVS).decide(change)
    assert r.auto == "none-required" and r.slots == () and "threshold beyondTier: +0 approver-platform" in r.reasons
    assert ApprovalRules(raw, ALL_ENVS).decide(f).auto_fallback == "beyond-tier"
    next(p for p in raw["autoApproval"]["policies"] if p["name"] == "baseline-rnd-namespace")["match"]["beyondTier"] = True
    assert ApprovalRules(raw, ALL_ENVS).decide(f).auto == "auto:baseline-rnd-namespace"
    # with the reference rules the threshold stops it first, and the guard that is named is the specific one
    assert ApprovalRules(yaml.safe_load((ex / "config/approval-rules.yaml").read_text()), ALL_ENVS).decide(f).auto_fallback == "beyond-tier"


def test_team_allowance_and_kill_switch(rules):
    f = facts(environment="rnd", namespace="payments-rnd", tier="small")
    assert rules.decide(f, team_auto_today=20).auto_fallback == "team-allowance"
    r = rules.decide(f, paused=True)
    assert r.auto is None and r.slots[0].group == "approver-platform" and r.auto_fallback == "paused"


def test_expired_namespace_delete(rules):
    f = facts(environment="qa", action="delete", reason="expired", namespace="critical-old",
              namespaceAgeDays=400, pods=50, noticesSent=3)
    r = rules.decide(f)                                         # pattern and delete threshold do not apply
    assert r.auto == "auto:expired-namespace"
    r = rules.decide({**f, "noticesSent": 1})
    assert r.auto is None and r.auto_fallback == "noticesSentAtLeast2"
    assert [(s.group, s.count) for s in r.slots] == [("approver-qa", 1)]


def test_protected_delete_refused(rules):
    with pytest.raises(Problem) as e:
        rules.decide(facts(action="delete", protected=True))
    assert e.value.code == "namespace-protected"


def test_team_metadata_policy_only_for_team_keys(rules):
    f = facts(plugin="metadata", action="patch", keyClasses=["team"])
    assert rules.decide(f).auto == "auto:team-metadata"
    assert rules.decide({**f, "keyClasses": ["team", "governed"]}).auto is None


# ---- ledger
APPROVER = dict(roles={"cmapi-approver"})


def test_ledger_fills_slots_by_group(rules):
    req = rules.decide(facts(action="delete", namespaceAgeDays=200))
    led = ApprovalLedger(req, requester_sub="sub-ola")
    a = person("amy", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER)
    b = person("bob", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER)
    c = person("cat", groups={"/cmapi/app-cmapi-rbac-approver-platform"}, **APPROVER)
    assert not led.approve(a)
    with pytest.raises(Problem) as e:
        led.approve(a)
    assert e.value.code == "already-approved"
    assert not led.approve(b)
    assert led.remaining() == [{"group": "approver-platform", "needed": 1}]
    assert led.approve(c)


def test_ledger_eligibility(rules):
    req = rules.decide(facts())
    led = ApprovalLedger(req, requester_sub="sub-ola", client_owner_subs=frozenset({"sub-own"}))
    for who, code in [(person("ola", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER), "self-approval"),
                      (person("own", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER), "self-approval"),
                      (person("dan", groups={"/cmapi/app-cmapi-rbac-approver-qa"}, **APPROVER), "not-eligible"),
                      (person("eve", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, roles={"cmapi-viewer"}), "forbidden")]:
        with pytest.raises(Problem) as e:
            led.approve(who)
        assert e.value.code == code
    with pytest.raises(Problem) as e:
        led.approve(person("fay", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER), permitted=False)
    assert e.value.code == "forbidden"            # the instance's roles do not grant approve in this environment


def test_self_approval_where_the_environment_allows_it(rules):
    req = rules.decide(facts(environment="rnd", namespace="payments-rnd", tier="large"))
    led = ApprovalLedger(req, requester_sub="sub-ola")
    assert led.approve(person("ola", groups={"/cmapi/app-cmapi-rbac-approver-platform"}, **APPROVER))


def test_relay_names_an_eligible_person(rules):
    req = rules.decide(facts())
    led = ApprovalLedger(req, requester_sub="sub-ola")
    relay = person("svc-servicenow", kind="service", client="svc-servicenow", roles={"cmapi-approval-relay"})
    amy = person("amy", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER)
    assert led.approve(amy, relay=relay)
    assert led.entries[0]["relayedBy"] == "svc-servicenow"


# ---- a decision is a person's (#811): a service decides only as a relay that names an eligible person
PROD = {"/cmapi/app-cmapi-rbac-approver-prod"}


def test_a_service_or_an_automation_account_decides_nothing(rules):
    """Each holds requests:approve, requests:reject and the approving group; each is refused, on both verbs, and the ledger
    is unchanged. Before #811 the service approved, filling the request's one slot."""
    led = ApprovalLedger(rules.decide(facts()), requester_sub="sub-ola")
    service = person("svc-reviewer", kind="service", client="svc-reviewer", groups=PROD, **APPROVER)
    automation = person("bot-user", roles={"cmapi-automation", "cmapi-approver"}, groups=PROD, client="cmapi-automation")
    for who in (service, automation):
        for verb, decide in (("approve", led.approve), ("reject", led.reject)):
            with pytest.raises(Problem) as e:
                decide(who)
            assert (e.value.status, e.value.code) == (403, "person-required"), (who.username, verb)
            assert f"cannot {verb}" in e.value.detail
    assert led.entries == [] and not led.met
    # The route passes the instance's answer (identity.automationRoles): an account that the instance does not count as
    # automation is a person, and a service client is never one.
    assert led.approve(automation, automated=False)
    with pytest.raises(Problem) as e:
        ApprovalLedger(rules.decide(facts()), requester_sub="sub-ola").approve(service, automated=False)
    assert e.value.code == "person-required"


def test_a_person_with_onboarding_decides(rules):
    """#841: cmapi-onboarding is a person's role. Before the fix it was the default automation role, so a person holding it
    beside cmapi-approver and the approving group got 403 person-required on both verbs."""
    kim = person("kim", roles={"cmapi-onboarding", "cmapi-approver"}, groups=PROD)
    assert ApprovalLedger(rules.decide(facts()), requester_sub="sub-ola").approve(kim)
    assert ApprovalLedger(rules.decide(facts()), requester_sub="sub-ola").reject(kim)


def test_a_relay_that_names_a_service_is_refused(rules):
    """The relay names the person who decides: a service named there is refused as it is with its own token."""
    led = ApprovalLedger(rules.decide(facts()), requester_sub="sub-ola")
    relay = person("svc-servicenow", kind="service", client="svc-servicenow", roles={"cmapi-approval-relay"})
    named = person("svc-reviewer", kind="service", client="svc-reviewer", groups=PROD, **APPROVER)
    with pytest.raises(Problem) as e:
        led.approve(named, relay=relay)
    assert e.value.code == "person-required" and led.entries == []


# The claims that Keycloak 26.6.4 writes on the client-credentials grant for a client without the `profile` client scope, which
# holds the preferred_username mapper: `sub` is the service account's user ID and `azp` the client (TokenManager.initToken), the
# roles and the groups are the service account's own, and no claim says it is a service account.
UNNAMED = {"sub": "0b6f3a52-5f0e-4c2e-9d57-2f1f6f8f1c11", "azp": "svc-reviewer", "typ": "Bearer", "groups": sorted(PROD),
           "resource_access": {"cmapi-nonprod": {"roles": ["cmapi-approver"]}}}


def test_a_token_that_names_no_person_decides_nothing(rules):
    """Reviewer 1's finding on #826: the token above reads as kind user, so before the fix it approved and rejected. It is
    refused whatever the route passes, as a service client is, and it gets none of a service's rights."""
    from cmapi.core.identity.claims import Identity, is_automated
    unnamed = Identity.from_claims(UNNAMED, "cmapi-nonprod")
    assert (unnamed.kind, unnamed.username) == ("user", unnamed.sub) and not is_automated(unnamed)
    led = ApprovalLedger(rules.decide(facts()), requester_sub="sub-ola")
    for verb, decide in (("approve", led.approve), ("reject", led.reject)):
        for automated in (None, False):
            with pytest.raises(Problem) as e:
                decide(unnamed, automated=automated)
            assert (e.value.status, e.value.code) == (403, "person-required"), (verb, automated)
            assert f"cannot {verb}" in e.value.detail and "preferred_username" in e.value.detail
    assert led.entries == [] and not led.met
    # A relay cannot name it either, and the same subject with a name is a person, in a client of any name.
    relay = person("svc-servicenow", kind="service", client="svc-servicenow", roles={"cmapi-approval-relay"})
    with pytest.raises(Problem) as e:
        led.approve(unnamed, relay=relay)
    assert e.value.code == "person-required" and led.entries == []
    for blank in ("", "  "):
        assert not Identity.from_claims({**UNNAMED, "preferred_username": blank}, "cmapi-nonprod").named
    amy = Identity.from_claims({**UNNAMED, "preferred_username": "amy", "azp": "portal-of-another-name"}, "cmapi-nonprod")
    assert amy.named and led.approve(amy)


# ---- regressions from the code review
def test_sensitive_key_adds_platform_leads_and_blocks_auto(rules):
    f = facts(plugin="metadata", action="patch", keyClasses=["team"], sensitiveKeyChanged=True)
    r = rules.decide(f)
    assert r.auto is None and ("approver-platform", 1) in {(s.group, s.count) for s in r.slots}


def test_expiry_beyond_limits_adds_platform_leads(rules):
    r = rules.decide(facts(environment="rnd", namespace="ledger-rnd", action="update", plugin="expiration",
                           expirationBeyondLimits=True))
    assert [(s.group, s.count) for s in r.slots] == [("approver-platform", 1)]


def test_pattern_group_replaces_environment_group(rules):
    r = rules.decide(facts(action="delete", namespace="critical-pay"))
    assert [(s.group, s.count) for s in r.slots] == [("approver-platform", 2)]


def test_missing_capacity_facts_do_not_auto_approve(rules):
    f = {k: v for k, v in facts(environment="rnd", namespace="payments-rnd", tier="small").items()
         if k not in ("capacity", "capacityFresh")}
    r = rules.decide(f)
    assert r.auto is None and r.auto_fallback == "capacity"


def test_multi_group_approver_counts_where_needed(rules):
    req = rules.decide(facts(action="update", quotaIncreasePct=150))      # 1 approver-prod + 1 approver-platform
    led = ApprovalLedger(req, requester_sub="sub-ola")
    both = person("amy", groups={"/cmapi/app-cmapi-rbac-approver-prod", "/cmapi/app-cmapi-rbac-approver-platform"}, **APPROVER)
    prod_only = person("bob", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER)
    assert not led.approve(both)
    assert led.approve(prod_only)                          # amy moves to approver-platform


def test_on_behalf_of_person_cannot_self_approve(rules):
    from cmapi.core.identity.checks import resolve_requester
    from cmapi.core.identity.claims import Person
    from cmapi.core.identity.directory import InMemoryDirectory
    d = InMemoryDirectory([Person("ola", "ola@ephico2real.com", sub="sub-ola")])
    who = resolve_requester(person("svc-ci", kind="service", client="svc-ci"), "ola", d)
    led = ApprovalLedger(rules.decide(facts()), requester_sub=who.sub)
    with pytest.raises(Problem) as e:
        led.approve(person("ola", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER))
    assert e.value.code == "self-approval"


def test_not_with_a_missing_fact_stays_false():
    assert not Expression("not quotaIncreasePct > 100")({})
    assert Expression("not quotaIncreasePct > 100")({"quotaIncreasePct": 5})


# ---- the group path is the instance's (identity.groupPath): a site with its own directory has its own names
def test_the_default_group_path_is_the_rbac_prefix(rules):
    req = rules.decide(facts())
    assert req.token_group("approver-prod") == "/cmapi/app-cmapi-rbac-approver-prod"


def test_a_ledger_reads_the_instances_group_path():
    raw = {"environments": {"prod": {"create": 1, "group": "approver-prod"}}}
    req = ApprovalRules(raw, {"prod"}, group_path="/corp/{name}-team").decide(facts())
    led = ApprovalLedger(req, requester_sub="sub-ola")
    with pytest.raises(Problem) as e:
        led.approve(person("amy", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER))
    assert e.value.code == "not-eligible", "the default path must not approve on an instance that names its own"
    assert led.approve(person("bob", groups={"/corp/approver-prod-team"}, **APPROVER))


@pytest.mark.parametrize("kind,fact", [("auto", {}), ("waived", {"namespace": "temp-x"})])
def test_every_requirement_carries_the_group_path(kind, fact):
    """decide() builds a Requirement on four paths; one that drops the setting would approve under the default."""
    raw = {"environments": {"prod": {"create": 1, "group": "approver-prod"}},
           "namespacePatterns": [{"match": "temp-*", "waive": ["create"]}],
           "autoApproval": {"enabled": kind == "auto", "policies": [{"name": "p", "match": {"plugin": "namespaces", "actions": ["create"], "environments": ["*"]}}]}}
    assert ApprovalRules(raw, {"prod"}, group_path="/corp/{name}").decide(facts(**fact)).group_path == "/corp/{name}"


def test_a_requirement_with_a_fallback_keeps_slots_and_the_group_path():
    raw = {"environments": {"prod": {"create": 1, "group": "approver-prod"}},
           "autoApproval": {"enabled": True, "policies": [{"name": "p", "match": {"plugin": "namespaces", "actions": ["create"], "environments": ["*"]}}]}}
    req = ApprovalRules(raw, {"prod"}, group_path="/corp/{name}").decide(facts(), paused=True)
    assert req.slots and req.auto_fallback == "paused" and req.token_group("approver-prod") == "/corp/approver-prod"


# ---- a rejection takes the checks of an approval and names its group (#779, #780)
def test_a_rejection_takes_each_check_of_an_approval(rules):
    req = rules.decide(facts())                                   # prod create: 1 from approver-prod
    led = ApprovalLedger(req, requester_sub="sub-ola", client_owner_subs=frozenset({"sub-own"}))
    for who, code in [(person("ola", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER), "self-approval"),
                      (person("own", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER), "self-approval"),
                      (person("dan", groups={"/cmapi/app-cmapi-rbac-approver-qa"}, **APPROVER), "not-eligible"),
                      (person("eve", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, roles={"cmapi-viewer"}), "forbidden")]:
        with pytest.raises(Problem) as e:
            led.reject(who)
        assert e.value.code == code, who.username
    with pytest.raises(Problem) as e:
        led.reject(person("fay", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER), permitted=False)
    assert e.value.code == "forbidden" and "requests:reject" in e.value.detail
    assert led.reject(person("amy", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER)) == "approver-prod"
    assert led.entries == [] and not led.met                      # a rejection fills no slot


def test_a_rejection_is_decided_for_the_group_still_needed(rules):
    req = rules.decide(facts(action="update", quotaIncreasePct=150))      # 1 approver-prod + 1 approver-platform
    led = ApprovalLedger(req, requester_sub="sub-ola")
    prod = {"/cmapi/app-cmapi-rbac-approver-prod"}
    assert not led.approve(person("bob", groups=prod, **APPROVER))
    with pytest.raises(Problem) as e:                             # the prod seat is filled: another prod approver has no say
        led.reject(person("cal", groups=prod, **APPROVER))
    assert e.value.code == "not-eligible" and "approver-platform" in e.value.detail
    with pytest.raises(Problem) as e:                             # the approval stands: its author does not veto it
        led.reject(person("bob", groups=prod, **APPROVER))
    assert e.value.code == "already-approved"
    both = person("amy", groups=prod | {"/cmapi/app-cmapi-rbac-approver-platform"}, **APPROVER)
    assert led.reject(both) == "approver-platform"


def test_a_requester_rejects_where_self_approval_is_allowed(rules):
    req = rules.decide(facts(environment="rnd", namespace="payments-rnd", tier="large"))
    led = ApprovalLedger(req, requester_sub="sub-ola")
    assert led.reject(person("ola", groups={"/cmapi/app-cmapi-rbac-approver-platform"}, **APPROVER)) == "approver-platform"


def test_who_may_reject_is_who_may_approve_and_the_group_is_one_still_open(rules):
    """amy is in both groups and holds the prod seat only because approver-prod is the rule's first slot. Her approval can
    move, so a prod approver can still complete the request, and can then reject it too: the answer does not hang on the
    order of the slots. A rejection moves no approval, so a person of both groups is recorded for the group remaining() names."""
    req = rules.decide(facts(action="update", quotaIncreasePct=150))      # 1 approver-prod + 1 approver-platform
    prod, platform = req.token_group("approver-prod"), req.token_group("approver-platform")
    people = [person("bob", groups={prod}, **APPROVER), person("cat", groups={platform}, **APPROVER),
              person("cal", groups={prod, platform}, **APPROVER), person("dan", groups={"/cmapi/app-cmapi-rbac-approver-qa"}, **APPROVER)]

    def ledger():
        led = ApprovalLedger(req, requester_sub="sub-ola")
        assert not led.approve(person("amy", groups={prod, platform}, **APPROVER))
        assert led.remaining() == [{"group": "approver-platform", "needed": 1}]
        return led

    def refusal(act, who):
        try:
            act(who)
        except Problem as e:
            return e.code
        return None

    assert [(p.username, refusal(ledger().approve, p)) for p in people] == \
        [(p.username, refusal(ledger().reject, p)) for p in people] == \
        [("bob", None), ("cat", None), ("cal", None), ("dan", "not-eligible")]
    led = ledger()
    assert [led.reject(p) for p in people[:3]] == ["approver-prod", "approver-platform", "approver-platform"]
    assert led.counted_for() == {"sub-amy": "approver-prod"} and len(led.entries) == 1      # no approval moved


# ---- a request rebuilt from Git after a restore (#762)
def test_a_rebuilt_request_is_approved_again_by_people_whatever_the_rules_would_waive(rules):
    """The approvals were lost with the database and Git carries no authority (docs/01): the policy that auto-approves the same
    create from a person does not, a rule that needs nobody still gets one approver, and self-approval is off."""
    auto = rules.decide(facts(environment="rnd", namespace="payments-rnd", tier="small", rebuilt=True, reason="rebuild"))
    assert auto.auto is None and auto.auto_fallback == "rebuilt" and not auto.self_approval
    assert [(s.group, s.count) for s in auto.slots] == [("approver-platform", 1)]
    waived = rules.decide(facts(environment="qa", action="update", namespace="temp-load", rebuilt=True))
    assert waived.auto is None and [(s.group, s.count) for s in waived.slots] == [("approver-platform", 1)]
    needed = rules.decide(facts(rebuilt=True))
    assert [(s.group, s.count) for s in needed.slots] == [("approver-prod", 1)] and needed.auto_fallback is None
    allowed = rules.decide(facts(environment="rnd", namespace="payments-rnd", tier="large", rebuilt=True))
    assert not allowed.self_approval


def test_the_requester_a_rebuilt_commit_names_cannot_decide_it(rules):
    req = rules.decide(facts(rebuilt=True))
    led = ApprovalLedger(req, requester_sub="sub-adam", named_requester="ola")
    for verb in (led.approve, led.reject):
        with pytest.raises(Problem) as e:
            verb(person("ola", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER))
        assert e.value.code == "self-approval" and "rebuilt from Git" in e.value.detail
    assert led.approve(person("amy", groups={"/cmapi/app-cmapi-rbac-approver-prod"}, **APPROVER))


def test_team_metadata_policy_requires_fresh_capacity(rules):
    request = facts(plugin="metadata", action="update", keyClasses=["team"], capacityFresh=False)
    result = rules.decide(request)
    assert result.auto is None and result.auto_fallback == "capacity"


def test_rightsizing_facts_can_be_named_by_an_approval_rule():
    """D7 of the capacity stream (#29): "The approval rules decide the request with the facts rightsizing,
    rightsizingDirection and rightsizingRiskVerdict". A threshold's `when` is refused at the start unless it knows the name."""
    from cmapi.core.expression import Expression
    rule = Expression('rightsizing and rightsizingDirection == "decrease" and not rightsizingRiskVerdict')
    assert rule({"rightsizing": True, "rightsizingDirection": "decrease", "rightsizingRiskVerdict": False})
    assert not rule({"rightsizing": True, "rightsizingDirection": "decrease", "rightsizingRiskVerdict": True})


def test_cmapis_rightsizing_decrease_needs_a_person_or_a_policy_that_names_it(rules, monkeypatch):
    """docs/03: "Rightsizing decreases may auto-approve: Yes, by policy" (rnd, qa). rnd's `change: 0` gave cmapi's own
    decrease no approver and no policy: nobody decided it. A person's own change is as before."""
    rightsizing = facts(environment="rnd", action="update", reason="rightsizing", rightsizing=True, automated=True)
    r = rules.decide(rightsizing)
    assert [(s.group, s.count) for s in r.slots] == [("approver-platform", 1)] and not r.approved_at_plan
    assert any("rightsizing" in line for line in r.reasons)
    person = rules.decide(facts(environment="rnd", action="update"))
    assert person.slots == () and person.auto == "none-required"
    # A policy for every namespace change does not cover it; one that names the reason does.
    broad = {"name": "any-rnd-change", "match": {"plugin": "namespaces", "actions": ["update"], "environments": ["rnd"]}}
    named = {"name": "rightsizing-decrease", "match": {**broad["match"], "reason": "rightsizing"}}
    assert rules._matches(broad, facts(environment="rnd", action="update")) and not rules._matches(broad, rightsizing)
    monkeypatch.setattr(rules, "policies", [named])
    approved = rules.decide({**rightsizing, "quotaBelowRequested": False})   # the plan says so on every update (compare)
    assert approved.auto == "auto:rightsizing-decrease" and approved.slots == ()


def test_the_rightsizing_decrease_guards_need_their_facts_and_read_the_plans_change():
    """Owner decision 30 (#996; docs/03: "its guards are no risk verdict and at most 50%", decreases only). Each guard fails
    closed: a request without the fact, or with a value of another type, is not covered."""
    from cmapi.core.approvals import POLICY_GUARDS
    ok = {"rightsizingDirection": "decrease", "rightsizingRiskVerdict": False, "quotaIncreasePct": 0.0,
          "quotaDecreasePct": 50.0, "quotaRaisedKeys": []}
    for guard in ("decreaseOnly", "noRiskVerdict", "decreaseAtMost50Pct"):
        assert POLICY_GUARDS[guard](ok), guard
        assert not POLICY_GUARDS[guard]({}), f"{guard} passed a request with none of its facts"
    stops = {"decreaseOnly": [{"rightsizingDirection": "increase"}, {"rightsizingDirection": "mixed"},
                              {"quotaIncreasePct": 10.0}, {"quotaDecreasePct": 0.0}, {"quotaIncreasePct": None},
                              {"quotaDecreasePct": True}],
             "noRiskVerdict": [{"rightsizingRiskVerdict": True}, {"rightsizingRiskVerdict": None},
                               {"rightsizingRiskVerdict": 0}],
             "decreaseAtMost50Pct": [{"quotaDecreasePct": 50.01}, {"quotaDecreasePct": 100.0}, {"quotaDecreasePct": "40"}]}
    for guard, cases in stops.items():
        for change in cases:
            assert not POLICY_GUARDS[guard]({**ok, **change}), (guard, change)


def test_a_policy_with_the_rightsizing_guards_loads_and_a_threshold_may_read_the_decrease():
    raw = {"environments": {"rnd": {"change": 0}},
           "thresholds": [{"when": "quotaDecreasePct > 40", "add": 0}],
           "autoApproval": {"enabled": True, "policies": [
               {"name": "rightsizing-decrease", "match": {"plugin": "namespaces", "actions": ["update"],
                                                         "environments": ["rnd"], "reason": "rightsizing"},
                "guards": ["decreaseOnly", "noRiskVerdict", "decreaseAtMost50Pct"]}]}}
    rules = ApprovalRules(raw, {"rnd"})
    decided = rules.decide(facts(environment="rnd", action="update", reason="rightsizing", rightsizing=True,
                                 rightsizingDirection="decrease", rightsizingRiskVerdict=False, quotaIncreasePct=-37.5,
                                 quotaDecreasePct=50.0, quotaRaisedKeys=[], quotaBelowRequested=False))
    assert decided.auto == "auto:rightsizing-decrease" and decided.slots == ()
    held = rules.decide(facts(environment="rnd", action="update", reason="rightsizing", rightsizing=True,
                              rightsizingDirection="decrease", rightsizingRiskVerdict=False, quotaIncreasePct=0.0,
                              quotaDecreasePct=62.5, quotaRaisedKeys=[], quotaBelowRequested=False))
    assert held.auto is None and held.auto_fallback == "decreaseAtMost50Pct" and held.total == 1


def test_no_policy_covers_a_rightsizing_decrease_below_what_the_pods_request_whatever_the_site_answers():
    """Owner decision 30 (#29): the automatic decrease is "never below what pods request (quotaBelowRequested)". A site may
    answer quotaBelowRequested with `add: 0` (_added: "with any group or with `add: 0`, is the site's policy and stands"),
    which adds no approver, so the threshold alone does not stop the policy. The engine does, and a plan that lacks the
    fact is not covered either."""
    raw = {"environments": {"rnd": {"change": 0}},
           "thresholds": [{"when": "quotaBelowRequested", "add": 0}],
           "autoApproval": {"enabled": True, "policies": [
               {"name": "rightsizing-decrease", "match": {"plugin": "namespaces", "actions": ["update"],
                                                         "environments": ["rnd"], "reason": "rightsizing"},
                "guards": ["decreaseOnly", "noRiskVerdict", "decreaseAtMost50Pct"]}]}}
    rules = ApprovalRules(raw, {"rnd"})
    decrease = dict(environment="rnd", action="update", reason="rightsizing", rightsizing=True,
                    rightsizingDirection="decrease", rightsizingRiskVerdict=False, quotaIncreasePct=-37.5,
                    quotaDecreasePct=50.0, quotaRaisedKeys=[])
    assert rules.decide(facts(**decrease, quotaBelowRequested=False)).auto == "auto:rightsizing-decrease"
    for below in ({"quotaBelowRequested": True}, {}, {"quotaBelowRequested": None}):
        held = rules.decide(facts(**decrease, **below))
        assert held.auto is None and held.auto_fallback == "below-requested" and held.total == 1, (below, held)


@pytest.mark.parametrize("guard, change", [
    ("decreaseAtMost50Pct", {"quotaDecreasePct": -1}),
    ("decreaseAtMost50Pct", {"quotaDecreasePct": float("-inf")}),
    ("decreaseAtMost50Pct", {"quotaDecreasePct": float("nan")}),
    ("decreaseAtMost50Pct", {"quotaDecreasePct": 10**400}),
    ("decreaseOnly", {"quotaIncreasePct": -101}),
    ("decreaseOnly", {"quotaIncreasePct": float("-inf")}),
    ("decreaseOnly", {"quotaIncreasePct": float("nan")}),
    ("decreaseOnly", {"quotaIncreasePct": -10**400}),
    ("decreaseOnly", {"quotaDecreasePct": 101}),
    ("decreaseOnly", {"quotaDecreasePct": float("inf")}),
    ("decreaseOnly", {"quotaDecreasePct": float("nan")}),
    ("decreaseOnly", {"quotaDecreasePct": 10**400}),
])
def test_the_rightsizing_guards_refuse_a_percentage_no_plan_can_give(guard, change):
    """The review of #1000 (Codex, Medium). A plan's quotaIncreasePct of a decrease is -100 to 0 and its quotaDecreasePct 0
    to 100 (QuotaChange); anything else, NaN, the infinities and an int too large for a float included, is not covered, and
    no guard raises on it."""
    from cmapi.core.approvals import POLICY_GUARDS
    ok = {"rightsizingDirection": "decrease", "rightsizingRiskVerdict": False, "quotaIncreasePct": -100,
          "quotaDecreasePct": 50, "quotaRaisedKeys": []}
    assert POLICY_GUARDS[guard](ok), "every sizable key down to nothing is still a decrease"
    assert not POLICY_GUARDS[guard]({**ok, **change})


@pytest.mark.parametrize("raised", [["requests.storage"], ["persistentvolumeclaims", "requests.cpu"], None, "requests.storage",
                                    "missing"], ids=["storage", "two-keys", "null", "not-a-list", "missing"])
def test_decrease_only_covers_no_plan_that_raises_any_key_of_the_quota(raised):
    """Found by the coordinator on #1000, the mirror of C1: quotaIncreasePct reads the sizable keys alone, so a decrease of CPU
    that re-renders requests.storage above what Git holds read as decrease-only. decreaseOnly now needs quotaRaisedKeys, every
    key the plan raises or removes, to be an empty list."""
    from cmapi.core.approvals import POLICY_GUARDS
    ok = {"rightsizingDirection": "decrease", "quotaIncreasePct": -37.5, "quotaDecreasePct": 50.0, "quotaRaisedKeys": []}
    assert POLICY_GUARDS["decreaseOnly"](ok)
    held = {k: v for k, v in ok.items() if k != "quotaRaisedKeys"} if raised == "missing" else {**ok, "quotaRaisedKeys": raised}
    assert not POLICY_GUARDS["decreaseOnly"](held)
