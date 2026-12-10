#!/usr/bin/env python3
"""deploy/kind-import/handover.py <field manager>: reads an object's metadata on stdin, as JSON (`kubectl get --show-managed-fields
-o jsonpath={.metadata}`), and prints the JSON Patch that hands the field manager's Update entries to its Apply entry, or nothing
when the manager has no Update entry. Python standard library only. Exits non-zero on input it cannot read.

Why (#1099). apply-in-order.sh --record creates an absent object with a POST, so that a name taken meanwhile fails the create and
the uid it records is of an object it made; the POST records its field manager with operation Update. It applies the object
server-side afterwards, which records the same name with operation Apply. The API server tells managers apart by operation too,
so these are two managers, and "A conflict is a special status error that occurs when an Apply operation tries to change a field
that another manager also claims to manage" (kubernetes.io, Server-Side Apply, "Conflicts"). Run 50b stopped so on
ValidatingAdmissionPolicy cmapi-issuer-declared-only: its spec.matchConstraints is atomic, the Update entry owns it whole with
the server's defaults in it, and the file's value has none of them.

The patch is client-go's own for this (k8s.io/client-go util/csaupgrade, UpgradeManagedFieldsPatch, release-1.35), the one
kubectl apply --server-side sends to move client-side apply's Update entries into its Apply entry, here with one name for both:
  - the manager's first Apply entry, or when it has none its first Update entry made into one, takes the union of its fields
    and those of the manager's first other Update entry of the same apiVersion;
  - every Update entry of the manager is removed;
  - managedFields is replaced whole and resourceVersion set to the version read, so the API server refuses the patch (409)
    when the object changed since it was read.
Entries of a subresource are left as they are, as csaupgrade leaves them by default.
"""
import json
import sys


def _member(node):
    """Whether a FieldsV1 node is itself in the set: "If a key maps to an empty Fields value, the field that key represents is
    part of the set", and a node with children says so with its key "." (apimachinery, meta/v1 types.go, FieldsV1)."""
    return node == {} or "." in node


def _union_children(a, b):
    merged = {key: node for key, node in a.items() if key != "."}
    for key, node in b.items():
        if key != ".":
            merged[key] = _union_node(merged[key], node) if key in merged else node
    return merged


def _union_node(a, b):
    children = _union_children(a, b)
    if children and (_member(a) or _member(b)):
        return {".": {}, **children}
    return children


def union(a, b):
    """The union of two FieldsV1 sets. The root is no field: its children are unioned, and it is never marked a member."""
    return _union_children(a, b)


def handover_patch(metadata, manager):
    """The JSON Patch (a list of operations) for `metadata`, or None when `manager` has no Update entry."""
    entries = metadata.get("managedFields") or []

    def ours(entry, operation):
        return entry.get("manager") == manager and entry.get("operation") == operation and not entry.get("subresource")

    updates = [i for i, entry in enumerate(entries) if ours(entry, "Update")]
    if not updates:
        return None
    handed = [dict(entry) for entry in entries]
    target = next((i for i, entry in enumerate(handed) if ours(entry, "Apply")), None)
    if target is None:
        target = updates[0]
        handed[target]["operation"] = "Apply"
    same = next((i for i in updates if i != target and handed[i].get("apiVersion") == handed[target].get("apiVersion")), None)
    if same is not None:
        handed[target]["fieldsV1"] = union(handed[target].get("fieldsV1") or {}, handed[same].get("fieldsV1") or {})
    handed = [entry for i, entry in enumerate(handed) if i == target or i not in updates]
    return [{"op": "replace", "path": "/metadata/managedFields", "value": handed},
            {"op": "replace", "path": "/metadata/resourceVersion", "value": metadata["resourceVersion"]}]


def main(argv):
    if len(argv) != 2 or not argv[1]:
        print("usage: handover.py <field manager>  (an object's metadata as JSON on stdin)", file=sys.stderr)
        return 2
    try:
        metadata = json.load(sys.stdin)
        patch = handover_patch(metadata, argv[1])
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"ERROR: handover.py: cannot read the object's metadata: {error!r}", file=sys.stderr)
        return 1
    if patch is not None:
        print(json.dumps(patch, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
