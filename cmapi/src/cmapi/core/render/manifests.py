"""The raw manifest renderer: one namespace's desired state in, one folder of plain YAML out.

    clusters/<clusterId>/namespaces/<ns>/
        namespace.yaml  resourcequota-<ns>-quota.yaml
        limitrange-<ns>-limits-cpu.yaml  limitrange-<ns>-limits-memory.yaml  [limitrange-<ns>-limits-storage.yaml]
        serviceaccounts.yaml  rolebindings.yaml  token-issuer-rolebinding.yaml

One file for each ResourceQuota and each LimitRange, named after the object (the adoption design's D8, #253). A folder
written before that layout (resourcequota.yaml, limitrange.yaml), or by hand, is read as a stream of documents
(kube_yaml.load_all, #250), and its next change removes those files and writes the named ones in the same commit.

cmapi changes only its own ResourceQuota and LimitRanges (D9, #250). Each other one in the folder is kept as Git holds
it, in its own file; a request names none of them, so none is changed or removed. When the folder holds several
ResourceQuotas and none is cmapi's own, or a lone one that is not cmapi's and the request changes no quota, tier or limits,
cmapi renders no quota and no LimitRange of the tier beside them (quotas_kept).

Nothing on the cluster expands these files, so the plan diff, Kyverno, kubeconform and the plan
hash all cover exactly what Argo CD applies. Rules:

- Keys are ordered system first (metadata.ordered), so diffs stay small and stable.
- cmapi.net/request-id on an object is the last request that changed it: an object whose content
  is unchanged keeps the request ID it already had in Git.
- cmapi.net/requested-by(-user) are written at create from the token and kept on later changes.
- Expiry keys are never written for prod (422 expiration-not-allowed).
- serviceaccounts.yaml and rolebindings.yaml are the access plugins' (core/access.py): kept here as Git holds them.
- token-issuer-rolebinding.yaml is written by every change of the folder, a namespace's here and an access plugin's
  (token_issuer_file, #1103). It is cmapi's, as namespace.yaml and the tier's files are: written whole, so a document added
  to it by hand goes, and Git's text is kept when it holds the issuer's binding alone.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Mapping

import yaml

from cmapi.core import kube_yaml
from cmapi.core.access import ACCESS_FILES, ACCESS_KINDS, declared_service_accounts
from cmapi.core.cluster_tokens import ISSUER_NAME, ISSUER_NAMESPACE, TOKEN_ACCOUNTS_ANNOTATION
from cmapi.core.errors import Problem
from cmapi.core.metadata import MetadataKeys
from cmapi.core.tiers import TierCatalog

SYNC_OPTIONS = "Prune=confirm,ServerSideApply=true"
# The sa-tokens plugin's grant in each managed namespace (#24): ClusterRole cmapi-issuer (create serviceaccounts/token, from the
# baseline) for the issuer's own ServiceAccount, never the reader. The name before #24, cmapi-token-issuer, bound the reader; its
# ClusterRole stays empty for good (examples/baseline), and a folder's next change, of any kind, replaces that binding with this
# one (token_issuer_file, #1103).
TOKEN_ISSUER = {"role": ISSUER_NAME, "sa": ISSUER_NAME, "sa_namespace": ISSUER_NAMESPACE}
TOKEN_ISSUER_FILE = "token-issuer-rolebinding.yaml"


@dataclass
class NamespaceSpec:
    namespace: str
    cluster_id: str
    instance: str
    env: str
    tier: str
    request_id: str
    requested_by_user: str               # the requester's username as a label value (claims.label_value_of), used at create
    requested_by_email: str | None
    labels: dict[str, str] = field(default_factory=dict)        # required, extra and other keys of the requester
    annotations: dict[str, str] = field(default_factory=dict)   # the same, for annotations; derived keys are added at render
    quota: dict[str, str] | None = None                         # sizable and overridable quota keys, custom tier only
    limit_range: dict[str, dict[str, dict[str, str]]] | None = None   # overridable LimitRange values, custom tier only
    approved: dict[str, str] = field(default_factory=dict)      # the custom values Git holds: not checked against the bounds again
    expires_at: date | None = None
    # The request changes the quota, the tier or the limits, or creates the namespace. False keeps a folder's ResourceQuotas
    # that hold no <ns>-quota, a lone one too (quotas_kept). True by default: a plan stored before #250 renders as it did.
    changes_quota: bool = True


def folder(cluster_id: str, namespace: str) -> str:
    return f"clusters/{cluster_id}/namespaces/{namespace}/"


OBJECT_FILE_STEM = {"ResourceQuota": "resourcequota", "LimitRange": "limitrange"}
# The kinds that cmapi writes to a namespace's folder, each from the code that writes it: the Namespace and the token issuer's
# RoleBinding (render, below), the tier's ResourceQuota and LimitRanges (OBJECT_FILE_STEM; adoption writes the same three) and
# the access plugins' files (ACCESS_KINDS). Apply mode writes and prunes these alone (core/sync.py, #924); the client's
# RESOURCES also holds kinds that cmapi only reads. test_apply_kind_scope_924 holds this set equal to what a namespace with a
# ServiceAccount and a grant renders and applies, and to what the deliverer's ClusterRole may create.
WRITTEN_KINDS = frozenset({"Namespace", "RoleBinding", *OBJECT_FILE_STEM, *ACCESS_KINDS.values()})
_NAME_MAX = 255                                  # bytes in a file name on the file systems that a Git checkout uses


def object_file(kind: str, name: str) -> str:
    """The file of one ResourceQuota or LimitRange: <kind>-<name>.yaml, or <kind>--<sha256 of the name>.yaml when that is
    longer than a file name can be, or when the name is no file name of the folder: empty, "." or "..", or with a "/". The
    API server refuses such a name, but a folder's file can hold one, and a kept object is written under its name (#250):
    "a/../../x" would name a path outside the folder. Readers find the objects by kind (objects_of), never by this name."""
    stem = OBJECT_FILE_STEM[kind]
    file = f"{stem}-{name}.yaml"
    if len(file.encode()) <= _NAME_MAX and name not in ("", ".", "..") and "/" not in name:
        return file
    # Ordinary names start with an alphanumeric character. The extra '-' keeps the hash
    # namespace disjoint from their paths, without needing a cryptographic collision.
    return f"{stem}--{hashlib.sha256(name.encode()).hexdigest()}.yaml"


def objects_of(files: Mapping[str, str | None], kind: str) -> list[dict[str, Any]]:
    """Every object of one kind in a folder's files, from any file and any document of it, in path order."""
    out = []
    for path in sorted(files):
        text = files[path]
        if not text or not path.endswith(".yaml"):
            continue
        out.extend(d for d in kube_yaml.load_all(text) if d.get("kind") == kind)
    return out


