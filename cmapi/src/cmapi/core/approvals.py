"""Approval rules engine, auto-approval and the approval ledger (config/approval-rules.yaml).

decide(facts) turns a plan's facts into a Requirement, evaluated in this order:

1. The environment's count for the action kind (create, change, delete) and its approving group.
2. Namespace patterns, first match wins: waive the action kind, or raise the count and set the group.
   Skipped for an expiry delete (reason expired).
3. Thresholds: each `when:` that is true adds approvers (its group, or defaults.group). An adoption (plugin adoption) that
   no rule gives an approver gets one of defaults.group: an unmanaged namespace is never taken over without a person
   (story #26, the adoption design's D10). So does a plan on a cluster over its capacity limit (capacity exceeded) that
   no rule reading `capacity` answers (#1223).
4. Auto-approval: when the master switch is on, the kill switch is off, a policy matches and every
   fixed guard and the policy's own guards pass, the request is approved by auto:<policy>. A request with a value
   beyond its tier (fact beyondTier) is covered only by a policy whose match says beyondTier: true.

A Requirement is a list of slots, one per approving group, so "2 approver-prod + 1 approver-platform"
is expressible. The ledger fills slots one approver at a time and enforces eligibility.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Mapping

from cmapi.core.authz import DEFAULT_GROUP_PATH, group_path, permissions as builtin_permissions
from cmapi.core.configfile import read_config
from cmapi.core.errors import Problem
from cmapi.core.expression import Expression
from cmapi.core.identity.claims import Identity, is_automated


def action_kind(action: str) -> str:
    return {"create": "create", "delete": "delete"}.get(action, "change")


@dataclass(frozen=True)
class Slot:
    group: str
    count: int
    reason: str


@dataclass(frozen=True)
class Requirement:
    rule: str                                  # e.g. "prod-delete"
    slots: tuple[Slot, ...]
    self_approval: bool
    timeout_hours: int
    reasons: tuple[str, ...]
    auto: str | None = None                    # auto:<policy>, or "none-required"
    auto_fallback: str | None = None           # the guard that stopped a matching policy
    # The instance's identity.groupPath when this was decided. Stored with the slots it names, like every other part of
    # a requirement, so a later config change does not move an open request's approvers under it.
    group_path: str = DEFAULT_GROUP_PATH

    @property
    def total(self) -> int:
        return sum(s.count for s in self.slots)

    def token_group(self, group: str) -> str:
        """The Keycloak group path a token carries for this approving group."""
        return group_path(group, self.group_path)

    @property
    def approved_at_plan(self) -> bool:
        return self.auto is not None


# The facts that say a request goes beyond its tier. A threshold that reads one of them is a beyond-tier rule, and the plan
# names the approvals that it adds (added_for).
BEYOND_FACTS = frozenset({"beyondTier", "beyondTierKeys", "networkExposure"})
ADOPTION = "adoption"                                    # the plugin of an adoption request (story #26)
# Their creates and changes need "fits" on fresh data. Every plan of a namespace's change renders its tier again, so a change
# of the metadata of a tier-outdated namespace can raise its quota too (#710): its plugin is here as well.
CAPACITY_PLUGINS = frozenset({"namespaces", "quotas", "metadata"})
RIGHTSIZING_MAX_DECREASE_PCT = 50   # docs/03: the rightsizing-decrease policy's "guards are no risk verdict and at most 50%"


def _pct(f: Mapping[str, Any], name: str) -> int | float | None:
    """A percentage fact as the plan gave it, or None for a missing or mistyped one. Never coerced: float() of a huge int
    raises, and the guards' range checks refuse NaN and the infinities as they are (review of #1000)."""
    value = f.get(name)
    return None if isinstance(value, bool) or not isinstance(value, (int, float)) else value


