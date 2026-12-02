"""Request-time identity checks: who the request is for, and the email-domain rule.

- A person calling with their own token is the requester; sending onBehalfOf is refused.
- A service client (a bot: a Keycloak service-account client such as svc-payments-ci) may request
  in its own name; it is then the requester. It may instead send onBehalfOf, a username or an
  employee ID resolved through the directory to an enabled person, and both identities are
  recorded. identity.requireOnBehalfOf: true makes onBehalfOf mandatory for services again.
- A user token without the employee_id claim is refused (identity-incomplete) when the instance
  requires it (identity.requireEmployeeId), unless the account holds an automation role
  (identity.automationRoles, default [cmapi-automation], the bot role: #841). An AI agent or a script signs in as the
  service client cmapi-automation, with client credentials. An automation caller may also send onBehalfOf.
- Every request records whether it was automated (a service client or an automation account).
- A request a service client sends records the owners of that client (identity.clientOwners, core/identity/owners.py; #789),
  whom the approval ledger refuses as approvers unless the rule has selfApproval: true. A step of an operation that a
  service client started records that client's owners too: the workflow client sends it, and delegation lowers no check.
- The request that a :revert opens is for the original requester and submitted by the caller of :revert, with the owners of
  its service client (#807; revert_payload, with_initiator): the person who asks for a revert does not approve it alone.
  The caller is checked at :revert as on its own request, except that it names no person: the request is for the original
  requester, so requireOnBehalfOf is met (#816). The rules read the caller's automated and client (initiator_facts, #815).
- Email-valued governed keys (cmapi.net/team-dl) must be an address in one of emailDomains from
  metadata-keys.yaml. Format only: DLs are never looked up.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Iterable, Mapping

from cmapi.core.errors import Problem
from cmapi.core.identity.claims import DEFAULT_AUTOMATION_ROLES, Identity, Person, is_automated, is_reserved
from cmapi.core.identity.directory import CachedDirectory, DirectoryProvider
from cmapi.core.identity.owners import ClientOwners, OwnerSnapshot

# What the request's record holds for the approval ledger only: stable identifiers, not part of the public contract. They stay in
# the row and out of every response (public_record).
PRIVATE_RECORD_KEYS = frozenset({"submittedBySub", "clientOwners", "starterClientOwners"})

_LOCAL = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]+$")


def email_in_domains(value: str, domains: Iterable[str]) -> bool:
    if value.count("@") != 1:
        return False
    local, domain = value.split("@")
    return bool(local) and bool(_LOCAL.fullmatch(local)) and \
        domain.lower() in {d.lower() for d in domains}


@dataclass(frozen=True)
class Requester:
    """Who the request is for (person) and who sent it (caller, when a service did)."""
    person: Identity | Person
    caller: Identity
    automated: bool = False
    client_owners: OwnerSnapshot | None = None     # the owners of the service client that sent it, when it has an entry
    # An operation's step, started by a service client with an entry: that client's owners, beside the sender's (#789).
    starter_client_owners: OwnerSnapshot | None = None

    @property
    def username(self) -> str:
        return self.person.username

    @property
    def sub(self) -> str:
        """The person's Keycloak user ID: the requester_sub the approval ledger refuses as approver."""
        if not self.person.sub:
            raise Problem.unprocessable("unknown-user", f"No user ID for {self.person.username}")
        return self.person.sub

    @property
    def email(self) -> str | None:
        return self.person.email

    def record(self) -> dict:
        rec = {"requester": self.person.record(), "automated": self.automated}
        if self.person is not self.caller:
            rec["submittedBy"] = self.caller.username
            rec["submittedBySub"] = self.caller.sub
            if self.caller.kind == "service":
                rec["submittedByClient"] = self.caller.client_id
        if self.client_owners is not None:
            rec["clientOwners"] = self.client_owners.record()
        if self.starter_client_owners is not None:
            rec["starterClientOwners"] = self.starter_client_owners.record()
        return rec


def public_record(record: dict) -> dict:
    """A request's requester record as a response shows it: without PRIVATE_RECORD_KEYS."""
    return {k: v for k, v in record.items() if k not in PRIVATE_RECORD_KEYS}


def resolve_requester(caller: Identity, on_behalf_of: str | None,
                      directory: DirectoryProvider | CachedDirectory | None,
                      require_employee_id: bool = True, require_on_behalf_of: bool = False,
                      automation_roles: Iterable[str] = DEFAULT_AUTOMATION_ROLES) -> Requester:
    automated = is_automated(caller, automation_roles)
    if not automated:
        if on_behalf_of:
            raise Problem.unprocessable("on-behalf-of-not-allowed",
                                        "A person calls as themselves; onBehalfOf is for service clients "
                                        "and automation accounts")
        if require_employee_id and not caller.employee_id:
            raise Problem.unprocessable("identity-incomplete",
                                        "The token has no employee_id claim; check the cmapi-identity client scope")
        return Requester(person=caller, caller=caller)
    if not on_behalf_of:
        if require_on_behalf_of:
            raise Problem.unprocessable("on-behalf-of-required",
                                        "A service client or automation account must name the person the "
                                        "request is for")
        return Requester(person=caller, caller=caller, automated=True)    # the bot is the requester
    if directory is None:
        raise Problem.unprocessable("unknown-user", "No directory is configured")
    person = directory.get_user(on_behalf_of) or directory.find_by_employee_id(on_behalf_of)
    if person is None or not person.enabled or is_reserved(person.sub, person.username):
        raise Problem.unprocessable("unknown-user", f"{on_behalf_of} is not an enabled user",
                                    onBehalfOf=on_behalf_of)
    return Requester(person=person, caller=caller, automated=True)


