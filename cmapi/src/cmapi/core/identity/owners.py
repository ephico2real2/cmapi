"""instance.yaml `identity.clientOwners`: the people who own each service client (#789).

docs/01, "Approval of record": an approver is "not an owner of the svc client that asked". Keycloak keeps no owner of a
client (its ClientRepresentation has only free `attributes`), so the instance says who they are, in Git with the rest of its
configuration (the owner's decision on #789, 2026-12-01):

    identity:
      clientOwners:
        svc-payments-ci: [jane, /cmapi/team-payments]

An entry is a username, or a Keycloak group by its full path, as the token's `groups` claim carries it (docs/15). A group
starts with `/`; a username never holds one, because Keycloak's default user profile refuses `/` in a username
(UsernameProhibitedCharactersValidator). An empty list says that the client has no owners.

Owners are compared by `sub`, as every other self-approval check is (core/approvals.py). A username is resolved to its `sub`
through the DirectoryProvider when the client files a request, and the request stores the result with `submittedBySub`
(Requester.record), as it stores its requirement and group path: a later change of the configuration does not move who may
decide a request already filed. A group is compared with the approver's token when they decide.

A username the directory does not know is never dropped: the request is refused with 500 internal-error, since the fault is
the instance's configuration and not the request (OWASP Secure Coding Practices, Access control: "Access controls should fail
securely"; "Deny all access if the application cannot access its security configuration information"). The log line
`client_owner_unknown`, with the answer's request ID, names the client and the username; the API's start warns of it first
(main.py, `check_client_owners`). This module only reads and resolves; the pipeline and the start log and answer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from cmapi.core.identity.directory import CachedDirectory, DirectoryProvider, DirectoryUnavailable

# White space and control characters: no Keycloak username holds them (the default user profile's
# username-prohibited-characters refuses \s and \p{Cntrl}), and a group path is checked for control characters only, since a
# Keycloak group's name may hold a space.
_SPACE_OR_CONTROL = re.compile(r"[\s\x00-\x1f\x7f]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def is_group(entry: str) -> bool:
    return entry.startswith("/")


@dataclass(frozen=True)
class OwnerSnapshot:
    """The owners of the client that filed one request, as they were when it filed it."""
    client: str
    subs: tuple[str, ...]
    groups: tuple[str, ...]

    def record(self) -> dict[str, Any]:
        return {"client": self.client, "subs": list(self.subs), "groups": list(self.groups)}

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "OwnerSnapshot":
        """The snapshot that record() wrote: an open_revert job carries the one taken when :revert was called (#807)."""
        return cls(record["client"], tuple(record["subs"]), tuple(record["groups"]))


class OwnerUnknown(LookupError):
    """identity.clientOwners names a username that the directory does not know, or there is no directory to ask."""

    def __init__(self, client_id: str, username: str, directory: bool):
        super().__init__(f"identity.clientOwners.{client_id} names {username}, "
                         + ("who is not a user of the directory" if directory else "and cmapi has no directory"))
        self.client_id, self.username, self.directory = client_id, username, directory


@dataclass(frozen=True)
class StartFindings:
    """What check_at_start found: clients it knows of without an entry, usernames the directory does not know, and why it
    could not ask the directory, if it could not."""
    unowned: list[str]
    unknown: list[OwnerUnknown]
    unchecked: str | None = None


@dataclass(frozen=True)
class ClientOwners:
    by_client: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    @classmethod
    def parse(cls, raw: Any) -> tuple["ClientOwners", list[str]]:
        """The setting and the problems that stop the start; an absent setting is no entry for any client."""
        where = "instance.identity.clientOwners"
        if raw is None:
            return cls(), []
        if not isinstance(raw, Mapping):
            return cls(), [f"{where} must be a mapping of a client ID to a list of usernames and group paths"]
        problems: list[str] = []
        owners: dict[str, tuple[str, ...]] = {}
        for client, entries in raw.items():
            if not isinstance(client, str) or not client.strip() or client != client.strip():
                problems.append(f"{where}: {client!r} is not a client ID")
                continue
            if not isinstance(entries, list):
                problems.append(f"{where}.{client} must be a list of usernames and group paths")
                continue
            for e in entries:
                if not isinstance(e, str) or not e:
                    problems.append(f"{where}.{client}: {e!r} is not a username or a group path")
                elif is_group(e) and (len(e) == 1 or _CONTROL.search(e)):
                    problems.append(f"{where}.{client}: {e!r} is not a Keycloak group path such as /cmapi/team-payments")
                elif not is_group(e) and _SPACE_OR_CONTROL.search(e):
                    problems.append(f"{where}.{client}: {e!r} is not a username: a username holds no white space, and a "
                                    "group path starts with /")
            owners[client] = tuple(e for e in entries if isinstance(e, str))
        return cls(owners), problems

    def configured(self, client_id: str) -> bool:
        return client_id in self.by_client

    def usernames(self) -> dict[str, list[str]]:
        """client ID -> the usernames of its entry, for each client whose entry names one."""
        named = {c: [e for e in entries if not is_group(e)] for c, entries in self.by_client.items()}
        return {c: names for c, names in named.items() if names}

    def resolve(self, client_id: str, directory: DirectoryProvider | CachedDirectory | None) -> OwnerSnapshot | None:
        """The owners of the client now, each username as its `sub`; None when the client has no entry.

        Raises DirectoryUnavailable when the directory cannot be reached and has no cached answer (CachedDirectory), and
        OwnerUnknown for a username it does not know, or when there is no directory: the request is refused, never filed
        without that owner."""
        entries = self.by_client.get(client_id)
        if entries is None:
            return None
        subs: list[str] = []
        for name in (e for e in entries if not is_group(e)):
            person = directory.get_user(name) if directory is not None else None
            if person is None or not person.sub:
                raise OwnerUnknown(client_id, name, directory is not None)
            subs.append(person.sub)
        return OwnerSnapshot(client_id, tuple(dict.fromkeys(subs)), tuple(dict.fromkeys(e for e in entries if is_group(e))))


def check_at_start(owners: ClientOwners, directory: DirectoryProvider | CachedDirectory | None,
                   known_clients: set[str]) -> StartFindings:
    """What the API's start can know about identity.clientOwners (the owner's decision on #789); main.py logs it.

    A service client is known before it calls only when the configuration names it (an auto-approval policy's
    requester.clients) or it has filed a request for another person before (change_requests): each of them without an entry
    is `unowned`. Any other client is named the first time it sends onBehalfOf (Pipeline.with_client_owners). Each username
    is looked up once: `unknown` holds each one the directory does not know, whose client's requests are refused until the
    entry is fixed; `unchecked` says why the directory could not be asked, and the check then waits for the first request."""
    unowned = sorted(c for c in known_clients if not owners.configured(c))
    unknown: list[OwnerUnknown] = []
    for client_id, names in sorted(owners.usernames().items()):
        for name in names:
            try:
                person = directory.get_user(name) if directory is not None else None
            except DirectoryUnavailable as exc:
                return StartFindings(unowned, unknown, str(exc)[:200])
            if person is None or not person.sub:
                unknown.append(OwnerUnknown(client_id, name, directory is not None))
    return StartFindings(unowned, unknown)
