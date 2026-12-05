"""ServiceAccount access (story #23): what a team may grant its ServiceAccounts, and the two files of a namespace's folder
that hold them (docs/01, "What cmapi writes to Git"; docs/05, "Access").

    serviceaccounts.yaml   the namespace's ServiceAccounts that cmapi manages
    rolebindings.yaml      their grants: a RoleBinding to a Role of the namespace or to an allowlisted ClusterRole, and the
                           SCC grants, each a RoleBinding to the ClusterRole system:openshift:scc:<name>

cmapi writes only these objects for access, and only through Git (docs/01, "ServiceAccount access"). Every binding it writes
names one subject, a ServiceAccount of the binding's own namespace (docs/05, "Subject rule"); there is no field for any
other subject, so a user or group grant cannot be written.

The allowlists are `access.yaml` of the instance (docs/18). Approval stays the gate of what an allowlist admits (the
approval rules read the facts `clusterRoles`, `roleKind`, `scc` and `serviceAccount`); the checks here refuse only what
would break an invariant of the design:

- a ClusterRole that the environment's allowlist does not name, or an SCC that it does not name;
- a Role or an allowlisted ClusterRole whose live rules let the ServiceAccount write RBAC objects, escalate or bind a
  role, impersonate a user or a group, or use an SCC (`unsafe_rules`): each of these would let it grant itself or
  others access that cmapi never grants, or reach an SCC that the SCC allowlist does not name;
- an SCC whose ClusterRole system:openshift:scc:<name> is not on the cluster, or grants more than `use` on that SCC.

The decision and its sources: docs/reviews/2026-12-02-sa/README.md.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from cmapi.core import kube_yaml

SERVICE_ACCOUNTS_FILE = "serviceaccounts.yaml"
BINDINGS_FILE = "rolebindings.yaml"
# The kind of each access file: AccessFolder reads each file for its kind alone, and apply mode writes no other (WRITTEN_KINDS).
ACCESS_KINDS = {SERVICE_ACCOUNTS_FILE: "ServiceAccount", BINDINGS_FILE: "RoleBinding"}
ACCESS_FILES = tuple(ACCESS_KINDS)
RBAC_GROUP = "rbac.authorization.k8s.io"
# OpenShift ships one ClusterRole for each default SCC, named so, whose one rule is `use` on that SCC
# (openshift/cluster-kube-apiserver-operator, release-4.18, bindata/bootkube/scc-manifests). An SCC grant binds it.
SCC_ROLE_PREFIX = "system:openshift:scc:"
# docs/05, "Role allowlist (proposed)" and "SCC allowlist (proposed)": the defaults when access.yaml is absent. admin is the
# owner's decision of 2026-12-02 (workbench decisions, item 16): "we should be able to grant service account edit or view or
# admin role in a namespace", which lifts docs/05's "Block admin" for admin alone.
DEFAULT_CLUSTER_ROLES = ("view", "edit", "admin")
# Kubernetes' default namespace-administrator ClusterRole. "If used in a RoleBinding, allows read/write access to most resources
# in a namespace, including the ability to create roles and role bindings within the namespace" (RBAC, "User-facing roles"):
# its RBAC writes are what it is, so they are the one finding that an allowlisted admin passes (unsafe_rules, exempt_rbac_writes).
ADMIN_ROLE = "admin"
DEFAULT_SCCS = ("nonroot-v2", "anyuid")
# cmapi's own ClusterRoles, each bound by cmapi to its own ServiceAccount alone: the apply-mode deliverer's
# (deploy/helm/cmapi/templates/rbac.yaml), the reader's and the reserved token issuer's (examples/baseline/cmapi-reader-rbac.yaml)
# and the issuer's (examples/baseline/cmapi-issuer-rbac.yaml). Granted to a team's ServiceAccount, one would hand it cmapi's own
# access in its namespace: cmapi-issuer's create on serviceaccounts/token, for one, outside the issuer's admission policy, which
# matches the issuer's username alone. So access.yaml may not name one, as the chart refuses to render one (#919's review).
RESERVED_CLUSTER_ROLES = ("cmapi-deliverer", "cmapi-issuer", "cmapi-reader", "cmapi-token-issuer")
# The ServiceAccounts that the platform makes in each namespace (Kubernetes: default; OpenShift's controllers: builder and
# deployer). cmapi never creates or deletes one: a controller recreates it, and Argo CD would fight that controller.
PLATFORM_SERVICE_ACCOUNTS = frozenset({"default", "builder", "deployer"})

_DNS1123_SUBDOMAIN = re.compile(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*")
NAME_MAX = 253               # the longest object name the API server stores for these kinds (DNS-1123 subdomain)


def is_subdomain(name: Any) -> bool:
    """A DNS-1123 subdomain: the name rule of a ServiceAccount and of an SCC (Kubernetes ValidateServiceAccountName)."""
    return isinstance(name, str) and 0 < len(name) <= NAME_MAX and bool(_DNS1123_SUBDOMAIN.fullmatch(name))


def is_rbac_name(name: Any) -> bool:
    """A name the RBAC API takes for a Role, a ClusterRole or a RoleBinding (ValidateRBACName, a path segment name): not
    empty, not "." or "..", with no "/" and no "%". Also within NAME_MAX, so a binding named after it stays storable."""
    return (isinstance(name, str) and 0 < len(name) <= NAME_MAX and name not in (".", "..")
            and "/" not in name and "%" not in name and name.isprintable() and not any(c.isspace() for c in name))


# ---------------------------------------------------------------------------------------------------- the allowlists


@dataclass(frozen=True)
class Allowlist:
    cluster_roles: tuple[str, ...] = DEFAULT_CLUSTER_ROLES
    sccs: tuple[str, ...] = DEFAULT_SCCS


@dataclass(frozen=True)
class AccessSettings:
    """access.yaml (docs/18). Optional: without it, docs/05's proposed lists hold in every environment.

        clusterRoles: [view, edit, admin]   # the ClusterRoles a team may bind to its ServiceAccount, in its namespace
        sccs: [nonroot-v2, anyuid]          # the SCCs it may grant, each through system:openshift:scc:<name>
        environments:                       # optional: an environment's own list replaces the one above
          prod: {sccs: [nonroot-v2]}
    """

    default: Allowlist = field(default_factory=Allowlist)
    environments: Mapping[str, Allowlist] = field(default_factory=dict)

    def allowlist(self, environment: str) -> Allowlist:
        return self.environments.get(environment, self.default)

    @classmethod
    def parse(cls, raw: Any, allowed_environments: Iterable[str]) -> "AccessSettings":
        """The settings of one file, or ValueError naming each problem."""
        if raw is None:
            return cls()
        if not isinstance(raw, Mapping):
            raise ValueError("access.yaml is a mapping with clusterRoles, sccs and environments")
        problems: list[str] = []
        problems += [f"unknown key {k!r}: the keys are clusterRoles, sccs and environments" for k in raw
                     if k not in ("clusterRoles", "sccs", "environments")]
        default = Allowlist(cls._names(raw, "clusterRoles", DEFAULT_CLUSTER_ROLES, "", problems),
                            cls._names(raw, "sccs", DEFAULT_SCCS, "", problems))
        envs: dict[str, Allowlist] = {}
        blocks = raw.get("environments") or {}
        if not isinstance(blocks, Mapping):
            problems.append("environments: a mapping of an environment to its clusterRoles and sccs")
            blocks = {}
        served = set(allowed_environments)
        for env, block in blocks.items():
            where = f"environments.{env}."
            if env not in served:
                problems.append(f"environments.{env}: not an environment of this instance ({sorted(served)})")
            if not isinstance(block, Mapping):
                problems.append(f"environments.{env}: a mapping with clusterRoles and sccs")
                continue
            problems += [f"{where}{k}: unknown key; the keys are clusterRoles and sccs" for k in block
                         if k not in ("clusterRoles", "sccs")]
            envs[env] = Allowlist(cls._names(block, "clusterRoles", default.cluster_roles, where, problems),
                                  cls._names(block, "sccs", default.sccs, where, problems))
        if problems:
            raise ValueError("; ".join(problems))
        return cls(default, envs)

    @staticmethod
    def _names(block: Mapping[str, Any], key: str, fallback: tuple[str, ...], where: str, problems: list[str]) -> tuple[str, ...]:
        if key not in block:
            return fallback
        value = block[key]
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            problems.append(f"{where}{key}: a list of names")
            return fallback
        for name in value:
            if key == "sccs" and not is_subdomain(name):
                problems.append(f"{where}{key}: {name!r} is not an SCC name (a DNS-1123 subdomain)")
            if key == "clusterRoles":
                if not is_rbac_name(name):
                    problems.append(f"{where}{key}: {name!r} is not a ClusterRole name")
                elif name.startswith(SCC_ROLE_PREFIX):
                    # One gate for each SCC: the sccs list, and its own approval facts (scc). A ClusterRole of an SCC here would
                    # grant the SCC through the role allowlist instead.
                    problems.append(f"{where}{key}: {name} grants an SCC; name the SCC in sccs instead")
                elif name in RESERVED_CLUSTER_ROLES:
                    problems.append(f"{where}{key}: {name} is cmapi's own ClusterRole, bound to cmapi's ServiceAccounts alone")
        if len(set(value)) != len(value):
            problems.append(f"{where}{key}: a name is listed twice")
        return tuple(value)


# ---------------------------------------------------------------------------------------------------- live role checks

_RBAC_GROUPS = {RBAC_GROUP, "authorization.openshift.io", "*"}          # OpenShift serves its RBAC objects in both groups
_RBAC_RESOURCES = {"roles", "rolebindings", "clusterroles", "clusterrolebindings", "*"}
_RBAC_WRITES = {"create", "update", "patch", "delete", "deletecollection", "*"}
_RBAC_ESCALATION = {"escalate", "bind", "*"}
_IMPERSONATION_GROUPS = {"", "authentication.k8s.io", "*"}
_IMPERSONATED = {"users", "groups", "uids", "*"}                     # and userextras/<name>
_SCC_GROUPS = {"security.openshift.io", "*"}
_SCC_RESOURCES = {"securitycontextconstraints", "*"}


def unsafe_rules(rules: Any, *, exempt_rbac_writes: bool = False) -> list[str]:
    """Why a role may not be granted to a ServiceAccount through cmapi: each rule that lets its holder write RBAC objects,
    escalate or bind a role, impersonate a user or a group, or use an SCC. Empty when none does.

    Kubernetes: "You can only create/update a role binding if you already have all the permissions contained in the
    referenced role ... or if you have been authorized to perform the bind verb on the referenced role" (RBAC, "Restrictions
    on role binding creation or update"). A ServiceAccount that may write RoleBindings in its namespace can so bind any role
    it holds to any subject: `admin` ("including the ability to create roles and role bindings within the namespace") would
    let it grant users and groups, which cmapi never writes. `edit` "does not allow viewing or modifying roles or role
    bindings"; its impersonation of the namespace's ServiceAccounts stays within the namespace, so it passes. A rule that
    grants `use` on SCCs would reach an SCC that the SCC allowlist does not name.

    `exempt_rbac_writes`: the owner's decision of 2026-12-02 lets a team grant `admin`, so the allowlisted ClusterRole `admin`
    passes the writes of Roles and RoleBindings that define it. Every other finding still refuses it: escalate or bind,
    impersonating a user or a group, using an SCC (an `admin` aggregated with such a rule on a cluster is not the default role)."""
    reasons: list[str] = []
    if rules is None:
        return []                     # the API server leaves `rules` out of a role that has none
    # Fail closed: rules that are not the API's shape (a list of rules, each with lists of names) are not read as "no rule".
    if not isinstance(rules, list):
        return ["its rules are not a list"]
    for rule in rules:
        if not isinstance(rule, Mapping) or any(
                not isinstance(rule.get(key, []), list) or not all(isinstance(v, str) for v in rule.get(key, []))
                for key in ("apiGroups", "resources", "verbs")):
            return ["a rule of it is not a rule with lists of apiGroups, resources and verbs"]
        groups = set(rule.get("apiGroups") or [])
        resources = set(rule.get("resources") or [])
        verbs = set(rule.get("verbs") or [])
        if groups & _RBAC_GROUPS and resources & _RBAC_RESOURCES:
            # The exemption is admin's own two resources, by name: clusterroles, clusterrolebindings and "*" still refuse.
            writes = resources & _RBAC_RESOURCES
            if exempt_rbac_writes:
                writes -= {"roles", "rolebindings"}
            if verbs & _RBAC_WRITES and writes:
                reasons.append(f"it may {'/'.join(sorted(verbs & _RBAC_WRITES))} "
                               f"{'/'.join(sorted(writes))}")
            if verbs & _RBAC_ESCALATION:
                reasons.append(f"it may {'/'.join(sorted(verbs & _RBAC_ESCALATION))} "
                               f"{'/'.join(sorted(resources & _RBAC_RESOURCES))}")
        # userextras/<name> is a subresource, which "*/<name>" names too (rbac/v1 ResourceMatches: "We can also match a
        # */subresource").
        impersonated = sorted(r for r in resources
                              if r in _IMPERSONATED or r == "userextras" or r.startswith(("userextras/", "*/")))
        if verbs & {"impersonate", "*"} and groups & _IMPERSONATION_GROUPS and impersonated:
            reasons.append(f"it may impersonate {'/'.join(impersonated)}")
        if groups & _SCC_GROUPS and resources & _SCC_RESOURCES and verbs & {"use", "*"}:
            reasons.append("it may use security context constraints")
    return list(dict.fromkeys(reasons))


def scc_role_problem(role: Mapping[str, Any] | None, scc: str) -> str | None:
    """Why the ClusterRole system:openshift:scc:<scc> cannot carry an SCC grant, or None: it is missing, or it grants more
    than `use` on that one SCC. A grant binds the role as the cluster holds it, so its live rules are what is granted."""
    if role is None:
        return f"the cluster has no ClusterRole {SCC_ROLE_PREFIX}{scc}"
    want = {"apiGroups": ["security.openshift.io"], "resources": ["securitycontextconstraints"],
            "resourceNames": [scc], "verbs": ["use"]}
    rules = role.get("rules") or []
    # Exactly the one rule OpenShift ships, every rule of it: a rule of another shape, or one that is not a rule, is "more".
    if "aggregationRule" in role or not isinstance(rules, list) or not rules or any(r != want for r in rules):
        return f"{SCC_ROLE_PREFIX}{scc} grants more than use on the SCC {scc}"
    return None


# ---------------------------------------------------------------------------------------------------- the folder


def _meta(doc: Mapping[str, Any]) -> Mapping[str, Any]:
    return doc.get("metadata") or {}


def is_managed(doc: Mapping[str, Any]) -> bool:
    return (_meta(doc).get("labels") or {}).get("cmapi.net/managed") == "true"


# docs/02, "Rules for every read": "An exception is acknowledged by an annotation on the object itself
# (cmapi.net/unmanaged-exception), never by an allowlist inside cmapi."
EXCEPTION_ANNOTATION = "cmapi.net/unmanaged-exception"


def exception_of(annotations: Any) -> str | None:
    """The exception that someone acknowledged on an object: the value of its EXCEPTION_ANNOTATION, None when the annotation
    is absent or empty. The live RBAC reads (core/live_read.py `binding_row`) and the drift read (core/plan_read.py
    `unheld_rbac`, #950) read it the same way."""
    value = annotations.get(EXCEPTION_ANNOTATION) if isinstance(annotations, Mapping) else None
    return value if isinstance(value, str) and value else None


# The digest at the start of an exception's value, in the OCI digest form (image-spec descriptor.md: digest ::= algorithm ":"
# encoded; for sha256 "the encoded portion MUST match /[a-f0-9]{64}/"), then whitespace and free text, or nothing (#950,
# the owner's decision 26).
_ACK_DIGEST = re.compile(r"(sha256:[0-9a-f]{64})(?:\s|$)")


def acknowledged_digest(exception: str | None) -> str | None:
    """The digest that an exception's value starts with, `sha256:<64 lowercase hex>`; None when it starts with anything else."""
    found = _ACK_DIGEST.match(exception or "")
    return found.group(1) if found else None


def _set(value: Any) -> list[str]:
    return sorted({v for v in value if isinstance(v, str)}) if isinstance(value, list) else []


def _canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def grants_digest(kind: str, obj: Mapping[str, Any], namespace: str) -> str | None:
    """What a Role or RoleBinding grants, as `sha256:<64 lowercase hex>`: the SHA-256 of the canonical JSON below, so that the
    drift read can tell whether an acknowledged object still grants what was acknowledged (#950, decision 26). `kind` is the
    object's kind, given apart because the items of a Kubernetes list carry none; None for any other kind.

    The canonical form keeps only what grants, normalised so that two objects that grant the same get the same digest:

    - Role: `{"kind":"Role","rules":[R, ...]}`, each rule R
      `{"apiGroups":[...],"nonResourceURLs":[...],"resourceNames":[...],"resources":[...],"verbs":[...]}` (the five
      PolicyRule fields; an absent one is `[]`). Each list is sorted and holds each string once; the rules are sorted by
      their canonical JSON and each is kept once. RBAC "permissions are purely additive (there are no "deny" rules)"
      (Kubernetes, RBAC), and a rule matches when any element of a list does, so neither order nor repetition grants anything.
    - RoleBinding: `{"kind":"RoleBinding","roleRef":{"apiGroup":...,"kind":...,"name":...},"subjects":[S, ...]}`, each
      subject S `{"apiGroup":...,"kind":...,"name":...,"namespace":...}`. The apiGroups take the API server's defaults
      (pkg/apis/rbac/v1/defaults.go: roleRef rbac.authorization.k8s.io; a User or Group subject rbac.authorization.k8s.io, a
      ServiceAccount ""); a ServiceAccount with no namespace takes the binding's, as the authorizer does; any other absent
      field is "". The subjects are sorted by their canonical JSON and each is kept once.

    Canonical JSON: keys sorted, no whitespace, UTF-8 (RFC 8785's output for these values, whose keys are ASCII and whose
    values are strings and arrays). SHA-256 in full, 71 characters: an object's annotations may total 256 KiB
    (apimachinery TotalAnnotationSizeLimitB), and a cut digest would let someone who may write the object search for wider
    grants that share the cut part."""
    if kind == "Role":
        rules = {_canonical_json({f: _set(r.get(f)) for f in ("apiGroups", "nonResourceURLs", "resourceNames", "resources",
                                                                  "verbs")})
                 for r in obj.get("rules") or [] if isinstance(r, Mapping)}
        form: dict[str, Any] = {"kind": "Role", "rules": [json.loads(r) for r in sorted(rules)]}
    elif kind == "RoleBinding":
        ref = obj.get("roleRef") if isinstance(obj.get("roleRef"), Mapping) else {}
        subjects = set()
        for s in obj.get("subjects") or []:
            if not isinstance(s, Mapping):
                continue
            sk = str(s.get("kind") or "")
            group = s.get("apiGroup") or ("" if sk == "ServiceAccount" else RBAC_GROUP if sk in ("User", "Group") else "")
            ns = s.get("namespace") or (namespace if sk == "ServiceAccount" else "")
            subjects.add(_canonical_json({"apiGroup": str(group), "kind": sk, "name": str(s.get("name") or ""),
                                          "namespace": str(ns)}))
        form = {"kind": "RoleBinding",
                "roleRef": {"apiGroup": str(ref.get("apiGroup") or RBAC_GROUP), "kind": str(ref.get("kind") or ""),
                            "name": str(ref.get("name") or "")},
                "subjects": [json.loads(s) for s in sorted(subjects)]}
    else:
        return None
    return "sha256:" + hashlib.sha256(_canonical_json(form)).hexdigest()


def sole_subject(binding: Mapping[str, Any], namespace: str) -> str | None:
    """The ServiceAccount that a binding names as its one subject, in its own namespace (an SA subject without one takes
    the binding's, as the authorizer reads it), or None for any other binding."""
    subjects = binding.get("subjects") or []
    if len(subjects) != 1 or not isinstance(subjects[0], Mapping):
        return None
    s = subjects[0]
    ns = s.get("namespace") or _meta(binding).get("namespace") or namespace
    return s.get("name") if s.get("kind") == "ServiceAccount" and ns == namespace else None


def names_subject(binding: Mapping[str, Any], sa: str, namespace: str) -> bool:
    """Whether a binding names the ServiceAccount among its subjects, alone or not."""
    for s in binding.get("subjects") or []:
        if isinstance(s, Mapping) and s.get("kind") == "ServiceAccount" and s.get("name") == sa and \
                (s.get("namespace") or _meta(binding).get("namespace") or namespace) == namespace:
            return True
    return False


# The RoleBindings that OpenShift's controllers make in each namespace: name -> (the ClusterRole it binds, its subjects), as
# openshift/openshift-controller-manager release-4.18 pkg/authorization/defaultrolebindings/project_policy.go writes them. The
# image puller's subject is the group of the namespace's ServiceAccounts (k8s.io/apiserver serviceaccount.MakeNamespaceGroupName,
# "system:serviceaccounts:" + namespace). Each one is "auto-managed by a controller; remove subjects to disable".
def platform_bindings(namespace: str) -> dict[str, tuple[str, tuple[tuple[str, str, str], ...]]]:
    return {"system:image-pullers": ("system:image-puller", (("Group", f"system:serviceaccounts:{namespace}", ""),)),
            "system:image-builders": ("system:image-builder", (("ServiceAccount", "builder", namespace),)),
            "system:deployers": ("system:deployer", (("ServiceAccount", "deployer", namespace),))}


def is_platform_binding(binding: Mapping[str, Any], namespace: str) -> bool:
    """Whether a RoleBinding is one that OpenShift makes in the namespace (platform_bindings): its name, the ClusterRole it binds
    and no subject but the controller's. Fewer subjects are the documented way to turn one off; another subject, or another role
    under the name, is a grant that someone made, and so not the platform's (#935)."""
    want = platform_bindings(namespace).get(str(_meta(binding).get("name") or ""))
    ref = binding.get("roleRef") or {}
    if want is None or ref.get("kind") != "ClusterRole" or ref.get("name") != want[0]:
        return False
    subjects = binding.get("subjects") or []
    return all(isinstance(s, Mapping) and (s.get("kind"), s.get("name"),
                                           (s.get("namespace") or namespace) if s.get("kind") == "ServiceAccount" else "")
               in want[1] for s in subjects)


def is_scc_binding(binding: Mapping[str, Any]) -> bool:
    ref = binding.get("roleRef") or {}
    return ref.get("kind") == "ClusterRole" and str(ref.get("name") or "").startswith(SCC_ROLE_PREFIX)


def grant_name(sa: str, kind: str, role: str) -> str:
    """The RoleBinding of a grant. A ClusterRole grant keeps the name the renderer gave it before #23, <sa>-<role>; a Role
    grant says so, so that a Role and a ClusterRole of one name are two grants."""
    return f"{sa}-{role}" if kind == "ClusterRole" else f"{sa}-role-{role}"


def scc_grant_name(sa: str, scc: str) -> str:
    return f"{sa}-scc-{scc}"


@dataclass
class AccessFolder:
    """The ServiceAccounts and RoleBindings of a namespace's folder, as Git holds them, each document in file order.
    The ServiceAccounts of serviceaccounts.yaml and the RoleBindings of rolebindings.yaml; the token issuer's binding has
    its own file and is the namespace renderer's."""

    namespace: str
    service_accounts: list[dict[str, Any]]
    bindings: list[dict[str, Any]]

    @classmethod
    def read(cls, files: Mapping[str, str | None], namespace: str) -> "AccessFolder":
        def docs(name: str) -> list[dict[str, Any]]:
            text = next((t for p, t in files.items() if p.endswith("/" + name) and t), None)
            return [d for d in kube_yaml.load_all(text) if isinstance(d, dict) and d.get("kind") == ACCESS_KINDS[name]]

        return cls(namespace, docs(SERVICE_ACCOUNTS_FILE), docs(BINDINGS_FILE))

    def service_account(self, name: str) -> dict[str, Any] | None:
        return next((d for d in self.service_accounts if _meta(d).get("name") == name), None)

    def binding(self, name: str) -> dict[str, Any] | None:
        return next((d for d in self.bindings if _meta(d).get("name") == name), None)

    def grants_of(self, sa: str, *, scc: bool) -> list[dict[str, Any]]:
        """The grants that cmapi wrote for the ServiceAccount: each managed binding whose one subject it is, the SCC grants
        or the others."""
        return [b for b in self.bindings if is_managed(b) and sole_subject(b, self.namespace) == sa
                and is_scc_binding(b) == scc]

    def same_grant(self, sa: str, kind: str, role: str) -> dict[str, Any] | None:
        """A binding that already gives the ServiceAccount this role, whatever its name."""
        return next((b for b in self.bindings if sole_subject(b, self.namespace) == sa
                     and (b.get("roleRef") or {}).get("kind") == kind and (b.get("roleRef") or {}).get("name") == role), None)


def declared_service_accounts(files: Mapping[str, str | None], namespace: str) -> list[str]:
    """The names of the ServiceAccounts that the folder's serviceaccounts.yaml declares, sorted: the Namespace's list for the
    token issuer (cluster_tokens.TOKEN_ACCOUNTS_ANNOTATION, #24), which the namespace renderer and every access write keep equal
    to this file."""
    return sorted({str(_meta(d).get("name")) for d in AccessFolder.read(files, namespace).service_accounts
                   if _meta(d).get("name") and _meta(d).get("namespace", namespace) == namespace})


def binding_doc(namespace: str, name: str, sa: str, kind: str, role: str, labels: Mapping[str, str],
                instance: str) -> dict[str, Any]:
    """A grant: one RoleBinding in the ServiceAccount's namespace, with that ServiceAccount as its only subject."""
    return {"apiVersion": f"{RBAC_GROUP}/v1", "kind": "RoleBinding",
            "metadata": {"name": name, "namespace": namespace, "labels": dict(labels),
                         "annotations": {"cmapi.net/instance": instance}},
            "roleRef": {"apiGroup": RBAC_GROUP, "kind": kind, "name": role},
            "subjects": [{"kind": "ServiceAccount", "name": sa, "namespace": namespace}]}


def _without_request_id(doc: Mapping[str, Any]) -> dict[str, Any]:
    out = kube_yaml.load_all(kube_yaml.dump(doc))[0]
    (out.get("metadata") or {}).get("annotations", {}).pop("cmapi.net/request-id", None)
    return out


def render(folder_path: str, before: AccessFolder, after: AccessFolder, previous: Mapping[str, str], *, request_id: str,
           order: Any) -> dict[str, str | None]:
    """The access files that `after` changes, keyed by path; None removes a file that holds nothing now. A file whose
    objects do not change is left out, so it keeps the text that Git holds. An object that changes, or is new, carries the
    request's ID; one that does not keeps the ID it has, as the namespace renderer does. `order` sorts a label or annotation
    map, system keys first (MetadataKeys.ordered). The objects of a file are sorted by name, so it reads the same whatever
    order the requests came in."""
    old = {(d.get("kind"), _meta(d).get("name")): d for d in [*before.service_accounts, *before.bindings]}
    out: dict[str, str | None] = {}
    for name, docs, held in ((SERVICE_ACCOUNTS_FILE, after.service_accounts, before.service_accounts),
                             (BINDINGS_FILE, after.bindings, before.bindings)):
        if docs == held:
            continue
        written = []
        for doc in sorted(docs, key=lambda d: str(_meta(d).get("name"))):
            was = old.get((doc.get("kind"), _meta(doc).get("name")))
            if was == doc:
                # Not changed by this request: written back as Git holds it. One written by hand is not cmapi's to stamp
                # with a request ID (delete_service_account: "keeps it as Git holds it").
                written.append(doc)
                continue
            d = _without_request_id(doc)
            meta = d.get("metadata") or {}
            kept_id = ((_meta(was).get("annotations") or {}).get("cmapi.net/request-id")
                       if was is not None and _without_request_id(was) == d else None)
            # The order the namespace renderer writes: name, namespace, labels (system first), annotations, then the rest.
            meta = {"name": meta.get("name"), "namespace": meta.get("namespace"), "labels": order(meta.get("labels") or {}),
                    "annotations": order({**(meta.get("annotations") or {}), "cmapi.net/request-id": kept_id or request_id}),
                    **{k: v for k, v in meta.items() if k not in ("name", "namespace", "labels", "annotations")}}
            head = {"apiVersion": d.get("apiVersion"), "kind": d.get("kind"), "metadata": meta}
            written.append({**head, **{k: v for k, v in d.items() if k not in head}})
        path = folder_path + name
        if written:
            out[path] = "---\n".join(kube_yaml.dump(d, sort_keys=False, default_flow_style=False) for d in written)
        elif path in previous:
            out[path] = None
    return out
