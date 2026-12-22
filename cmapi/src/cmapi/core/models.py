"""The public API models (docs/02, Schemas). camelCase on the wire, snake_case in Python.

Every field carries a description and an example, because core/docs.py refuses to start a route
whose models are not fully described. A model without a cluster ID cannot be declared for a
cluster-scoped resource: inherit ClusterScoped.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from pydantic.alias_generators import to_camel
from pydantic_core import PydanticCustomError

# The one form of a cluster ID (docs/05, "Cluster ID on every object"), which every answer about a cluster carries through
# ClusterScoped. clusters.yaml, an import Secret's label and the lookup of a path's cluster are checked with is_cluster_id
# (core/registry.py), so no answer about a cluster can fail this pattern as a 500 (#891). strict: text only, as is_cluster_id
# takes, where pydantic's lax mode would decode bytes or take an Enum's value; the published schema is the same.
# 2 to 63 characters, the last a letter or a digit: every cluster ID is also the label value cmapi.net/cluster-id, which
# "unless empty, must begin and end with an alphanumeric character" (Kubernetes, "Labels and Selectors", fetched 2026-12-08;
# #1030). Each copy of it is held equal to this one by a test: migration 0020, deploy/kind-import/import-secret.py and the
# portal's stand-in (cmapi-portal-ui/tests/api/standin-admin.mjs).
CLUSTER_ID_PATTERN = r"^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$"
ClusterId = Annotated[str, StringConstraints(strict=True, pattern=CLUSTER_ID_PATTERN)]
DnsLabel = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")]

ChangeStatus = Literal["pending_approval", "approved", "pr_open", "merged", "awaiting_prune", "rejected",
                       "synced", "failed", "sync_failed", "superseded", "cancelled", "timeout", "reverted", "applied", "merge_failed"]


class Api(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid",
                              serialize_by_alias=True)


class ClusterScoped(Api):
    cluster_id: ClusterId = Field(description="The cluster the object lives on", examples=["OCP_GF1"])


_CLUSTER_ID = re.compile(CLUSTER_ID_PATTERN)


def is_cluster_id(value: Any) -> bool:
    """Whether `value` is text that ClusterId takes. fullmatch, not match: Python's `$` also matches "just before the newline
    at the end of the string" (the re module's docs), and pydantic-core's Rust regex, which checks ClusterId, matches only at
    "the end of a haystack" (docs.rs/regex)."""
    return isinstance(value, str) and _CLUSTER_ID.fullmatch(value) is not None


# PostgreSQL stores no U+0000, in text or in jsonb (its docs, sections 8.3 and 8.14), so a request that holds one is refused
# before it is read: a body here, a path or a query in main.py's RefuseNulMiddleware (#653).
NUL_REFUSED = "A value of the request holds the character NUL (U+0000), which cmapi does not take"


# The place of a value as a linked list, built into a tuple only where an error names it: None at the top of the body, else
# (the link of its container, its key or index).
Link = tuple[Any, str | int] | None


def strings_of(value: Any) -> Iterator[tuple[str, Link, bool]]:
    """Each string of a parsed JSON value, and each key, in document order: (the string, the link of its place, whether it
    is a key). A key comes before its value, and has its value's place.

    A loop over a stack of the containers it is in, not recursion: json.loads parses a body nested far deeper than Python's
    recursion limit of 1000, since its decoder counts depth against CPython's C recursion limit instead (10000 here; CPython
    3.12.14 Include/cpython/pystate.h C_RECURSION_LIMIT, Modules/_json.c; measured, depth 9900 parses). A recursive walk
    raised RecursionError from about depth 600, which answered 500. No place is copied on the way down, so the walk is
    linear in the size of the body at any depth."""
    if not isinstance(value, (dict, list)):
        if isinstance(value, str):
            yield value, None, False
        return
    stack: list[tuple[Iterator[tuple[str | int, Any]], Link]] = [(_items(value), None)]
    while stack:
        items, link = stack[-1]
        for step, child in items:
            if isinstance(step, str):
                yield step, (link, step), True
            if isinstance(child, str):
                yield child, (link, step), False
            elif isinstance(child, (dict, list)):
                stack.append((_items(child), (link, step)))
                break
        else:
            stack.pop()


def _items(container: dict | list) -> Iterator[tuple[str | int, Any]]:
    return iter(container.items()) if isinstance(container, dict) else enumerate(container)


def holds_nul(value: Any) -> bool:
    """Whether a parsed JSON value holds U+0000 in a string or a key, at any depth."""
    return any("\x00" in text for text, _, _ in strings_of(value))


# A string made of Unicode scalar values holds no code point from U+D800 to U+DFFF (#353). json.loads joins an escaped
# surrogate pair into one character, so a code point of that range left in a parsed string is not a character: a lone
# `\ud800`, a reversed pair, or the bytes ED A0 80, which json.loads decodes with "surrogatepass". RFC 7493, section 2.1:
# names and string values "MUST NOT include code points that identify Surrogates", escaped or not. Kubernetes reads such a
# value as U+FFFD or not at all, and PostgreSQL and the UTF-8 answer cannot hold it, so a body is refused at the edge
# (docs/reviews/2026-11-25-issue-353/README.md).
SURROGATE = re.compile(r"[\ud800-\udfff]")
SURROGATE_CODE = "string_surrogate"
SURROGATE_REFUSED = "A string of the request holds a surrogate code point, which is not a Unicode character"
Place = tuple[str | int, ...]
# The places a refusal names, at most. Each is one error of the answer, and its field grows with the depth of the place:
# without a bound, a 1 MB body of 100,000 lone surrogates nested 400 deep was answered with 93 MB in 15 s.
MAX_PLACES = 20


def _shown(key: str) -> str:
    """A key as an error names it: each surrogate as its escape, since the UTF-8 answer cannot carry one."""
    return key.encode("utf-8", "backslashreplace").decode("utf-8")


def place_of(link: Link) -> Place:
    """The place that a link of strings_of stands for, from the top of the body, each key as an error names it."""
    steps: list[str | int] = []
    while link is not None:
        link, step = link
        steps.append(_shown(step) if isinstance(step, str) else step)
    return tuple(reversed(steps))


def surrogate_places(value: Any) -> list[tuple[Place, str]]:
    """The first MAX_PLACES places of a parsed JSON value whose string, or key, holds a surrogate code point, in document
    order, with what is wrong there (the first such code point). A key's place ends in "[key]", as pydantic names the
    error of a key."""
    found: list[tuple[Place, str]] = []
    for text, link, is_key in strings_of(value):
        if match := SURROGATE.search(text):
            found.append(((*place_of(link), "[key]") if is_key else place_of(link),
                          f"holds U+{ord(match.group()):04X}, a surrogate code point, which is not a Unicode character"))
            if len(found) == MAX_PLACES:
                break
    return found


class RequestBody(Api):
    """The base of every request body. A body with U+0000 anywhere, in a label or an annotation too, is 422 validation-failed
    before a route reads it; before #653 PostgreSQL refused it at the first write, and the caller got 500.

    So is a body with a surrogate code point in any string or key (#353): one error of type string_surrogate whose context
    `places` holds each place, the first MAX_PLACES, which main.py's request_validation_handler names as one error each
    below the body."""

    @model_validator(mode="before")
    @classmethod
    def refuse_what_is_not_text(cls, data: Any) -> Any:
        if holds_nul(data):
            raise ValueError(NUL_REFUSED)
        if places := surrogate_places(data):
            raise PydanticCustomError(SURROGATE_CODE, SURROGATE_REFUSED, {"places": places})
        return data


# --------------------------------------------------------------------------- problems


class ProblemDetail(BaseModel):
    """RFC 9457 problem details, the one shape of every refusal."""
    model_config = ConfigDict(extra="allow")
    type: str = Field(description="Problem type URI", examples=["https://cmapi.ephico2real.com/problems/policy-violation"])
    title: str = Field(description="Short name of the problem", examples=["policy violation"])
    status: int = Field(description="HTTP status", examples=[422])
    detail: str = Field(description="What went wrong, for a person", examples=["Metadata refused"])
    code: str = Field(description="The problem code, the last segment of type", examples=["policy-violation"])
    errors: list[dict[str, Any]] | None = Field(default=None, description="One entry for each key or limit that a policy-violation refuses: `code` (reserved_key, invalid_key, invalid_value, derived_key, missing_required_key, too_many_keys or annotations_too_large) and, where they apply, `key`, `kind` (label or annotation) and `detail`, the rule in words", examples=[[{"code": "reserved_key", "key": "cmapi.net/tier"}]])


# --------------------------------------------------------------------------- identity


class RoleAccess(Api):
    role: str = Field(description="A Keycloak client role in the token", examples=["cmapi-requester"])
    permissions: list[str] = Field(description="Permissions the role grants", examples=[["namespaces:create", "objects:read"]])
    environments: list[str] | Literal["all"] = Field(description="Environments the role covers, or all", examples=["all"])


class Access(Api):
    roles: list[RoleAccess] = Field(description="Each held role with its permissions and environments")
    permissions: list[str] = Field(description="Every permission the caller holds somewhere", examples=[["objects:read"]])


class IdentityRecord(Api):
    sub: str | None = Field(description="Keycloak user ID", examples=["6f1c2a9e-4b7d-4e21-9c3a-0d8e5b7f2a14"])
    username: str = Field(description="preferred_username, or the client ID of a service", examples=["ola"])
    email: str | None = Field(description="Email from the token", examples=["ola@ephico2real.com"])
    given_name: str | None = Field(description="First name", examples=["Ola"])
    middle_name: str | None = Field(description="Middle name, from the cmapi-identity scope", examples=["A"])
    family_name: str | None = Field(description="Last name", examples=["Adeyemi"])
    employee_id: str | None = Field(description="Employee ID, from the cmapi-identity scope", examples=["1001"])
    kind: Literal["user", "service"] = Field(description="A person or a service-account client", examples=["user"])
    client_id: str | None = Field(default=None, description="azp of the token", examples=["cmapi-portal"])


class Me(Api):
    username: str = Field(description="Who is calling", examples=["ola"])
    kind: Literal["user", "service"] = Field(description="A person or a service-account client", examples=["user"])
    client: str = Field(description="The client the token was issued to", examples=["cmapi-portal"])
    roles: list[str] = Field(description="Client roles in the token", examples=[["cmapi-requester"]])
    groups: list[str] = Field(description="Keycloak group paths in the token", examples=[["/cmapi/app-cmapi-rbac-requester"]])
    identity: IdentityRecord = Field(description="The identity cmapi records for this caller")
    access: Access = Field(description="What the roles allow, and where")
    instance: str = Field(description="The instance answering", examples=["nonprod"])
    operator: bool = Field(description="Whether the caller is an operator somewhere: it holds namespaces:protect, so it may "
                                       "set the operator-only labels and annotations of metadata-keys.yaml "
                                       "(cmapi.net/protected). The portal shows the operator's controls from it; the API "
                                       "checks each write in its environment", examples=[False])
    operator_environments: list[str] | Literal["all"] = Field(description="Where the caller is an operator: the environments "
                                                              "of namespaces:protect, or all", examples=[[]])


class DirectoryUser(Api):
    username: str = Field(description="Username", examples=["ola"])
    email: str | None = Field(description="Email", examples=["ola@ephico2real.com"])
    name: str = Field(description="Display name", examples=["Ola A Adeyemi"])
    employee_id: str | None = Field(default=None, description="Employee ID; only for an operator (namespaces:protect)", examples=["1001"])


class DirectoryUsers(Api):
    items: list[DirectoryUser] = Field(description="Up to ten matches")


# --------------------------------------------------------------------------- requests


class ApprovalSlot(Api):
    group: str = Field(description="Approving group (token path identity.groupPath, by default /cmapi/app-cmapi-rbac-<group>)", examples=["approver-platform"])
    count: int = Field(description="Approvals needed from the group", examples=[1])
    reason: str = Field(description="Why this slot exists", examples=["Critical namespace pattern"])


class ApprovalEntry(Api):
    username: str = Field(description="Who approved", examples=["amy"])
    sub: str | None = Field(default=None, description="Approver's Keycloak user ID", examples=["7d2e..."])
    comment: str = Field(default="", description="Comment given with the approval", examples=["ok"])
    relayed_by: str | None = Field(default=None, description="Channel client that relayed the decision", examples=[None])
    at: datetime | None = Field(default=None, description="When", examples=["2026-11-05T10:00:00Z"])


class ApprovalRemaining(Api):
    group: str = Field(description="Group still needed", examples=["approver-platform"])
    needed: int = Field(description="Approvals still needed from it", examples=[1])


class ApprovalView(Api):
    rule: str = Field(description="The rule that applied", examples=["dev-create"])
    auto: str | None = Field(description="auto:<policy> or none-required when approved at plan time", examples=["auto:baseline-rnd-namespace"])
    auto_fallback: str | None = Field(description="The guard that stopped a matching policy", examples=[None])
    self_approval: bool = Field(default=False, description="Whether the requester may approve", examples=[True])
    timeout_hours: int = Field(default=24, description="Approval window", examples=[8])
    slots: list[ApprovalSlot] = Field(description="One slot per approving group")
    remaining: list[ApprovalRemaining] = Field(description="What is still needed")
    approvals: list[ApprovalEntry] = Field(description="Approvals recorded so far")
    reasons: list[str] = Field(description="Why approvals are needed", examples=[["Critical namespace pattern"]])


class CapacityView(Api):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="allow", serialize_by_alias=True)
    status: Literal["fits", "warn", "exceeded", "unknown"] = Field(description="The capacity check", examples=["fits"])
    fresh: bool = Field(default=True, description="Whether the data was fresh", examples=[True])
    binding_resource: str | None = Field(default=None, description="cpu or memory, whichever binds", examples=["memory"])


class PrView(Api):
    number: int = Field(description="PR number", examples=[12])
    url: str = Field(description="PR URL", examples=["https://git.example/cmapi/cluster-configs-nonprod/pulls/12"])
    branch: str = Field(description="Bot branch", examples=["cmapi/CRC/req-20261105-0001"])
    head: str = Field(description="PR head commit", examples=["0a1b2c3d"])


class RequestEvent(Api):
    at: datetime = Field(description="When", examples=["2026-11-05T10:00:00Z"])
    event: str = Field(description="Lifecycle event or note", examples=["pr_opened"])
    status: str | None = Field(description="Status after the event", examples=["pr_open"])
    by: str = Field(description="Actor", examples=["cmapi-bot"])
    note: str = Field(default="", description="Detail", examples=["cmapi/CRC/req-20261105-0001"])


class RequesterView(Api):
    requester: IdentityRecord = Field(description="The person or client the request is for")
    automated: bool = Field(description="Whether a service or automation account submitted it", examples=[False])
    submitted_by: str | None = Field(default=None, description="The caller, when it differs from the requester", examples=[None])
    submitted_by_client: str | None = Field(default=None, description="The service client that submitted", examples=[None])


class ChangeRequest(ClusterScoped):
    request_id: str = Field(description="Request ID", examples=["req-20261105-0001"])
    instance: str = Field(description="Instance that recorded it", examples=["nonprod"])
    namespace: str = Field(description="Target namespace", examples=["payments-dev"])
    env: str = Field(description="Environment", examples=["dev"])
    plugin: str = Field(description="Plugin that planned it", examples=["namespaces"])
    action: str = Field(description="create, update, delete (a namespace), adopt, patch (a merge patch of a ServiceAccount's "
                                    "metadata) or remove (a ServiceAccount or a grant leaves the namespace's folder)",
                        examples=["create"])
    reason: str | None = Field(description="Why the request was opened, when a plugin sets one", examples=["expiration:extend"])
    justification: str | None = Field(default=None, description="The requester's justification", examples=["Payments dev namespace"])
    status: ChangeStatus = Field(description="Lifecycle state", examples=["pending_approval"])
    plan_hash: str = Field(description="SHA-256 of the planned files; the PR must match it", examples=["9f2c..."])
    base_sha: str | None = Field(default=None, description="Git commit the plan was made against", examples=["0a1b2c3d"])
    approval: ApprovalView | None = Field(description="Approval requirement and ledger")
    requester: RequesterView = Field(description="Who asked")
    pr: PrView | None = Field(description="The bot PR, once open")
    merge_sha: str | None = Field(description="Merge commit, once merged", examples=["4e5f6a7b"])
    files: dict[str, str] = Field(description="Per file: added, changed, removed or unchanged", examples=[{"clusters/CRC/namespaces/payments-dev/namespace.yaml": "added"}])
    beyond_tier: BeyondTier | None = Field(default=None, description="The values beyond the tier and the approvals they add; null when the request has none")
    events: list[RequestEvent] = Field(description="Every state change, oldest first")
    created_at: datetime = Field(description="When it was submitted", examples=["2026-11-05T10:00:00Z"])
    updated_at: datetime = Field(description="Last change", examples=["2026-11-05T10:00:00Z"])
    links: dict[str, str] = Field(description="self, events, pr", examples=[{"self": "/api/v1/requests/req-20261105-0001"}])


class PageInfo(Api):
    limit: int = Field(description="Page size", examples=[50])
    total: int = Field(description="Rows matching the filters", examples=[120])
    from_: int = Field(alias="from", description="1-based index of the first row", examples=[1])
    to: int = Field(description="Index of the last row", examples=[50])
    next_cursor: str | None = Field(description="Cursor for the next page", examples=["eyJ..."])
    prev_cursor: str | None = Field(description="Cursor for the previous page", examples=[None])


class RequestPage(Api):
    items: list[ChangeRequest] = Field(description="One page of requests")
    page: PageInfo = Field(description="Paging")
    letters: dict[str, int] = Field(description="Rows per first letter of the namespace", examples=[{"P": 3}])


class RequestEvents(Api):
    request_id: str = Field(description="Request ID", examples=["req-20261105-0001"])
    status: ChangeStatus = Field(description="Current state", examples=["synced"])
    events: list[RequestEvent] = Field(description="Every event, oldest first")


class ApprovalStatus(Api):
    request_id: str = Field(description="Request ID", examples=["req-20261105-0001"])
    approved: bool = Field(description="Whether the request is approved or further along", examples=[True])
    status: ChangeStatus = Field(description="Current state", examples=["pr_open"])
    plan_hash: str = Field(description="The approved plan hash", examples=["9f2c..."])


class DecisionBody(RequestBody):
    comment: str = Field(default="", description="A comment; required for a rejection", examples=["sizing reviewed"])


# --------------------------------------------------------------------------- namespaces

# kind (container, pvc) -> part (min, defaultRequest, default, max) -> resource (cpu, memory, storage) -> quantity. The catalog
# decides which keys a request can send (tiers.yaml, overridable), so the model does not fix them.
LimitRangeValues = dict[str, dict[str, dict[str, str]]]
# No pvc item: storage LimitRanges are off unless tiers.yaml turns them on (#253), so the instances refuse one.
LIMIT_RANGE_EXAMPLE = {"container": {"default": {"cpu": "1", "memory": "1Gi"}, "max": {"cpu": "4", "memory": "8Gi"}}}


class BeyondTierKey(Api):
    key: str = Field(description="The key: a quota key, or limitRange.<kind>.<part>.<resource>", examples=["limitRange.container.max.cpu"])
    tier: str | None = Field(description="The value that the tier sets, or null when the tier sets none", examples=["2"])
    requested: str = Field(description="The value that the request asks for", examples=["4"])


class BeyondTier(Api):
    keys: list[BeyondTierKey] = Field(description="Each value of this request that differs from its tier and from the value that Git holds")
    approvals: list[ApprovalSlot] = Field(description="The approvals that the beyond-tier rules of approval-rules.yaml add for them, "
                                                      "on top of the environment's rule")


class MissingKey(Api):
    kind: Literal["label", "annotation"] = Field(description="Whether the key is a label or an annotation", examples=["label"])
    key: str = Field(description="A key that metadata-keys.yaml declares and the namespace lacks", examples=["cmapi.net/team"])
    required: bool = Field(description="Whether the rules require it: until a request adds it, each plan lists it as a finding",
                           examples=[True])
    value: str | None = Field(description="The only value a request may add for a key that cmapi fills in (value.from) or that "
                                          "starts the namespace name (namespacePrefix), as at create; null for a key whose "
                                          "value the requester chooses by its rule in GET /api/v1/metadata-keys",
                              examples=[None])


class AdoptBody(RequestBody):
    justification: str | None = Field(default=None, description="Why the namespace is adopted, which the approvers read",
                                      examples=["Bring the team's namespace under cmapi"])
    labels: dict[str, str] | None = Field(
        default=None, description="Labels that the live namespace lacks, to add at the adoption (#739). Each is checked by "
                                  "the rules of a create (GET /api/v1/metadata-keys): a key that cmapi fills in or that "
                                  "starts the name only with its `value` in `missingKeys`. A key that the namespace already "
                                  "has is 422 `adoption-key-held`: the adoption keeps every key it finds as it is. Each "
                                  "required key added drops its `missing-required-key` finding. Leave it out to add none",
        examples=[{"cmapi.net/team": "payments"}])
    annotations: dict[str, str] | None = Field(
        default=None, description="Annotations that the live namespace lacks, to add at the adoption, by the same rules as "
                                  "`labels`",
        examples=[None])


AdoptionState = Literal["candidate", "skipped", "managed", "excluded", "unlabelled"]


class AdoptionStanding(Api):
    name: str = Field(description="The namespace", examples=["abc-rnd"])
    state: AdoptionState = Field(description="candidate: it can be adopted. skipped: it carries the opt-in label and a rule "
                                             "stops it. managed, excluded, unlabelled: never adopted", examples=["candidate"])
    rule: str | None = Field(description="What stops it: excluded, terminating, managed, tracked-elsewhere or not-labelled; "
                                         "null for a candidate", examples=[None])
    detail: str = Field(description="The rule in words, empty for a candidate", examples=[""])
    labelled: bool = Field(description="Whether it carries the opt-in label of adoption.yaml (cmapi.net/adopt: \"true\")",
                           examples=[True])
    recognised: list[str] = Field(description="Each adoptionLabels key and value it carries: made by another tool",
                                  examples=[["company.net/provisioner=cluster-configs"]])
    application: str | None = Field(description="The Argo CD Application that tracks it, when another one does",
                                    examples=[None])
    missing_keys: list[MissingKey] | None = Field(
        default=None, description="For a candidate: each declared label and annotation it lacks, which the adoption may add "
                                  "(`labels` and `annotations` of `:adopt`), required ones first. Null for a namespace that is "
                                  "not a candidate", examples=[[{"kind": "label", "key": "cmapi.net/team", "required": True,
                                                                 "value": None}]])


class AdoptionList(Api):
    # Each list of one cluster names it at the top, so an empty page still says which cluster it read (docs/02, "API
    # contract": "every body carries clusterId"; #1037). A plain string, as ListPage's: no cluster ID's form is checked.
    cluster_id: str = Field(description="The cluster that was read", examples=["CRC"])
    items: list[AdoptionStanding] = Field(description="The namespaces, by name")
    total: int = Field(description="How many items there are", examples=[1])
    label: str = Field(description="The opt-in label that a namespace carries to be adopted, with the value \"true\"",
                       examples=["cmapi.net/adopt"])


class AdoptionScanBody(RequestBody):
    namespaces: list[DnsLabel] | None = Field(default=None, max_length=200,
                                              description="Only these candidates, by name. Left out: every candidate of the "
                                                          "cluster, by name. A name that is not a candidate is listed with its "
                                                          "refusal, `namespace-not-adoptable` and its `rule`",
                                              examples=[["abc-rnd"]])
    justification: str | None = Field(default=None, description="Why the namespaces are adopted: each request carries it",
                                      examples=["Bring the platform team's namespaces under cmapi"])


class AdoptionScanProblem(Api):
    code: str = Field(description="The problem code that `POST .../namespaces/{ns}:adopt` would answer", examples=["namespace-not-adoptable"])
    detail: str = Field(description="Its detail", examples=["abc-rnd is not a candidate for adoption: it is managed"])


class AdoptionScanItem(Api):
    namespace: str = Field(description="The namespace", examples=["abc-rnd"])
    outcome: Literal["planned", "requested", "refused"] = Field(
        description="`planned`: the dry run's plan, nothing opened. `requested`: its adoption request is open (or was, for a "
                    "scan sent again with the same Idempotency-Key). `refused`: the plan was refused, and `problem` says why",
        examples=["planned"])
    request_id: str | None = Field(description="The adoption request, when one is open", examples=[None])
    status: str | None = Field(description="That request's status", examples=[None])
    plan_hash: str | None = Field(description="The plan's hash, as the dry run of `:adopt` gives it", examples=["9f2c..."])
    findings: int | None = Field(description="How many findings the plan has: each difference from the instance's rules, which "
                                             "the adoption keeps and reports", examples=[2])
    approval: ApprovalView | None = Field(description="The approval that the adoption needs", examples=[None])
    problem: AdoptionScanProblem | None = Field(description="Why it was refused; null otherwise", examples=[None])


class AdoptionScanView(Api):
    cluster_id: str = Field(description="The cluster scanned", examples=["CRC"])
    dry_run: bool = Field(description="True when nothing was opened: the default", examples=[True])
    candidates: int = Field(description="The candidates of the cluster, or the names asked for", examples=[3])
    items: list[AdoptionScanItem] = Field(description="Each namespace planned in this call, by name")
    not_scanned: list[str] = Field(description="The candidates past the most that one call plans (25): send them in `namespaces` "
                                               "in another call", examples=[[]])


class NamespaceCreate(RequestBody):
    namespace: DnsLabel = Field(description="Namespace name: DNS-1123, not reserved", examples=["payments-dev"])
    tier: str = Field(default="small", description="A tier from the catalog, or custom", examples=["small"])
    quota: dict[str, str] | None = Field(default=None, description="Custom tier only: each sizable quota key, and any overridable quota key of GET /tiers. An overridable value that differs from the tier needs the beyond-tier approval", examples=[None])
    limit_range: LimitRangeValues | None = Field(default=None, description="Container and PVC limits that differ from the custom tier, custom tier only. A pvc value is taken only where storageLimitRange.enabled of GET /tiers is true, and is refused with storage-limits-off elsewhere. Each key is one of `overridable` of GET /tiers, without its limitRange. prefix. A key that is left out keeps the tier's value. Each value that differs from the tier needs the beyond-tier approval", examples=[LIMIT_RANGE_EXAMPLE])
    labels: dict[str, str] = Field(default_factory=dict, description="Governed and team labels", examples=[{"cmapi.net/team": "payments"}])
    annotations: dict[str, str] = Field(default_factory=dict, description="Governed and team annotations", examples=[{"cmapi.net/team-dl": "payments-team@ephico2real.com"}])
    expires_at: date | None = Field(default=None, description="Optional expiry; never in prod", examples=["2026-12-15"])
    placement_id: str | None = Field(default=None, description="The `placementId` of POST /api/v1/capacity:place: its hold "
                                                               "becomes this request's own. The placement must be active and "
                                                               "made for the path's cluster, its environment and the "
                                                               "team label named by metadata-keys.yaml `teamKey` "
                                                               "(`cmapi.net/team` by default)", examples=[None])
    on_behalf_of: str | None = Field(default=None, description="Username or employee ID, for services and automation", examples=[None])
    justification: str | None = Field(default=None, description="Why the namespace is needed", examples=["Payments service dev namespace"])


class NamespacePatch(RequestBody):
    tier: str | None = Field(default=None, description="New tier", examples=["large"])
    quota: dict[str, str] | None = Field(default=None, description="Custom quota values. On a namespace that is already on the custom tier, they are merged over its values in Git, key by key", examples=[None])
    limit_range: LimitRangeValues | None = Field(default=None, description="Custom container and PVC limits, custom tier only (a pvc value only where storageLimitRange.enabled of GET /tiers is true), merged over the namespace's values in Git, key by key. Send the tier's value to remove an override", examples=[LIMIT_RANGE_EXAMPLE])
    labels: dict[str, str | None] | None = Field(default=None, description="Merge patch; null removes a key", examples=[{"cmapi.net/cost-center": "cc-4410"}])
    annotations: dict[str, str | None] | None = Field(default=None, description="Merge patch; null removes a key", examples=[None])
    on_behalf_of: str | None = Field(default=None, description="Username or employee ID, for services and automation", examples=[None])
    justification: str | None = Field(default=None, description="Why", examples=["More capacity for the batch"])


class MetadataValue(Api):
    value: str = Field(description="The value that the namespace will carry", examples=["abc"])
    source: str = Field(description="Where it came from: request (the body sent it); namespace, environment, cluster or "
                                    "instance (cmapi filled it in from the request's target, value.from of "
                                    "metadata-keys.yaml); or default:<key> (copied from that key, default.from)",
                        examples=["request"])


class PlanMetadata(Api):
    namespace: str = Field(description="The namespace name", examples=["abc-payments-dev"])
    labels: dict[str, MetadataValue] = Field(description="Each label that the request sets or that cmapi fills in, with "
                                                         "its source. cmapi's own system labels are not listed",
                                             examples=[{"cmapi.net/team": {"value": "payments", "source": "request"}}])
    annotations: dict[str, MetadataValue] = Field(description="Each annotation that the request sets or that cmapi fills "
                                                              "in, with its source",
                                                  examples=[{}])


class MetadataChange(Api):
    before: str | None = Field(description="The value that Git holds; null when the change adds the key", examples=["1"])
    after: str | None = Field(description="The value after the change; null when the change removes the key", examples=["2"])
    source: str = Field(description="request (the body sent the key), or the value.from target that cmapi filled it in from: "
                                    "namespace, environment, cluster or instance", examples=["request"])


class PlanMetadataDiff(Api):
    labels: dict[str, MetadataChange] = Field(
        description="Each label whose value the change moves, by key: only effective changes, and only the keys that a "
                    "request may name or that cmapi fills in (cmapi's own system labels are not listed)",
        examples=[{"cmapi.net/cost-center": {"before": "cc-4410", "after": None, "source": "request"}}])
    annotations: dict[str, MetadataChange] = Field(
        description="Each annotation whose value the change moves, by key, in the same form",
        examples=[{"runbook.ephico2real.com/url": {"before": None, "after": "https://wiki.ephico2real.com/payments/runbook",
                                                   "source": "request"}}])


UsageVerdict = Literal["quota-tight", "idle", "quota-oversized", "requests-oversized", "right-sized", "insufficient-data"]


class UsageFigures(Api):
    now: int | None = Field(description="Usage now, in the unit of `units`; null unless `state` is ok", examples=[6100])
    # The alias is the name: to_camel would write avg7D.
    avg7d: int | None = Field(alias="avg7d", description="The average over the last 7 days", examples=[5400])
    p95: int | None = Field(description="The 95th percentile over the last 14 days", examples=[8200])
    peak: int | None = Field(description="The highest 5-minute sample over the last 14 days", examples=[9600])
    quota: int | None = Field(description="The hard limit now (requests.cpu or requests.memory); null when it has none",
                              examples=[16000])
    new_quota: int | None = Field(description="The hard limit the change plans", examples=[32000])
    new_over_peak: float | None = Field(description="The planned hard limit over the 14-day peak; null without a peak",
                                        examples=[3.33])


class PlanUsage(Api):
    state: Literal["ok", "insufficient-data", "unavailable"] = Field(
        description="`ok`, the figures can be judged by. `insufficient-data`: no usage source is configured, or Thanos has too "
                    "few samples (under 80% of the 14-day window's 5-minute steps), and the figures are null. "
                    "`unavailable`: Thanos did not answer in 10 seconds; the change needs a platform approval (docs/01)",
        examples=["ok"])
    reason: str | None = Field(description="Why the state is not ok, in a sentence; null when it is", examples=[None])
    window: Literal["14d"] = Field(description="The window of p95 and peak", examples=["14d"])
    coverage: float | None = Field(description="The share of the window's 4,032 five-minute steps with a running-pod sample",
                                   examples=[0.98])
    # A string, as the plan's routes dump the view without JSON mode (plugins/namespaces/router.py).
    evaluated_at: str | None = Field(description="The one instant every query used, RFC 3339; null when nothing was read",
                                     examples=["2026-11-25T10:00:00+00:00"])
    units: dict[str, str] = Field(description="The unit of each resource's figures", examples=[{"cpu": "millicores",
                                                                                              "memory": "bytes"}])
    cpu: UsageFigures = Field(description="CPU, in millicores")
    memory: UsageFigures = Field(description="Memory, in bytes")


class SuppliedMetadata(Api):
    labels: dict[str, str] = Field(description="Each label that the request adds, by key", examples=[{"cmapi.net/team": "payments"}])
    annotations: dict[str, str] = Field(description="Each annotation that the request adds, by key", examples=[{}])


class AdoptedObject(Api):
    kind: Literal["Namespace", "ResourceQuota", "LimitRange"] = Field(description="The object's kind", examples=["ResourceQuota"])
    name: str = Field(description="The object's name", examples=["abc-rnd-quota"])
    uid: str = Field(description="The object's uid as the plan read it: a namespace made again has another, and the "
                                 "request then fails with adoption-plan-stale", examples=["0f3c2b1a-7d6e-4c5b-9a8f-1e2d3c4b5a69"])
    resource_version: str = Field(description="Its resourceVersion as the plan read it: any change after the plan fails the "
                                              "request with adoption-plan-stale", examples=["48211"])


class AdoptionKey(Api):
    kind: Literal["label", "annotation"] = Field(description="Whether the key is a label or an annotation", examples=["label"])
    key: str = Field(description="A key under a skip prefix of adoption.yaml", examples=["pod-security.kubernetes.io/enforce"])
    kept: bool = Field(description="True: written to Git as it is, because leaving it out could remove it from the cluster on "
                                   "the first sync. False: left out of Git, which changes nothing on the cluster",
                       examples=[False])
    managers: list[str] = Field(description="The field managers that own it on the live object (metadata.managedFields)",
                                examples=[["pod-security-admission-label-synchronization-controller"]])
    why: str = Field(description="Why it is kept or left out, in words",
                     examples=["none of its managers is kubectl-client-side-apply, whose fields Argo CD's client-side apply "
                               "migration takes over, so it stays on the cluster"])


class PlanAdoption(Api):
    objects: list[AdoptedObject] = Field(description="Each object that the plan read and adopts: the Namespace, each "
                                                     "ResourceQuota and each LimitRange. cmapi reads them again when the "
                                                     "request is approved, when the bot opens the pull request and in its "
                                                     "check; a difference fails the request")
    label: str = Field(description="The opt-in label. It stays on the namespace after the adoption and is then ignored; "
                                   "removing it before the merge cancels the request", examples=["cmapi.net/adopt"])
    recognised: list[str] = Field(description="Each adoptionLabels key and value of metadata-keys.yaml that the namespace "
                                              "carries: made by another tool", examples=[["company.net/provisioner=cluster-configs"]])
    keys: list[AdoptionKey] = Field(description="Each label and annotation under a skip prefix, and whether it is kept")
    not_adopted: dict[str, int | None] = Field(description="How many objects of the other kinds the namespace has, which stay "
                                                           "unmanaged; null when they could not be counted",
                                               examples=[{"ServiceAccount": 2, "RoleBinding": 1}])
    snapshot_hash: str = Field(description="SHA-256 of the objects as read: the base of the policy checks at plan time and in "
                                           "the pull request's check, which never take it from the pull request",
                               examples=["5d1f0c9e2b7a4c3d8e6f1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d"])
    supplied: SuppliedMetadata = Field(description="The labels and annotations that the request adds to the namespace (#739), "
                                                 "which it lacked: empty maps when it adds none")
    missing_keys: list[MissingKey] = Field(description="Each declared key that the adopted namespace will still lack, which "
                                                       "a later change request can add, required ones first",
                                           examples=[[]])


class PlanView(Api):
    changes: dict[str, str] = Field(description="Per changed file: added, changed or removed", examples=[{"clusters/CRC/namespaces/payments-dev/namespace.yaml": "added"}])
    plan_hash: str = Field(description="SHA-256 of the planned files", examples=["9f2c..."])
    # An entity tag is opaque (RFC 9110, 8.8.3.1): say how to use it, never what it is made of (#565).
    etag: str | None = Field(description="The entity tag of the namespace that the plan was made against, as `GET "
                                         ".../namespaces/{ns}` gives it. On a change it is the one that `If-Match` "
                                         "matched: send the same `If-Match` when you submit the change. A list of tags "
                                         "passes when one of them is this one; `*` is 428 `precondition-required`, and a "
                                         "weak tag (`W/\"...\"`) never matches. A create takes no `If-Match`, so ignore "
                                         "it there. Compare it; never parse it",
                             examples=["3f9a1c0b7e2d4a68"])
    requester: RequesterView = Field(description="Who the request would be for")
    capacity: CapacityView = Field(description="The capacity check")
    approval: ApprovalView = Field(description="The approval that would apply")
    files: dict[str, str] = Field(description="Rendered content of each changed file", examples=[{"clusters/CRC/namespaces/payments-dev/namespace.yaml": "apiVersion: v1\nkind: Namespace\n..."}])
    findings: list[dict[str, Any]] = Field(default_factory=list, description="Validator warnings", examples=[[]])
    beyond_tier: BeyondTier | None = Field(default=None, description="The values beyond the tier and the approvals they add; null when the request has none")
    metadata: PlanMetadata | None = Field(default=None, description="On a create: the final labels and annotations, each "
                                                                     "with its source (#479). Null on other writes")
    metadata_diff: PlanMetadataDiff | None = Field(
        default=None, description="On a change of an existing namespace (PATCH and the expiry calls): each label and "
                                  "annotation that it moves, before and after, with its source (#481). Empty maps when it "
                                  "moves none. Null on a create, whose `metadata` lists every key")
    usage: PlanUsage | None = Field(
        default=None, description="On a change of an existing namespace's quota: its live usage over the last 14 days, read "
                                  "from Thanos for this plan and cached 10 minutes (#310). Null on a create and on a change "
                                  "that leaves the quota as it is")
    adoption: PlanAdoption | None = Field(default=None, description="On an adoption: the objects it read, the keys under a "
                                                                    "skip prefix, and what stays unmanaged (story #26). Null "
                                                                    "on other writes")


SyncState = Literal["in-sync", "pending", "drift", "unknown"]


class OpenRequestRef(Api):
    request_id: str = Field(description="The request that holds the namespace", examples=["req-20261120-0007"])
    status: ChangeStatus = Field(description="Its lifecycle state: merged means that Git has the change and the cluster "
                                             "may not have it yet", examples=["pending_approval"])


class DriftedKey(Api):
    kind: Literal["label", "annotation"] = Field(description="Whether the key is a label or an annotation", examples=["label"])
    key: str = Field(description="The key", examples=["cmapi.net/cost-center"])
    git: str | None = Field(description="Its value in Git; null when Git does not hold it", examples=["cc-4410"])
    live: str | None = Field(description="Its value on the cluster; null when the live namespace does not carry it",
                             examples=["cc-9999"])


class NamespaceSync(Api):
    state: SyncState = Field(
        description="pending: an open request holds the namespace (openRequest), also once Git is merged and the cluster "
                    "does not have it yet. drift: no request is open and a governed, extra or operator-only key differs "
                    "between Git and the cluster (driftedKeys), or the cluster does not have the namespace. in-sync: they are the same. unknown: cmapi cannot compare, "
                    "because the cluster's watch is not fresh, or because the read holds no Git (the list)",
        examples=["drift"])
    open_request: OpenRequestRef | None = Field(description="The open request that holds the namespace, or null",
                                                examples=[None])
    drifted_keys: list[DriftedKey] = Field(
        description="Each governed, extra or operator-only key whose value differs between Git and the cluster, leaving out "
                    "the keys that only the cluster writes (liveOnlyKeys of metadata-keys.yaml). Empty when cmapi cannot "
                    "compare",
        examples=[[{"kind": "label", "key": "cmapi.net/cost-center", "git": "cc-4410", "live": "cc-9999"}]])


class KeyEdit(Api):
    """x-cmapi-edit of one key (#481 design section 3): how it may change on an existing namespace."""
    mode: Literal["fixed", "automatic", "required", "optional"] = Field(
        description="fixed (kept as Git holds it), automatic (filled in by cmapi), required (changed, never removed) or optional",
        examples=["fixed"])
    reason: str | None = Field(description="What a person sees beside the key; null for none", examples=["Managed by cmapi."])
    sensitive: bool = Field(description="A change of it adds one approval (sensitiveKeys)", examples=[False])
    removable: bool = Field(default=False, description="A key that no rule admits: a change may remove it (null) and never set "
                                                       "or change it (#492 M2)", examples=[False])


class GitKeyEdits(Api):
    labels: dict[str, KeyEdit] = Field(description="Each undeclared or operator-only label of Git, by key",
                                       examples=[{"cmapi.net/managed": {"mode": "fixed", "reason": "Managed by cmapi.",
                                                                        "sensitive": False, "removable": False}}])
    annotations: dict[str, KeyEdit] = Field(description="Each undeclared or operator-only annotation of Git, by key",
                                            examples=[{}])


class GitMetadata(Api):
    labels: dict[str, str] = Field(description="The labels of namespace.yaml in Git", examples=[{"cmapi.net/team": "payments"}])
    annotations: dict[str, str] = Field(description="The annotations of namespace.yaml in Git",
                                        examples=[{"cmapi.net/team-dl": "payments-team@ephico2real.com"}])
    edits: GitKeyEdits = Field(description="x-cmapi-edit of each undeclared or operator-only key that Git holds "
                                           "(other declared keys' are in GET /api/v1/metadata-keys); operator-only reasons name "
                                           "the cluster's environment. A system, reserved or adoption "
                                           "key is fixed, a key that allowOther admits is optional, and a key that no rule admits "
                                           "is fixed and removable (#484)")
    missing_keys: list[MissingKey] = Field(description="Each declared key that Git lacks and a change request can add, required "
                                                       "ones first, with the only value it may take where cmapi fills it in "
                                                       "or the name starts with it (#732, #739): what an adopted namespace "
                                                       "lacks", examples=[[]])


class NamespaceView(ClusterScoped):
    name: str = Field(description="Namespace name", examples=["payments-dev"])
    env: str | None = Field(description="Environment label", examples=["dev"])
    team: str | None = Field(description="The team: the label that metadata-keys.yaml names in `teamKey`, "
                                         "`cmapi.net/team` by default", examples=["payments"])
    tier: str | None = Field(description="cmapi.net/tier", examples=["small"])
    labels: dict[str, str] = Field(description="Labels", examples=[{"cmapi.net/team": "payments"}])
    annotations: dict[str, str] = Field(description="Annotations", examples=[{"cmapi.net/team-dl": "payments-team@ephico2real.com"}])
    managed: bool = Field(description="Whether cmapi manages it", examples=[True])
    expires_at: str | None = Field(description="cmapi.net/expires-at", examples=[None])
    etag: str | None = Field(description="The namespace's entity tag: the `ETag` header without its quotes. Send it back "
                                         "unchanged, in double quotes, as `If-Match` on a change or a delete. A list of "
                                         "tags passes when one of them is this one; another value is 412 "
                                         "`precondition-failed`, except on an Idempotency-Key replay, which returns the "
                                         "original request in its current state. A weak tag (`W/\"...\"`) never "
                                         "matches, and `*` is 428 `precondition-required`, on a replay too. It changes "
                                         "when the `.yaml` files directly in the namespace's folder in Git change. "
                                         "Compare it; never parse it. Null on the list, which reads no Git",
                             examples=["3f9a1c0b7e2d4a68"])
    open_request: str | None = Field(description="Request holding the namespace lock", examples=[None])
    protected: bool | None = Field(default=None, description="Whether cmapi refuses a delete request for it (422 "
                                   "namespace-protected): its labels in Git, which a delete checks, match protected.labels of "
                                   "approval-rules.yaml. Null on the list, which reads no Git", examples=[False])
    protected_by: list[str] | None = Field(default=None, description="The entries of protected.labels that its labels in Git "
                                           "match, such as cmapi.net/protected=true. Null on the list", examples=[[]])
    mnemonic: str | None = Field(description="The value of the key that starts the namespace name "
                                 "(namespacePrefix of metadata-keys.yaml), from the live labels; null when no key has "
                                 "namespacePrefix or the namespace does not carry it", examples=[None])
    git: GitMetadata | None = Field(description="Its labels and annotations in Git, from the same read as its "
                                    "etag (the desired state; `labels` and `annotations` are the live ones). Null on the "
                                    "list, which reads no Git, and when Git holds no folder for it")
    sync: NamespaceSync = Field(description="Git against the cluster: the state, the request that holds "
                                       "the namespace and the keys that differ (#481)")


class NamespaceFacets(Api):
    mnemonics: dict[str, int] = Field(description="The namespaces of each mnemonic on the cluster, over the current filters "
                                                  "but `mnemonic`, so each chip keeps its count", examples=[{"abc": 3}])


class NamespaceList(Api):
    # Named at the top as well as in each item, so an empty page still says which cluster it read (#1037; see AdoptionList).
    cluster_id: str = Field(description="The cluster that was read", examples=["CRC"])
    items: list[NamespaceView] = Field(description="Managed namespaces on the cluster: all of them by name with no "
                                                   "parameter, or the first `limit` matches, best match first")
    total: int = Field(description="The namespaces that match the filters, before `limit`", examples=[3])
    facets: NamespaceFacets = Field(description="Counts for filter chips")


# --------------------------------------------------------------------------- quotas


class QuotaRowProblem(Api):
    code: str = Field(description="`quantity-unreadable`: cmapi cannot read a quantity of requests.cpu, requests.memory, pods, "
                                  "cpu or memory of the ResourceQuota that `detail` names: it does not parse, or is above "
                                  "2^63-1. `used` leaves that key out. When cmapi reads no hard value of CPU or memory of "
                                  "an unscoped quota, `detail` names the resources that capacity counts at the namespace's "
                                  "live requests (`status.used`), and those it cannot count yet. `tier-unknown`, "
                                  "`tier-not-offered` or `environment-not-served`: the catalog cannot resolve the namespace's "
                                  "live tier label in this cluster's environment. A change of the namespace checks the tier "
                                  "that Git holds", examples=["tier-unknown"])
    detail: str = Field(description="What, in a sentence", examples=["No tier named retired"])


class QuotaRow(Api):
    name: str = Field(description="Namespace", examples=["payments-dev"])
    cluster_id: str = Field(description="Cluster", examples=["CRC"])
    env: str | None = Field(description="Environment", examples=["dev"])
    team: str | None = Field(description="Team", examples=["payments"])
    app: str | None = Field(default=None, description="cmapi.net/app", examples=[None])
    tier: str | None = Field(description="Tier", examples=["small"])
    cpu: list[str | None] = Field(description="[used, hard] requests.cpu", examples=[["0", "8"]])
    memory: list[str | None] = Field(description="[used, hard] requests.memory", examples=[["0", "16Gi"]])
    pods: list[str | None] = Field(description="[used, hard] pods", examples=[["0", "50"]])
    used: float = Field(description="Highest used/hard ratio of the three, over the keys with a positive hard that cmapi "
                                    "reads; 0 when there is none", examples=[0.0])
    expires_at: str | None = Field(description="cmapi.net/expires-at", examples=[None])
    tier_hash: str | None = Field(description="Catalog hash the quota was rendered from", examples=["dec3e603bf8d"])
    tier_outdated: bool = Field(description="The catalog changed since it was rendered", examples=[False])
    open_request: str | None = Field(default=None, description="Request holding the namespace", examples=[None])
    verdict: UsageVerdict = Field(
        description="The usage verdict of the latest daily sweep (docs/03, \"Verdicts\"): its worst risk, else its largest "
                    "waste, else `right-sized`. `insufficient-data` when the sweep could not judge it, when no sweep has run "
                    "yet, or when the instance has no usage source; `verdictReason` says which",
        examples=["insufficient-data"])
    verdict_kind: Literal["ok", "info", "waste", "risk"] = Field(description="What the verdict is: `risk`, `waste`, `ok` or "
                                                                             "`info` (insufficient data)", examples=["info"])
    verdict_resources: list[Literal["cpu", "memory"]] = Field(
        description="The resources the verdict holds for, CPU first; empty when no sweep judged the namespace",
        examples=[[]])
    verdict_reason: str = Field(description="Why, in a sentence, with the numbers and the threshold",
                                examples=["No usage source is configured on this instance (capacity.yaml usage.source is "
                                          "none), so there is no 14-day usage."])
    verdict_day: date | None = Field(description="The UTC day of the sweep that made the verdict; null when none did. A missed "
                                                 "sweep leaves the previous day's verdict", examples=[None])
    verdict_shadow_until: date | None = Field(
        default=None, description="While the cluster's usage verdicts are in their shadow period (analysis.yaml `shadowDays`, 30 "
                                  "days from its first sweep by default; docs/03) and the caller is not a platform lead "
                                  "(`reports:read`), the day it ends: the verdict is then `insufficient-data` and "
                                  "`verdictReason` says so. Null otherwise", examples=[None])
    # Left out when empty, as Kubernetes leaves out an empty optional list (`omitempty`), so a row that cmapi reads in full is
    # what it was before #1159.
    problems: list[QuotaRowProblem] = Field(
        default_factory=list, exclude_if=lambda v: not v,
        description="What cmapi could not read of this namespace (#1159, #1167). The row is still listed, with what cmapi did "
                    "read; one such namespace never fails the list. Present only when there is one",
        examples=[[{"code": "tier-unknown", "detail": "No tier named retired"}]])


class QuotaPage(Api):
    items: list[QuotaRow] = Field(description="One page")
    page: PageInfo = Field(description="Paging")
    letters: dict[str, int] = Field(description="Rows per first letter", examples=[{"P": 3}])
    facets: dict[str, int] = Field(description="Attention counts over the filters, each the count that `state` with its name "
                                               "lists: `quota-tight`, `near-limit` (a use of 80% or more), `oversized` "
                                               "(`quota-oversized` or `requests-oversized`), `idle`, `tier-outdated`, "
                                               "`open-request`, and `needs-attention`: the rows whose severity is 1 or more "
                                               "(`sort=severity`)",
                                   examples=[{"quota-tight": 0, "near-limit": 0, "oversized": 0, "idle": 0, "tier-outdated": 0,
                                              "open-request": 0, "needs-attention": 0}])


# --------------------------------------------------------------------------- expirations

ExpiryState = Literal["permanent", "active", "expiring", "grace", "pending_delete"]


class ExpirationRow(Api):
    name: str = Field(description="Namespace", examples=["sprint-dev"])
    cluster_id: str = Field(description="Cluster", examples=["CRC"])
    env: str | None = Field(description="Environment (`cmapi.net/env`)", examples=["dev"])
    team: str | None = Field(description="Team from the label named by metadata-keys.yaml `teamKey` (`cmapi.net/team` by "
                                         "default)", examples=["payments"])
    app: str | None = Field(default=None, description="`cmapi.net/app`", examples=[None])
    created: date | None = Field(description="The day the namespace was created on the cluster (its creationTimestamp), UTC",
                                 examples=["2026-10-01"])
    expires_at: str | None = Field(description="`cmapi.net/expires-at` as the cluster has it; null for a permanent namespace",
                                   examples=["2026-12-15"])
    days_left: int | None = Field(description="Days from `today` of the page to the expiry date: 0 on the date, negative after it; "
                                              "null when the namespace is permanent", examples=[29])
    state: ExpiryState = Field(description="`permanent` (no date), `active` (further away than the first notice), `expiring` "
                                           "(within the first notice, before the date), `grace` (from the date for graceDays; it still "
                                           "runs and can be extended) or `pending_delete` (grace is over)", examples=["active"])
    grace_ends: date | None = Field(description="The first day after grace: from this day the namespace is `pending_delete`. "
                                                "Null when it is permanent", examples=["2026-12-22"])
    lifetime_days: int | None = Field(description="Days from `created` to the expiry date; null when either is not known",
                                      examples=[75])
    notices_sent: int = Field(description="The expiry notices recorded for this date (of 14, 7 and 1 days before), from the "
                                          "database", examples=[0])
    open_request: str | None = Field(default=None, description="The request that holds the namespace; while it is open, another "
                                                               "change is refused with 409 change-pending", examples=[None])
    actions: list[Literal["extend", "set", "makePermanent"]] = Field(
        description="The expiry writes this namespace takes (#479): `extend` and `makePermanent` with a date, `set` without one. "
                    "Where expiration is off in its environment, only `makePermanent`, for a date kept from before",
        examples=[["extend", "makePermanent"]])


class ExpirationRulesView(Api):
    max_extension_days: int = Field(description="The most days that one extension adds, and how far out a first date can be set",
                                    examples=[30])
    max_lifetime_days: int = Field(description="Days from creation past which a date adds an approval from approver-platform",
                                   examples=[180])
    notify_days_before: list[int] = Field(description="When the notices go out, in days before the date", examples=[[14, 7, 1]])
    grace_days: int = Field(description="Days from the date during which the namespace still runs", examples=[7])


class ExpirationPage(Api):
    items: list[ExpirationRow] = Field(description="One page")
    page: PageInfo = Field(description="Paging")
    letters: dict[str, int] = Field(description="Rows per first letter", examples=[{"S": 1}])
    facets: dict[str, int] = Field(description="Rows in each state, and `attention` (expiring, grace and pending_delete), over the "
                                               "other filters", examples=[{"attention": 0, "active": 1, "permanent": 2}])
    rules: dict[str, ExpirationRulesView] = Field(description="The expiration rules of each environment in the caller's scope where "
                                                              "a namespace can expire (config/expiration.yaml). Empty on an instance "
                                                              "where none can, such as prod")
    today: date = Field(description="The day that `daysLeft` and `state` are counted from: the day the API plans an extension "
                                    "from, and the day the daily expiry check counts from. Today's date in UTC, whatever the "
                                    "server's time zone",
                        examples=["2026-11-16"])


# --------------------------------------------------------------------------- one namespace's sub-resources (stories #22, #25)
# GET, PUT and PATCH of .../namespaces/{ns}/quota, /limitrange and /metadata, and GET .../expiration (docs/02, the endpoint
# catalog). Each read gives the namespace's `etag`, the ETag of its folder in Git that a write sends as If-Match; each write
# is a namespace change request (core/pipeline.py, plan_namespace).

SIZES_EXAMPLE = {"requests.cpu": "4", "requests.memory": "8Gi", "pods": "20"}
# A JSON Merge Patch of the limits (RFC 7396): a value sets an override, null removes it.
LimitRangePatchValues = dict[str, dict[str, dict[str, str | None]]]
MetadataOwner = Literal["system", "operator", "reserved", "governed", "team", "disallowed", "unmanaged"]


class QuotaPut(RequestBody):
    hard: dict[str, str] = Field(
        description="Every sizable key of GET /api/v1/tiers (`sizable`) and no other, each a Kubernetes quantity. Values equal to "
                    "a named tier of the namespace's environment move it to that tier; others put it on the custom tier, within "
                    "its bounds and steps. A custom namespace with approved values beyond its tier stays custom. A key left "
                    "out is 422 `custom-quota-required`, another key `quota-key-not-sizable`",
        examples=[SIZES_EXAMPLE])
    on_behalf_of: str | None = Field(default=None, description="Username or employee ID, for services and automation", examples=[None])
    justification: str | None = Field(default=None, description="Why", examples=["More capacity for the batch"])


class QuotaPatch(RequestBody):
    hard: dict[str, str] = Field(
        description="Sizable keys of GET /api/v1/tiers (`sizable`) to change, merged over the values of the quota that Git holds "
                    "(JSON Merge Patch, RFC 7396). A key left out keeps its value. null is refused: every sizable key stays "
                    "bounded. The result decides the tier as PUT does",
        examples=[{"requests.cpu": "6"}])
    on_behalf_of: str | None = Field(default=None, description="Username or employee ID, for services and automation", examples=[None])
    justification: str | None = Field(default=None, description="Why", examples=["More capacity for the batch"])


class LiveQuota(Api):
    hard: dict[str, str] = Field(description="`spec.hard` of the object on the cluster", examples=[{"pods": "50",
                                 "requests.cpu": "8", "requests.memory": "16Gi"}])
    used: dict[str, str] = Field(description="`status.used` of the object on the cluster: what the pods request now, not what "
                                             "they consume", examples=[{"pods": "3", "requests.cpu": "750m"}])
    fresh: bool = Field(description="Whether the cluster's watch of ResourceQuotas is fresh; when false the values may be old",
                        examples=[True])


class QuotaObject(Api):
    name: str = Field(description="The ResourceQuota's name", examples=["payments-dev-quota"])
    hard: dict[str, str] = Field(description="Its `spec.hard` in Git", examples=[{"pods": "50", "requests.cpu": "8"}])
    scoped: bool = Field(description="Whether it has `scopes` or a `scopeSelector`, so it bounds only some pods",
                         examples=[False])


class QuotaView(ClusterScoped):
    namespace: str = Field(description="The namespace", examples=["payments-dev"])
    env: str | None = Field(description="The cluster's environment", examples=["dev"])
    tier: str | None = Field(description="The tier that Git's Namespace names (`cmapi.net/tier`)", examples=["small"])
    custom: bool = Field(description="Whether that tier is the custom tier, whose sizable values the namespace's request set",
                         examples=[False])
    etag: str = Field(description="The namespace's entity tag, as GET .../namespaces/{ns} gives it: send it, quoted, as "
                                  "If-Match on PUT or PATCH .../quota", examples=["3f9a1c0b7e2d4a68"])
    sizable: list[str] = Field(description="The keys that PUT and PATCH .../quota take", examples=[["requests.cpu",
                               "requests.memory", "pods"]])
    resource_quota: str | None = Field(description="The ResourceQuota that a change of the quota acts on: `<ns>-quota`, or the "
                                                   "only one in the folder. Null when Git holds none, or several and none of "
                                                   "them is `<ns>-quota` (a change is then 409 `several-resource-quotas`)",
                                       examples=["payments-dev-quota"])
    resource_quotas: list[QuotaObject] = Field(description="Every ResourceQuota of the namespace's folder in Git, by name: "
                                                          "cmapi's and any that an adoption kept as it was (#251)")
    hard: dict[str, str] = Field(description="`spec.hard` of that ResourceQuota in Git: the desired values. Empty when there is "
                                             "none", examples=[{"pods": "50", "requests.cpu": "8", "requests.memory": "16Gi"}])
    beyond_tier: list[str] = Field(description="The keys of that ResourceQuota that an approved request set beyond the tier "
                                               "(`cmapi.net/beyond-tier`)", examples=[[]])
    tier_hash: str | None = Field(description="The catalog hash that the ResourceQuota was rendered from (`cmapi.net/tier-hash`)",
                                  examples=["dec3e603bf8d"])
    tier_outdated: bool = Field(description="The catalog changed since the ResourceQuota was rendered: the next change of the "
                                            "namespace renders its tier again", examples=[False])
    live: LiveQuota | None = Field(description="The same ResourceQuota on the cluster, from the watch cache (no Thanos call). Null "
                                               "when the cluster does not have it or is not connected")
    open_request: str | None = Field(description="The request that holds the namespace; while it is open, a change is 409 "
                                                 "`change-pending`", examples=[None])


class LimitRangePut(RequestBody):
    limit_range: LimitRangeValues = Field(
        description="Every container and PVC limit that differs from the custom tier: the whole set of the namespace's "
                    "overrides. A key left out takes the tier's value again, so `{}` removes every override. Custom tier only "
                    "(422 `limits-with-named-tier` otherwise). Each key is one of `overridable` of GET /api/v1/tiers without "
                    "its `limitRange.` prefix; a pvc value only where storageLimitRange.enabled is true. Each value that "
                    "differs from the tier needs the beyond-tier approval",
        examples=[LIMIT_RANGE_EXAMPLE])
    on_behalf_of: str | None = Field(default=None, description="Username or employee ID, for services and automation", examples=[None])
    justification: str | None = Field(default=None, description="Why", examples=["The batch jobs need 4 cores per container"])


class LimitRangePatch(RequestBody):
    limit_range: LimitRangePatchValues = Field(
        description="A JSON Merge Patch (RFC 7396) of the namespace's limit overrides: a value sets one, null removes it so the "
                    "key takes the tier's value again, and a key left out keeps the value that Git holds. Custom tier only, with "
                    "the keys and rules of PUT",
        examples=[{"container": {"max": {"cpu": "4"}, "default": {"cpu": None}}}])
    on_behalf_of: str | None = Field(default=None, description="Username or employee ID, for services and automation", examples=[None])
    justification: str | None = Field(default=None, description="Why", examples=["The batch jobs need 4 cores per container"])


class LiveLimitRange(Api):
    limit_range: LimitRangeValues = Field(description="The values of cmapi's LimitRanges on the cluster, after the API server's "
                                                      "defaults", examples=[{"container": {"max": {"cpu": "2"}}}])
    fresh: bool = Field(description="Whether the cluster's watch of LimitRanges is fresh; when false the values may be old",
                        examples=[True])


class LimitRangeView(ClusterScoped):
    namespace: str = Field(description="The namespace", examples=["payments-dev"])
    env: str | None = Field(description="The cluster's environment", examples=["dev"])
    tier: str | None = Field(description="The tier that Git's Namespace names (`cmapi.net/tier`)", examples=["custom"])
    custom: bool = Field(description="Whether that tier is the custom tier: only then do PUT and PATCH .../limitrange take values",
                         examples=[True])
    etag: str = Field(description="The namespace's entity tag, as GET .../namespaces/{ns} gives it: send it, quoted, as "
                                  "If-Match on PUT or PATCH .../limitrange", examples=["3f9a1c0b7e2d4a68"])
    limit_range: LimitRangeValues = Field(description="The values of cmapi's own LimitRanges (`<ns>-limits-*`) in Git: what the "
                                                      "namespace has, the tier's values and its overrides together. Empty when "
                                                      "Git holds none",
                                          examples=[{"container": {"defaultRequest": {"cpu": "100m", "memory": "256Mi"},
                                                                   "default": {"cpu": "1", "memory": "1Gi"},
                                                                   "max": {"cpu": "4", "memory": "8Gi"}}}])
    tier_limit_range: LimitRangeValues | None = Field(description="The values that the tier sets in this environment, from the "
                                                                  "catalog. Null when the catalog has no such tier here",
                                                      examples=[{"container": {"max": {"cpu": "2", "memory": "4Gi"}}}])
    overrides: list[str] = Field(description="The keys that an approved request set beyond the tier (`cmapi.net/beyond-tier` of "
                                             "the LimitRanges), as `limitRange.<kind>.<part>.<resource>`",
                                 examples=[["limitRange.container.max.cpu"]])
    overridable: list[str] = Field(description="The limit keys that a request on the custom tier may change (`overridable` of "
                                               "GET /api/v1/tiers)", examples=[["limitRange.container.max.cpu"]])
    storage_limit_range: bool = Field(description="storageLimitRange.enabled of the environment: whether pvc values are taken",
                                      examples=[False])
    limit_ranges: list[str] = Field(description="Every LimitRange of the namespace's folder in Git, by name, cmapi's and any "
                                                "other that an adoption kept", examples=[["payments-dev-limits-cpu",
                                                                                          "payments-dev-limits-memory"]])
    live: LiveLimitRange | None = Field(description="cmapi's LimitRanges on the cluster, from the watch cache. Null when the "
                                                    "cluster has none of them or is not connected")
    open_request: str | None = Field(description="The request that holds the namespace; while it is open, a change is 409 "
                                                 "`change-pending`", examples=[None])


class MetadataPatch(RequestBody):
    labels: dict[str, str | None] | None = Field(default=None, description="Merge patch; null removes a key",
                                                 examples=[{"cmapi.net/cost-center": "cc-4410"}])
    annotations: dict[str, str | None] | None = Field(default=None, description="Merge patch; null removes a key", examples=[None])
    on_behalf_of: str | None = Field(default=None, description="Username or employee ID, for services and automation", examples=[None])
    justification: str | None = Field(default=None, description="Why", examples=["The team moved to cost centre 4410"])


class MetadataPut(RequestBody):
    labels: dict[str, str] = Field(description="The whole set of governed and team labels: a key that Git holds and this leaves "
                                               "out is removed", examples=[{"cmapi.net/team": "payments",
                                                                            "cmapi.net/cost-center": "cc-4410"}])
    annotations: dict[str, str] = Field(description="The whole set of governed and team annotations, in the same way",
                                        examples=[{"cmapi.net/team-dl": "payments-team@ephico2real.com"}])
    on_behalf_of: str | None = Field(default=None, description="Username or employee ID, for services and automation", examples=[None])
    justification: str | None = Field(default=None, description="Why", examples=["The team moved to cost centre 4410"])


class MetadataKey(Api):
    value: str | None = Field(description="The value on the cluster; null when the live namespace does not carry the key, or "
                                          "the cluster is not connected", examples=["payments"])
    git: str | None = Field(description="The value in Git, the desired one; null when Git does not hold the key",
                            examples=["payments"])
    owner: MetadataOwner = Field(description="Who sets the key (docs/02, \"Labels and annotations\"): `system` (cmapi), "
                                             "`operator` (operator-only), `reserved` (the platform's prefixes and adoption marks), "
                                             "`governed` (declared in metadata-keys.yaml), `team` (any other key that allowOther "
                                             "admits) or `disallowed` (no rule admits it: a change may remove it). A key on the "
                                             "cluster that Git does not hold is `unmanaged`", examples=["governed"])


class MetadataView(ClusterScoped):
    namespace: str = Field(description="The namespace", examples=["payments-dev"])
    etag: str = Field(description="The namespace's entity tag, as GET .../namespaces/{ns} gives it: send it, quoted, as "
                                  "If-Match on PUT or PATCH .../metadata", examples=["3f9a1c0b7e2d4a68"])
    labels: dict[str, MetadataKey] = Field(description="Each label on the cluster or in Git, by key",
                                           examples=[{"cmapi.net/team": {"value": "payments", "git": "payments",
                                                                         "owner": "governed"}}])
    annotations: dict[str, MetadataKey] = Field(description="Each annotation on the cluster or in Git, by key",
                                                examples=[{"cmapi.net/team-dl": {"value": "payments-team@ephico2real.com",
                                                                                 "git": "payments-team@ephico2real.com",
                                                                                 "owner": "governed"}}])
    live_fresh: bool = Field(description="Whether the live values come from a fresh watch of the cluster's namespaces",
                             examples=[True])
    open_request: str | None = Field(description="The request that holds the namespace; while it is open, a change is 409 "
                                                 "`change-pending`", examples=[None])


class ExpiryNotice(Api):
    threshold_days: int = Field(description="Days before the date that the notice was for: 14, 7 or 1", examples=[14])
    sent_at: datetime = Field(description="When the worker's expire_check sent it, UTC", examples=["2026-12-01T06:00:00Z"])


class ExpirationView(ClusterScoped):
    namespace: str = Field(description="The namespace", examples=["sprint-dev"])
    env: str | None = Field(description="The cluster's environment", examples=["dev"])
    team: str | None = Field(description="Team from the label named by metadata-keys.yaml `teamKey` (`cmapi.net/team` by "
                                         "default), as Git holds it", examples=["payments"])
    etag: str = Field(description="The namespace's entity tag, as GET .../namespaces/{ns} gives it: send it, quoted, as "
                                  "If-Match on :extend, :set or :makePermanent", examples=["3f9a1c0b7e2d4a68"])
    enabled: bool = Field(description="Whether namespaces expire in this environment (config/expiration.yaml); never in prod",
                          examples=[True])
    expires_at: str | None = Field(description="`cmapi.net/expires-at` in Git: the date that the expiry writes act on. Null for "
                                               "a permanent namespace", examples=["2026-12-15"])
    live_expires_at: str | None = Field(description="`cmapi.net/expires-at` on the cluster. It differs from `expiresAt` while a "
                                                    "change is on its way, and null when the cluster does not carry it",
                                        examples=["2026-12-15"])
    created: date | None = Field(description="The day the namespace was created on the cluster (its creationTimestamp), UTC",
                                 examples=["2026-10-01"])
    days_left: int | None = Field(description="Days from `today` to `expiresAt`: 0 on the date, negative after it; null when "
                                              "permanent", examples=[29])
    state: ExpiryState = Field(description="As GET /api/v1/expirations gives it, from `expiresAt`", examples=["active"])
    grace_ends: date | None = Field(description="The first day after grace; null when permanent or where expiration is off",
                                    examples=["2026-12-22"])
    lifetime_days: int | None = Field(description="Days from `created` to `expiresAt`; null when either is not known",
                                      examples=[75])
    notices: list[ExpiryNotice] = Field(description="The expiry notices that the worker sent for `expiresAt`, oldest first",
                                        examples=[[]])
    rules: ExpirationRulesView | None = Field(description="The environment's expiration rules; null where expiration is off")
    actions: list[Literal["extend", "set", "makePermanent"]] = Field(
        description="The expiry writes that the namespace takes now: `extend` and `makePermanent` with a date, `set` without "
                    "one. Where expiration is off, only `makePermanent`, for a date kept from before",
        examples=[["extend", "makePermanent"]])
    open_request: str | None = Field(description="The request that holds the namespace; while it is open, a change is 409 "
                                                 "`change-pending`", examples=[None])
    today: date = Field(description="The UTC day that `daysLeft` and `state` count from, as GET /api/v1/expirations",
                        examples=["2026-11-16"])


# --------------------------------------------------------------------------- policies (#302)

PolicyMode = Literal["enforce", "audit", "off"]
ReportState = Literal["ok", "loading", "not-installed", "forbidden", "not-imported", "unreachable", "stale", "capped", "drift",
                      "mode-off", "engine-off"]


class Policy(Api):
    engine: Literal["kyverno", "none"] = Field(description="The policy engine of the instance: `kyverno`, or `none`, which runs no "
                                                          "policy anywhere", examples=["kyverno"])
    kyverno_version: str | None = Field(description="The Kyverno CLI that the image pins: the least version that the clusters must "
                                                    "run. Null outside the image", examples=["v1.20.0"])
    environments: dict[str, PolicyMode] = Field(description="The mode of each served environment: `audit` (the default: admitted, "
                                                            "reported and warned), `enforce` (denied) or `off` (no policy)",
                                                examples=[{"dev": "audit", "rnd": "audit"}])


class PolicyCounts(Api):
    pass_: int = Field(alias="pass", description="Results that passed", examples=[412])
    fail: int = Field(description="Results that failed. In `audit` the resource was admitted and the failure recorded; in "
                                  "`enforce` a failure at admission was denied, and a background scan still reports one", examples=[2])
    warn: int = Field(description="Results of a policy that is not scored: Kyverno reports such a failure as warn", examples=[0])
    error: int = Field(description="Results that Kyverno could not evaluate", examples=[0])
    skip: int = Field(description="Results that did not apply", examples=[0])


class PolicyHidden(Api):
    unmanaged: int = Field(description="Results on namespaces that cmapi does not manage, and on cluster-scoped objects other than "
                                       "a Namespace: counted, never listed", examples=[1840])
    other_policies: int = Field(description="Results of policies that are not in the bundle of the cluster's environment",
                                examples=[41])
    stale: int = Field(description="Results of a bundle policy that is not on the cluster any more: Kyverno drops them at its "
                                   "next reconcile", examples=[0])


class PolicyBundleView(Api):
    expected: int = Field(description="The policies of the bundle for the cluster's environment", examples=[31])
    live: int = Field(description="Of those, the ones on the cluster", examples=[31])
    current: int = Field(description="Of those, the ones whose `cmapi.net/policy-digest` is the render's", examples=[31])
    ready: int = Field(description="Of those, the ones whose `status.conditionStatus.ready` is true", examples=[31])
    missing: list[str] = Field(description="Bundle policies that are not on the cluster (at most 20 names)", examples=[[]])
    differing: list[str] = Field(description="Bundle policies whose digest on the cluster is not the render's (at most 20)",
                                 examples=[[]])
    actions_differ: list[str] = Field(description="Rendered policies whose live `validationActions` are not those of the "
                                                  "environment's mode (at most 20)", examples=[[]])
    actions_differ_total: int = Field(description="How many rendered policies on the cluster have other `validationActions` "
                                                  "than the mode's: `actionsDiffer` names 20 at most", examples=[0])


class PolicyBundleReadinessView(PolicyBundleView):
    current: int | None = Field(description="Live policies matching the rendered digest, or null when a render lacks a digest", examples=[31])
    ready: int | None = Field(description="The number reporting ready, or null while any live policy lacks readiness", examples=[31])


class PolicyBundleHashes(Api):
    rendered: str | None = Field(description="Version 1 SHA-256 of the generated policies rendered for this environment. "
                                             "Null for an empty render.", examples=[None])
    live: str | None = Field(description="Version 1 SHA-256 from the generated policy digest annotations observed on this "
                                         "cluster. Null for an empty bundle or an unavailable policy list.", examples=[None])


class PolicyCluster(Api):
    cluster_id: str = Field(description="Cluster", examples=["CRC"])
    env: str = Field(description="Its environment", examples=["dev"])
    mode: PolicyMode = Field(description="The mode that instance.yaml configures for the environment", examples=["audit"])
    live_actions: list[str] = Field(description="The `validationActions` that the cluster's copies of the bundle carry: "
                                                "`Audit` and `Warn` for audit, `Deny` for enforce. Empty when none is read",
                                    examples=[["Audit", "Warn"]])
    state: ReportState = Field(description="What can be said of the cluster's reports: `ok`; `loading` (not listed yet); "
                                           "`not-installed` (discovery does not serve wgpolicyk8s.io/v1alpha2); `forbidden` "
                                           "(cmapi-reader may not list the reports or the policies); `not-imported` (clusters.yaml "
                                           "names the cluster and no import Secret does: nothing was tried); `unreachable` (the "
                                           "cluster's import is not connected: the detail names its status of GET /clusters); "
                                           "`stale` (no good read for 30 minutes: the counts are the last ones read); `capped` "
                                           "(rows past policy.reports.maxResultsPerCluster are counted and not listed); `drift` "
                                           "(the bundle on the cluster is not the render, or its actions are not the mode's); "
                                           "`mode-off` (the environment's mode is off); `engine-off` (policy.engine is none)",
                               examples=["ok"])
    state_detail: str | None = Field(description="Why, in words; null when the state is ok", examples=[None])
    as_of: datetime | None = Field(description="The last good read of the reports. For `unreachable` and `not-imported`, "
                                               "when the registry observed the current import status, or null if never imported.",
                                   examples=["2026-11-17T18:02:11Z"])
    bundle: PolicyBundleView | None = Field(description="The bundle on the cluster against the render. Null when the policies "
                                                        "are not read", examples=[None])
    hashes: PolicyBundleHashes = Field(description="The environment's rendered hash and the cluster's observed hash.")
    hash_state: Literal["current", "behind", "drift", "unknown", "off"] = Field(
        description="Current when the live hash matches the render, drift when it differs, off for an empty bundle, "
                    "unknown when the reports or live policies cannot establish the comparison. Behind means live "
                    "matches Git while the render differs. The API has no Git hash yet, so behind cannot occur.",
        examples=["current"])
    counts: PolicyCounts | None = Field(description="Results of the bundle's policies on the managed namespaces. Null, never "
                                                    "zero, when they are not known", examples=[None])
    hidden: PolicyHidden | None = Field(description="Results that are counted and not shown. Null when the counts are null",
                                        examples=[None])
    dropped: int | None = Field(description="Rows past the cap, counted in `counts` and not listed. Null when the counts are null",
                                examples=[0])


class PolicyBundleCluster(PolicyCluster):
    bundle: PolicyBundleReadinessView | None = Field(description="The bundle on the cluster against the render. Null when "
                                                                 "the policies are not read", examples=[None])


class PolicyCheck(Api):
    kind: str = Field(description="What the rendered policy checks: label, annotation, quota or limit", examples=["label"])
    key: str | None = Field(description="The key it checks; null for a rule over the keys that no stanza declares",
                            examples=["cmapi.net/team"])
    rule: str = Field(description="The rule: required, pattern, enum, max, prefix and the others of core/policygen.py",
                      examples=["pattern"])


class PolicySummary(Api):
    name: str = Field(description="The policy's name, from the bundle", examples=["cmapi-metadata-dev-label-cmapi-net-team-pattern"])
    kind: str = Field(description="Its kind", examples=["ValidatingPolicy"])
    description: str | None = Field(description="`policies.kyverno.io/description`", examples=["The labels and annotations that "
                                                                                               "metadata-keys.yaml requires"])
    check: PolicyCheck | None = Field(description="What a rendered policy checks, from the bundle's index.json; null for a "
                                                  "hand-written policy", examples=[None])
    environments: list[str] = Field(description="The environments in scope whose bundle has it", examples=[["dev"]])
    generated: bool = Field(description="True for a policy that cmapi renders from its configuration", examples=[True])
    counts: PolicyCounts | None = Field(description="Its results over the clusters in scope that run it and have counts, "
                                                    "following `clusterId`, `env` and `namespace`. Null, never zero, when no such "
                                                    "cluster has counts: Kyverno not installed, the policy not on the cluster, "
                                                    "the reports not readable or not listed yet", examples=[None])


class PolicyResource(Api):
    api_version: str = Field(description="apiVersion", examples=["v1"])
    kind: str = Field(description="Kind", examples=["Namespace"])
    name: str = Field(description="Name", examples=["orders-dev"])


class PolicyResultRow(Api):
    cluster_id: str = Field(description="Cluster", examples=["CRC"])
    env: str = Field(description="Environment", examples=["dev"])
    mode: PolicyMode = Field(description="The environment's mode: in `audit` the resource was admitted, in `enforce` an "
                                         "admission was denied", examples=["audit"])
    namespace: str = Field(description="The managed namespace: the resource's, or the Namespace itself", examples=["orders-dev"])
    resource: PolicyResource = Field(description="The resource the result is about")
    policy: str = Field(description="The policy", examples=["cmapi-metadata-dev-label-other-keys-prefix"])
    rule: str | None = Field(description="The rule: index.json's rule of a rendered policy, else Kyverno's own rule",
                             examples=["prefix"])
    kyverno_rule: str | None = Field(description="Kyverno's own rule name from the report (`validation` for a ValidatingPolicy)",
                                     examples=["validation"])
    result: Literal["fail", "warn", "error"] = Field(description="The verdict", examples=["fail"])
    message: str = Field(description="Kyverno's message, at most 300 characters",
                         examples=["the label keys other.example/x are not declared in metadata-keys.yaml"])
    process: str | None = Field(description="`admission review` or `background scan`", examples=["background scan"])
    source: str | None = Field(description="The result's source, as Kyverno writes it", examples=["KyvernoValidatingPolicy"])
    observed_at: datetime | None = Field(description="The result's timestamp", examples=["2026-11-17T17:58:40Z"])


class PolicyResultPage(Api):
    policy: Policy = Field(description="The engine, the pinned Kyverno version and each environment's mode: the `policy` object "
                                       "of GET /api/v1/admin/integrations")
    clusters: list[PolicyCluster] = Field(description="Each cluster of an environment where the caller holds objects:read")
    policies: list[PolicySummary] = Field(description="Each policy of the bundles of those environments, with its counts")
    items: list[PolicyResultRow] = Field(description="One page of fail, warn and error results on managed namespaces")
    page: PageInfo = Field(description="Paging")
    letters: dict[str, int] = Field(description="Rows per first letter of the namespace", examples=[{"O": 1}])


class PolicyOnCluster(Api):
    cluster_id: str = Field(description="A cluster of the policy's environment, in the caller's scope", examples=["CRC"])
    live: bool | None = Field(description="Whether the policy is on the cluster. Null when the cluster's policies are not read "
                                          "(its `state` in `clusters` says why)", examples=[True])
    current: bool | None = Field(description="Whether its `cmapi.net/policy-digest` on the cluster is the render's: the cluster "
                                             "runs this instance's version of the policy. Null when the policy is not on the "
                                             "cluster, or is hand-written and has no digest", examples=[True])
    ready: bool | None = Field(description="Kyverno's `status.conditionStatus.ready` of the policy on the cluster. Null when it "
                                           "is not on the cluster or Kyverno has not said", examples=[True])
    actions: list[str] = Field(description="Its `validationActions` on the cluster; empty when it is not there",
                               examples=[["Audit", "Warn"]])


class PolicyFailingResource(Api):
    cluster_id: str = Field(description="Cluster", examples=["CRC"])
    namespace: str = Field(description="The managed namespace: the resource's, or the Namespace itself", examples=["orders-dev"])
    resource: PolicyResource = Field(description="The resource that the policy failed on")
    result: Literal["fail", "warn", "error"] = Field(description="The verdict: `fail`, `warn` (an unscored failure) or `error` "
                                                                 "(Kyverno could not evaluate it)", examples=["fail"])
    message: str = Field(description="Kyverno's message, at most 300 characters",
                         examples=["the label keys other.example/x are not declared in metadata-keys.yaml"])
    observed_at: datetime | None = Field(description="The result's timestamp", examples=["2026-11-17T17:58:40Z"])


class BundlePolicyView(PolicySummary):
    digest: str | None = Field(description="`cmapi.net/policy-digest` of the render: the version of the policy that this instance "
                                           "holds. Null for a hand-written policy", examples=["9b1f0c4e7a2d5b83"])
    clusters: list[PolicyOnCluster] = Field(description="Each cluster in scope whose environment's bundle has the policy, with "
                                                        "the policy's version and readiness there")
    failing: list[PolicyFailingResource] = Field(description="The resources on managed namespaces that the policy fails, warns "
                                                             "or errors on, by cluster, namespace, kind and name: at most 20, "
                                                             "and `failingTotal` counts them all")
    failing_total: int | None = Field(description="The fail, warn and error results of the policy on the clusters in scope that "
                                                  "have counts. Null, never zero, when none of them has counts", examples=[1])


class PolicyBundlePage(Api):
    policy: Policy = Field(description="The engine, the pinned Kyverno version and each environment's mode: the `policy` object "
                                       "of GET /api/v1/admin/integrations")
    clusters: list[PolicyBundleCluster] = Field(description="Each cluster in scope: its bundle's version against the render "
                                                      "(`hashes`, `hashState`), its policies' readiness (`bundle`) and the state "
                                                      "of its reports, as GET /api/v1/policies/results gives them")
    policies: list[BundlePolicyView] = Field(description="Each policy of the bundles of the environments in scope, by name, with "
                                                         "its version, its readiness on each cluster and the resources it fails")


class RejectionFinding(Api):
    source: str = Field(description="`cmapi` (its own checks), `kyverno`, `kubeconform`, or `ci` (the Git host's CI)",
                        examples=["cmapi"])
    policy: str = Field(description="The policy or check: a Kyverno policy, `metadata-keys`, a problem code, `cmapi-check`",
                        examples=["metadata-keys"])
    rule: str | None = Field(description="The rule: the error's code for cmapi, index.json's rule of a rendered policy",
                             examples=["invalid_value"])
    kyverno_rule: str | None = Field(description="Kyverno's own rule name, for a Kyverno finding", examples=[None])
    path: str | None = Field(description="Where: `labels/<key>`, or the file of the plan", examples=["labels/cmapi.net/team"])
    severity: Literal["error", "warning"] = Field(description="`error` refused; `warning` reported only (audit)",
                                                  examples=["error"])
    message: str = Field(description="What it said, at most 300 characters", examples=["must match ^[a-z][a-z0-9-]{1,30}$"])


class Rejection(Api):
    id: str = Field(description="`rej-<n>`; never a request ID", examples=["rej-1042"])
    first_at: datetime = Field(description="When it was first refused on its UTC day: the order of the list", examples=["2026-11-17T17:02:11Z"])
    last_at: datetime = Field(description="When it was last refused that day", examples=["2026-11-17T17:05:40Z"])
    count: int = Field(description="How many times that day", examples=[2])
    stage: Literal["plan", "ci"] = Field(description="`plan` (the API's plan) or `ci` (the worker's checks of the pull request)",
                                         examples=["plan"])
    outcome: Literal["refused", "warned"] = Field(description="`refused`, or `warned`: Kyverno's findings on a plan that went on to "
                                                              "a request", examples=["refused"])
    problem: str | None = Field(description="The problem code of the 422 of a refused plan", examples=["policy-violation"])
    cluster_id: str = Field(description="Cluster", examples=["CRC"])
    env: str = Field(description="Environment", examples=["dev"])
    namespace: str = Field(description="Namespace", examples=["checkout-dev"])
    plugin: str = Field(description="Plugin", examples=["namespaces"])
    action: str = Field(description="`create`, `update`, `delete`, `expiration:extend`, `expiration:set` or "
                                    "`expiration:makePermanent`", examples=["create"])
    request_id: str | None = Field(description="The request of a warned plan or a CI refusal; null for a refused plan, which "
                                               "never became one", examples=[None])
    username: str = Field(description="Who asked: the username only, never the email, the employee ID or the justification",
                          examples=["ola"])
    automated: bool = Field(description="A service client or an automation account", examples=[False])
    findings: list[RejectionFinding] = Field(description="Each error and warning, at most 20")


class RejectionPage(Api):
    since: str = Field(description="The window asked for, in days", examples=["7d"])
    from_: datetime = Field(alias="from", description="The start of the window", examples=["2026-11-10T18:02:11Z"])
    truncated: bool = Field(description="True when the window holds more than the 10,000 newest rows that one list reads",
                            examples=[False])
    items: list[Rejection] = Field(description="One page, newest first")
    page: PageInfo = Field(description="Paging")
    letters: dict[str, int] = Field(description="Rows per first letter of the namespace", examples=[{"C": 1}])


# --------------------------------------------------------------------------- capacity (#302)

CapacityStatus = Literal["ok", "warn", "critical", "over"]
CapacityState = Literal["ok", "loading", "not-imported", "unreachable", "forbidden", "stale", "no-size"]
NodesState = Literal["ok", "loading", "forbidden", "stale", "not-imported", "unreachable"]


class CapacityResource(Api):
    unit: Literal["millicores", "bytes"] = Field(description="The unit of every amount here: `millicores` for cpu, `bytes` for "
                                                            "memory. Integers, exact", examples=["millicores"])
    simulated: int | None = Field(description="clusters.yaml `simulatedCapacity`: a configured size, not a measurement. Null "
                                              "when the cluster has none", examples=[64000])
    allocatable: int | None = Field(description="The sum of `status.allocatable` over the nodes that count (Ready, not cordoned, "
                                                "no NoSchedule or NoExecute taint outside capacity.yaml `countTaints`). Null when "
                                                "the nodes are not known", examples=[7800])
    overcommit: float = Field(description="The environment's overcommit from capacity.yaml, 1.0 when it sets none",
                              examples=[2.0])
    limit: int | None = Field(description="The size of `basis` × `overcommit`: what the managed quotas may commit. Null with no "
                                          "basis", examples=[128000])
    committed: int | None = Field(description="What cmapi's quotas commit: per managed namespace the smallest unscoped "
                                              "ResourceQuota `requests.cpu` or `cpu` (`requests.memory` or `memory`), summed. "
                                              "Null, never 0, when the quotas are not known", examples=[72000])
    quota_used: int | None = Field(description="What the pods of those namespaces request within the quotas: the binding quota's "
                                               "`status.used`, summed. Null when the quotas are not known or when any binding "
                                               "quota has not reported its use (`quotaUsedMissing`): never a partial sum",
                                   examples=[0])
    quota_used_missing: int | None = Field(description="Namespaces whose binding quota reports no `status.used` for the resource "
                                                       "yet. Null when the quotas are not known", examples=[0])
    headroom: int | None = Field(description="`limit` − `committed`; negative when the quotas commit more than the limit",
                                 examples=[56000])
    commitment: float | None = Field(description="`committed` ÷ `limit`, to 4 places; above 1 when over", examples=[0.5625])
    status: CapacityStatus | None = Field(description="Against the environment's targets: `over` above 1, `critical` or `warn` "
                                                      "at the targets, else `ok`. Null when the commitment is not known",
                                          examples=["ok"])
    requested: int | None = Field(description="The requests of the cluster's live pods, from its newest complete snapshot (#21). "
                                              "Null when no snapshot measured it: capacity.yaml `usage.source` none, or no "
                                              "complete snapshot yet", examples=[None])
    used_avg: int | None = Field(description="The pods' average use over the newest complete snapshot's interval (#21). Null "
                                             "when not measured", examples=[None])
    used_peak: int | None = Field(description="The pods' peak use over that interval, in 5-minute steps (#21). Null when not "
                                              "measured", examples=[None])


class CapacityNodes(Api):
    total: int = Field(description="Nodes of the cluster", examples=[1])
    counted: int = Field(description="Of those, the ones whose allocatable counts", examples=[1])
    not_ready: int = Field(description="Nodes whose Ready condition is not True", examples=[0])
    cordoned: int = Field(description="Nodes with `spec.unschedulable`", examples=[0])
    tainted: int = Field(description="Nodes with a NoSchedule or NoExecute taint outside capacity.yaml `countTaints`",
                         examples=[0])


SnapshotFreshness = Literal["ok", "stale", "incomplete", "none"]


class CapacitySnapshotState(Api):
    state: SnapshotFreshness = Field(description="`ok`: the newest complete snapshot is within capacity.yaml "
                                                 "`staleAfterIntervals`; `incomplete`: the newest one is not complete (`detail`); "
                                                 "`stale`: the newest complete one is older; `none`: no snapshot yet. Placement "
                                                 "takes only `ok`", examples=["ok"])
    taken_at: datetime | None = Field(description="The end of the newest complete snapshot's interval", examples=["2026-11-26T17:00:00Z"])
    source: Literal["thanos", "api"] | None = Field(description="What measured it: `thanos` (capacity.yaml `usage.source: "
                                                                "thanos`), or `api`, the nodes and quotas alone", examples=["api"])
    detail: str | None = Field(description="Why the newest snapshot is incomplete, or how old the newest complete one is",
                               examples=[None])


class CapacityCluster(Api):
    cluster_id: str = Field(description="Cluster", examples=["CRC"])
    env: str = Field(description="Its environment in clusters.yaml", examples=["dev"])
    region: str | None = Field(description="Its clusters.yaml label `region`", examples=["us-central"])
    writes: bool = Field(description="clusters.yaml `writes`: a read-only cluster takes no placement and is left out of its "
                                     "group", examples=[True])
    state: CapacityState = Field(description="What can be said of its figures: `ok`; `loading` (the quotas, or the nodes of a "
                                             "cluster sized by them, are being listed; or an unscoped managed quota whose "
                                             "CPU or memory hard value cmapi cannot read has no `status.used` that cmapi can "
                                             "read for it, so its namespace's live requests are not known); `not-imported` "
                                             "(clusters.yaml names the cluster and no import Secret does: nothing was tried); "
                                             "`unreachable` (the import is not connected: the detail names its status of GET "
                                             "/clusters); `forbidden` (cmapi-reader may not list ResourceQuotas); `stale` (no "
                                             "good read for 30 minutes: the figures are the last ones read); `no-size` (no "
                                             "`simulatedCapacity`, and the nodes' allocatable is not known)", examples=["ok"])
    state_detail: str | None = Field(description="Why, in words; null when the state is ok", examples=[None])
    as_of: datetime | None = Field(description="The last good read of the figures, to the minute. For `unreachable` and "
                                               "`not-imported`, the minute the registry observed the current import status, "
                                               "or null if never imported.",
                                   examples=["2026-11-18T09:14:00Z"])
    basis: Literal["simulated", "allocatable"] | None = Field(
        description="The size the commitment is measured against: `simulated` when clusters.yaml sets `simulatedCapacity`, else "
                    "`allocatable` from the nodes. The plan's capacity check and placement use the same size, and a node read "
                    "that is not fresh is unknown to them (#21). Null when neither is known", examples=["simulated"])
    nodes_state: NodesState = Field(description="What can be said of the nodes: `ok`; `loading`; `forbidden` (cmapi-reader may not "
                                                "list nodes); `stale`; `not-imported` and `unreachable`, as `state`",
                                    examples=["ok"])
    nodes_detail: str | None = Field(description="Why, in words; null when the nodes' state is ok", examples=[None])
    nodes: CapacityNodes | None = Field(description="The node counts. Null when the nodes are not known", examples=[None])
    zones: list[str] | None = Field(description="The distinct `topology.kubernetes.io/zone` of the nodes that count. Empty when "
                                                "they carry no zone label; null when the nodes are not known", examples=[[]])
    managed_namespaces: int | None = Field(description="Namespaces with an unscoped managed quota, which the commitment sums. "
                                                       "Null when the quotas are not known", examples=[6])
    scoped_quotas: int | None = Field(description="Managed quotas left out because they are scoped (`scopes` or "
                                                  "`scopeSelector`). Null when the quotas are not known", examples=[0])
    status: CapacityStatus | None = Field(description="The worse status of cpu and memory. Null when neither is known",
                                          examples=["ok"])
    bound_by: Literal["cpu", "memory", "both"] | None = Field(description="The resource with the higher commitment; `both` when "
                                                                          "they agree to 3 places", examples=["cpu"])
    cpu: CapacityResource = Field(description="CPU, in millicores")
    memory: CapacityResource = Field(description="Memory, in bytes")
    history: list[dict[str, Any]] | None = Field(description="Always null here: a cluster's snapshots are "
                                                             "`GET /api/v1/clusters/{clusterId}/capacity`", examples=[None])
    snapshot: CapacitySnapshotState = Field(description="The cluster's stored capacity snapshots (#21), which placement reads")


class CapacityPlacement(Api):
    value: int = Field(description="The largest headroom of one included cluster, floored at 0", examples=[56000])
    cluster_id: str = Field(description="That cluster", examples=["CRC"])


class CapacityGroupResource(Api):
    unit: Literal["millicores", "bytes"] = Field(description="The unit of the amounts", examples=["millicores"])
    committed: int = Field(description="The sum over the included clusters", examples=[72000])
    limit: int = Field(description="The sum over the included clusters", examples=[128000])
    commitment: float | None = Field(description="The summed `committed` ÷ the summed `limit`, to 4 places: recomputed, never an "
                                                 "average of the clusters' ratios", examples=[0.5625])
    headroom: int = Field(description="The sum of each included cluster's headroom floored at 0: capacity does not move between "
                                      "clusters", examples=[56000])
    largest_placement: CapacityPlacement = Field(description="What one new namespace can get on one cluster of the group")


class CapacityExcluded(Api):
    cluster_id: str = Field(description="A cluster of the group left out of its figures", examples=["OCP_GF7"])
    reason: str = Field(description="Its state (`stale`, `not-imported`, `unreachable`, `loading`, `forbidden`, `no-size`), or "
                                    "`not-writable`",
                        examples=["stale"])
    as_of: datetime | None = Field(description="The excluded cluster's Capacity asOf value, to the minute",
                                   examples=["2026-11-18T08:30:00Z"])


class CapacityStatusCounts(Api):
    ok: int = Field(description="Included clusters with status ok", examples=[1])
    warn: int = Field(description="Included clusters with status warn", examples=[0])
    critical: int = Field(description="Included clusters with status critical", examples=[0])
    over: int = Field(description="Included clusters with status over", examples=[0])


class CapacityGroup(Api):
    key: dict[str, str | None] = Field(description="The value of each `groupBy` key; null when a cluster has no such label",
                                       examples=[{"region": "us-central", "environment": "dev"}])
    name: str = Field(description="The values joined with ` · `", examples=["us-central · dev"])
    cluster_ids: list[str] = Field(description="The clusters of the group in the caller's scope, by cluster ID: those of "
                                               "`clusters` that it is made of", examples=[["CRC"]])
    matching: int = Field(description="The clusters of the group in the caller's scope", examples=[1])
    included: int = Field(description="Of those, the ones in the figures: state ok and writable", examples=[1])
    coverage: float | None = Field(description="`included` ÷ `matching`", examples=[1.0])
    excluded: list[CapacityExcluded] = Field(description="Every cluster left out, with the reason")
    status: CapacityStatus | None = Field(description="The worst status of the included clusters, each against its own "
                                                      "environment's targets. Null when none is included", examples=["ok"])
    status_counts: CapacityStatusCounts = Field(description="The included clusters per status")
    bound_by: Literal["cpu", "memory", "both"] | None = Field(description="The resource with the higher group commitment",
                                                              examples=["cpu"])
    cpu: CapacityGroupResource | None = Field(description="CPU, in millicores. Null when no cluster is included",
                                              examples=[None])
    memory: CapacityGroupResource | None = Field(description="Memory, in bytes. Null when no cluster is included",
                                                 examples=[None])


class CapacityOvercommit(Api):
    cpu: float = Field(description="CPU overcommit", examples=[2.0])
    memory: float = Field(description="Memory overcommit", examples=[1.25])


class CapacityThresholds(Api):
    warn: float = Field(description="The commitment at which a cluster is `warn`", examples=[0.85])
    critical: float = Field(description="The commitment at which a cluster is `critical`", examples=[0.95])


class CapacityTarget(Api):
    env: str = Field(description="An environment where the caller holds capacity:read", examples=["dev"])
    overcommit: CapacityOvercommit = Field(description="capacity.yaml `overcommit.<env>`")
    overcommit_default: bool = Field(description="True when capacity.yaml sets no overcommit for the environment: 1.0 applies",
                                     examples=[False])
    commitment: CapacityThresholds = Field(description="capacity.yaml `targets.<env>.commitment`, 0.85 and 0.95 by default")


class CapacityPage(Api):
    source: Literal["live"] = Field(description="Where the figures come from: `live`, each cluster's watch of its quotas and "
                                                "nodes. No request calls a cluster", examples=["live"])
    snapshot_state: Literal["stored"] = Field(description="The capacity snapshots (#21): `stored` every `snapshotIntervalSeconds` "
                                                          "by the worker; each cluster's own state is its `snapshot`",
                                              examples=["stored"])
    snapshot_interval_seconds: int = Field(description="capacity.yaml `snapshotInterval`, in seconds", examples=[1800])
    stale_after_seconds: int = Field(description="How old a cluster's newest complete snapshot may be before placement excludes "
                                                 "it: `snapshotInterval` × `staleAfterIntervals`", examples=[3600])
    not_measured: list[str] = Field(description="The fields that are null for every cluster: `history`, and with capacity.yaml "
                                                "`usage.source` none `requested`, `usedAvg` and `usedPeak`, which only Thanos "
                                                "measures", examples=[["requested", "usedAvg", "usedPeak", "history"]])
    group_by: list[str] = Field(description="The keys the groups are made of", examples=[["region", "environment"]])
    hidden_clusters: int = Field(description="Clusters of environments where the caller lacks capacity:read: counted, not "
                                             "shown", examples=[0])
    targets: list[CapacityTarget] = Field(description="The overcommit and the targets of each environment in the caller's scope")
    groups: list[CapacityGroup] = Field(description="One group per combination of `groupBy` values, computed from every cluster "
                                                    "in scope")
    clusters: list[CapacityCluster] = Field(description="Every cluster in scope, by cluster ID")


# ---- placement and the stored snapshots (#21, #303; docs/02, "Placement", "Cluster and fleet capacity")

PlacementReason = Literal["not-connected", "not-writable", "placement-disabled", "outside-region", "outside-zones",
                          "outside-selector", "stale-data", "partial-data", "no-size", "max-namespaces", "no-cpu-headroom",
                          "no-memory-headroom", "zone-failure-headroom"]
LabelValue = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9]([-A-Za-z0-9_.]{0,61}[A-Za-z0-9])?$")]


class ClusterSelector(Api):
    match_labels: dict[str, str] = Field(default_factory=dict, description="Each label the cluster must carry with this value: "
                                                                          "clusters.yaml `labels`", examples=[{"region": "us-central"}])


class PlacementConstraints(Api):
    region: str | None = Field(default=None, description="Only clusters whose clusters.yaml label `region` is this",
                               examples=["us-central"])
    zones: list[str] = Field(default_factory=list, description="Only clusters with a counted node in each of these zones",
                             examples=[[]])
    cluster_selector: ClusterSelector | None = Field(default=None, description="Only clusters whose labels match",
                                                     examples=[None])


class PlacementRequest(RequestBody):
    environment: str = Field(description="The environment of the new namespace: one this instance serves", examples=["dev"])
    team: LabelValue | None = Field(default=None, description="The team the namespace is for: the create's team label "
                                                              "(metadata-keys.yaml `teamKey`, `cmapi.net/team` by default) "
                                                              "must be the same. Left out on an instance whose metadata "
                                                              "keys have no team label; the cap of 3 active placements is then "
                                                              "the caller's own", examples=["payments"])
    tier: str = Field(default="small", description="A tier of GET /tiers, or custom", examples=["small"])
    quota: dict[str, str] | None = Field(default=None, description="Custom tier only: the sizable quota keys, as the create "
                                                                   "sends them", examples=[None])
    constraints: PlacementConstraints = Field(default_factory=PlacementConstraints,
                                              description="Where the namespace may go")


class PlacementAsk(Api):
    environment: str = Field(description="As asked", examples=["dev"])
    team: str | None = Field(description="As asked", examples=["payments"])
    tier: str = Field(description="As asked", examples=["small"])
    cpu: int = Field(description="The tier's `requests.cpu`, in millicores: what is reserved", examples=[8000])
    memory: int = Field(description="The tier's `requests.memory`, in bytes", examples=[17179869184])
    pods: int = Field(description="The tier's `pods`, 0 when it sets none", examples=[50])
    constraints: PlacementConstraints = Field(description="As asked")


class PlacementFigures(Api):
    unit: Literal["millicores", "bytes"] = Field(description="The unit of the amounts", examples=["millicores"])
    quota_headroom_before: int = Field(description="Size × overcommit − committed − active reservations, now", examples=[120000])
    quota_headroom_after: int = Field(description="The same after this namespace", examples=[112000])
    zone_failure_headroom_after: int | None = Field(description="The headroom after this namespace with the largest zone lost; "
                                                                "only in placement.yaml `zoneFailureEnvironments` (prod)",
                                                    examples=[None])
    usage_p95: float | None = Field(description="The 14-day p95 of use over allocatable, from the snapshots. Null when no "
                                                "snapshot measured use", examples=[None])


class PlacementFactors(Api):
    quota_headroom: float = Field(description="0 to 1: the smaller resource's headroom after placement, over its limit",
                                  examples=[0.875])
    usage_headroom: float = Field(description="0 to 1: 1 − the 14-day p95 of use; 0 when not measured", examples=[0.0])
    balance: float = Field(description="0 to 1: 0.5 at the environment's average commitment, more below it", examples=[0.5])
    team_affinity: float = Field(description="1 when the team already has a namespace on the cluster, else 0", examples=[0.0])
    zone_spread: float = Field(description="0 to 1: the smallest zone's allocatable over the largest's; 0 with under two zones",
                               examples=[0.0])


class PlacementRanked(Api):
    cluster_id: str = Field(description="A cluster that passes every hard filter", examples=["CRC"])
    score: int = Field(description="0 to 100: the weighted factors × the cluster's `placement.weight`, capped at 100",
                       examples=[50])
    reserved: bool = Field(description="True on the cluster the placement holds: the first that still fit under its lock",
                           examples=[True])
    basis: Literal["simulated", "allocatable"] | None = Field(description="The size headroom is measured against, as the "
                                                                          "Capacity tab's", examples=["simulated"])
    snapshot_at: datetime | None = Field(description="The end of the newest complete snapshot's interval",
                                         examples=["2026-11-26T17:00:00Z"])
    bound_by: Literal["cpu", "memory", "both"] = Field(description="The resource whose commitment is higher after placement",
                                                       examples=["cpu"])
    factors: PlacementFactors = Field(description="Each factor of the score, before its weight")
    cpu: PlacementFigures = Field(description="CPU, in millicores")
    memory: PlacementFigures = Field(description="Memory, in bytes")


class PlacementExcluded(Api):
    cluster_id: str = Field(description="A cluster of the environment left out", examples=["OCP_GF7"])
    reason: PlacementReason = Field(description="The first hard filter it fails", examples=["stale-data"])
    detail: str = Field(description="Why, in words", examples=["newest complete snapshot 95 min old, limit 60 min"])


class PlacementResult(Api):
    placement_id: str | None = Field(description="The reservation to send as the create's `placementId`. Null on a dry run",
                                     examples=["pl-20261126-3f9a1c2e"])
    expires_at: datetime | None = Field(description="When the reservation lapses unless a create claims it. Null on a dry run",
                                        examples=["2026-11-26T17:15:00Z"])
    cluster_id: str | None = Field(description="The reserved cluster: the create's path cluster. Null on a dry run",
                                   examples=["CRC"])
    as_of: datetime = Field(description="When the clusters were ranked", examples=["2026-11-26T17:00:12Z"])
    request: PlacementAsk = Field(description="What was asked, sized from the tier")
    ranked: list[PlacementRanked] = Field(description="The clusters that pass, best first; ties go to the lower cluster ID")
    excluded: list[PlacementExcluded] = Field(description="Every other cluster of the environment in the caller's scope, with "
                                                          "its reason")


class SnapshotResource(Api):
    unit: Literal["millicores", "bytes"] = Field(description="The unit of the amounts", examples=["millicores"])
    capacity: int | None = Field(description="The nodes' `status.capacity`", examples=[8000])
    allocatable: int | None = Field(description="The counted nodes' `status.allocatable`", examples=[7500])
    requested: int | None = Field(description="Live pods' requests (Thanos). Null when not measured", examples=[None])
    limits: int | None = Field(description="Live pods' limits (Thanos). Null when not measured", examples=[None])
    used_avg: int | None = Field(description="Average use over the interval (Thanos). Null when not measured", examples=[None])
    used_peak: int | None = Field(description="Peak use over the interval, in 5-minute steps (Thanos)", examples=[None])
    quota_committed: int | None = Field(description="What cmapi's quotas committed at the snapshot (cluster row only)",
                                        examples=[8000])


class SnapshotScope(Api):
    scope: str = Field(description="`cluster`, `zone:<name>` or `role:<worker|infra|master>`", examples=["cluster"])
    cpu: SnapshotResource = Field(description="CPU, in millicores")
    memory: SnapshotResource = Field(description="Memory, in bytes")
    pods: dict[str, int | None] = Field(description="`allocatable` and `running` (Thanos)",
                                        examples=[{"allocatable": 250, "running": None}])
    nodes: dict[str, int | None] = Field(description="`total`, `schedulable`, `notReady`, `memoryPressure`, `diskPressure`",
                                         examples=[{"total": 1, "schedulable": 1, "notReady": 0, "memoryPressure": 0,
                                                    "diskPressure": 0}])


class ClusterSnapshot(Api):
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    env: str = Field(description="Its environment", examples=["dev"])
    interval_seconds: int = Field(description="capacity.yaml `snapshotInterval`, in seconds", examples=[1800])
    stale_after_seconds: int = Field(description="Older than this, placement excludes the cluster as stale-data",
                                     examples=[3600])
    snapshot: CapacitySnapshotState = Field(description="Its freshness, as placement reads it")
    scopes: list[SnapshotScope] = Field(description="The newest complete snapshot's rows: the cluster, each zone, each role. "
                                                    "Empty when there is none")


class SnapshotRun(Api):
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    queued: bool = Field(description="True when a run was queued; false when one was already waiting", examples=[True])


class Suggestion(Api):
    name: str = Field(description="Namespace", examples=["payments-dev"])
    cluster_id: str = Field(description="Cluster", examples=["CRC"])
    why: str = Field(description="Why it matched", examples=["name starts with"])


class Suggestions(Api):
    items: list[Suggestion] = Field(description="Up to ten matches")


# --------------------------------------------------------------------------- clusters, tiers, health


class ClusterTrust(Api):
    """How cmapi verified the cluster's API server in its last check (docs/02, "TLS: one mode per cluster", #434)."""
    source: Literal["caData", "trusted", "insecure"] = Field(
        description="caData: the import Secret's CA alone. trusted: the image's system store and the bundles of "
                    "CMAPI_TRUSTED_CA_FILE (the injected bundle and an operator's). insecure: no verification, allowed by "
                    "instance.clusterTLS for the cluster's environment", examples=["trusted"])
    downgrade: bool = Field(description="True when verification is off (source insecure): a deliberate downgrade",
                            examples=[False])
    server_name: str | None = Field(description="The import Secret's tlsServerName: the name sent in SNI and checked against the "
                                                "certificate, when it is not the host of apiUrl", examples=[None])


class ClusterFinding(Api):
    finding: str = Field(description="Redacted import finding", examples=["missing field token"])
    fix: str = Field(description="Suggested corrective action", examples=["Supply the reader's token in the import Secret."])


class ClusterDelivery(Api):
    """How an approved change reaches the cluster, from configuration (#968). GET .../sync reads Argo CD's own state live."""
    mode: Literal["argocd", "gitops", "apply"] = Field(
        description="The cluster's delivery mode: its clusters.yaml `delivery`, else integrations.yaml `delivery.mode`. "
                    "gitops: whatever applies Git main applies the folder. argocd: Argo CD applies it, and cmapi reads after "
                    "Argo CD reports it Synced. apply: cmapi's worker applies it before the merge. Read from configuration "
                    "alone, so a cluster that does not answer shows it too", examples=["argocd"])


class ClusterView(Api):
    cluster_id: str = Field(description="Cluster ID", examples=["CRC"])
    environment: str = Field(description="Environment from clusters.yaml", examples=["dev"])
    gitops_path: str = Field(description="Folder in cluster-configs", examples=["clusters/CRC"])
    writes: bool = Field(description="Whether writes are allowed", examples=[True])
    status: str = Field(description="connected, unreachable, auth_failed, not-imported, ...", examples=["connected"])
    findings: list[str] = Field(description="Import check findings", examples=[[]])
    finding_details: list[ClusterFinding] = Field(default_factory=list, description="Findings in order with a suggested fix for each")
    secret_name: str | None = Field(default=None, description="Name of the import Secret, null without a unique source")
    token_expires_at: datetime | None = Field(default=None, description="Expiry from cmapi.net/token-expires-at, when known")
    last_probe_at: datetime | None = Field(default=None, description="Last completed remote probe result, including a failed probe")
    server_version: str | None = Field(description="Kubernetes version seen", examples=["v1.35.6"])
    labels: dict[str, str] = Field(description="Metadata labels", examples=[{"region": "us-central"}])
    checked_at: datetime | None = Field(description="Last import check", examples=["2026-11-05T10:00:00Z"])
    status_since: datetime | None = Field(default=None, description="When this registry first observed the current import status. "
                                          "Null for a cluster that has never been imported.", examples=["2026-11-05T09:55:00Z"])
    trust: ClusterTrust | None = Field(default=None, description="The TLS mode of the last check; null when the import Secret was "
                                                               "refused before one was chosen, or there is none",
                                       examples=[{"source": "caData", "downgrade": False, "serverName": None}])
    delivery: ClusterDelivery = Field(description="How the cluster is delivered, from configuration: no call to the cluster or "
                                                  "Argo CD", examples=[{"mode": "argocd"}])


class ClusterList(Api):
    items: list[ClusterView] = Field(description="Every cluster this instance knows")


# --------------------------------------------------------------------------- one cluster, its health and its live reads (story #15)
# Each item of a live read names its cluster in `clusterId`, the ID of GET /api/v1/clusters: a plain string, as ClusterView's, so
# the published schema has no pattern for it. A read finds its cluster through ClusterRegistry.get, which finds only a cluster ID
# (#891), so the value always has ClusterId's form.

CacheState = Literal["ok", "stale", "loading", "forbidden", "not-served"]


class ReadCoverage(Api):
    kind: str = Field(description="The Kubernetes or OpenShift kind that the answer read", examples=["RoleBinding"])
    state: CacheState = Field(
        description="ok: read from the cluster's watch, current. stale: no good read for over 30 minutes, the objects are the "
                    "last ones read. loading: the first list has not ended. forbidden: the reader may not list the kind, so "
                    "nothing of it is shown. not-served: the cluster does not serve the kind (an OpenShift kind on plain "
                    "Kubernetes). In the last three the answer holds none of the kind, which never means that there are none",
        examples=["ok"])
    detail: str | None = Field(description="Why, when the state is not ok", examples=[None])
    as_of: datetime | None = Field(description="The last good read of the kind from the cluster", examples=["2026-12-02T10:00:00Z"])
    cache_age_seconds: float | None = Field(description="Seconds from asOf to this answer", examples=[12.4])


class CacheHealth(Api):
    kind: str = Field(description="A kind that cmapi watches on the cluster", examples=["Namespace"])
    state: Literal["ok", "stale", "loading", "forbidden", "failing"] = Field(
        description="ok: current. stale: no good read for over 30 minutes. loading: not listed yet. forbidden: the last list "
                    "or watch was refused (401 or 403). failing: listed before, and the last list or watch failed",
        examples=["ok"])
    detail: str | None = Field(description="The last error, when there is one", examples=[None])
    as_of: datetime | None = Field(description="The last good read", examples=["2026-12-02T10:00:00Z"])
    cache_age_seconds: float | None = Field(description="Seconds from asOf to this answer", examples=[3.2])


class NodeHealth(Api):
    state: Literal["ok", "stale", "loading", "forbidden", "not-watched"] = Field(
        description="The node watch: ok, stale, loading or forbidden as for a cache; not-watched on a process that keeps no "
                    "node watch", examples=["ok"])
    detail: str | None = Field(description="Why, when the state is not ok", examples=[None])
    as_of: datetime | None = Field(description="The last good read of the nodes", examples=["2026-12-02T10:00:00Z"])
    total: int | None = Field(description="Nodes on the cluster; null when not known", examples=[3])
    not_ready: int | None = Field(description="Nodes whose Ready condition is not True", examples=[0])
    cordoned: int | None = Field(description="Nodes marked unschedulable", examples=[0])
    tainted: int | None = Field(description="Nodes with a NoSchedule or NoExecute taint that capacity.yaml countTaints does not "
                                            "name", examples=[0])


class ClusterHealth(Api):
    cluster_id: str = Field(description="Cluster ID", examples=["CRC"])
    healthy: bool = Field(description="True when the cluster is connected with no import finding, each watch below is ok and "
                                      "the nodes are ok or not watched by this process, and none of them is not ready",
                          examples=[True])
    status: str = Field(description="The import status, as GET /api/v1/clusters gives it", examples=["connected"])
    findings: list[ClusterFinding] = Field(description="The redacted findings of the import checks, each with its fix",
                                           examples=[[]])
    server_version: str | None = Field(description="The Kubernetes version of the last check", examples=["v1.35.6"])
    checked_at: datetime | None = Field(description="The last import check", examples=["2026-12-02T10:00:00Z"])
    status_since: datetime | None = Field(description="When the registry first saw the current status",
                                          examples=["2026-12-02T09:55:00Z"])
    watches: list[CacheHealth] = Field(description="Each kind of the cluster's watch cache (namespaces, ResourceQuotas, "
                                                   "LimitRanges); empty when the cluster is not connected", examples=[[]])
    nodes: NodeHealth = Field(description="The cluster's nodes, from the node watch")


class PolicyRuleView(Api):
    api_groups: list[str] = Field(description="The API groups; \"\" is the core group, \"*\" every group", examples=[[""]])
    resources: list[str] = Field(description="The resources", examples=[["pods"]])
    verbs: list[str] = Field(description="The verbs", examples=[["get", "list", "watch"]])
    resource_names: list[str] = Field(description="The object names; empty means every object", examples=[[]])
    non_resource_urls: list[str] = Field(alias="nonResourceURLs", description="Non-resource URLs, for a ClusterRole only",
                                          examples=[[]])


class ObjectMeta(Api):
    """The metadata that every object of a live read carries."""
    cluster_id: str = Field(description="The cluster the object is on", examples=["CRC"])
    name: str = Field(description="The object's name", examples=["admin"])
    namespace: str | None = Field(description="Its namespace; null for a cluster-scoped object", examples=["payments-dev"])
    labels: dict[str, str] = Field(description="Its labels", examples=[{"cmapi.net/managed": "true"}])
    annotations: dict[str, str] = Field(description="Its annotations, without kubectl's last-applied-configuration copy",
                                        examples=[{}])
    created_at: str | None = Field(description="metadata.creationTimestamp", examples=["2026-11-20T08:00:00Z"])


class RoleView(ObjectMeta):
    rules: list[PolicyRuleView] = Field(description="What the role grants")
    aggregated: bool | None = Field(default=None, description="For a ClusterRole: whether an aggregationRule fills its rules from "
                                                              "other ClusterRoles; null for a Role", examples=[False])


class SubjectView(Api):
    kind: str = Field(description="User, Group or ServiceAccount", examples=["Group"])
    name: str = Field(description="The subject's name, compared byte for byte", examples=["payments-admins"])
    namespace: str | None = Field(description="A ServiceAccount's namespace. One that the binding does not name is the "
                                              "RoleBinding's own, as the authorizer reads it; null on a ClusterRoleBinding, "
                                              "where such a subject matches no ServiceAccount", examples=[None])
    api_group: str | None = Field(description="The subject's apiGroup", examples=["rbac.authorization.k8s.io"])


class RoleRefView(Api):
    api_group: str | None = Field(description="rbac.authorization.k8s.io", examples=["rbac.authorization.k8s.io"])
    kind: str | None = Field(description="Role or ClusterRole", examples=["ClusterRole"])
    name: str | None = Field(description="The role's name", examples=["admin"])


class BindingView(ObjectMeta):
    """A binding as it is on the cluster, and whether cmapi made it: a read passes no judgement on a binding that cmapi did
    not create (#986)."""
    role_ref: RoleRefView = Field(description="The role the binding grants")
    subjects: list[SubjectView] = Field(description="Each subject once, as the authorizer matches them")
    managed_by: Literal["cmapi"] | None = Field(
        description="cmapi when the binding carries cmapi.net/managed: \"true\" (made through cmapi); null otherwise",
        examples=[None])


class SccView(ObjectMeta):
    priority: int | None = Field(description="The SCC's priority; null is 0", examples=[10])
    users: list[str] = Field(description="The users that the SCC's own users field lets use it", examples=[[]])
    groups: list[str] = Field(description="The groups that its groups field lets use it", examples=[["system:cluster-admins"]])
    allow_privileged_container: bool = Field(description="allowPrivilegedContainer", examples=[False])
    allow_privilege_escalation: bool = Field(description="allowPrivilegeEscalation; unset is true", examples=[True])
    allow_host_network: bool = Field(description="allowHostNetwork", examples=[False])
    allow_host_pid: bool = Field(alias="allowHostPID", description="allowHostPID", examples=[False])
    read_only_root_filesystem: bool = Field(description="readOnlyRootFilesystem", examples=[False])
    run_as_user: str | None = Field(description="runAsUser.type", examples=["MustRunAsRange"])
    se_linux_context: str | None = Field(description="seLinuxContext.type", examples=["MustRunAs"])
    volumes: list[str] = Field(description="The volume types it allows", examples=[["configMap", "secret"]])
    allowed_capabilities: list[str] = Field(description="allowedCapabilities", examples=[[]])


class UserView(ObjectMeta):
    full_name: str | None = Field(description="fullName", examples=["Pat Doe"])
    identities: list[str] = Field(description="The user's identities, <provider>:<user name at the provider>. Empty means "
                                              "the User was made by hand and nobody has logged in as it", examples=[["ldap:pdoe"]])
    groups: list[str] | None = Field(description="The OpenShift groups whose users list holds the name, byte-exact, sorted; "
                                                 "null when the groups cannot be read (coverage says why)",
                                     examples=[["payments-admins"]])


class GroupView(ObjectMeta):
    users: list[str] = Field(description="The members, each once, sorted", examples=[["pdoe"]])


class ListPage(Api):
    cluster_id: str = Field(description="The cluster that was read", examples=["CRC"])
    page: PageInfo = Field(description="Paging")
    letters: dict[str, int] = Field(description="Rows per first letter of the name", examples=[{"A": 2}])
    coverage: list[ReadCoverage] = Field(description="Each kind that the answer read, with its state and age. A kind whose "
                                                     "state is not ok or stale adds none of its objects")


class RoleList(ListPage):
    items: list[RoleView] = Field(description="One page of roles, by name")


class BindingList(ListPage):
    items: list[BindingView] = Field(description="One page of bindings, by name")


class SccList(ListPage):
    items: list[SccView] = Field(description="One page of SecurityContextConstraints, by name")


class UserList(ListPage):
    items: list[UserView] = Field(description="One page of users, by name")


class GroupList(ListPage):
    items: list[GroupView] = Field(description="One page of groups, by name")


class UserRead(Api):
    user: UserView = Field(description="The user")
    coverage: list[ReadCoverage] = Field(description="Each kind that the answer read")


class GroupRead(Api):
    group: GroupView = Field(description="The group")
    coverage: list[ReadCoverage] = Field(description="Each kind that the answer read")


class AccessGrant(Api):
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    kind: Literal["RoleBinding", "ClusterRoleBinding", "SecurityContextConstraints"] = Field(
        description="What grants the access: a binding, or an SCC", examples=["RoleBinding"])
    name: str = Field(description="The binding's or the SCC's name", examples=["payments-admins-edit"])
    namespace: str | None = Field(description="The RoleBinding's namespace, where the grant holds; null for a cluster-wide "
                                              "grant", examples=["payments-dev"])
    path: Literal["direct", "group", "scc-users", "scc-groups", "scc-rbac"] = Field(
        description="direct: the binding names the user (or, for a group, the group). group: it names a group that the user is "
                    "in (`via`). scc-users and scc-groups: the SCC's own users or groups field names the user or the group "
                    "(`via` for the group). scc-rbac: a role bound to the subject grants `use` on the SCC (`via` names that "
                    "binding as <kind>/<namespace>/<name>)", examples=["group"])
    via: str | None = Field(description="The group, or the binding, the access comes through", examples=["payments-admins"])
    role_ref: RoleRefView | None = Field(description="The role a binding grants; null for an SCC")
    managed_by: Literal["cmapi"] | None = Field(description="cmapi when the binding was made through cmapi", examples=[None])


class AccessGrantList(ListPage):
    subject: str = Field(description="The user or group the grants are for", examples=["pdoe"])
    items: list[AccessGrant] = Field(description="One page of grants, by name")


class ArgoResource(Api):
    kind: str = Field(description="The resource's kind", examples=["Namespace"])
    namespace: str | None = Field(description="Its namespace", examples=[None])
    name: str = Field(description="Its name", examples=["payments-dev"])
    status: str = Field(description="Its sync status: Synced, OutOfSync or Unknown", examples=["OutOfSync"])
    requires_pruning: bool = Field(description="Argo CD would delete it at the next pruning sync", examples=[False])


class ArgoCondition(Api):
    type: str = Field(description="The condition's type", examples=["SyncError"])
    message: str = Field(description="Its message, at most 300 characters", examples=["one or more objects failed to apply"])


class ApplicationSync(Api):
    namespace: str = Field(description="The Application's namespace (integrations.yaml delivery.argocd.namespace)",
                           examples=["openshift-gitops"])
    name: str = Field(description="The Application's name", examples=["cluster-configs-crc"])
    state: Literal["found", "not-found", "forbidden", "unreadable"] = Field(
        description="found: read. not-found: the Application does not exist. forbidden: the reader may not get it. "
                    "unreadable: the answer could not be read", examples=["found"])
    detail: str | None = Field(description="Why, when it was not read", examples=[None])
    sync: str | None = Field(description="status.sync.status: Synced, OutOfSync or Unknown", examples=["Synced"])
    revision: str | None = Field(description="status.sync.revision: the Git commit compared", examples=["9cd975b0"])
    health: str | None = Field(description="status.health.status", examples=["Healthy"])
    operation_phase: str | None = Field(description="status.operationState.phase of the last sync", examples=["Succeeded"])
    operation_message: str | None = Field(description="Its message, at most 300 characters", examples=[None])
    reconciled_at: str | None = Field(description="status.reconciledAt", examples=["2026-12-02T10:00:00Z"])
    conditions: list[ArgoCondition] = Field(description="status.conditions", examples=[[]])
    resources: int | None = Field(description="The resources the Application tracks", examples=[12])
    out_of_sync: list[ArgoResource] = Field(description="Each resource that is not Synced or would be pruned, at most 100",
                                            examples=[[]])


class ClusterSync(Api):
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    mode: str = Field(description="The cluster's delivery mode: argocd, gitops or apply (clusters.yaml delivery, else "
                                  "integrations.yaml delivery.mode)", examples=["argocd"])
    state: Literal["read", "not-applicable"] = Field(
        description="read: the Argo CD Applications that deliver the cluster were read. not-applicable: no Argo CD Application "
                    "of cmapi's delivers it (apply mode, or gitops without delivery.signal argocd)", examples=["read"])
    detail: str | None = Field(description="Why, when not applicable", examples=[None])
    applications: list[ApplicationSync] = Field(description="The root Application, or one Application for each managed "
                                                            "namespace when delivery.argocd.rootApplication names one per "
                                                            "namespace", examples=[[]])
    read_at: datetime = Field(description="When the Applications were read, live", examples=["2026-12-02T10:00:00Z"])


class DriftDifference(Api):
    object: str = Field(description="<Kind>/<name> of the object", examples=["ResourceQuota/payments-dev-quota"])
    field: str = Field(description="What differs: a label, an annotation, a field path; empty for the whole object",
                       examples=["spec.hard.requests.cpu"])
    git: Any = Field(description="The value in Git; null for absent", examples=["4"])
    live: Any = Field(description="The value on the cluster; null for absent", examples=["8"])
    removal: bool = Field(description="An object that Git no longer holds and the cluster still has", examples=[False])


class NamespaceDrift(Api):
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    namespace: str = Field(description="The namespace", examples=["payments-dev"])
    state: Literal["in-sync", "drift", "pending"] = Field(
        description="in-sync: the cluster holds what Git holds. drift: it does not (differences, driftedKeys). pending: an open "
                    "request holds the namespace, so a difference may be the change on its way", examples=["in-sync"])
    open_request: OpenRequestRef | None = Field(description="The open request that holds the namespace, or null",
                                                examples=[None])
    compared: str = Field(description="What was compared, in words",
                          examples=["1 Namespace, 1 ResourceQuota and 1 LimitRange match the plan"])
    differences: list[DriftDifference] = Field(description="Each object or value of Git that the cluster does not hold as Git "
                                                           "holds it", examples=[[]])
    drifted_keys: list[DriftedKey] = Field(description="Each governed, extra or operator-only key of the Namespace whose value "
                                                       "differs, in either direction, leaving out the keys only the cluster "
                                                       "writes (liveOnlyKeys)", examples=[[]])
    git_commit: str = Field(description="The commit of the default branch that was read", examples=["9cd975b0e1f2"])
    read_at: datetime = Field(description="When the cluster was read, live", examples=["2026-12-02T10:00:00Z"])


class Health(Api):
    status: str = Field(description="ok, or degraded when the database does not answer", examples=["ok"])
    instance: str = Field(description="Instance name", examples=["nonprod"])
    version: str = Field(description="cmapi version", examples=["0.2.0"])
    issuer: str = Field(description="OIDC issuer trusted", examples=["https://keycloak.apps-crc.testing/realms/cmapi"])
    audience: str = Field(description="Token audience required", examples=["cmapi-nonprod"])
    database: str = Field(description="ok or an error class", examples=["ok"])
    git: str = Field(description="Repository the bot writes to", examples=["cmapi/cluster-configs-nonprod"])
    clusters: dict[str, str] = Field(description="Cluster ID to import status", examples=[{"CRC": "connected"}])
    oldest_due_job_seconds: float | None = Field(default=None, description="Age of the oldest job no worker has claimed; it grows when the worker is dead. Null when the database cannot say", examples=[0.0])


class TierCatalogView(BaseModel):
    """Body of GET /tiers: the catalog as core/tiers.py describes it."""
    model_config = ConfigDict(extra="allow")
    catalog_hash: str = Field(alias="catalogHash", description="Hash of the catalog", examples=["dec3e603bf8d"])
    sizable: list[str] = Field(description="Quota keys a request may size", examples=[["requests.cpu", "requests.memory", "pods"]])
    overridable: list[str] = Field(default_factory=list, description="More keys that a custom-tier request can change: a quota key, or limitRange.<kind>.<part>.<resource>. A value that differs from the tier needs the beyond-tier approval", examples=[["requests.storage", "limitRange.container.max.cpu"]])
    environments: dict[str, Any] = Field(description="Per environment: tiers, custom bounds, and storageLimitRange.enabled: whether cmapi renders the storage LimitRange <ns>-limits-storage and takes limitRange.pvc.* values (off unless tiers.yaml turns it on)", examples=[{"dev": {"tiers": [], "custom": {}, "storageLimitRange": {"enabled": False}}}])


class TierValues(Api):
    name: str = Field(description="The tier's name", examples=["small"])
    order: int = Field(description="Its place among the tiers, smallest first", examples=[1])
    description: str = Field(description="What it is for", examples=["Small team namespace"])
    custom: bool = Field(description="True for the custom tier, whose sizable values come from each approved request",
                         examples=[False])
    hash: str = Field(description="The resolved tier's hash: what a namespace rendered from it now carries as "
                                  "`cmapi.net/tier-hash`", examples=["5e1f2a9c0b3d"])
    quota: dict[str, str] = Field(description="The quota it renders. For the custom tier, only the keys that are not sizable",
                                  examples=[{"requests.cpu": "4", "requests.memory": "8Gi", "pods": "20"}])
    limit_range: dict[str, Any] = Field(description="The LimitRange values it renders, by item type and part",
                                        examples=[{"container": {"default": {"cpu": "500m", "memory": "512Mi"}}}])


class TierView(Api):
    name: str = Field(description="The tier", examples=["small"])
    catalog_hash: str = Field(description="The catalog's hash, as GET /api/v1/tiers gives it", examples=["dec3e603bf8d"])
    environments: dict[str, TierValues] = Field(description="The tier resolved in each environment asked for that offers it: "
                                                            "the catalog's defaults, the tier and the environment's override, "
                                                            "merged key by key")


class TierNamespaceRow(Api):
    name: str = Field(description="Namespace", examples=["payments-dev"])
    cluster_id: str = Field(description="Cluster", examples=["CRC"])
    env: str = Field(description="Its environment (`cmapi.net/env`)", examples=["dev"])
    team: str | None = Field(description="Team, from the label that metadata-keys.yaml names in `teamKey`", examples=["payments"])
    rendered_hash: str | None = Field(description="`cmapi.net/tier-hash` of its ResourceQuota on the cluster: the catalog it was "
                                                  "rendered from. Null when it has no quota of cmapi's rendering",
                                      examples=["5e1f2a9c0b3d"])
    current_hash: str | None = Field(description="The hash of the tier in its environment now. Null when the environment no "
                                                 "longer offers the tier", examples=["5e1f2a9c0b3d"])
    state: Literal["current", "outdated"] | None = Field(
        description="The observed quota compared with the offered tier. Null until the quota is listed or when there "
                    "is no applicable quota or offered tier to compare.", examples=["current"])
    open_request: str | None = Field(description="The open request that holds the namespace", examples=[None])


class TierNamespacePage(Api):
    items: list[TierNamespaceRow] = Field(description="One page, by name")
    page: PageInfo = Field(description="Paging")
    letters: dict[str, int] = Field(description="Rows per first letter", examples=[{"P": 3}])
    facets: dict[str, int] = Field(description="Over the other filters: how many are `current` and how many `outdated`",
                                   examples=[{"current": 3, "outdated": 1}])


class MetadataKeysView(Api):
    """Body of GET /api/v1/metadata-keys (#336): this instance's metadata-keys.yaml as the JSON Schema 2020-12 of a new
    namespace's labels and annotations. Each object is the one that the API document holds at NamespaceCreate.labels and
    .annotations, without the title, description and examples that the document puts around it."""
    labels: dict[str, Any] = Field(
        description="The JSON Schema of NamespaceCreate.labels on this instance: each declared key with its rule, which keys "
                    "are required, which cmapi fills in (x-cmapi-derived-from) and which only an operator may set "
                    "(x-cmapi-operator-only). Each key's x-cmapi-edit says how it may change on an existing namespace "
                    "(#481): mode fixed, automatic, required or optional, the reason a person sees, and sensitive when a "
                    "change of it adds one approval",
        examples=[{"type": "object", "properties": {"cmapi.net/team": {"type": "string", "pattern": "^(?:^[a-z0-9-]{2,40}$)$",
                                                                       "title": "Team", "x-cmapi-rule": "must match ^[a-z0-9-]{2,40}$",
                                                                       "x-cmapi-edit": {"mode": "required",
                                                                                        "reason": "Required on every namespace.",
                                                                                        "sensitive": False}}},
                   "required": ["cmapi.net/team"]}])
    annotations: dict[str, Any] = Field(
        description="The JSON Schema of NamespaceCreate.annotations on this instance, in the same form",
        examples=[{"type": "object", "properties": {"cmapi.net/team-dl": {"type": "string", "title": "Team DL",
                                                                          "x-cmapi-format": "email-in-domains"}},
                   "required": ["cmapi.net/team-dl"]}])
    expiration: dict[str, Any] = Field(
        alias="x-cmapi-expiration",
        description="NamespaceCreate.expiresAt's x-cmapi-expiration (#479): the expiration rules of each environment that "
                    "this instance serves, from expiration.yaml; {\"enabled\": false} alone where it takes no expiry",
        examples=[{"environments": {"dev": {"enabled": True, "allowedAtCreate": True, "maxLifetimeDays": 180,
                                            "notifyDaysBefore": [14, 7, 1], "graceDays": 7}, "prod": {"enabled": False}}}])


class PruneConfirm(RequestBody):
    namespace: str = Field(description="Namespace whose delete is awaiting a prune", examples=["payments-dev"])
    cluster_id: str | None = Field(default=None, description="Cluster, when the name is ambiguous", examples=["CRC"])


# --------------------------------------------------------------------------- ServiceAccounts and their grants (story #23)

SA_LABELS_EXAMPLE = {"cmapi.net/team": "payments"}
SA_ANNOTATIONS_EXAMPLE = {"cmapi.net/team-dl": "payments-team@ephico2real.com"}
ON_BEHALF_OF = "Username or employee ID of the person the request is for, sent by a service or an automation account"


class ServiceAccountCreate(RequestBody):
    name: str = Field(description="The ServiceAccount's name: a DNS-1123 subdomain, not one that the platform makes in every "
                                  "namespace (default, builder, deployer), and not one in the namespace already",
                      examples=["payments-deployer"])
    labels: dict[str, str] = Field(default_factory=dict, description="Its labels, by the same key classes and rules as a "
                                                                     "namespace's (docs/02, Labels and annotations): the "
                                                                     "governed required keys must be present",
                                   examples=[SA_LABELS_EXAMPLE])
    annotations: dict[str, str] = Field(default_factory=dict, description="Its annotations, by the same rules",
                                        examples=[SA_ANNOTATIONS_EXAMPLE])
    on_behalf_of: str | None = Field(default=None, description=ON_BEHALF_OF, examples=[None])
    justification: str | None = Field(default=None, description="Why the ServiceAccount is needed",
                                      examples=["The payments pipeline deploys with it"])


class GrantCreate(RequestBody):
    """A role for the ServiceAccount of the path, in its namespace. The subject is always that ServiceAccount: the body has no
    subject, so a grant to a user, a group or a ServiceAccount of another namespace cannot be sent (422 validation-failed).
    It is written as a RoleBinding in the ServiceAccount's namespace, never a ClusterRoleBinding: a ClusterRole grant is
    namespace-scoped too (the owner, 2026-12-02)."""
    kind: Literal["ClusterRole", "Role"] = Field(description="ClusterRole: one that the environment's allowlist names "
                                                             "(access.yaml clusterRoles; by default view, edit and admin), "
                                                             "bound in the ServiceAccount's namespace only. Role: a Role of the "
                                                             "ServiceAccount's namespace", examples=["ClusterRole"])
    name: str = Field(description="The role's name, read live before the plan. A ClusterRole off the allowlist is 422 "
                                  "policy-violation `not_allowlisted`, whose detail names the allowed ones; cluster-admin is "
                                  "never on it. A role that would let the ServiceAccount write RBAC objects, escalate or bind a "
                                  "role, impersonate a user or a group, or use an SCC is 422 `role_unsafe`, except the "
                                  "allowlisted ClusterRole admin, whose Role and RoleBinding writes are what it is; an admin "
                                  "grant needs one more approval (approver-platform, the shipped rules)", examples=["edit"])
    on_behalf_of: str | None = Field(default=None, description=ON_BEHALF_OF, examples=[None])
    justification: str | None = Field(default=None, description="Why the ServiceAccount needs the role",
                                      examples=["The pipeline deploys the payments service"])


class SccGrantCreate(RequestBody):
    scc: str = Field(description="An SCC that the environment's allowlist names (access.yaml sccs; by default nonroot-v2 "
                                 "and anyuid). Off the list it is 422 policy-violation `not_allowlisted`, whose detail names "
                                 "the allowed ones. It is granted by a RoleBinding in the ServiceAccount's namespace to the "
                                 "cluster's ClusterRole system:openshift:scc:<scc>, which must exist and grant only `use` on that "
                                 "SCC (`scc_role_unusable` otherwise). anyuid needs one more approval (approver-platform, the "
                                 "shipped rules)", examples=["anyuid"])
    on_behalf_of: str | None = Field(default=None, description=ON_BEHALF_OF, examples=[None])
    justification: str | None = Field(default=None, description="Why the ServiceAccount needs the SCC",
                                      examples=["The vendor image runs as a fixed UID"])


class ServiceAccountMetadataPatch(RequestBody):
    labels: dict[str, str | None] | None = Field(default=None, description="JSON merge patch (RFC 7396): a value sets a key, "
                                                                           "null removes it, a key left out stays",
                                                 examples=[{"app.ephico2real.com/component": "deployer"}])
    annotations: dict[str, str | None] | None = Field(default=None, description="The same, for annotations", examples=[None])
    on_behalf_of: str | None = Field(default=None, description=ON_BEHALF_OF, examples=[None])
    justification: str | None = Field(default=None, description="Why", examples=["Name the component"])


class ServiceAccountMetadataPut(RequestBody):
    labels: dict[str, str] = Field(description="The governed and team labels the ServiceAccount carries after the change: each "
                                               "one that Git holds and this leaves out is removed. System keys stay, and so "
                                               "does any other key that this does not name", examples=[SA_LABELS_EXAMPLE])
    annotations: dict[str, str] = Field(description="The same, for annotations", examples=[SA_ANNOTATIONS_EXAMPLE])
    on_behalf_of: str | None = Field(default=None, description=ON_BEHALF_OF, examples=[None])
    justification: str | None = Field(default=None, description="Why", examples=["Replace the keys"])


class ObjectMetadata(Api):
    labels: dict[str, str] = Field(description="Its labels", examples=[SA_LABELS_EXAMPLE])
    annotations: dict[str, str] = Field(description="Its annotations", examples=[SA_ANNOTATIONS_EXAMPLE])


ETAG_OF_FOLDER = ("The namespace's entity tag, as `GET .../namespaces/{ns}` gives it: a ServiceAccount and its grants are files "
                  "of the namespace's folder. Send it, in double quotes, as `If-Match` on a delete or a change of metadata. "
                  "Compare it; never parse it")


class GrantView(Api):
    name: str = Field(description="The RoleBinding's name: the `grant` of `DELETE .../grants/{grant}`",
                      examples=["payments-deployer-edit"])
    kind: Literal["ClusterRole", "Role"] = Field(description="The kind of the role it binds. Either way the binding is a "
                                                             "RoleBinding in the ServiceAccount's namespace", examples=["ClusterRole"])
    role: str = Field(description="The role it binds: an allowlisted ClusterRole (by default view, edit or admin) or a Role "
                                  "of the namespace, for the grants cmapi writes", examples=["edit"])
    managed: bool = Field(description="cmapi wrote it: Git holds it with cmapi.net/managed, with this ServiceAccount as its "
                                      "one subject. Only such a grant is removed through cmapi", examples=[True])
    on_cluster: bool = Field(description="The cluster has it now, read live", examples=[True])
    in_git: bool = Field(description="Git holds it", examples=[True])


class SccGrantView(Api):
    name: str = Field(description="The RoleBinding's name", examples=["payments-deployer-scc-anyuid"])
    scc: str = Field(description="The SCC: the `scc` of `DELETE .../scc/{scc}`", examples=["anyuid"])
    managed: bool = Field(description="cmapi wrote it", examples=[True])
    on_cluster: bool = Field(description="The cluster has it now, read live", examples=[True])
    in_git: bool = Field(description="Git holds it", examples=[True])


class ServiceAccountView(ClusterScoped):
    namespace: str = Field(description="The namespace", examples=["payments-dev"])
    name: str = Field(description="The ServiceAccount's name", examples=["payments-deployer"])
    managed: bool = Field(description="cmapi manages it: Git holds it with cmapi.net/managed. Only such a ServiceAccount can be "
                                      "granted, changed or deleted through cmapi", examples=[True])
    managed_by: Literal["cmapi", "platform", "other"] = Field(
        description="Who manages it: cmapi (`managed`), the platform (default, builder and deployer, which its controllers "
                    "make in every namespace), or other (made outside cmapi, by hand or by another tool)", examples=["cmapi"])
    on_cluster: bool = Field(description="The cluster has it now, read live", examples=[True])
    labels: dict[str, str] = Field(description="Its live labels; empty when the cluster does not have it",
                                   examples=[SA_LABELS_EXAMPLE])
    annotations: dict[str, str] = Field(description="Its live annotations", examples=[SA_ANNOTATIONS_EXAMPLE])
    git: ObjectMetadata | None = Field(description="Its labels and annotations in Git, the desired state; null when Git does not "
                                                   "hold it")
    grants: list[GrantView] = Field(description="Each RoleBinding of the namespace that gives it a role, live or in Git, as "
                                                "`GET .../grants` lists them")
    sccs: list[SccGrantView] = Field(description="Each RoleBinding of the namespace that gives it an SCC, live or in Git, as "
                                                 "`GET .../scc` lists them")
    etag: str = Field(description=ETAG_OF_FOLDER, examples=["3f9a1c0b7e2d4a68"])


class ServiceAccountList(Api):
    # Named at the top as well as in each item, so an empty page still says which cluster it read (#1037; see AdoptionList).
    cluster_id: str = Field(description="The cluster that was read", examples=["CRC"])
    items: list[ServiceAccountView] = Field(description="Each ServiceAccount of the namespace, on the cluster or in Git, by name")


class GrantList(ClusterScoped):
    namespace: str = Field(description="The namespace", examples=["payments-dev"])
    service_account: str = Field(description="The ServiceAccount", examples=["payments-deployer"])
    items: list[GrantView] = Field(description="Each RoleBinding of the namespace, on the cluster or in Git, that names the "
                                               "ServiceAccount as a subject, by name")
    etag: str = Field(description=ETAG_OF_FOLDER, examples=["3f9a1c0b7e2d4a68"])


class SccGrantList(ClusterScoped):
    namespace: str = Field(description="The namespace", examples=["payments-dev"])
    service_account: str = Field(description="The ServiceAccount", examples=["payments-deployer"])
    items: list[SccGrantView] = Field(description="Each RoleBinding of the namespace, on the cluster or in Git, that binds a "
                                                  "system:openshift:scc:<name> ClusterRole to the ServiceAccount, by name. A "
                                                  "grant through the SCC's own users or groups fields is not cmapi's and not "
                                                  "listed")
    etag: str = Field(description=ETAG_OF_FOLDER, examples=["3f9a1c0b7e2d4a68"])


class KeyState(Api):
    value: str = Field(description="The value: Git's, or the live one for an unmanaged key", examples=["payments"])
    owner: Literal["system", "operator", "governed", "team", "reserved", "disallowed", "unmanaged"] = Field(
        description="Who may set it (docs/02, Labels and annotations): system (cmapi's renderer), operator (an operator only), "
                    "governed (a key that metadata-keys.yaml declares), team (a key that allowOther admits), reserved (the "
                    "platform's prefixes, kept as Git holds it), disallowed (no rule admits it: a change may remove it, "
                    "never set it), or unmanaged: on the cluster and not in Git",
        examples=["governed"])


class ServiceAccountMetadataView(ClusterScoped):
    namespace: str = Field(description="The namespace", examples=["payments-dev"])
    service_account: str = Field(description="The ServiceAccount", examples=["payments-deployer"])
    etag: str = Field(description=ETAG_OF_FOLDER, examples=["3f9a1c0b7e2d4a68"])
    labels: dict[str, KeyState] = Field(description="Each label in Git with its class, and each live label that Git does not hold "
                                                    "as unmanaged", examples=[{"cmapi.net/team": {"value": "payments",
                                                                                                  "owner": "governed"}}])
    annotations: dict[str, KeyState] = Field(description="The same, for annotations",
                                             examples=[{"cmapi.net/team-dl": {"value": "payments-team@ephico2real.com",
                                                                             "owner": "governed"}}])


# --------------------------------------------------------------------------- capacity history and forecast (#27)

class HistoryResource(Api):
    unit: Literal["millicores", "bytes"] = Field(description="The unit of the amounts", examples=["millicores"])
    capacity: int | None = Field(description="The nodes' `status.capacity`, the bucket's mean", examples=[8000])
    allocatable: int | None = Field(description="The counted nodes' allocatable, the bucket's mean", examples=[7500])
    requested: int | None = Field(description="Live pods' requests (Thanos), the bucket's mean; null when not measured",
                                  examples=[None])
    limits: int | None = Field(description="Live pods' limits (Thanos), the bucket's mean; null when not measured",
                               examples=[None])
    quota_committed: int | None = Field(description="What cmapi's quotas committed, the bucket's mean (cluster scope only)",
                                        examples=[8000])
    used_avg: int | None = Field(description="Average use (Thanos), the bucket's mean; null when not measured", examples=[None])
    used_peak: int | None = Field(description="Peak use (Thanos), the bucket's highest; null when not measured", examples=[None])
    limit: int | None = Field(description="The size × overcommit that the commitment is measured against: clusters.yaml "
                                          "simulatedCapacity when set, else the allocatable (cluster scope only)",
                              examples=[15000])
    commitment: float | None = Field(description="quotaCommitted ÷ limit (cluster scope only)", examples=[0.5333])


class HistoryPoint(Api):
    at: datetime = Field(description="The start of the bucket (for `interval`, the end of the snapshot's interval)",
                         examples=["2026-11-26T17:00:00Z"])
    complete: bool = Field(description="Every snapshot the bucket should hold is there and complete", examples=[True])
    samples: int = Field(description="The complete snapshots in the bucket", examples=[2])
    expected: int = Field(description="The snapshots the bucket holds at the snapshot interval", examples=[2])
    detail: str | None = Field(description="Why the bucket is not complete: a snapshot's own reason, or the count it has",
                               examples=[None])
    cpu: HistoryResource | None = Field(description="CPU, in millicores; null when the bucket has no complete snapshot")
    memory: HistoryResource | None = Field(description="Memory, in bytes; null when the bucket has no complete snapshot")
    pods: dict[str, int | None] | None = Field(description="`allocatable` and `running`, the bucket's means",
                                               examples=[{"allocatable": 250, "running": None}])
    nodes: dict[str, int | None] | None = Field(description="`total`, `schedulable` and `notReady`, the bucket's highest",
                                                examples=[{"total": 1, "schedulable": 1, "notReady": 0}])


class ClusterCapacityHistory(Api):
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    env: str = Field(description="Its environment", examples=["dev"])
    scope: str = Field(description="`cluster`, `zone:<name>` or `role:<worker|infra|master>`", examples=["cluster"])
    resolution: Literal["interval", "1h", "1d"] = Field(description="The width of each point", examples=["1h"])
    from_: datetime = Field(alias="from", description="The start of the span", examples=["2026-11-26T00:00:00Z"])
    to: datetime = Field(description="The end of the span", examples=["2026-11-27T00:00:00Z"])
    interval_seconds: int = Field(description="capacity.yaml `snapshotInterval` now, in seconds", examples=[1800])
    points: list[HistoryPoint] = Field(description="The buckets that hold any stored snapshot, oldest first. A bucket with no "
                                                   "snapshot is not listed: the gap between two points is the missing data")


class FleetResource(Api):
    unit: Literal["millicores", "bytes"] = Field(description="The unit of the amounts", examples=["millicores"])
    allocatable: int | None = Field(description="The sum over the included clusters", examples=[15000])
    requested: int | None = Field(description="The sum; null when any included cluster did not measure it", examples=[None])
    quota_committed: int | None = Field(description="The sum of committed quota", examples=[8000])
    used_avg: int | None = Field(description="The sum of average use; null when any included cluster did not measure it",
                                 examples=[None])
    limit: int | None = Field(description="The sum of each cluster's size × overcommit", examples=[30000])
    coincident_peak_upper: int | None = Field(description="The sum of the clusters' peaks: an upper bound, since peaks on "
                                                          "different clusters are rarely at the same time", examples=[None])
    headroom: int | None = Field(description="The sum of each cluster's limit − committed, each floored at 0", examples=[22000])
    commitment: float | None = Field(description="Summed committed ÷ summed limit, never an average of ratios",
                                     examples=[0.2667])
    utilisation: float | None = Field(description="Summed average use ÷ summed allocatable", examples=[None])


class FleetPoint(Api):
    at: datetime = Field(description="The start of the bucket", examples=["2026-11-26T17:00:00Z"])
    matching: int = Field(description="The group's clusters", examples=[1])
    included: int = Field(description="The clusters with a complete snapshot in the bucket", examples=[1])
    coverage: float = Field(description="included ÷ matching", examples=[1.0])
    excluded: list[str] = Field(description="The clusters left out of the bucket: no complete snapshot in it", examples=[[]])
    cpu: FleetResource | None = Field(description="CPU, in millicores; null when no cluster is included")
    memory: FleetResource | None = Field(description="Memory, in bytes; null when no cluster is included")


class FleetGroupHistory(Api):
    key: dict[str, str | None] = Field(description="The group's value of each `groupBy` key",
                                       examples=[{"region": "us-central", "environment": "dev"}])
    name: str = Field(description="The values joined, `—` for a cluster without one", examples=["us-central · dev"])
    cluster_ids: list[str] = Field(description="The group's clusters", examples=[["CRC"]])
    points: list[FleetPoint] = Field(description="One per bucket that any of its clusters has a snapshot in, oldest first")


class FleetCapacityHistory(Api):
    group_by: list[str] = Field(description="The keys of the groups", examples=[["region", "environment"]])
    resolution: Literal["1h", "1d"] = Field(description="The width of each point", examples=["1d"])
    from_: datetime = Field(alias="from", description="The start of the span", examples=["2026-11-20T00:00:00Z"])
    to: datetime = Field(description="The end of the span", examples=["2026-11-27T00:00:00Z"])
    hidden_clusters: int = Field(description="Clusters of environments where the caller lacks capacity:read, left out "
                                             "unnamed", examples=[0])
    groups: list[FleetGroupHistory] = Field(description="The groups, by name")


class ForecastTarget(Api):
    warn: float = Field(description="capacity.yaml `targets.<env>.commitment.warn`; the strictest of the group's "
                                    "environments", examples=[0.85])
    critical: float = Field(description="capacity.yaml `targets.<env>.commitment.critical`", examples=[0.95])


class ForecastResource(Api):
    commitment_now: float | None = Field(description="The trend's commitment today", examples=[0.61])
    commitment_slope_per_day: float | None = Field(description="Its change per day", examples=[0.004])
    request_ratio_now: float | None = Field(description="The trend of requested ÷ allocatable today; null when not measured",
                                            examples=[None])
    request_ratio_slope_per_day: float | None = Field(description="Its change per day", examples=[None])
    days_to_warn: float | None = Field(description="Days until the trend reaches the warn target: 0 when it is there, null "
                                                   "when it is not rising or there is too little history", examples=[60.0])
    days_to_critical: float | None = Field(description="The same for the critical target", examples=[85.0])
    target: ForecastTarget = Field(description="The targets")


class ForecastGroup(Api):
    key: dict[str, str | None] = Field(description="The group's value of each `groupBy` key", examples=[{"environment": "dev"}])
    name: str = Field(description="The values joined", examples=["dev"])
    cluster_ids: list[str] = Field(description="The group's clusters", examples=[["CRC"]])
    state: Literal["ok", "insufficient-history"] = Field(
        description="`insufficient-history` until 30 days of the last 90 have a complete snapshot of every cluster of the "
                    "group (docs/02); the figures are then null", examples=["insufficient-history"])
    history_days: int = Field(description="The days of the last 90 that count", examples=[3])
    cpu: ForecastResource = Field(description="CPU")
    memory: ForecastResource = Field(description="Memory")


class CapacityForecast(Api):
    as_of: date = Field(description="The day the trend is read for", examples=["2026-11-27"])
    window_days: int = Field(description="The days of history the trend is fitted to", examples=[90])
    min_history_days: int = Field(description="The days needed before a forecast is given", examples=[30])
    group_by: list[str] = Field(description="The keys of the groups", examples=[["environment"]])
    hidden_clusters: int = Field(description="Clusters left out because the caller lacks capacity:read there", examples=[0])
    groups: list[ForecastGroup] = Field(description="The groups, by name")


# --------------------------------------------------------------------------- usage and analysis (#27, #29)

class UsageWindowFigures(Api):
    now: int | None = Field(description="Usage now; null unless `state` is ok", examples=[350])
    mean: int | None = Field(description="The mean over the window", examples=[300])
    p95: int | None = Field(description="The 95th percentile over the window, of 5-minute samples", examples=[600])
    peak: int | None = Field(description="The highest 5-minute sample of the window", examples=[900])
    requested: int | None = Field(description="The live pods' requests now (Thanos)", examples=[2000])
    limits: int | None = Field(description="The live pods' limits now (Thanos)", examples=[4000])
    quota: int | None = Field(description="The binding hard of the unscoped ResourceQuotas, from the API's watch; null with "
                                          "none, and when cmapi cannot read it: `problems` then names it", examples=[8000])
    quota_used: int | None = Field(description="Their `status.used`, from the API's watch; null as `quota` is", examples=[2000])


class NamespaceUsageWindow(Api):
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    namespace: str = Field(description="The namespace", examples=["payments-dev"])
    environment: str = Field(description="The cluster's environment", examples=["dev"])
    window: Literal["1d", "7d", "14d"] = Field(description="The window read", examples=["14d"])
    state: Literal["ok", "insufficient-data", "unavailable"] = Field(
        description="`ok`; `insufficient-data` (no usage source, or under 80% of the window's steps, or no sample); "
                    "`unavailable` (Thanos did not answer in 10 seconds). The usage figures are null unless ok, never 0",
        examples=["insufficient-data"])
    reason: str | None = Field(description="Why the state is not ok, in a sentence", examples=[
        "No usage source is configured on this instance (capacity.yaml usage.source is none), so there is no 14-day usage."])
    coverage: float | None = Field(description="Steps with a running pod ÷ the window's five-minute steps", examples=[None])
    evaluated_at: datetime | None = Field(description="The one instant every query was evaluated at", examples=[None])
    cpu: UsageWindowFigures = Field(description="CPU, in millicores")
    memory: UsageWindowFigures = Field(description="Memory, in bytes")
    problems: list[QuotaRowProblem] = Field(
        default_factory=list, exclude_if=lambda v: not v,
        description="The quantities of the namespace's quota that cmapi cannot read, each `quantity-unreadable`. `quota` and "
                    "`quotaUsed` of that resource are then null, which is not the same as no quota; `state` and the usage "
                    "figures stand. Present only when there is one (#1189)",
        examples=[[{"code": "quantity-unreadable",
                    "detail": "cmapi cannot read the quantity of requests.cpu in ResourceQuota payments-dev-quota."}]])


class AnalysisVerdict(Api):
    resource: Literal["cpu", "memory"] = Field(description="The resource", examples=["cpu"])
    verdict: UsageVerdict = Field(description="The verdict (docs/03, \"Verdicts\")", examples=["requests-oversized"])
    kind: Literal["ok", "info", "waste", "risk"] = Field(description="What it is", examples=["waste"])
    reason: str = Field(description="Why, with the numbers and the threshold", examples=[
        "Pods request 4.00 cores of CPU and use 0.30 cores at p95 over 14 days: 8%, below dev's floor of 20%."])
    evidence: dict[str, Any] = Field(description="The numbers behind it: window, coverage, p95, peak, mean, requested, quota, "
                                                 "threshold, environment", examples=[{"window": "14d", "threshold": 0.2}])


class VerdictHeadline(Api):
    verdict: UsageVerdict = Field(description="Its worst risk, else its largest waste", examples=["requests-oversized"])
    kind: Literal["ok", "info", "waste", "risk"] = Field(description="What it is", examples=["waste"])
    resources: list[Literal["cpu", "memory"]] = Field(description="The resources it holds for", examples=[["cpu"]])
    reason: str = Field(description="Why", examples=["Pods request 4.00 cores of CPU and use 0.30 cores at p95 over 14 days"])


class RecommendationAmounts(Api):
    quota: int | None = Field(description="The binding hard (millicores or bytes)", examples=[8000])
    requested: int | None = Field(description="What the pods request (millicores or bytes)", examples=[4000])


class ProposedAmounts(Api):
    quota: int | None = Field(description="The quota to set (millicores or bytes)", examples=[4000])
    requests: int | None = Field(description="The requests the workloads should aim for: CPU p95 or memory peak × the "
                                             "headroom factor (millicores or bytes)", examples=[500])


class RecommendationCurrent(Api):
    cpu: RecommendationAmounts = Field(description="CPU, in millicores")
    memory: RecommendationAmounts = Field(description="Memory, in bytes")
    pods: str | None = Field(description="The pods hard, kept as it is", examples=["50"])


class RecommendationProposed(Api):
    tier: str | None = Field(description="The named tier the quota snapped to, within 10%; null for a custom quota",
                             examples=[None])
    quota: dict[str, str] = Field(description="The quota to set, as Kubernetes quantities",
                                  examples=[{"requests.cpu": "4", "requests.memory": "8Gi", "pods": "50"}])
    cpu: ProposedAmounts = Field(description="CPU, in millicores")
    memory: ProposedAmounts = Field(description="Memory, in bytes")


class FreedAmounts(Api):
    quota: int | None = Field(description="Quota freed (negative: added)", examples=[4000])
    nodes: int | None = Field(description="Requests that come back on the nodes once the workloads lower them", examples=[3500])


class RecommendationFreed(Api):
    cpu: FreedAmounts = Field(description="CPU, in millicores")
    memory: FreedAmounts = Field(description="Memory, in bytes")


class Recommendation(Api):
    id: str = Field(description="The recommendation's ID", examples=["5b0c2f1e-8d1a-4c3e-9a77-1f2e3d4c5b6a"])
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    namespace: str = Field(description="The namespace", examples=["payments-dev"])
    environment: str = Field(description="The cluster's environment", examples=["dev"])
    created_on: date = Field(description="The day of the sweep that made it", examples=["2026-11-27"])
    expires_on: date = Field(description="Not acted on by this day, it expires and is made again (docs/03)",
                             examples=["2026-12-11"])
    state: Literal["open", "applied", "dismissed", "superseded", "expired"] = Field(description="Its state", examples=["open"])
    direction: Literal["decrease", "increase", "mixed"] = Field(description="What it does to the quota", examples=["decrease"])
    advice_only: bool = Field(description="Never applied by the weekly loop: uat and prod, and every increase (docs/03)",
                              examples=[False])
    opted_in: bool = Field(description="The namespace carried cmapi.net/rightsizing: auto when it was made", examples=[False])
    current: RecommendationCurrent = Field(description="The size it was made from")
    proposed: RecommendationProposed = Field(description="The size it proposes")
    freed: RecommendationFreed = Field(description="What it frees")
    evidence: dict[str, Any] = Field(description="The verdicts, the window's figures, the factors and the guardrails that "
                                                 "shaped it", examples=[{"window": "14d", "headroomFactor": 1.1}])
    workloads: list[dict[str, Any]] | None = Field(description="The workloads holding the most request slack: null, not "
                                                               "measured by this build", examples=[None])
    request_id: str | None = Field(description="The change request that applied it", examples=[None])
    state_at: datetime | None = Field(description="When it reached its state", examples=["2026-11-27T02:00:00Z"])
    state_by: str | None = Field(description="Who moved it there: a username, or cmapi-rightsizing", examples=[None])
    dismissed_reason: str | None = Field(description="Why it was dismissed", examples=[None])
    dismissed_until: date | None = Field(description="Until when; after it, it comes back if the verdict still holds",
                                         examples=[None])
    notified_on: date | None = Field(description="The day the weekly loop last sent it to the team DL", examples=[None])


AnalysisState = Literal["ok", "shadow", "not-swept", "not-configured", "live"]


class NamespaceAnalysis(Api):
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    namespace: str = Field(description="The namespace", examples=["payments-dev"])
    environment: str = Field(description="The cluster's environment", examples=["dev"])
    team: str | None = Field(description="Its team label", examples=["payments"])
    state: AnalysisState = Field(
        description="`ok`: the latest sweep's verdicts; `live`: judged now from Thanos (`live=true`), not stored; `shadow`: "
                    "the cluster's verdicts are in their shadow period and only platform leads see them; `not-swept`: no "
                    "sweep has judged it yet; `not-configured`: the instance has no usage source", examples=["not-configured"])
    reason: str | None = Field(description="Why there are no verdicts, when there are none", examples=[None])
    day: date | None = Field(description="The UTC day of the sweep", examples=[None])
    sweep_status: Literal["complete", "partial", "failed"] | None = Field(description="That sweep's status", examples=[None])
    shadow_until: date | None = Field(description="The end of the cluster's shadow period, while it lasts", examples=[None])
    headline: VerdictHeadline | None = Field(description="Its worst risk, else its largest waste")
    verdicts: list[AnalysisVerdict] = Field(description="Every verdict, by resource")
    recommendation: Recommendation | None = Field(description="The open recommendation, else the newest of any state")
    not_measured: list[str] = Field(description="What docs/03 names that this build does not measure", examples=[["workloads"]])


class AnalysisRow(Api):
    name: str = Field(description="The namespace", examples=["payments-dev"])
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    team: str | None = Field(description="Its team label", examples=["payments"])
    verdict: UsageVerdict = Field(description="The headline verdict", examples=["requests-oversized"])
    kind: Literal["ok", "info", "waste", "risk"] = Field(description="What it is", examples=["waste"])
    resources: list[Literal["cpu", "memory"]] = Field(description="The resources it holds for", examples=[["cpu"]])
    reason: str = Field(description="Why", examples=["Pods request 4.00 cores of CPU and use 0.30 cores at p95"])
    verdicts: list[UsageVerdict] = Field(description="Every verdict of the namespace", examples=[["requests-oversized"]])
    recommendation_id: str | None = Field(description="Its open recommendation", examples=[None])
    freed_cpu: int | None = Field(description="The CPU quota its open recommendation frees, in millicores", examples=[None])


class AnalysisPage(Api):
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    state: Literal["ok", "shadow", "not-swept", "not-configured"] = Field(description="As `NamespaceAnalysis.state`",
                                                                          examples=["not-configured"])
    reason: str | None = Field(description="Why there are no rows, when there are none", examples=[None])
    day: date | None = Field(description="The latest sweep's UTC day", examples=[None])
    sweep_status: Literal["complete", "partial", "failed"] | None = Field(description="Its status", examples=[None])
    shadow_until: date | None = Field(description="The end of the shadow period, while it lasts", examples=[None])
    counts: dict[str, int] = Field(description="Rows per kind over the other filters, `verdict` and `team`: `kind` does not "
                                               "narrow them, so they stay the same while one kind is listed",
                                   examples=[{"risk": 0, "waste": 1, "info": 0, "ok": 2}])
    items: list[AnalysisRow] = Field(description="One page, worst first: risk, waste, info, ok, then by name")
    page: PageInfo = Field(description="Paging")


class RecommendationList(Api):
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    shadow_until: date | None = Field(description="The end of the shadow period, while it lasts", examples=[None])
    items: list[Recommendation] = Field(description="Largest freed CPU quota first (docs/03: \"the top 20 by freed "
                                                    "capacity\")")


class DismissBody(RequestBody):
    reason: str = Field(min_length=1, max_length=500, description="Why the team does not apply it",
                        examples=["Month-end batch needs the headroom"])
    until: date = Field(description="Until when: after today and at most 180 days away. After it, the recommendation comes "
                                    "back if the verdict still holds", examples=["2027-01-15"])


class ApplyBody(RequestBody):
    justification: str | None = Field(default=None, max_length=1000, description="Why, added before the evidence",
                                      examples=["Agreed with the team"])


class SweepRun(Api):
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    queued: bool = Field(description="True when a sweep was queued; false when one was already waiting", examples=[True])


class CapacityCheckRequest(RequestBody):
    cluster_id: str = Field(description="The cluster to check", examples=["CRC"])
    namespace: str | None = Field(default=None, description="An existing namespace whose quota would change: only the "
                                                            "increase over what it commits now counts, and its own hold "
                                                            "does not",
                                  examples=[None])
    tier: str | None = Field(default=None, description="A tier of the cluster's environment (GET /tiers); `small` when "
                                                       "neither tier nor quota is sent", examples=["medium"])
    quota: dict[str, str] | None = Field(default=None, description="Custom quota values, with tier `custom`",
                                         examples=[None])


class CapacityCheck(Api):
    cluster_id: str = Field(description="The cluster", examples=["CRC"])
    environment: str = Field(description="Its environment", examples=["dev"])
    namespace: str | None = Field(description="The namespace checked, when one was sent", examples=[None])
    status: Literal["fits", "warn", "exceeded", "unknown"] = Field(
        description="The plan's own check: `fits`; `warn` (at or above the environment's warn target: an approval reason); "
                    "`exceeded` (a resource is over its limit: a plan is 422 capacity-exceeded only when it raises that "
                    "resource, #1223); `unknown` (no size, or the committed quota is not known: auto-approval waits)",
        examples=["fits"])
    fresh: bool = Field(description="The size and the committed quota are current", examples=[True])
    binding_resource: Literal["cpu", "memory"] | None = Field(description="The resource with the higher commitment",
                                                              examples=["memory"])
    commitment: dict[str, float] | None = Field(description="(committed + held + asked) ÷ limit, per resource, after the "
                                                            "change", examples=[{"cpu": 0.3, "memory": 0.4}])
    reserved: dict[str, int] | None = Field(description="What open requests and placements hold: millicores and bytes",
                                            examples=[{"cpu": 0, "memory": 0}])
    asked: dict[str, int] = Field(description="The increase checked: millicores and bytes, rounded up. The whole size when "
                                              "no `namespace` was sent, and while `status` is `unknown`",
                                  examples=[{"cpu": 4000, "memory": 8589934592}])
    source: Literal["simulated", "allocatable"] | None = Field(description="The size's basis", examples=["allocatable"])
    reason: str | None = Field(description="Why the status is unknown", examples=[None])


class CapacityReport(Api):
    period_start: date = Field(description="The first day of the period", examples=["2026-11-20"])
    period_end: date = Field(description="The last day", examples=["2026-11-27"])
    created_at: datetime = Field(description="When it was made", examples=["2026-11-27T02:00:00Z"])
    summary: dict[str, Any] = Field(description="The headline figures", examples=[{"placements": 0, "breaches": 0}])
    body: dict[str, Any] = Field(description="The rows: the clusters above target and the candidates (rebalance), or one row "
                                             "per placement (placement-backtest)", examples=[{"placements": []}])


class CapacityReports(Api):
    kind: Literal["rebalance", "placement-backtest"] = Field(description="The kind", examples=["placement-backtest"])
    items: list[CapacityReport] = Field(description="Newest first")