def _name(doc: Mapping[str, Any]) -> str:
    return str((doc.get("metadata") or {}).get("name") or "")


def own_quota(quotas: list[dict[str, Any]], namespace: str) -> dict[str, Any] | None:
    """The ResourceQuota that a change of the quota, the tier or the limits acts on: <ns>-quota, or the only one there is
    (#253; D9, "the name may be left out"). None when there are several and none is <ns>-quota, or none at all. A change that
    sends none of them keeps a lone quota of another name (quotas_kept)."""
    named = [d for d in quotas if _name(d) == f"{namespace}-quota"]
    return named[0] if named else quotas[0] if len(quotas) == 1 else None


def quotas_kept(quotas: list[dict[str, Any]], namespace: str, *, changes_quota: bool = True,
                existing_custom: bool = False) -> bool:
    """True when a change keeps every ResourceQuota and LimitRange as Git holds them, and renders none of the tier's beside
    them (D9): the folder holds ResourceQuotas, none of them is cmapi's own rendering (rendered_quota), and either there are several (a second
    quota would bind with the others, and a request cannot name which one it means) or the request changes no quota, tier
    or limits. D9: "Any other request, a change of a label for example, leaves every object unchanged." A lone quota of
    another name is still the one that a change of the quota, the tier or the limits acts on (own_quota, #253; D9: "When the
    namespace has exactly one object of the kind, the name may be left out, as today"). A custom namespace that holds no
    quota (an adoption with no-resourcequota, D16) keeps none on such a change too: a later quota request adds one."""
    if not quotas:
        return existing_custom and not changes_quota
    if any(rendered_quota(d, namespace) for d in quotas):
        return False
    return len(quotas) > 1 or not changes_quota


