"""Who is calling, from a token core/auth.py has already verified.

The requester's identity is never taken from a request body: username and email go on the
Namespace (cmapi.net/requested-by-user, cmapi.net/requested-by); names and employee ID stay in the
database with the request. Claims come from the cmapi-identity client scope (employee_id,
middle_name) and the standard OIDC claims.

is_access_token says whether a verified token is an access token at all: core/auth.py and the local reference app
(examples/local/app.py) both refuse one that is not (#809).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Mapping

from cmapi.core.errors import Problem

# instance.yaml `identity.automationRoles` when it names none: an account holding one of these is an automation account.
# cmapi-automation is the bot role, granted only to the service accounts of automation clients (#841). It is not
# cmapi-onboarding, which people hold too: a role that marked its holder as automation took from a person the right to decide,
# and the rule is that roles only add permissions. Keycloak keeps client roles apart from client IDs, so this role and the
# client cmapi-automation do not clash (docs/reviews/2026-12-02-issue-841/README.md).
DEFAULT_AUTOMATION_ROLES = ("cmapi-automation",)

# The name of cmapi's own expire_check, the requester of the delete it opens after an expiry's grace (core/pipeline.py). No
# token and no directory entry may carry it: a request's requester may cancel it by username (routers/requests.py), and the
# audit trail names the actor by username, so a person or client of that name would act as the worker and be recorded as it.
EXPIRY_NAME = "cmapi-expire-check"
# The requester of the rightsizing decreases that the opted-in weekly loop opens when analysis.yaml
# rightsizing.autoApplyDecreases is true (#29, capacity/rightsizing.py): reserved for the same reasons.
RIGHTSIZING_NAME = "cmapi-rightsizing"
RESERVED_NAMES = (EXPIRY_NAME, RIGHTSIZING_NAME)

_LABEL_VALUE = re.compile(r"^[a-z0-9]([-a-z0-9_.]{0,61}[a-z0-9])?$")


def label_value_of(username: str) -> str:
    """cmapi.net/requested-by-user: the username, lower-cased; refused if it cannot be a label."""
    v = username.lower()
    if not _LABEL_VALUE.fullmatch(v):
        raise ValueError(f"username {username!r} cannot be a label value")
    return v


def reserved_name(sub: str | None, username: str | None) -> str | None:
    """The name of cmapi's own worker identity that the subject or the username is, in any case (Keycloak lower-cases
    usernames); None when it is none of them."""
    return next((n for n in RESERVED_NAMES if sub == n or (username or "").casefold() == n), None)


def is_reserved(sub: str | None, username: str | None) -> bool:
    """True for the subject or the username of one of cmapi's own worker identities."""
    return reserved_name(sub, username) is not None


@dataclass(frozen=True)
class Identity:
    sub: str
    username: str                      # preferred_username, or the client ID for a service account
    kind: Literal["user", "service"]
    client_id: str                     # azp: cmapi-portal, cmapi-cli, svc-...
    email: str | None = None
    given_name: str | None = None
    middle_name: str | None = None
    family_name: str | None = None
    employee_id: str | None = None
    roles: frozenset[str] = frozenset()
    groups: frozenset[str] = frozenset()
    # False for a token with no preferred_username (from_claims): it names no person, so it decides no request (#811).
    named: bool = True

    @property
    def label_value(self) -> str:
        return label_value_of(self.username)

    def record(self) -> dict[str, Any]:
        """What change_requests stores about the requester (database only, never Git)."""
        return {"sub": self.sub, "username": self.username, "email": self.email,
                "givenName": self.given_name, "middleName": self.middle_name,
                "familyName": self.family_name, "employeeId": self.employee_id,
                "kind": self.kind, "clientId": self.client_id}

    @classmethod
    def from_claims(cls, claims: Mapping[str, Any], audience: str) -> "Identity":
        username = claims.get("preferred_username", claims["sub"])
        service = username.startswith("service-account-")
        reserved = reserved_name(claims["sub"], username.removeprefix("service-account-"))
        if reserved is not None:
            raise Problem(401, "unauthenticated", f"The identity {reserved} is cmapi's own and no token may carry it")
        roles = claims.get("resource_access", {}).get(audience, {}).get("roles", [])
        return cls(
            sub=claims["sub"],
            username=username.removeprefix("service-account-"),
            kind="service" if service else "user",
            client_id=claims.get("azp", ""),
            email=claims.get("email"),
            given_name=claims.get("given_name"),
            middle_name=claims.get("middle_name"),
            family_name=claims.get("family_name"),
            employee_id=claims.get("employee_id"),
            roles=frozenset(roles),
            groups=frozenset(claims.get("groups", [])),
            # Keycloak writes preferred_username from the `profile` client scope. Without that scope a client-credentials
            # token has only `sub` (the service account's user ID) and `azp`: it reads as kind user, and names nobody.
            named=bool(str(claims.get("preferred_username") or "").strip()),
        )


