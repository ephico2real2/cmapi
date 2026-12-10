#!/usr/bin/env python3
"""deploy/kind-import/handover.py <field manager>: reads an object's metadata on stdin, as JSON (`kubectl get --show-managed-fields
-o jsonpath={.metadata}`), and prints the JSON Patch that makes the field manager's Update entry its Apply entry, or nothing when
the manager has no Update entry. Python standard library only. Exits non-zero on input it cannot read.

Why (#1099). apply-in-order.sh --record creates an absent object with a POST, so that a name taken meanwhile fails the create and
the uid it records is of an object it made; the POST records its field manager with operation Update. It applies the object
server-side afterwards, which records the same name with operation Apply. The API server tells managers apart by operation too,
so these are two managers, and "A conflict is a special status error that occurs when an Apply operation tries to change a field
that another manager also claims to manage" (kubernetes.io, Server-Side Apply, "Conflicts"). Run 50b stopped so on
ValidatingAdmissionPolicy cmapi-issuer-declared-only: its spec.matchConstraints is atomic, the Update entry owns it whole with
the server's defaults in it, and the file's value has none of them.

The patch, after client-go's for a move from client-side to server-side apply (util/csaupgrade, release-1.35):
  - when the manager has no Apply entry, its first Update entry becomes one: the operation renamed, fields and time kept. That
    is every object the script creates, and the ones the script before #1099 created;
  - when it has an Apply entry already (an object of the script before #1099 that a later run applied without a conflict), that
    entry holds what the file sets, and the Update entry is only removed. Its fields are not joined to the Apply entry, as
    csaupgrade joins them, so the apply after it removes nothing: a field of the create that the file no longer sets keeps its
    value, as it did before #1099, now owned by no one. The script cannot make that state again;
  - every other Update entry of the manager is removed. An entry is never removed without one of the manager's left, because a
    patch that leaves managedFields empty strips them, and the next apply then gives every field to "before-first-apply";
  - managedFields is replaced whole and resourceVersion set to the version read, so the API server refuses the patch (409)
    when the object changed since it was read.
Entries of a subresource are left as they are, as csaupgrade leaves them by default.
"""
import json
import sys


def handover_patch(metadata, manager):
    """The JSON Patch (a list of operations) for `metadata`, or None when `manager` has no Update entry."""
    entries = metadata.get("managedFields") or []

    def ours(entry, operation):
        return entry.get("manager") == manager and entry.get("operation") == operation and not entry.get("subresource")

    updates = [i for i, entry in enumerate(entries) if ours(entry, "Update")]
    if not updates:
        return None
    handed = [dict(entry) for entry in entries]
    if not any(ours(entry, "Apply") for entry in entries):
        handed[updates.pop(0)]["operation"] = "Apply"
    handed = [entry for i, entry in enumerate(handed) if i not in updates]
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
