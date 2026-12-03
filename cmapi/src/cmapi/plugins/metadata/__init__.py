"""The metadata plugin: one namespace's labels and annotations, GET, PATCH and PUT .../namespaces/{ns}/metadata (docs/02,
"Labels and annotations", Endpoints; Epic #481).

A write is a namespace change request (Pipeline.plan_namespace) that changes only labels and annotations, checked by the same
rules as the namespace PATCH (metadata-keys.yaml). Its request names this plugin, so a policy of approval-rules.yaml that
matches `plugin: metadata` (the reference `team-metadata`) can approve it. The service accounts' metadata of the design
(.../serviceaccounts/{sa}/metadata) belongs to the service-account plugins, which are not built.
"""
from __future__ import annotations

from typing import Any

from fastapi import Depends, Response

from cmapi import __version__
from cmapi.core.context import AppContext
from cmapi.core.docs import DocumentedRouter
from cmapi.core.identity.claims import Identity
from cmapi.core.metadata import KINDS
from cmapi.core.models import ChangeRequest, MetadataPatch, MetadataPut, MetadataView, PlanView
from cmapi.core.pipeline import metadata_of
from cmapi.plugins.namespaces.reads import READ_PROBLEMS, read_namespace, send_etag
from cmapi.plugins.namespaces.router import (CHANGE_PROBLEMS, NAMESPACE_ETAG_HEADER, ON_BEHALF_PROBLEMS, RENDER_PROBLEMS,
                                             WRITE_PROBLEMS, change_write)
from cmapi.routers import ClusterId, DryRun, NamespaceName, ctx, idempotency_key, if_match, require

PLUGIN = "metadata"
PERMISSION = "namespaces:write"
PATH = "/namespaces/{ns}/metadata"
# A change of metadata renders the tier again too (#710), so it can meet every refusal of a namespace change.
WRITE_PROBLEMS_OF_METADATA = (WRITE_PROBLEMS + ON_BEHALF_PROBLEMS + RENDER_PROBLEMS + CHANGE_PROBLEMS
                              + ["no-change", "several-resource-quotas"])
# A key class of core/metadata.py as GET .../metadata names its owner (docs/02, "Labels and annotations", the class table).
OWNERS = {"system": "system", "operatorOnly": "operator", "reserved": "reserved", "governed": "governed", "team": "team",
          "disallowed": "disallowed"}
FIELDS = {"label": "labels", "annotation": "annotations"}

router = DocumentedRouter(PLUGIN, prefix="/api/v1/clusters/{cluster_id}", version=__version__, group="Namespaces and metadata",
                          description="The labels and annotations of one namespace: each key with its value on the cluster, "
                                      "its value in Git and who sets it, and its change through a change request.")


def _owner(c: AppContext, kind: str, key: str) -> str:
    """The owner of a key that Git holds. A team key that no rule admits in this spelling is disallowed, as its x-cmapi-edit
    says (MetadataKeys.edit_rule: removable)."""
    if c.cfg.metadata.edit_rule(kind, key).get("removable"):
        return "disallowed"
    return OWNERS[c.cfg.metadata.classify(key, kind)]


@router.read(PATH, summary="Get a namespace's labels and annotations and its ETag",
             returns="Each label and annotation of the namespace with its value on the cluster, its value in Git and who sets "
                     "it, and the ETag that PATCH and PUT send in If-Match.",
             permission="objects:read", response_model=MetadataView, problems=READ_PROBLEMS,
             responses={"200": {"headers": NAMESPACE_ETAG_HEADER}})
def get_metadata(cluster_id: ClusterId, ns: NamespaceName, response: Response,
                 who: Identity = Depends(require("objects:read")), c: AppContext = Depends(ctx)) -> dict:
    """Every key of the namespace, on the cluster or in Git, with both values and its owner (docs/02, "GET .../metadata:
    every live key with its value and class; keys on the cluster but not in Git show as unmanaged"). `value` is the live
    one, from the watch cache; `git` is the desired one. A key that Git holds and the cluster lacks is on its way, or was
    removed by hand; a key on the cluster that Git does not hold is `unmanaged`, such as one that a controller adds. The
    `etag` (and the `ETag` header) is the namespace's: send it as If-Match on PATCH or PUT."""
    read = read_namespace(c, who, cluster_id, ns)
    git = metadata_of(read.git)
    live_meta = (read.live or {}).get("metadata") or {}
    live = {"label": live_meta.get("labels") or {}, "annotation": live_meta.get("annotations") or {}}
    out: dict[str, Any] = {"clusterId": cluster_id, "namespace": ns, "etag": read.etag, "liveFresh": read.fresh("Namespace"),
                           "openRequest": read.open_request}
    for kind in KINDS:
        out[FIELDS[kind]] = {key: {"value": live[kind].get(key) if read.live is not None else None,
                                   "git": git[kind].get(key),
                                   "owner": _owner(c, kind, key) if key in git[kind] else "unmanaged"}
                             for key in sorted(set(git[kind]) | set(live[kind]))}
    send_etag(response, read.etag)
    return out


