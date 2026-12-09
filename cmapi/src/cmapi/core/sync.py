"""How a merged folder reaches the cluster, and how cmapi learns it did (docs/01, Sync).

Three delivery modes, chosen in config/integrations.yaml (`delivery.mode`) or per cluster (#751):

    gitops   For a cluster with a deliverer: whatever applies Git main (Argo CD, Flux, ACM, a pipeline)
             applies the folder, and cmapi confirms by a read of the full approved plan (read_plan),
             whoever applied it. The deliverer's own status, when configured and readable, is signal
             for people (deliverer_signal), never proof. Deletes wait in awaiting_prune for a read of
             absence.
    argocd   Each cluster's Argo CD applies clusters/<id>/namespaces; the worker reads the root
             Application (SyncSignal poll) and then confirms with the same read. Deletes wait in
             awaiting_prune until an operator confirms the prune in Argo CD.
    apply    For a cluster with no deliverer (CRC): once Git main's folder is seen to equal the
             approved plan (for a :retry, the plan with only documents of kinds that cmapi does
             not write taken out, #949), the worker applies that plan with server-side apply as a separate
             deliverer identity, confirms with the read, and holds deletes until an operator
             confirms through POST /admin/prune:confirm. It refuses a namespace that exists and
             is not cmapi-managed. This is the only cluster write cmapi ever makes, and it is
             documented as a deployment choice, not the design's default.

All three end the same way: a request is synced only when a read shows the cluster as the plan says
(docs/reviews/2026-11-27-issue-751/README.md, D2).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Literal, Mapping

import yaml

from cmapi.core import kube_yaml
from cmapi.core.clients.kube import RESOURCES, BadResponse, ClusterUnreachable, KubeClient, KubeError, apply_body
from cmapi.core.plan_read import (Difference, Getter, PlanRead, Unreadable, defaulted_limit, read_plan,  # noqa: F401 (the API)
                                  removed_objects)
from cmapi.core.plan_read import _docs, _identity
from cmapi.core.ports import AppStatus
from cmapi.core.render.manifests import WRITTEN_KINDS

if TYPE_CHECKING:
    from cmapi.core.registry import ClusterPolicy          # core/registry imports this module

DeliveryMode = Literal["argocd", "gitops", "apply"]
MODES: tuple[str, ...] = ("argocd", "gitops", "apply")
# Whose status joins a gitops request's notes (#751, D4). Never proof: see read_plan.
SIGNALS: tuple[str, ...] = ("none", "argocd", "flux")


@dataclass(frozen=True)
class DeliveryConfig:
    mode: DeliveryMode = "argocd"     # unchanged for a file that names none; gitops is the mode to choose (#751, D1)
    poll_seconds: int = 30
    sync_timeout_seconds: int = 1800
    argocd_namespace: str = "openshift-gitops"
    argocd_root_application: str = "cluster-configs-{clusterId}"
    signal: str = "none"
    flux_namespace: str = "flux-system"
    flux_kustomization: str = "cluster-configs-{clusterId}"

    def __post_init__(self) -> None:
        # Before #751 a misspelt mode ran as argocd: the watch's else branch took it. Now it stops the start.
        if self.mode not in MODES:
            raise ValueError(f"integrations.yaml: delivery.mode must be one of {', '.join(MODES)}, not {self.mode!r}")
        if self.signal not in SIGNALS:
            raise ValueError(f"integrations.yaml: delivery.signal must be one of {', '.join(SIGNALS)}, not {self.signal!r}")
        # A name template that cannot be filled would raise in the middle of a sync poll, past every handler there.
        for key, template in (("argocd.rootApplication", self.argocd_root_application),
                              ("flux.kustomization", self.flux_kustomization)):
            try:
                application_name(template, "CLUSTER", "namespace")
            except (KeyError, IndexError, ValueError, AttributeError) as exc:
                raise ValueError(f"integrations.yaml: delivery.{key} {template!r} takes only {{clusterId}} and "
                                 f"{{namespace}}: {type(exc).__name__} {exc}") from None

    def mode_for(self, policy: ClusterPolicy | None) -> str:
        """One cluster's delivery mode: its clusters.yaml `delivery`, else this file's `delivery.mode` (docs/18). The one rule
        that the worker, the Argo CD webhook and GET /api/v1/clusters read it by, so the list shows the mode the worker
        delivers the cluster with (#968). Configuration only: it never calls the cluster."""
        return policy.delivery if policy is not None and policy.delivery else self.mode

    @classmethod
    def from_integrations(cls, raw: Mapping[str, Any] | None) -> "DeliveryConfig":
        raw = raw or {}
        d = raw.get("delivery") or {}
        s = raw.get("syncSignal") or {}
        argocd, flux = d.get("argocd") or {}, d.get("flux") or {}
        poll_seconds = _seconds(s.get("pollInterval", "30s"))
        if poll_seconds < 1:
            raise ValueError("integrations.yaml: syncSignal.pollInterval must be at least one second")
        return cls(mode=d.get("mode", "argocd"), poll_seconds=poll_seconds,
                   sync_timeout_seconds=_seconds(d.get("syncTimeout", "30m")),
                   argocd_namespace=argocd.get("namespace", "openshift-gitops"),
                   argocd_root_application=argocd.get("rootApplication", "cluster-configs-{clusterId}"),
                   signal=d.get("signal", "none"), flux_namespace=flux.get("namespace", "flux-system"),
                   flux_kustomization=flux.get("kustomization", "cluster-configs-{clusterId}"))


def _seconds(v: str | int) -> int:
    if isinstance(v, int):
        return v
    units = {"s": 1, "m": 60, "h": 3600}
    return int(v[:-1]) * units[v[-1]] if v[-1] in units else int(v)


class PruneRefused(ValueError):
    """An object the plan removes that the request may not delete. Nothing was deleted, and no retry can change that."""


class ApplyRefused(ValueError):
    """A document of the plan that the request may not write. Nothing was written, and no retry can change that."""


# The problem type of a plan that writes or removes an object of a kind that cmapi does not write (#924). No operation of the
# API returns it: apply mode's jobs end the request with it in the note; /problems/kind-not-written documents it.
KIND_NOT_WRITTEN = "kind-not-written"


def _shown(value: Any) -> Any:
    """A document's identity field (a kind, a name, a namespace, an apiVersion) as a refusal shows it: a scalar as it is, a
    mapping or a sequence only by its type. The field is Git's, so it can be a misindented block, and a Secret's data in it
    was printed whole into the refusal, the request's note and the job's log (#1048's review)."""
    return value if value is None or isinstance(value, (str, int, float, bool)) else f"a {type(value).__name__}"


def _outside(namespace: str, kind: Any, ns: str | None, name: Any) -> str | None:
    """Why the request for `namespace` may not write or delete this object, or None when it may.

    A request acts in its own namespace only, and on exactly the object named. A folder is whatever Git held, and the
    deliverer may write and delete in every managed namespace, so the namespace and the name are checked here, never taken
    on trust from a document. Kubernetes refuses ".", ".." and a name with "/" or "%" (apimachinery,
    IsValidPathSegmentName), and the HTTP client resolves "..", so serviceaccounts/.. would be the Namespace itself. An
    empty name is the collection: the API server trims the trailing "/" (apiserver requestinfo.go, splitPath)."""
    # Role and ClusterRole are in RESOURCES for the live read of a grant's role (story #23) only: never written or pruned, and
    # refused in the words they were refused in before the table held them.
    if not isinstance(kind, str) or kind not in RESOURCES or kind in ("Role", "ClusterRole"):
        return f"{_shown(kind)}/{_shown(name)}: cmapi has no API path for {_shown(kind)}"
    if ns != namespace:
        return f"{kind}/{_shown(name)} names namespace {_shown(ns)}, not the request's {namespace}"
    if not RESOURCES[kind][1]:
        return f"{kind}/{_shown(name)}: {kind} is not a namespaced kind"
    if not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "%" in name:
        return f"{kind} name {_shown(name)!r} is not one URL path segment"
    return None


def written_kind(kind: Any) -> bool:
    """Whether apply mode writes and deletes objects of this kind (WRITTEN_KINDS). The kind is Git's, so any YAML value: a
    list is not hashable, and is no kind that cmapi writes."""
    return isinstance(kind, str) and kind in WRITTEN_KINDS


def _not_written(kind: Any, name: Any) -> str | None:
    """Why apply mode may not write or delete an object of this kind, or None when cmapi writes the kind (WRITTEN_KINDS).

    RESOURCES, the client's table of paths, also holds the kinds that cmapi only reads: Pod and PersistentVolumeClaim for
    capacity, PolicyReport for the policy view, Role for a grant's live rules. A folder is whatever Git holds, so a document of
    such a kind that a person wrote would be written with the deliverer's identity. The rule is an allowlist, as Argo CD's
    AppProject `namespaceResourceWhitelist` ("Deny all namespaced-scoped resources from being created, except for ...",
    argo-cd.readthedocs.io, operator-manual/project.yaml, fetched 2026-12-04)."""
    if written_kind(kind):                                    # asked first, so that every refused kind has the code
        return None
    # The kind and the name are Git's, of any length, and the PR path keeps 240 characters of the note (jobs/apply.py _stop):
    # cut here, so that the note always holds the code.
    what = f"{_shown(kind)}/{_shown(name)}"
    what = what if len(what) <= 120 else what[:117] + "..."
    return f"{what}: {KIND_NOT_WRITTEN}: cmapi writes only {', '.join(sorted(WRITTEN_KINDS))}"


def _api_version(kind: str) -> str:
    """The apiVersion of the path that the client writes a kind to (RESOURCES): "v1" for /api/v1/..., and
    "<group>/<version>" for /apis/<group>/<version>/..."""
    parts = RESOURCES[kind][0].split("/")
    return parts[2] if parts[1] == "api" else f"{parts[2]}/{parts[3]}"


def _api_group(version: Any) -> str | None:
    """The API group that an apiVersion names, "" for the core group, or None when the value is no apiVersion. "The core group
    is not specified as part of the apiVersion field, for example, apiVersion: v1", and "The named groups are at REST path
    /apis/$GROUP_NAME/$VERSION and use apiVersion: $GROUP_NAME/$VERSION" (Kubernetes, "API Overview",
    https://kubernetes.io/docs/reference/using-api/, fetched 2026-12-08)."""
    if not isinstance(version, str):
        return None
    parts = version.split("/")
    if len(parts) > 2 or not all(parts):
        return None
    return parts[0] if len(parts) == 2 else ""


def written_document(doc: Mapping[str, Any]) -> bool:
    """Whether apply mode writes and deletes the object of this document: a kind that cmapi writes (written_kind) in the API
    group that cmapi writes it in. A ServiceAccount of another group is another object, which no DELETE of cmapi may name:
    "Kubernetes uniquely identifies objects using a combination of four attributes: API group, Resource type, Namespace,
    Name" (Kubernetes, "Object Names and IDs", https://kubernetes.io/docs/concepts/overview/working-with-objects/names/,
    fetched 2026-12-08), and kubectl's `--prune-allowlist` is "A list of group-version-kinds (GVKs) to consider for pruning"
    (Kubernetes, "Declarative Management of Kubernetes Objects Using Configuration Files", fetched 2026-12-08). The version is
    not asked: "all the different versions are actually representations of the same persisted data" (Kubernetes, "The
    Kubernetes API", fetched 2026-12-08), and a write's version is _other_version's."""
    kind = doc.get("kind")
    return written_kind(kind) and _api_group(doc.get("apiVersion")) == _api_group(_api_version(kind))


def document_name(doc: Mapping[str, Any]) -> str:
    """kind.group/name, as kubectl names an object (deployment.apps/web), the group left out for the core group and for a
    value that is no apiVersion: so a ServiceAccount of another group is never named as the one that cmapi writes."""
    group = _api_group(doc.get("apiVersion"))
    meta = doc.get("metadata")
    name = meta.get("name") if isinstance(meta, dict) else None
    return f"{_shown(doc.get('kind'))}{'.' + group if group else ''}/{_shown(name)}"


def _other_group(doc: Mapping[str, Any]) -> str:
    """Why a removal of this document, of a kind that cmapi writes in another API group, is refused (scoped_removals)."""
    what = document_name(doc)
    what = what if len(what) <= 120 else what[:117] + "..."          # cut as _not_written cuts, so the note keeps the code
    return (f"{what}: {KIND_NOT_WRITTEN}: cmapi deletes {doc['kind']} of apiVersion {_api_version(doc['kind'])} only, and a "
            f"delete names no API group")


def _other_version(doc: Mapping[str, Any], kind: str, name: Any) -> str | None:
    """Why the API server would refuse to apply this document, a kind that cmapi writes, or None. The client writes a kind to
    its path in RESOURCES whatever the document's apiVersion, and the server refuses an apply patch of another version than
    the endpoint's: "Incorrect version specified in apply patch. Specified patch version: %s, expected: %s" (kubernetes,
    staging/src/k8s.io/apimachinery/pkg/util/managedfields/internal/structuredmerge.go, Apply, fetched 2026-12-04). Asked
    before the first write, so that such a plan is not applied in part (check_plan). A removal is a DELETE of the path,
    which reads no body."""
    expected = _api_version(kind)
    if doc.get("apiVersion") == expected:
        return None
    return (f"{kind}/{_shown(name)}: apiVersion {_shown(doc.get('apiVersion'))!r} is not {expected}, the version the API server "
            f"applies {kind} at")


def scoped_removals(namespace: str, files: Mapping[str, str | None],
                    previous: Mapping[str, str | None]) -> tuple[list[tuple[str, str | None, str]], str | None]:
    """The objects the previous folder holds and the plan does not (removed_objects), and why the first that the request may
    not delete is refused, or None: an object of a kind that cmapi does not write (_not_written, asked first: #947), or
    outside the request's namespace (_outside), or a previous document of a kind that cmapi writes, in another API group
    (written_document), that the plan does not hold in that group. removed_objects names an object by kind, namespace and
    name, and the client deletes the kind at its own path (RESOURCES): a removed ServiceAccount of another group would delete
    the core ServiceAccount of that name, and a core one that the plan keeps hid the removal (#1040's review). So each such
    removal is matched with its group, as kubectl's --prune-allowlist names group-version-kinds."""
    removed = removed_objects(namespace, files, previous)
    for kind, ns, name in removed:
        why = _not_written(kind, name) or _outside(namespace, kind, ns, name)
        if why:
            return removed, why
    planned = {(_api_group(d.get("apiVersion")), _identity(d, namespace)) for d in _docs(files)}
    other = next((d for d in _docs(previous) if written_kind(d.get("kind")) and not written_document(d)
                  and (_api_group(d.get("apiVersion")), _identity(d, namespace)) not in planned), None)
    return removed, (_other_group(other) if other is not None else None)


def check_readable(*folders: Mapping[str, str | None]) -> None:
    """ApplyRefused naming the first file of these folders that the reader refuses, and where (kube_yaml.problem_at). A plan
    stored before the reader refused a value (#1048) can hold one, in its files or in its previous folder. Apply mode's jobs
    ask this before any other read of the plan (a :retry's scope, adoption_writes, check_plan), so that such a file ends the
    attempt as a refusal that names it, not as a job error (#1048's review)."""
    for files in folders:
        for path in sorted(files):
            try:
                kube_yaml.load_stream(files[path])
            except yaml.YAMLError as exc:
                raise ApplyRefused(f"nothing applied: {path}: {kube_yaml.problem_at(exc)}") from exc


def check_plan(namespace: str, writes: Mapping[str, str], files: Mapping[str, str | None],
               previous: Mapping[str, str | None]) -> None:
    """Every file, every write with the body it sends (scoped_documents) and every removal of a plan, checked before the first
    write: ApplyRefused, so that no plan that apply mode refuses is applied in part (#924, #1048). `writes` is what
    apply_folder writes, `files` and `previous` what prune_objects compares; each still checks its own on its own.

    What no check here can know is the API server's answer to each write. Kubernetes writes one object per request: "These
    verbs with single resource support have no support for submitting multiple resources together in an ordered or unordered
    list or transaction" (Kubernetes, "Kubernetes API Concepts", Single resource API,
    https://kubernetes.io/docs/reference/using-api/api-concepts/, fetched 2026-12-08). So a write the server refuses, or a
    connection lost, after the first write leaves the objects written before it; the jobs then end the request in its
    documented failure state (docs/02, #1048)."""
    check_readable(writes, files, previous)
    scoped_documents(writes, namespace)
    _, why = scoped_removals(namespace, files, previous)
    if why:
        raise ApplyRefused(f"nothing applied or pruned: {why}")


def unwritten_set_aside(files: Mapping[str, str | None]) -> dict[str, str]:
    """The folder with each object that cmapi does not write (written_document) taken out (#949). A file that holds no such
    object keeps its text, and one left with no document is left out, as Git holds no such file once a person takes the object
    out. A file that loses one keeps each other document, an object or not, written again with kube_yaml.dump_all, which every
    reader takes back as the same data. A written `null` is a document; an empty one (a `---` alone) is none (load_stream)."""
    out: dict[str, str] = {}
    for path, text in files.items():
        if text is None:
            continue
        docs = kube_yaml.load_stream(text)
        kept = [d for d in docs if not isinstance(d, dict) or written_document(d)]
        if len(kept) == len(docs):
            out[path] = text
        elif kept:
            out[path] = kube_yaml.dump_all(kept, sort_keys=False)
    return out


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A JSON object whose names are unique: two YAML keys that JSON writes as one name (true and "true") are refused, as "The
    names within an object SHOULD be unique" and receivers differ on which one counts (RFC 8259, section 4)."""
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("one name twice in a JSON object")
    return out


def _wire(text: str) -> str:
    """The documents of a YAML stream as the deliverer sends them (KubeClient.apply: json.dumps of each), in one canonical
    form: each key as JSON writes it, then sorted, since "An object is an unordered collection of zero or more name/value
    pairs" (RFC 8259, section 1). Python's equality is not the API server's: True == 1 == 1.0, while JSON writes true, 1 and
    1.0, and as keys "true", "1" and "1.0": "When a dictionary is converted into JSON, all the keys of the dictionary are
    converted to strings" (Python, json, https://docs.python.org/3/library/json.html, fetched 2026-12-08). ValueError or
    TypeError for a value that JSON cannot write, which no apply could send."""
    sent = json.dumps(kube_yaml.load_stream(text), allow_nan=False)
    return json.dumps(json.loads(sent, object_pairs_hook=_unique), sort_keys=True, allow_nan=False)


def written_documents_match(main: Mapping[str, str], files: Mapping[str, str]) -> bool:
    """Git main's folder is the plan with only objects that cmapi does not write taken out (#949): main holds exactly the files
    of unwritten_set_aside(plan). A file that lost no document holds the plan's text. A file that lost one holds the plan's
    other documents, compared as what the deliverer sends (_wire), never as Python values: YAML's `true` and `1` are two keys
    ("Two nodes must have the same tag and content to be equal", YAML 1.2.2, 3.2.1.3, https://yaml.org/spec/1.2.2/, fetched
    2026-12-08) and two annotation names on the wire, and Python takes them as one (#1040's review). A file that is not YAML,
    or that holds a value JSON cannot write, matches nothing."""
    try:
        expected = unwritten_set_aside(files)
        return main.keys() == expected.keys() and all(
            (main[path] == text) if text == files[path] else (_wire(main[path]) == _wire(text))
            for path, text in expected.items())
    except (yaml.YAMLError, ValueError, TypeError, RecursionError):
        return False


def set_aside_names(namespace: str, *folders: Mapping[str, str | None]) -> list[str]:
    """The name of each object that unwritten_set_aside takes out of these folders, once each, in order (document_name): for
    the note of a :retry's `applied` (#949). Its name only, never a field, so a Secret's data stays in Git. One in another
    namespace than the request's is named with it. A document whose kind, name or namespace is not text (a misindented block)
    names no object, and is not named: its fields stay out of the note (#1040's review)."""
    names: dict[str, None] = {}
    for files in folders:
        for path in sorted(files):
            for doc in kube_yaml.load_all(files[path]):
                kind, meta = doc.get("kind"), doc.get("metadata")
                if written_document(doc) or not isinstance(kind, str) or not kind or not isinstance(meta, dict):
                    continue
                name, ns = meta.get("name"), meta.get("namespace") or namespace
                if not isinstance(name, str) or not name or not isinstance(ns, str):
                    continue
                names[document_name(doc) if ns == namespace else f"{document_name(doc)} in namespace {ns}"] = None
    return list(names)


def scoped_documents(files: Mapping[str, str], namespace: str) -> list[dict[str, Any]]:
    """The documents of a folder that apply writes, the Namespace first, each in the request's namespace and as the JSON that
    the API server receives (apply_body). ApplyRefused, before anything is written, when one is of a kind that cmapi does not
    write (_not_written, #924), is not the request's Namespace or an object in it (_outside), names another apiVersion than
    the path it is written to (_other_version), or holds a value that JSON cannot carry (#1048).

    The renderer keeps each ResourceQuota and LimitRange that is not cmapi's own as Git holds it (D9), so the plan can hold
    a document that a person wrote. A namespaced document that names no namespace is the request's, as the read takes it
    (plan_read._identity) and as `kubectl apply -n` does (cli-runtime RequireNamespace: it "will either set a namespace if
    none is provided ... or if the namespace is set and does not match the provided value, returns an error"). Each is
    written with metadata.namespace set, so the URL and the body name the same namespace.

    Every body is built here, before the first write, and apply_folder hands the client these: KubeClient.apply's json.dumps
    raised at a document holding a date after the documents before it were written (#1048). Each is the JSON that the body
    reads back as, so its only types are JSON's own, and the client builds the same bytes from it again, which cannot fail.
    The reader refuses a value JSON cannot carry (kube_yaml), so a plan has none since; a file of a plan stored before that is
    refused here, by its path, as a whole."""
    docs: list[dict[str, Any]] = []
    for path, text in sorted(files.items(), key=lambda kv: not kv[0].endswith("namespace.yaml")):
        try:
            docs.extend(kube_yaml.load_all(text))
        except yaml.YAMLError as exc:
            raise ApplyRefused(f"nothing applied: {path}: {kube_yaml.problem_at(exc)}") from exc
    out: list[dict[str, Any]] = []
    for d in docs:
        kind, meta = d.get("kind"), d.get("metadata")
        if not isinstance(meta, dict):
            raise ApplyRefused(f"nothing applied: {_shown(kind)} metadata must be an object")
        if kind == "Namespace":
            why = (_other_version(d, kind, namespace) if meta.get("name") == namespace
                   else f"Namespace/{_shown(meta.get('name'))} is not the request's {namespace}")
        else:
            ns = meta.get("namespace")          # unset only when missing, null or "", as the API server reads it (checkName)
            name = meta.get("name")
            why = (_not_written(kind, name) or _outside(namespace, kind, namespace if ns is None or ns == "" else ns, name)
                   or _other_version(d, kind, name))
        if why:
            raise ApplyRefused(f"nothing applied: {why}")
        scoped = d if kind == "Namespace" else {**d, "metadata": {**meta, "namespace": namespace}}
        try:
            out.append(json.loads(apply_body(scoped)))
        except (TypeError, ValueError) as exc:
            raise ApplyRefused(f"nothing applied: {kind}/{meta.get('name')}: a value that JSON cannot carry: {exc}") from None
    return out


@dataclass(frozen=True)
class Prepared:
    """Every request of one apply, built and not sent (ApplyDelivery.prepare): each a call that sends it."""
    writes: tuple[Callable[[], Any], ...]
    deletes: tuple[Callable[[], Any], ...]


class ApplyDelivery:
    """Server-side apply of one namespace folder with the deliverer identity."""

    def __init__(self, client: KubeClient):
        self.client = client

    def prepare(self, namespace: str, writes: Mapping[str, str], files: Mapping[str, str | None],
                previous: Mapping[str, str | None]) -> Prepared:
        """check_plan, then every PATCH and every DELETE of the apply built whole by the client (the URL with the cluster's
        address, the query, the body), none sent: ApplyRefused for one that cannot be built. So nothing in the plan can stop
        the apply after its first write; deliver sends what was built. Before #1048's review the client built each request at
        its own write, and a name that httpx's URL parser refuses failed after the writes before it."""
        check_plan(namespace, writes, files, previous)
        removed, _ = scoped_removals(namespace, files, previous)
        return Prepared(tuple(self._write(d) for d in scoped_documents(writes, namespace)),
                        tuple(self._delete(kind, namespace, name, ApplyRefused, "nothing applied or pruned")
                              for kind, _, name in removed))

    def deliver(self, prepared: Prepared) -> tuple[int, int]:
        """Send each prepared write, then each delete, and the count of each: no request is built here. One request per
        object: a write that the API server refuses (KubeError), or a connection lost (ClusterUnreachable), stops the loop
        with the objects before it written (check_plan)."""
        for send in prepared.writes + prepared.deletes:
            send()
        return len(prepared.writes), len(prepared.deletes)

    def _write(self, doc: Mapping[str, Any]) -> Callable[[], Any]:
        try:
            return self.client.prepare_apply(doc)
        except (TypeError, ValueError):
            raise ApplyRefused(f"nothing applied: {_named(doc['kind'], doc['metadata'].get('name'))}: a request that cannot "
                               "be built") from None

    def _delete(self, kind: str, namespace: str, name: str, refusal: type[ValueError], nothing: str) -> Callable[[], Any]:
        try:
            return self.client.prepare_delete(kind, namespace, name)
        except (TypeError, ValueError):
            raise refusal(f"{nothing}: {_named(kind, name)}: a request that cannot be built") from None

    def apply_folder(self, files: Mapping[str, str], namespace: str) -> int:
        """Apply each document of the folder in the request's namespace (scoped_documents), every request built before the
        first is sent: one that is not in it, or whose body or request cannot be built, refuses the whole apply before the
        first write (ApplyRefused, #756, #1048)."""
        writes = [self._write(d) for d in scoped_documents(files, namespace)]
        return self.deliver(Prepared(tuple(writes), ()))[0]

    def prune_objects(self, namespace: str, files: Mapping[str, str | None], previous: Mapping[str, str | None]) -> int:
        """Delete each object the previous folder holds and the plan does not (removed_objects): per object, so one dropped
        from a file that stays goes too, and one that moved to another file stays (#754). A delete of an object already
        gone is a 404, which the client takes as done, so a :retry prunes again safely. Every removal is checked, and its
        request built, before the first delete (PruneRefused): each is an object in the request's own namespace (_outside)
        of a kind that cmapi writes (_not_written, #924), and each delete uses the request's namespace, never the
        document's."""
        removed, why = scoped_removals(namespace, files, previous)
        if why:
            raise PruneRefused(f"nothing pruned: {why}")
        deletes = [self._delete(kind, namespace, name, PruneRefused, "nothing pruned") for kind, _, name in removed]
        return self.deliver(Prepared((), tuple(deletes)))[1]


def _named(kind: Any, name: Any) -> str:
    """kind/name for a refusal, cut as _not_written cuts it: a name that cannot be built into a URL can be very long."""
    what = f"{_shown(kind)}/{_shown(name)}"
    return what if len(what) <= 120 else what[:117] + "..."


def application_name(template: str, cluster_id: str, namespace: str) -> str:
    """The Application to read. Kubernetes refuses an upper-case object name (measured on 1.35.6) and a cluster id is
    upper-case (CRC), so {clusterId} takes the spelling deploy/baseline-crc.sh gives the cluster's import Secret."""
    return template.format(clusterId=cluster_id.lower().replace("_", "-"), namespace=namespace)


class ArgoCdSignal:
    """SyncSignal poll: the root Application's sync status and its resources."""

    def __init__(self, client: KubeClient, namespace: str, application: str):
        self.client, self.namespace, self.application = client, namespace, application

    def status(self, cluster_id: str) -> AppStatus:
        app = self.client.get(f"/apis/argoproj.io/v1alpha1/namespaces/{self.namespace}/applications/{self.application}")
        if app is None:
            raise KubeError(404, self.application, "root Application not found")
        st = app.get("status", {})
        sync = st.get("sync", {})
        op = st.get("operationState", {}) or {}
        revisions = frozenset(r for r in (sync.get("revisions") or [sync.get("revision")]) if r)
        return AppStatus(cluster_id=cluster_id, revision=sync.get("revision", ""),
                         sync=sync.get("status", "Unknown"), health=st.get("health", {}).get("status", "Unknown"),
                         phase=op.get("phase"), revisions=revisions,
                         resources=tuple((r.get("kind", ""), r.get("namespace") or "", r.get("name", ""), r.get("status", "Unknown"))
                                         for r in st.get("resources", [])))


def _object_keys(files: Mapping[str, str]) -> list[tuple[str, str, str]]:
    """(kind, namespace, name) of each object. A plan's previous folder is whatever Git held, so a document with no name
    (a kustomization.yaml, say) is not an object Argo CD would report."""
    keys = []
    for text in files.values():
        for d in kube_yaml.load_all(text):
            meta = d.get("metadata") or {}
            if meta.get("name") and d.get("kind"):
                keys.append((d["kind"], meta.get("namespace") or "", meta["name"]))
    return keys


def not_synced(app: AppStatus, files: Mapping[str, str], previous: Mapping[str, str] | None = None) -> list[str]:
    """The planned objects Argo CD does not report Synced, and the objects this plan removed that it still reports (a
    removal is delivered when the object has left the Application: until then it is live, OutOfSync, requiresPruning).
    The Application's own status covers every namespace in its folder: one neighbour waiting for Prune=confirm leaves
    it OutOfSync, so it says nothing about this one."""
    seen = {(k, ns, n): s for k, ns, n, s in app.resources}
    planned = _object_keys(files)
    out = [f"{k[0]}/{k[2]}: {seen.get(k, 'not in the Application')}" for k in planned if seen.get(k) != "Synced"]
    out += [f"{k[0]}/{k[2]}: removed by this plan, still in the Application ({seen[k]})"
            for k in _object_keys(previous or {}) if k not in planned and k in seen]
    return out


# --------------------------------------------------------------------------- the read that ends a request (#751, D2)

def confirmed_by_read(get: Getter, namespace: str, files: Mapping[str, str | None],
                      previous: Mapping[str, str | None] | None = None, **rules: Any) -> tuple[bool, str]:
    """read_plan (core/plan_read.py) as (confirmed, why): the argocd and apply jobs' form of it."""
    found = read_plan(get, namespace, files, previous, **rules)
    return found.ok, found.summary()


# --------------------------------------------------------------------------- the deliverer's status, as signal (#751, D4)

def _argocd_phrase(name: str, app: Mapping[str, Any]) -> str:
    st = app.get("status") or {}
    op = st.get("operationState") or {}
    sync, health = (st.get("sync") or {}).get("status", "Unknown"), (st.get("health") or {}).get("status", "Unknown")
    words = f"Argo CD {name}: {sync}, {health}"
    if op.get("phase"):
        words += f", last operation {op['phase']}"
        if op.get("message"):
            words += f": {op['message']}"
    errors = [c.get("message", "") for c in st.get("conditions") or [] if str(c.get("type", "")).endswith("Error")]
    if errors:
        words += f"; {'; '.join(errors)}"
    return words


def _flux_phrase(name: str, ks: Mapping[str, Any]) -> str:
    st = ks.get("status") or {}
    ready = next((c for c in st.get("conditions") or [] if c.get("type") == "Ready"), None)
    words = f"Flux {name}: " + (f"Ready {ready.get('status')} ({ready.get('reason', '')}): {ready.get('message', '')}"
                                if ready else "no Ready condition yet")
    return f"{words}; applied {st.get('lastAppliedRevision') or 'nothing'}, attempted {st.get('lastAttemptedRevision') or 'nothing'}"


def deliverer_signal(client: Any, config: DeliveryConfig, cluster_id: str, namespace: str) -> str | None:
    """One phrase on what the deliverer reports, for a person reading the request, or None when no signal is set.

    It never raises and never decides: a request is confirmed or failed by read_plan alone. A deliverer that is not there,
    a read the reader may not make, or a cluster that does not answer is said in a phrase, and nothing else changes."""
    if config.signal == "none":
        return None
    if config.signal == "argocd":
        name = application_name(config.argocd_root_application, cluster_id, namespace)
        label, path = f"Argo CD {name}", f"/apis/argoproj.io/v1alpha1/namespaces/{config.argocd_namespace}/applications/{name}"
    else:
        name = application_name(config.flux_kustomization, cluster_id, namespace)
        label = f"Flux {name}"
        path = f"/apis/kustomize.toolkit.fluxcd.io/v1/namespaces/{config.flux_namespace}/kustomizations/{name}"
    try:
        if client is None:
            raise ClusterUnreachable("no reader")
        found = client.get(path)
    except KubeError as exc:
        return f"{label}: {'forbidden to the reader' if exc.status == 403 else f'unreadable ({exc.status})'}"
    except (ClusterUnreachable, BadResponse) as exc:
        return f"{label}: unreadable ({type(exc).__name__})"
    if found is None:
        return f"{label}: not found"
    try:
        phrase = _argocd_phrase(name, found) if config.signal == "argocd" else _flux_phrase(name, found)
    except (AttributeError, TypeError):           # a status of another shape: still only a phrase, never a failed job
        return f"{label}: a status cmapi cannot read"
    return phrase[:300]