def rendered_quota(doc: Mapping[str, Any], namespace: str) -> bool:
    """A ResourceQuota that cmapi rendered from a tier: named <ns>-quota and carrying the cmapi.net/tier-hash that every
    rendering writes, as own_limit_range asks of a LimitRange. An adopted quota keeps its own name, which may be <ns>-quota,
    and carries no tier hash (the adoption design, D4): a change that sends no quota, tier or limits keeps it and every
    LimitRange as Git holds them (D9), instead of writing the tier's objects over them under the same names (#26)."""
    annotations = (doc.get("metadata") or {}).get("annotations") or {}
    # D4 writes Prune=confirm on each adopted object and the tier renders none: a tier hash that the live quota already
    # carried at the adoption does not make it a rendering.
    return (_name(doc) == f"{namespace}-quota" and "cmapi.net/tier-hash" in annotations
            and annotations.get("argocd.argoproj.io/sync-options") != "Prune=confirm")


def own_limit_range(doc: Mapping[str, Any], namespace: str) -> bool:
    """A LimitRange that cmapi rendered: named <ns>-limits-<resource> (limit_object_name, #253) or the single <ns>-limits of
    before, and carrying the cmapi.net/tier-hash that every rendering of a tier writes (tiers.render; before #253 too). The
    name alone is not enough: a team's own LimitRange may be called <ns>-limits-gpu, and a change would remove it from Git and
    from the cluster. An adopted object carries no tier hash (the adoption design, D3). The object that cmapi renders under
    the same name is the same Kubernetes object, and the renderer replaces it whatever it carries."""
    name = _name(doc)
    annotations = (doc.get("metadata") or {}).get("annotations") or {}
    return (name == f"{namespace}-limits" or name.startswith(f"{namespace}-limits-")) and "cmapi.net/tier-hash" in annotations


# What plan_hash writes for a removed file, and for an empty one. Persisted plan hashes depend on it (jobs/delivery.py,
# jobs/pr_checks.py), so it stays; folder_etag (core/pipeline.py) tells the two apart another way (#584).
DELETED = "<deleted>"


def plan_hash(files: Mapping[str, str | None]) -> str:
    """sha256 over path and content of every file the plan writes or removes (None = removed)."""
    h = hashlib.sha256()
    for path in sorted(files):
        h.update(path.encode() + b"\0" + (files[path] or DELETED).encode() + b"\0")
    return h.hexdigest()


def _dump(docs: list[dict[str, Any]]) -> str:
    # kube_yaml quotes each string that kubectl, Argo CD or Kyverno would read as a bool, number or null (#355)
    return "---\n".join(kube_yaml.dump(d, sort_keys=False, default_flow_style=False) for d in docs)


def _load(text: str | None) -> list[dict[str, Any]]:
    return kube_yaml.load_all(text)


def _identity(doc: Mapping[str, Any]) -> tuple[str, str]:
    return doc["kind"], doc["metadata"]["name"]


def _without_request_id(doc: Mapping[str, Any]) -> dict[str, Any]:
    d = yaml.safe_load(yaml.safe_dump(doc))
    d.get("metadata", {}).get("annotations", {}).pop("cmapi.net/request-id", None)
    return d


def token_issuer_file(cluster_id: str, namespace: str, instance: str, request_id: str,
                      previous: Mapping[str, str] | None, order: Callable[[Mapping[str, str]], dict[str, str]]
                      ) -> dict[str, str]:
    """token-issuer-rolebinding.yaml, which every change of a namespace's folder writes: the namespace renderer's and each
    access plugin's (core/access_plan.py, #1103). The file is cmapi's and holds one object, the RoleBinding of TOKEN_ISSUER: it
    is written whole, as the renderer writes namespace.yaml and the access plugins their files, so a document added to it by
    hand goes with the change and its object is pruned. A folder delivered before #24 holds cmapi-token-issuer there, which
    bound the reader, and an adopted folder holds no binding: the change replaces or adds it, and the object that Git no longer
    holds is pruned (#754). A new name, because "If you do want to change the roleRef for a binding, you need to remove the
    binding object and create a replacement" (Kubernetes, RBAC, https://kubernetes.io/docs/reference/access-authn-authz/rbac/,
    fetched 2026-12-10).

    The binding keeps the request ID that the folder holds for it when nothing else of it changed, as the renderer keeps every
    object's. A file that holds that binding alone keeps Git's text, a comment or another layout too, as the renderer keeps an
    object alone in its own file: no access write rewrites it for nothing. `order`: MetadataKeys.ordered."""
    doc = {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
           "metadata": {"name": TOKEN_ISSUER["role"], "namespace": namespace,
                        "labels": order({"cmapi.net/cluster-id": cluster_id, "cmapi.net/managed": "true"}),
                        "annotations": order({"cmapi.net/instance": instance, "cmapi.net/request-id": request_id})},
           "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": TOKEN_ISSUER["role"]},
           "subjects": [{"kind": "ServiceAccount", "name": TOKEN_ISSUER["sa"], "namespace": TOKEN_ISSUER["sa_namespace"]}]}
    # Wherever the folder holds it, the last copy, as ManifestRenderer.render reads every object of the previous folder.
    held = [d for text in (previous or {}).values() for d in _load(text)
            if d.get("kind") == "RoleBinding" and _name(d) == TOKEN_ISSUER["role"]]
    kept = ((held[-1].get("metadata") or {}).get("annotations") or {}).get("cmapi.net/request-id") if held else None
    if isinstance(kept, str) and _without_request_id(held[-1]) == _without_request_id(doc):
        doc["metadata"]["annotations"]["cmapi.net/request-id"] = kept
    path = folder(cluster_id, namespace) + TOKEN_ISSUER_FILE
    text = (previous or {}).get(path)
    # Every document of the file, objects or not (load_stream), so that the text kept holds nothing but the binding.
    return {path: text if text is not None and kube_yaml.load_stream(text) == [doc] else _dump([doc])}