def _metadata_write(c: AppContext, who: Identity, cluster_id: str, ns: str, body: MetadataPatch | MetadataPut, *,
                    replace: bool, key: str | None, etag: str | None, dry_run: bool):
    raw: dict[str, Any] = {"namespace": ns, "clusterId": cluster_id, "replaceMetadata": replace}
    # Read from the model, not model_dump(exclude_none): in a merge patch null is what removes a key.
    for field in FIELDS.values():
        if getattr(body, field) is not None:
            raw[field] = getattr(body, field)
    if body.on_behalf_of:
        raw["onBehalfOf"] = body.on_behalf_of
    fingerprinted = {**raw, "justification": body.justification, "route": "metadata:put" if replace else "metadata:patch"}
    return change_write(c, who, cluster_id, raw, key=key, etag=etag, dry_run=dry_run, reason=None,
                        justification=body.justification, fingerprinted=fingerprinted, plugin=PLUGIN, permission=PERMISSION)


@router.write(PATH, summary="Change some of a namespace's labels and annotations", permission=PERMISSION, method="PATCH",
              response_model=ChangeRequest, dry_run_model=PlanView, problems=WRITE_PROBLEMS_OF_METADATA)
def patch_metadata(cluster_id: ClusterId, ns: NamespaceName, body: MetadataPatch, dry_run: DryRun = False,
                   key: str | None = Depends(idempotency_key), etag: str | None = Depends(if_match),
                   who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)):
    """Changes labels and annotations of a namespace through a change request: a JSON Merge Patch (RFC 7396,
    https://www.rfc-editor.org/rfc/rfc7396) of `labels` and `annotations` over the keys that Git holds. A string sets a key,
    null removes it, and a key left out keeps its value. The body is read as JSON whether it is sent as
    `application/merge-patch+json` or `application/json`. It is the namespace PATCH with labels and annotations only, and
    its request names the metadata plugin, which approval-rules.yaml can match (`team-metadata` in the reference rules).

    **The rules** are the namespace PATCH's: `x-cmapi-edit` of each key, in `GET /api/v1/metadata-keys` and in `git.edits`
    of GET .../namespaces/{ns}, says how it may change. 422 `policy-violation` has one `errors` entry for each key that breaks
    a rule (`reserved_key`, `invalid_key`, `invalid_value`, `derived_key`, `missing_required_key`, `too_many_keys`,
    `annotations_too_large`); a key that only an operator may change is 403 `forbidden` without `namespaces:protect` in the
    namespace's environment; a sensitive key adds one approval; a body that changes nothing is 422 `no-change`.

    **If-Match** is the namespace's etag, from this resource's GET or GET .../namespaces/{ns}: 428 `precondition-required`
    without it or with `*`, 412 `precondition-failed` with the current `etag` when Git changed since. A namespace missing
    from Git is 404 first. One request at a time holds a namespace: 409 `change-pending` names it. `dryRun=true` answers 200
    with the plan, whose `metadataDiff` lists each effective change, and opens nothing; otherwise the Idempotency-Key is
    required, and the answer is 202 with the change request."""
    return _metadata_write(c, who, cluster_id, ns, body, replace=False, key=key, etag=etag, dry_run=dry_run)


@router.write(PATH, summary="Replace a namespace's labels and annotations", permission=PERMISSION, method="PUT",
              response_model=ChangeRequest, dry_run_model=PlanView, problems=WRITE_PROBLEMS_OF_METADATA)
def put_metadata(cluster_id: ClusterId, ns: NamespaceName, body: MetadataPut, dry_run: DryRun = False,
                 key: str | None = Depends(idempotency_key), etag: str | None = Depends(if_match),
                 who: Identity = Depends(require(PERMISSION)), c: AppContext = Depends(ctx)):
    """Replaces the governed and team labels and annotations of a namespace through a change request (docs/02: "Replaces the
    whole governed and team set; keys left out are removed"). Each key of `labels` and `annotations` is set; each governed or
    team key that Git holds and the body leaves out is removed, so a required one left out is 422 `missing_required_key`.
    Kept as Git holds them whatever the body says: cmapi's system keys, the keys that cmapi fills in or that start or end the
    name (x-cmapi-edit `automatic` and `fixed`), the operator-only keys, which only an operator removes with PATCH and null,
    and the platform's reserved keys, adoption marks and keys that no rule admits.

    **The rules** are the namespace PATCH's: 422 `policy-violation` has one `errors` entry for each key that breaks a rule
    (`reserved_key`, `invalid_key`, `invalid_value`, `derived_key`, `missing_required_key`, `too_many_keys`,
    `annotations_too_large`); a key that only an operator may change is 403 `forbidden` without `namespaces:protect` in the
    namespace's environment; a sensitive key adds one approval; a body that changes nothing is 422 `no-change`.

    **If-Match** is the namespace's etag, from this resource's GET or GET .../namespaces/{ns}: 428 `precondition-required`
    without it or with `*`, 412 `precondition-failed` with the current `etag` when Git changed since. A namespace missing
    from Git is 404 first. One request at a time holds a namespace: 409 `change-pending` names it. `dryRun=true` answers 200
    with the plan, whose `metadataDiff` lists each effective change, and opens nothing; otherwise the Idempotency-Key is
    required, and the answer is 202 with the change request."""
    return _metadata_write(c, who, cluster_id, ns, body, replace=True, key=key, etag=etag, dry_run=dry_run)