# The guards of the rightsizing-decrease policy (#29, owner decision 30; docs/03: "A rightsizing-decrease auto-approval policy
# covers rnd and qa decreases only; its guards are no risk verdict and at most 50%"). Each reads the plan's own change, which
# is what merges, beside the recommendation's facts (capacity/rightsizing.py, facts_of), and fails closed: a request that
# lacks a fact, or holds a value no plan can give (outside -100 to 0 for an increase of a decrease, 0 to 100 for a decrease,
# NaN), is not covered.
def _decrease_only(f: Mapping[str, Any]) -> bool:
    """A decrease that lowers a quota key and raises none, sizable or not (docs/03: "An increase always goes to the owning
    team, never auto-applied"). quotaRaisedKeys is every key whose bound the plan raises or removes; the weekly loop refuses
    such a plan before it submits too (capacity/rightsizing.py, raised_bounds)."""
    up, down, raised = _pct(f, "quotaIncreasePct"), _pct(f, "quotaDecreasePct"), f.get("quotaRaisedKeys")
    return (f.get("rightsizingDirection") == "decrease" and up is not None and -100 <= up <= 0
            and down is not None and 0 < down <= 100 and isinstance(raised, list) and not raised)


def _no_risk_verdict(f: Mapping[str, Any]) -> bool:
    return f.get("rightsizingRiskVerdict") is False


def _decrease_at_most_50_pct(f: Mapping[str, Any]) -> bool:
    """No key of the namespace's quota, sizable or not, loses more than half (quotaDecreasePct, QuotaChange)."""
    down = _pct(f, "quotaDecreasePct")
    return down is not None and 0 <= down <= RIGHTSIZING_MAX_DECREASE_PCT


POLICY_GUARDS = {
    "noOpenRequest": lambda f: not f.get("openRequestOnNamespace", False),
    "notProtected": lambda f: not f.get("protected", False),
    "noExtensionInLast24h": lambda f: f.get("lastExtensionHoursAgo") is None or f["lastExtensionHoursAgo"] >= 24,
    "noticesSentAtLeast2": lambda f: f.get("noticesSent", 0) >= 2,
    "decreaseOnly": _decrease_only,
    "noRiskVerdict": _no_risk_verdict,
    "decreaseAtMost50Pct": _decrease_at_most_50_pct,
}