# RFC 9068, section 4: the resource server "MUST verify that the "typ" header value is "at+jwt" or "application/at+jwt"".
ACCESS_TOKEN_TYPES = frozenset({"at+jwt", "application/at+jwt"})


def is_access_token(header: Mapping[str, Any], claims: Mapping[str, Any], *, legacy: bool = False) -> bool:
    """Whether a verified token is an access token: never an ID token or a refresh token (docs/14, step 1).

    header is the token's JOSE header, under the signature already verified. RFC 9068 form: the header `typ` is `at+jwt` or
    `application/at+jwt`, and Keycloak's own claim `typ`, when present, is `Bearer`. legacy (instance.yaml
    `auth.acceptLegacyTokenType`) also takes a Keycloak that writes the header `JWT` on every token and says what the token is
    only in that claim: the header `JWT` with the claim `Bearer`, both, and never a token without the claim."""
    header_type, claim_type = str(header.get("typ") or "").lower(), claims.get("typ")
    rfc9068 = header_type in ACCESS_TOKEN_TYPES and claim_type in (None, "Bearer")
    return rfc9068 or (legacy and header_type == "jwt" and claim_type == "Bearer")


def automation_roles_of(identity: Mapping[str, Any]) -> tuple[str, ...]:
    """instance.yaml `identity.automationRoles`, or DEFAULT_AUTOMATION_ROLES when the instance names none. The one reading of
    the setting: each caller that copied the default once drifted from the constant when it changed (#841).

    ValueError for a value that is not a list of role names, which load_instance turns into a refused start: read as it
    came, the text `cmapi-automation` gives one role for each of its letters, so no bot holds one and each is read as a
    person. An empty list is a choice: only service clients are automation then."""
    if "automationRoles" not in identity:
        return DEFAULT_AUTOMATION_ROLES
    roles = identity["automationRoles"]
    if not isinstance(roles, list) or not all(isinstance(role, str) and role.strip() for role in roles):
        raise ValueError(f"identity.automationRoles: {roles!r} is not a list of role names")
    return tuple(roles)


def is_automated(who: Identity, automation_roles: Iterable[str] = DEFAULT_AUTOMATION_ROLES) -> bool:
    """A service client, or an account that holds a role of `identity.automationRoles` (docs/01, "Requester identity").

    One rule for its two uses: such a caller may file for a person with onBehalfOf (core/identity/checks.py), and it decides
    no request (ApprovalLedger._eligible, #811)."""
    return who.kind == "service" or bool(set(automation_roles) & set(who.roles))


@dataclass(frozen=True)
class Person:
    """A directory entry: a user cmapi looked up rather than one holding the token."""
    username: str
    email: str | None
    enabled: bool = True
    sub: str | None = None             # Keycloak user ID: the same value as the person's token sub
    given_name: str | None = None
    middle_name: str | None = None
    family_name: str | None = None
    employee_id: str | None = None
    groups: frozenset[str] = field(default_factory=frozenset)

    def record(self) -> dict[str, Any]:
        return {"sub": self.sub, "username": self.username, "email": self.email, "givenName": self.given_name,
                "middleName": self.middle_name, "familyName": self.family_name,
                "employeeId": self.employee_id, "kind": "user"}

    def public(self, include_employee_id: bool) -> dict[str, Any]:
        """GET /api/v1/directory/users: employee ID only for an operator (namespaces:protect)."""
        out = {"username": self.username, "email": self.email,
               "name": " ".join(x for x in (self.given_name, self.middle_name, self.family_name) if x)}
        if include_employee_id:
            out["employeeId"] = self.employee_id
        return out