def sends_as_client(caller: Identity) -> bool:
    """Whether what the caller sends is its client's own: a service client, or a token that names no person.

    Keycloak writes preferred_username from the `profile` client scope. A client-credentials token of a client without
    that scope reads as kind user (Identity.from_claims), and its signed `azp` is still the client that sends: its owners
    count, as the owners of a service client do (#789, #809). A named person's token is never read this way."""
    return caller.kind == "service" or not caller.named


def add_client_owners(requester: Requester, owners: ClientOwners,
                      directory: DirectoryProvider | CachedDirectory | None) -> Requester:
    """The requester with the owners of the service client that sends it (identity.clientOwners, #789), resolved now, so
    that the request stores them (Requester.record) and the ledger refuses them (ApprovalLedger.for_request).

    A named person's request, and a client without an entry, are returned as they are (sends_as_client). Raises
    DirectoryUnavailable and OwnerUnknown as ClientOwners.resolve does; the caller answers them (Pipeline.with_client_owners,
    and the local reference app)."""
    caller = requester.caller
    if not sends_as_client(caller):
        return requester
    snapshot = owners.resolve(caller.client_id, directory)
    return requester if snapshot is None else replace(requester, client_owners=snapshot)


def check_team_dl(value: str | None, domains: Iterable[str]) -> None:
    if not value:
        raise Problem.policy_violation("cmapi.net/team-dl is required",
                                       [{"code": "missing_required_key", "key": "cmapi.net/team-dl"}])
    if not email_in_domains(value, domains):
        raise Problem.unprocessable("invalid-team-dl",
                                    f"{value} is not an address in {sorted(domains)}",
                                    emailDomains=sorted(domains))


def revert_payload(initiator: Requester) -> dict[str, Any]:
    """The open_revert job's payload (#807): who called :revert, and the owners of its service client as they are now.

    `initiator` is the caller as its own requester, checked and with its client's owners (Pipeline.revert_initiator). Only the
    stable identifiers travel, and `automated` as resolve_requester decided it, which the job cannot decide again: it has no
    roles (#815). The job builds no more than a submitter (with_initiator) and the rules' facts (initiator_facts) from them.
    `by` stays, the display name that a job queued before #807 carries alone."""
    who = initiator.caller
    payload: dict[str, Any] = {"by": who.username, "initiator": {"sub": who.sub, "username": who.username, "kind": who.kind,
                                                                   "clientId": who.client_id, "automated": initiator.automated}}
    if initiator.client_owners is not None:
        payload["clientOwners"] = initiator.client_owners.record()
    return payload


def with_initiator(requester: Requester, payload: Mapping[str, Any]) -> Requester:
    """The inverse request of a revert: for the original requester, submitted by whoever called :revert (#807).

    The initiator is recorded as the submitter (submittedBy, submittedBySub, submittedByClient) and its client's owners as
    clientOwners, so the approval ledger refuses them under selfApproval: false, as for a request that a tool files for a
    person (docs/reviews/2026-12-01-issue-807). The original requester stays the requester. A requester who reverts their
    own request is the requester only, as when they file one. A job queued before #807 has no `initiator` and keeps the
    earlier reading: the original requester alone."""
    initiator = payload.get("initiator")
    if not initiator:
        return requester
    owners = payload.get("clientOwners")
    snapshot = OwnerSnapshot.from_record(owners) if owners else None
    if initiator["sub"] == requester.sub:
        return replace(requester, client_owners=snapshot)      # the requester reverts their own: no second party
    caller = Identity(sub=initiator["sub"], username=initiator["username"], kind=initiator["kind"],
                      client_id=initiator["clientId"])
    return replace(requester, caller=caller, client_owners=snapshot)


def initiator_facts(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """What the approval rules read about the caller of :revert, as on its own revert (#815): its `automated` and its client.

    The job decides the inverse twice with them (`starterApprovalFacts`, ApprovalRules.decide): as the worker sends it, and as
    the caller's own request, so a rule that adds approvers for a person or for a named client seats them. A job queued by
    #807's version names the caller without `automated`: a service client is automated, anyone else is decided as a person,
    which never seats fewer approvers than the caller's own request. A job queued before #807 names no caller: None, and the
    worker's facts alone decide, as they did."""
    initiator = payload.get("initiator")
    if not initiator:
        return None
    service = initiator["kind"] == "service"
    return {"automated": bool(initiator.get("automated", service)),
            "requesterClient": initiator["clientId"] if service else None}