class ApprovalRules:
    def __init__(self, raw: Mapping[str, Any], allowed_environments: set[str] | None = None,
                 group_path: str = DEFAULT_GROUP_PATH):
        self.group_path = group_path
        self.defaults = {"required": 0, "group": "approver-platform", "timeoutHours": 24,
                         "selfApproval": False, **(raw.get("defaults") or {})}
        self.environments = {e: {**self.defaults, **(v or {})} for e, v in (raw.get("environments") or {}).items()}
        self.patterns = list(raw.get("namespacePatterns") or [])
        self.thresholds = [(Expression(t["when"]), t) for t in raw.get("thresholds") or []]
        self.protected = list((raw.get("protected") or {}).get("labels", []))
        auto = raw.get("autoApproval") or {}
        self.auto_enabled = bool(auto.get("enabled", False))
        self.max_per_team = int(auto.get("maxPerTeamPerDay", 20))
        self.policies = list(auto.get("policies") or [])
        problems = []
        if allowed_environments is not None:
            extra = set(self.environments) - allowed_environments
            if extra:
                problems.append(f"environments not served by this instance: {sorted(extra)}")
            for p in self.policies:
                envs = set(p.get("match", {}).get("environments", [])) - {"*"}
                if envs - allowed_environments and p.get("enabled", True):
                    # a combined reference file lists every environment; a deployed one may not
                    problems.append(f"policy {p['name']}: environments not served {sorted(envs - allowed_environments)}")
        for p in self.policies:
            for g in p.get("guards", []):
                if g not in POLICY_GUARDS:
                    problems.append(f"policy {p['name']}: unknown guard {g}")
        if problems:
            raise ValueError("invalid approval-rules.yaml: " + "; ".join(problems))

    @classmethod
    def load(cls, path: str | Path, allowed_environments: set[str] | None = None) -> "ApprovalRules":
        return cls(read_config(path, "approval-rules.yaml"), allowed_environments)

    def requester_clients(self) -> set[str]:
        """The service clients that the auto-approval policies name (requester.clients)."""
        return {c for p in self.policies for c in (p.get("requester") or {}).get("clients") or []}

    def tier_names(self) -> set[str]:
        return {t for p in self.policies for t in p.get("match", {}).get("tiers", [])}

    def protected_by(self, labels: Mapping[str, str]) -> list[str]:
        """The entries of protected.labels ("key=value") that these labels match, in the file's order. One answer for the
        delete refusal (is_protected) and for GET on a namespace (protectedBy, #366)."""
        matched = []
        for entry in self.protected:
            key, _, value = entry.partition("=")
            if labels.get(key) == value:
                matched.append(entry)
        return matched

    def is_protected(self, labels: Mapping[str, str]) -> bool:
        return bool(self.protected_by(labels))

    def protected_values(self) -> dict[str, str]:
        """Each label of protected.labels with the value that protects: the only value a request may set it to (#366)."""
        return {k: v for k, _, v in (p.partition("=") for p in self.protected)}

    def _added(self, facts: Mapping[str, Any]) -> list[tuple[Slot, str, frozenset[str]]]:
        """What the thresholds add for these facts: (slot, the line for `reasons`, the facts that the rule reads).

        A request beyond its tier always gets an answer from a rule. When no threshold that reads a beyond-tier fact is true,
        one approver of defaults.group is added: an instance that removes the rule does not open the gate by accident. A
        rule that means no extra approval says so with `add: 0`. A quota lowered below what the pods request, or lowered
        while their use cannot be read (quotaBelowRequested, #256), gets its answer the same way: docs/01, "A decrease
        below what pods already request is refused unless approver-platform approve".
        """
        out = []
        for expr, t in self.thresholds:
            if expr(facts):
                g, n = t.get("group", self.defaults["group"]), int(t.get("add", 1))
                out.append((Slot(g, n, t.get("reason") or expr.source), f"threshold {expr.source}: +{n} {g}",
                            frozenset(expr.names())))
        if facts.get("usage") == "unavailable" and not any(
            "usage" in names and slot.group == "approver-platform" and slot.count > 0 for slot, _, names in out
        ):
            # A site may still mount the policy shipped before live usage existed.
            out.append((Slot("approver-platform", 1, "Live usage unavailable"),
                        "live usage unavailable: +1 approver-platform", frozenset({"usage"})))
        if facts.get("quotaBelowRequested") and not any("quotaBelowRequested" in names for _, _, names in out):
            # The fact was always false before #256, so a file without the rule never answered it. A file that answers it,
            # with any group or with `add: 0`, is the site's policy and stands, also for a use that could not be read.
            g = self.defaults["group"]
            out.append((Slot(g, 1, "Quota below what pods request"),
                        f"quota below what pods request, and no rule reads quotaBelowRequested: +1 {g}",
                        frozenset({"quotaBelowRequested"})))
        if facts.get("capacity") == "exceeded" and not any("capacity" in names for _, _, names in out):
            # Before #1223 a plan on a cluster over its limit was refused, so a file that reads only `capacity == "warn"`
            # never answered it, and would ask less of such a cluster than of one near its limit. Answered as above.
            g = self.defaults["group"]
            out.append((Slot(g, 1, "Cluster over its capacity limit"),
                        f"cluster over its capacity limit, and no rule answers it: +1 {g}", frozenset({"capacity"})))
        if facts.get("beyondTier") and not any(names & BEYOND_FACTS for _, _, names in out):
            g = self.defaults["group"]
            out.append((Slot(g, 1, "Value beyond the tier"), f"beyond the tier, and no rule reads beyondTier: +1 {g}",
                        frozenset({"beyondTier"})))
        return out

    def added_for(self, facts: Mapping[str, Any], names: frozenset[str]) -> list[Slot]:
        """The approvers that the rules reading one of the named facts add for these facts, one slot for each rule."""
        return [slot for slot, _, read in self._added(facts) if read & names and slot.count]

    # ---- decide
    def decide(self, facts: Mapping[str, Any], *, paused: bool = False,
               team_auto_today: int = 0) -> Requirement:
        """The approvals a request needs. A delegated request (an operation's step: sent by svc-cmapi-workflows for the
        person who started the run) is decided twice: as sent, and as the starter's own request (`starterApprovalFacts`
        replace the facts about the sender). It must satisfy both, so delegation never lowers what the starter's own request
        needs (RFC 8693, section 1.1: the delegate acts with rights the starter delegated, no more), and a rule about the
        workflow client or about automated requests still adds its approvers."""
        req = self._requirement(facts, paused, team_auto_today)
        if "starterApprovalFacts" not in facts:
            return req
        direct = self._requirement({**facts, **facts["starterApprovalFacts"]}, paused, team_auto_today)
        if direct.approved_at_plan:
            return req                    # the starter's own request needs nobody: what the sender's needs is the answer
        if req.approved_at_plan:
            return replace(direct, reasons=(*direct.reasons, "delegated change requires the starter's approvals"))
        # Both need approvers: every slot of each. In a group that both name, the larger count covers both.
        slots = {slot.group: slot for slot in req.slots}
        for slot in direct.slots:
            if slot.group not in slots or slot.count > slots[slot.group].count:
                slots[slot.group] = slot
        return replace(direct, slots=tuple(slots.values()), reasons=tuple(dict.fromkeys((*direct.reasons, *req.reasons))))

    def _requirement(self, facts: Mapping[str, Any], paused: bool, team_auto_today: int) -> Requirement:
        env = facts["environment"]
        if env not in self.environments:     # Pipeline._decide refuses first, with the serving instance's URLs (#671)
            raise Problem.unprocessable("environment-not-served", f"No approval rules for {env}")
        rule = self.environments[env]
        kind = action_kind(facts["action"])
        if kind == "delete" and facts.get("protected"):
            raise Problem.unprocessable("namespace-protected", "Protected namespaces cannot be deleted")
        count, group = int(rule.get(kind, rule["required"])), rule["group"]
        reasons = [f"{env} {kind}: {count} from {group}"]
        added = False
        if facts.get("reason") != "expired":
            for p in self.patterns:
                if fnmatchcase(facts.get("namespace") or "", p["match"]):
                    if kind in p.get("waive", []):
                        count = 0
                        reasons.append(f"waived by pattern {p['match']}: {p.get('reason', '')}".rstrip(": "))
                    if "required" in p:              # the pattern's group replaces the environment's
                        count, group, added = max(count, p["required"]), p.get("group", group), True
                        reasons.append(f"pattern {p['match']}: {count} from {group}")
                    break
        slots = [Slot(group, count, reasons[-1])] if count else []
        for slot, line, _ in self._added(facts):
            reasons.append(line)
            if slot.count:                    # `add: 0` is a rule that answers and adds no approver
                slots.append(slot)
                added = True
        merged: dict[str, Slot] = {}
        for s in slots:
            m = merged.get(s.group)
            merged[s.group] = Slot(s.group, s.count + (m.count if m else 0),
                                   s.reason if not m else f"{m.reason}; {s.reason}")
        if facts.get("plugin") == ADOPTION and not any(s.count for s in merged.values()):
            g = self.defaults["group"]
            merged[g] = Slot(g, 1, "An adoption needs an approver")
            reasons.append(f"an adoption, and no rule gives it an approver: +1 {g}")
            added = True
        if facts.get("rightsizing") and not any(s.count for s in merged.values()):
            # cmapi's own decrease (the weekly rightsizing loop, #29). docs/03: "Rightsizing decreases may auto-approve: Yes,
            # by policy". Where a change needs no approver (rnd: `change: 0`), none would decide it and no policy either. So
            # a person does, unless a policy that names it approves it (_matches). `added` stays False: the policy still can.
            merged[group] = Slot(group, 1, "A rightsizing decrease needs an approver or its own policy")
            reasons.append(f"cmapi's rightsizing decrease, and no rule gives it an approver: +1 {group}")
        if facts.get("rebuilt"):
            # A request rebuilt from Git after a database restore (#762). Its approvals were lost with the database and Git
            # carries no authority (docs/01, "Approval of record"), so people decide it again: at least one approver, never a
            # policy, and never the requester or the person who started the reconcile run (no self-approval).
            if not any(s.count for s in merged.values()):
                g = self.defaults["group"]
                merged[g] = Slot(g, 1, "A request rebuilt from Git needs an approver")
                reasons.append(f"rebuilt from Git after a restore, and no rule gives it an approver: +1 {g}")
            policy, fallback = self._auto(facts, kind, added, paused, team_auto_today)
            return Requirement(f"{env}-{kind}", tuple(merged.values()), False, int(rule["timeoutHours"]),
                               (*reasons, "rebuilt from Git: approved again by people, with no self-approval"),
                               auto_fallback="rebuilt" if policy or fallback else None, group_path=self.group_path)
        req = Requirement(rule=f"{env}-{kind}", slots=tuple(merged.values()),
                          self_approval=bool(rule.get("selfApproval")), timeout_hours=int(rule["timeoutHours"]),
                          reasons=tuple(reasons), group_path=self.group_path)
        policy, fallback = self._auto(facts, kind, added, paused, team_auto_today)
        if policy:
            return Requirement(req.rule, (), req.self_approval, req.timeout_hours,
                               req.reasons + (f"auto-approved by policy {policy}",), auto=f"auto:{policy}",
                               group_path=self.group_path)
        if not req.slots:
            return Requirement(req.rule, (), req.self_approval, req.timeout_hours, req.reasons,
                               auto="none-required", auto_fallback=fallback, group_path=self.group_path)
        return Requirement(req.rule, req.slots, req.self_approval, req.timeout_hours, req.reasons,
                           auto_fallback=fallback, group_path=self.group_path)

    def _auto(self, f: Mapping[str, Any], kind: str, added: bool, paused: bool,
              team_today: int) -> tuple[str | None, str | None]:
        if not self.auto_enabled:
            return None, None
        for p in self.policies:
            if not p.get("enabled", True) or not self._matches(p, f):
                continue
            if paused:                                  # the kill switch: recorded as the guard that stopped it
                return None, "paused"
            expiry_policy = p.get("match", {}).get("reason") == "expired"
            if kind == "delete" and not expiry_policy:
                return None, "delete"
            # The owner's rule (#211): approval is the gate of a value beyond the tier. Only a policy that names the fact
            # covers such a request, so an instance with no beyond-tier threshold does not auto-approve one by accident.
            if f.get("beyondTier") and p.get("match", {}).get("beyondTier") is not True:
                return None, "beyond-tier"
            if added:
                return None, "rules-added-approvers"
            # Owner decision 30 (#29): an automatic decrease is "never below what pods request". The rules' answer to
            # quotaBelowRequested is the site's (`add: 0` adds nobody, _added), so the engine holds this one itself: no policy
            # covers cmapi's own decrease unless the plan says the quota stays at or above the pods' requests. A request
            # without the fact is not covered (fail closed, #256).
            if f.get("rightsizing") and f.get("quotaBelowRequested") is not False:
                return None, "below-requested"
            needs_capacity = f.get("plugin") in CAPACITY_PLUGINS and kind != "delete"
            if needs_capacity and not (f.get("capacity") == "fits" and f.get("capacityFresh") is True):
                return None, "capacity"
            if not needs_capacity and f.get("capacity") not in (None, "fits"):
                return None, "capacity"
            if f.get("warnings"):
                return None, "warnings"
            if team_today >= self.max_per_team:
                return None, "team-allowance"
            for g in p.get("guards", []):
                if not POLICY_GUARDS[g](f):
                    return None, g
            return p["name"], None
        return None, None

    @staticmethod
    def _matches(p: Mapping[str, Any], f: Mapping[str, Any]) -> bool:
        m = p.get("match", {})
        def any_of(key: str, value: Any) -> bool:
            allowed = m.get(key)
            return allowed is None or "*" in allowed or value in allowed
        if m.get("plugin") and m["plugin"] != f.get("plugin"):
            return False
        if f.get("plugin") == ADOPTION and m.get("plugin") != ADOPTION:
            return False                # D10: auto-approval never covers an adoption unless a policy names the plugin
        if f.get("rightsizing") and m.get("reason") != "rightsizing":
            return False                # nor cmapi's rightsizing decrease, unless a policy names its reason (docs/03, #29)
        if not (any_of("actions", f.get("action")) and any_of("environments", f.get("environment"))
                and any_of("tiers", f.get("tier"))):
            return False
        if "reason" in m and m["reason"] != f.get("reason"):
            return False
        if "keyClasses" in m and not set(f.get("keyClasses", [])) <= set(m["keyClasses"]):
            return False
        if "clusterRoles" in m:
            # Fail closed (#257, story #23): a policy that limits the roles covers only a request that names the cluster roles
            # it grants, each of them listed. A missing or empty fact is no role, never "every role": a Role grant, an SCC
            # grant or any other request falls back to the rules.
            roles = f.get("clusterRoles")
            if not isinstance(roles, list) or not roles or not set(roles) <= set(m["clusterRoles"]):
                return False
        clients = (p.get("requester") or {}).get("clients")
        if clients and f.get("requesterClient") not in clients:
            return False
        want = (m.get("clusterSelector") or {}).get("matchLabels", {})
        labels = f.get("clusterLabels", {})
        return all(labels.get(k) == v for k, v in want.items())