class ManifestRenderer:
    def __init__(self, catalog: TierCatalog, keys: MetadataKeys):
        self.catalog, self.keys = catalog, keys

    def render(self, spec: NamespaceSpec, previous: Mapping[str, str] | None = None) -> dict[str, str | None]:
        """Files for the namespace's folder, keyed by path; None means the file is removed.
        previous: the folder as it is in Git."""
        if spec.expires_at and spec.env == "prod":
            raise Problem.unprocessable("expiration-not-allowed", "Production namespaces never expire")
        base = folder(spec.cluster_id, spec.namespace)
        prev = {p.removeprefix(base): _load(t) for p, t in (previous or {}).items()}
        prev_objects = [d for name in sorted(prev) for d in prev[name]]
        common_labels = {"cmapi.net/cluster-id": spec.cluster_id, "cmapi.net/managed": "true"}

        def meta(name: str, ns: str | None, labels: dict[str, str], ann: dict[str, str]) -> dict[str, Any]:
            m: dict[str, Any] = {"name": name}
            if ns:
                m["namespace"] = ns
            m["labels"] = self.keys.ordered(labels)
            m["annotations"] = self.keys.ordered({**ann, "cmapi.net/instance": spec.instance,
                                                  "cmapi.net/request-id": spec.request_id})
            return m

        # namespace.yaml
        old_ns = next((d for d in prev.get("namespace.yaml", []) if d.get("kind") == "Namespace"), None)
        old_ann = (old_ns or {}).get("metadata", {}).get("annotations", {})
        old_lab = (old_ns or {}).get("metadata", {}).get("labels", {})
        # caller keys first, then the keys that cmapi derives (value.from of metadata-keys.yaml), system keys last:
        # a caller can never override what the renderer owns
        derived_labels, derived_ann = self.keys.derived({"namespace": spec.namespace, "environment": spec.env,
                                                         "cluster": spec.cluster_id, "instance": spec.instance})
        if old_ns is not None:
            # A change keeps each automatic key as Git holds it, and keeps it absent where Git lacks it: its target
            # (environment, instance) may have moved since the create (#481, design section 3, row 5).
            derived_labels = {key: old_lab[key] for key in derived_labels if key in old_lab}
            derived_ann = {key: old_ann[key] for key in derived_ann if key in old_ann}
        labels = {**spec.labels, **derived_labels, **common_labels, "cmapi.net/env": spec.env, "cmapi.net/tier": spec.tier,
                  "cmapi.net/requested-by-user": old_lab.get("cmapi.net/requested-by-user", spec.requested_by_user)}
        # The issuer's list is written on every namespace, empty when the folder declares no ServiceAccount: an absent key
        # would leave a value that another writer put on the live namespace in force (server-side apply keeps a field it
        # does not own), and the confirming read compares only the keys the plan writes.
        # The ServiceAccounts are the access plugins' file (story #23): the list is the names it declares, as Git holds it.
        ann = {**spec.annotations, **derived_ann, "argocd.argoproj.io/sync-options": SYNC_OPTIONS,
               TOKEN_ACCOUNTS_ANNOTATION: ",".join(declared_service_accounts(previous or {}, spec.namespace))}
        requested_by = old_ann.get("cmapi.net/requested-by", spec.requested_by_email)
        if requested_by:
            ann["cmapi.net/requested-by"] = requested_by
        if spec.expires_at:
            labels["cmapi.net/expiry"] = "managed"
            ann["cmapi.net/expires-at"] = spec.expires_at.isoformat()
        namespace_doc = {"apiVersion": "v1", "kind": "Namespace",
                         "metadata": meta(spec.namespace, None, labels, ann)}

        # the ResourceQuota and the LimitRanges from the tier catalog, one file each, unless the folder's quotas are kept
        quotas = [d for d in prev_objects if d.get("kind") == "ResourceQuota"]
        files: dict[str, list[dict[str, Any]]] = {"namespace.yaml": [namespace_doc]}
        tier_objects: list[dict[str, Any]] = []
        existing_custom = old_ns is not None and self.catalog.resolve(spec.env, spec.tier).custom
        if quotas_kept(quotas, spec.namespace, changes_quota=spec.changes_quota, existing_custom=existing_custom):
            kept = [d for d in prev_objects if d.get("kind") in OBJECT_FILE_STEM]
        else:
            rq, lrs = self.catalog.render(namespace=spec.namespace, cluster_id=spec.cluster_id,
                                         instance=spec.instance, env=spec.env, tier=spec.tier,
                                         request_id=spec.request_id, hard=spec.quota, limits=spec.limit_range,
                                         approved=spec.approved)
            tier_objects = [rq, *lrs]
            # An object that the tier renders now is replaced, whatever its file or its copy: a second copy of it, kept,
            # would be written over the rendered one.
            rendered = {(d["kind"], d["metadata"]["name"]) for d in tier_objects}
            own = own_quota(quotas, spec.namespace)
            kept = [d for d in quotas if d is not own and ("ResourceQuota", _name(d)) not in rendered]
            kept += [d for d in prev_objects if d.get("kind") == "LimitRange" and not own_limit_range(d, spec.namespace)
                     and ("LimitRange", _name(d)) not in rendered]
        for d in tier_objects:
            d["metadata"]["labels"] = self.keys.ordered(d["metadata"]["labels"])
            d["metadata"]["annotations"] = self.keys.ordered(d["metadata"]["annotations"])
            files[object_file(d["kind"], d["metadata"]["name"])] = [d]

        # keep the request ID of every object whose content did not change, wherever the previous folder held it
        old = {_identity(d): d for docs in prev.values() for d in docs if isinstance(d, Mapping) and d.get("metadata")}
        for docs in files.values():
            for d in docs:
                o = old.get(_identity(d))
                if o and _without_request_id(o) == _without_request_id(d):
                    d["metadata"]["annotations"]["cmapi.net/request-id"] = \
                        o["metadata"]["annotations"]["cmapi.net/request-id"]
        out: dict[str, str | None] = {base + name: _dump(docs) for name, docs in files.items()}
        out.update(token_issuer_file(spec.cluster_id, spec.namespace, spec.instance, spec.request_id, previous,
                                     self.keys.ordered))
        for name in ACCESS_FILES:
            # The ServiceAccounts and their grants are the access plugins' (core/access.py, story #23): a change of the
            # namespace keeps them as Git holds them, labels and request IDs too.
            if (previous or {}).get(base + name) is not None:
                out[base + name] = previous[base + name]
        for d in kept:
            # As Git holds it: the same text where the object is already alone in its own file, else the same object
            # written to that file (D8's move of an old-layout file).
            name = object_file(d["kind"], _name(d))
            text = (previous or {}).get(base + name)
            out[base + name] = text if text is not None and prev.get(name) == [d] else _dump([d])
        for name in prev:                     # a file of the old layout: the file goes
            if base + name not in out:
                out[base + name] = None
        return out

    def delete(self, cluster_id: str, namespace: str, previous: Mapping[str, str]) -> dict[str, None]:
        """A delete removes the whole folder: every path of previous inside it maps to None. previous is the folder's full
        listing (GitProvider.list_folder), every file at any depth, not only the manifests read_folder reads (#616)."""
        base = folder(cluster_id, namespace)
        return {p: None for p in previous if p.startswith(base)}


def diff_files(before: Mapping[str, str], after: Mapping[str, str | None]) -> dict[str, str]:
    """added | changed | removed | unchanged per path, for the plan and the PR body."""
    out = {}
    for p in sorted(set(before) | set(after)):
        b, a = before.get(p), after.get(p, before.get(p))
        out[p] = ("added" if b is None and a is not None else "removed" if a is None
                  else "unchanged" if a == b else "changed")
    return out