# ---------------------------------------------------------------------------- the ledger


def decider_refusal(person: Identity, verb: str, permitted: bool | None, automated: bool | None = None) -> Problem | None:
    """The first checks of a decision, approve or reject, which read the person and not the request: the problem that every
    request answers them with, or None. ApprovalLedger._eligible starts with them; GET /api/v1/requests?approver=me asks them
    before it reads a request's ledger, so a caller who can decide nothing costs no read (#840).

    permitted and automated are as in ApprovalLedger.approve()."""
    permission = f"requests:{verb}"
    ok = permitted if permitted is not None else permission in builtin_permissions(person)
    if not ok:
        return Problem.forbidden(f"Missing permission {permission} for this environment")
    # A decision is a person's own (docs/01, "Approval of record": "take the approver's own token"). A service takes part
    # only as the relay that names the person (approvals:relay), so the one who decides is never a service (#811).
    if person.kind == "service" or (automated if automated is not None else is_automated(person)):
        return Problem.forbidden(f"A person decides a request with their own token: {person.username} is a service client "
                                 f"or an automation account, and cannot {verb} it", code="person-required")
    # Nor is it a token that names no person (Identity.named): Keycloak's client-credentials token of a client without
    # the `profile` scope has no preferred_username, so it reads as kind user, with the service account's roles and groups.
    if not person.named:
        return Problem.forbidden(f"A person decides a request with their own token: this token names no person (it has "
                                 f"no preferred_username claim), and cannot {verb} it", code="person-required")
    return None


@dataclass
class ApprovalLedger:
    """Who has approved one request. Persisted as approvals rows.

    Slots are not claimed first come, first served: an approver in two approving groups would
    otherwise block a later approver who fits only one. Each approve re-solves the assignment of
    approvers to slots (bipartite matching), so a person counts wherever they are needed most.
    """
    requirement: Requirement
    requester_sub: str                         # the person the request is for (Requester.sub)
    operation_starter_sub: str | None = None
    # The owners of the service client that filed it (identity.clientOwners, #789): by sub, and by a group of the token.
    client_owner_subs: frozenset[str] = frozenset()
    client_owner_groups: frozenset[str] = frozenset()
    # A rebuilt request (#762): the username that its Git commit names as requester. Git carries no sub, and the name is
    # unverified, so it only ever refuses: that person cannot decide the change they asked for.
    named_requester: str | None = None
    entries: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def for_request(cls, requirement: Requirement | None, requester_sub: str, record: Mapping[str, Any] | None, *,
                    named_requester: str | None = None) -> "ApprovalLedger | None":
        """The ledger of one request, with no approval yet: None when its requirement has no slot.

        record is the request's stored requester record (Requester.record). Who filed it for someone else (`submittedBySub`)
        is a second identity on the request, and the owners of the service client that filed it are a third (#789, stored
        when it was filed): under a no-self-approval rule none of them may decide it. An operation's step holds two owner
        snapshots, its sender's and its starter's client's, and the ledger refuses both. The service (RequestRepo.ledger) and
        the local reference app (examples/local/app.py) both build their ledgers here, so the two hold the same rule (#809)."""
        if requirement is None or not requirement.slots:
            return None
        record = record or {}
        owners = [] if requirement.self_approval else \
            [record[k] for k in ("clientOwners", "starterClientOwners") if record.get(k)]
        return cls(requirement, requester_sub=requester_sub,
                   operation_starter_sub=None if requirement.self_approval else record.get("submittedBySub"),
                   client_owner_subs=frozenset(sub for o in owners for sub in o.get("subs", ())),
                   client_owner_groups=frozenset(group for o in owners for group in o.get("groups", ())),
                   named_requester=named_requester)

    def _seats(self) -> list[str]:
        return [s.group for s in self.requirement.slots for _ in range(s.count)]

    def _assign(self, people: list[dict[str, Any]]) -> dict[int, int]:
        """seat index -> person index, maximum matching (people are few)."""
        seats, match = self._seats(), {}
        def try_person(pi: int, seen: set[int]) -> bool:
            for si, group in enumerate(seats):
                if si in seen or self.requirement.token_group(group) not in people[pi]["groups"]:
                    continue
                seen.add(si)
                if si not in match or try_person(match[si], seen):
                    match[si] = pi
                    return True
            return False
        for pi in range(len(people)):
            try_person(pi, set())
        return match

    @property
    def met(self) -> bool:
        return len(self._assign(self.entries)) == len(self._seats())

    def counted_for(self) -> dict[str, str]:
        """approver sub -> the approving group whose slot the approval fills now.

        Each approve solves the assignment again, so an earlier approval can move to another slot when a later one arrives.
        The caller stores the whole answer after each approval; the answer at the last approval is the final one."""
        seats = self._seats()
        return {self.entries[pi]["sub"]: seats[si] for si, pi in self._assign(self.entries).items()}

    def remaining(self) -> list[dict[str, Any]]:
        seats, taken = self._seats(), self._assign(self.entries)
        need: dict[str, int] = {}
        for si, g in enumerate(seats):
            if si not in taken:
                need[g] = need.get(g, 0) + 1
        return [{"group": g, "needed": n} for g, n in need.items()]

    def approve(self, approver: Identity, *, permitted: bool | None = None, relay: Identity | None = None,
                relay_permitted: bool | None = None, comment: str = "", automated: bool | None = None) -> bool:
        """approver is the eligible person; relay is the channel client (approvals:relay) if any.

        permitted / relay_permitted: whether the instance's role policy grants requests:approve (in
        this request's environment) and approvals:relay. None falls back to the built-in roles.
        automated: whether the instance counts the approver as an automation account (identity.automationRoles); None falls
        back to the default roles. A service client, or a token that names no person, is refused whatever it says (#811).
        """
        if relay is not None:
            ok = relay_permitted if relay_permitted is not None else "approvals:relay" in builtin_permissions(relay)
            if not ok:
                raise Problem.forbidden("Relay client lacks approvals:relay")
        entry = {"sub": approver.sub, "username": approver.username, "groups": frozenset(approver.groups),
                 "comment": comment, "relayedBy": relay.client_id if relay else None}
        self._eligible(approver, "approve", permitted, entry, automated)
        self.entries.append(entry)
        return self.met

    def reject(self, rejecter: Identity, *, permitted: bool | None = None, automated: bool | None = None) -> str:
        """Checks a rejection as an approval is checked, and returns the approving group it is decided for (#779, #780).

        permitted: whether the instance's role policy grants requests:reject in this request's environment; None falls back
        to the built-in roles. automated: as in approve(). The rejection fills no slot and is not added to the entries: one
        eligible rejection ends the request. Who may reject is who may approve. The group is one that remaining() names when
        the person is in one, because a rejection moves no approval; otherwise it is the group their approval would have
        counted for."""
        entry = {"sub": rejecter.sub, "username": rejecter.username, "groups": frozenset(rejecter.groups)}
        seat = self._eligible(rejecter, "reject", permitted, entry, automated)
        still_open = [r["group"] for r in self.remaining() if self.requirement.token_group(r["group"]) in rejecter.groups]
        return still_open[0] if still_open else self._seats()[seat]

    def can_approve(self, person: Identity, *, permitted: bool | None = None, automated: bool | None = None) -> bool:
        """Whether approve() would take this person's approval now: approve()'s checks (_eligible), with nothing written.

        GET /api/v1/requests?approver=me asks it of each pending request, so the list holds only what :approve accepts
        (docs/01, "Approval of record": it "lists what a person can approve"; #840). permitted and automated are as in
        approve(). The entry is approve()'s without its comment and relay, which no check reads."""
        entry = {"sub": person.sub, "username": person.username, "groups": frozenset(person.groups)}
        try:
            self._eligible(person, "approve", permitted, entry, automated)
        except Problem:
            return False
        return True

    def _eligible(self, person: Identity, verb: str, permitted: bool | None, entry: dict[str, Any],
                  automated: bool | None = None) -> int:
        """The checks of a decision, approve or reject, in docs/14's order; returns the seat the person would fill.

        A rejection takes the checks of an approval (docs/01, "Approval of record"; #779): only a person whose approval could
        count now may veto the request, and a person decides a request once."""
        refusal = decider_refusal(person, verb, permitted, automated)
        if refusal is not None:
            raise refusal
        if person.sub in {e["sub"] for e in self.entries}:
            raise Problem.conflict("already-approved", "This person already approved the request"
                                   + ("" if verb == "approve" else ", and a person decides a request once"))
        if person.sub in self.client_owner_subs or self.client_owner_groups & person.groups \
                or person.sub == self.operation_starter_sub:
            raise Problem.conflict("self-approval", f"The submitter, the operation starter or a client owner cannot {verb}")
        if person.sub == self.requester_sub and not self.requirement.self_approval:
            raise Problem.conflict("self-approval", f"Requesters cannot {verb} their own request here"
                                   + ("" if verb == "approve" else "; :cancel withdraws it"))
        if self.named_requester is not None and person.username == self.named_requester:
            raise Problem.conflict("self-approval", f"This request was rebuilt from Git, whose commit names {person.username} "
                                                    f"as its requester: they cannot {verb} it")
        before, after = self._assign(self.entries), self._assign(self.entries + [entry])
        if len(after) <= len(before):
            raise Problem.forbidden(f"Not in an approving group still needed: "
                                    f"{[r['group'] for r in self.remaining()]}", code="not-eligible")
        # The person is tried last and the matching grew, so the augmenting path that grew it starts at them: they hold a seat.
        return next(si for si, pi in after.items() if pi == len(self.entries))

