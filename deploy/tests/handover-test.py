#!/usr/bin/env python3
"""deploy/kind-import/handover.py, run as apply-in-order.sh runs it: an object's metadata on stdin, the JSON Patch on stdout (#1099).

The cases are the managedFields a POST by apply-in-order.sh --record leaves, alone (a create of this run, or run 50a's issuer policy
on CRC, beside its status controller's entry) and beside a later Apply entry of the same manager (an object of an older run that a
later apply did not conflict on). Each must come out as client-go's csaupgrade makes it: one Apply entry of the manager with the
union of both entries' fields, no Update entry of the manager, every other entry as it was, and the version read as the patch's
precondition. A manager with no Update entry gets no patch, so a run on a handed-over object writes nothing. The union is checked
on FieldsV1 itself: a field in one set whose children are in the other keeps both ("." marks the node, apimachinery FieldsV1).
Python standard library only. usage: handover-test.py. Exit 1 on any failure.
"""
import copy
import json
import os
import subprocess
import sys

HANDOVER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "kind-import", "handover.py")
fails = []


def check(ok, label):
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        fails.append(label)


def run(metadata, manager="cmapi-wave1"):
    """handover.py as a process: (exit code, the patch or None, stderr)."""
    stdin = metadata if isinstance(metadata, str) else json.dumps(metadata)
    done = subprocess.run([sys.executable, HANDOVER, manager], input=stdin, capture_output=True, text=True)
    return done.returncode, (json.loads(done.stdout) if done.stdout.strip() else None), done.stderr


def entry(manager, operation, fields, time="2026-12-09T21:35:10Z", api_version="admissionregistration.k8s.io/v1", **extra):
    return {"manager": manager, "operation": operation, "apiVersion": api_version, "time": time, "fieldsType": "FieldsV1",
            "fieldsV1": fields, **extra}


def patched(metadata, patch):
    """The metadata the API server would hold after the patch: both operations replace one key of metadata."""
    out = copy.deepcopy(metadata)
    assert [op["op"] for op in patch] == ["replace", "replace"], patch
    assert [op["path"] for op in patch] == ["/metadata/managedFields", "/metadata/resourceVersion"], patch
    out["managedFields"], out["resourceVersion"] = patch[0]["value"], patch[1]["value"]
    return out


# Run 50a's issuer policy on CRC (ob1-run50 logs/stop7-vap.txt): the POST's Update entry owns spec.matchConstraints whole (atomic),
# and the status controller applies the status.
POLICY_FIELDS = {"f:metadata": {"f:labels": {".": {}, "f:app.kubernetes.io/part-of": {}}},
                 "f:spec": {"f:failurePolicy": {}, "f:matchConditions": {".": {}, 'k:{"name":"only-the-issuer"}': {".": {}, "f:expression": {}, "f:name": {}}},
                            "f:matchConstraints": {}, "f:validations": {}, "f:variables": {}}}
STATUS = entry("validatingadmissionpolicy-status", "Apply", {"f:status": {"f:observedGeneration": {}, "f:typeChecking": {}}})
crc_policy = {"name": "cmapi-issuer-declared-only", "uid": "17aa9b1f-66df-479d-8038-ee3018fd876a", "resourceVersion": "48211",
              "generation": 1, "managedFields": [STATUS, entry("cmapi-wave1", "Update", POLICY_FIELDS)]}

print("the issuer's policy as run 50a's POST left it on CRC")
rc, patch, err = run(crc_policy)
check(rc == 0 and patch is not None, f"a patch, exit 0 (rc {rc}, {err.strip()})")
if patch:
    after = patched(crc_policy, patch)
    check(after["resourceVersion"] == "48211", "the patch carries the version read, so a write since fails it (409)")
    check(after["managedFields"] == [STATUS, {**entry("cmapi-wave1", "Apply", POLICY_FIELDS)}],
          "the Update entry is now the manager's Apply entry, with its fields and time; the status controller's is as it was")
    check(run(after)[1] is None, "read again after the patch: nothing left to hand over")

print("an object of an older run that a later apply took: the manager's Update and Apply entries")
sa_apply = {"f:metadata": {"f:labels": {"f:app.kubernetes.io/part-of": {}}}}
sa_update = {"f:metadata": {"f:labels": {".": {}, "f:app.kubernetes.io/part-of": {}, "f:dropped-since": {}}}, "f:secrets": {}}
other = entry("kube-controller-manager", "Update", {"f:imagePullSecrets": {}}, api_version="v1")
older = {"resourceVersion": "900", "managedFields": [entry("cmapi-wave1", "Apply", sa_apply, time="2026-12-10T05:06:00Z", api_version="v1"),
                                                      entry("cmapi-wave1", "Update", sa_update, api_version="v1"), other]}
rc, patch, err = run(older)
check(rc == 0 and patch is not None, f"a patch, exit 0 (rc {rc}, {err.strip()})")
if patch:
    after = patched(older, patch)
    check(after["managedFields"] == [entry("cmapi-wave1", "Apply", {"f:metadata": {"f:labels": {".": {}, "f:app.kubernetes.io/part-of": {}, "f:dropped-since": {}}}, "f:secrets": {}},
                                           time="2026-12-10T05:06:00Z", api_version="v1"), other],
          "the Apply entry holds the union, so a field the file has dropped since is the manager's to remove; another manager's Update entry stays")

print("what is never handed over")
for label, metadata in (
        ("a manager with an Apply entry alone", {"resourceVersion": "1", "managedFields": [entry("cmapi-wave1", "Apply", POLICY_FIELDS), STATUS]}),
        ("another manager's Update entry", {"resourceVersion": "1", "managedFields": [entry("cmapi-wave1-other", "Update", POLICY_FIELDS), entry("kubectl-create", "Update", {})]}),
        ("the manager's Update entry of a subresource", {"resourceVersion": "1", "managedFields": [entry("cmapi-wave1", "Update", {"f:status": {}}, subresource="status")]}),
        ("an object with no managedFields", {"resourceVersion": "1"})):
    rc, patch, err = run(metadata)
    check(rc == 0 and patch is None, f"{label}: no patch (rc {rc}, patch {patch}, {err.strip()})")

print("Update entries of other apiVersions: removed, as csaupgrade removes them; the same apiVersion's fields joined")
mixed = {"resourceVersion": "5", "managedFields": [entry("m", "Update", {"f:a": {}}, api_version="g/v1"),
                                                    entry("m", "Update", {"f:b": {}}, api_version="g/v1beta1"),
                                                    entry("m", "Update", {"f:c": {}}, api_version="g/v1", time="2026-12-09T21:36:00Z")]}
rc, patch, err = run(mixed, "m")
got = patch and patched(mixed, patch)["managedFields"]
check(rc == 0 and got == [entry("m", "Apply", {"f:a": {}, "f:c": {}}, api_version="g/v1")],
      "one Apply entry of the first one's apiVersion and time, with both of its apiVersion's fields" + ("" if rc == 0 and got else f" ({patch}, {err.strip()})"))

print("the union of FieldsV1 sets")
sys.path.insert(0, os.path.dirname(HANDOVER))
from handover import union  # noqa: E402  (the module under test, beside apply-in-order.sh)
for label, a, b, want in (
        ("a field and its children", {"f:spec": {"f:x": {}}}, {"f:spec": {"f:x": {"f:y": {}}}}, {"f:spec": {"f:x": {".": {}, "f:y": {}}}}),
        ("children and the field", {"f:spec": {"f:x": {"f:y": {}}}}, {"f:spec": {"f:x": {}}}, {"f:spec": {"f:x": {".": {}, "f:y": {}}}}),
        ("two fields", {"f:a": {}}, {"f:b": {}}, {"f:a": {}, "f:b": {}}),
        ("a node marked in one", {"f:l": {".": {}, "f:a": {}}}, {"f:l": {"f:b": {}}}, {"f:l": {".": {}, "f:a": {}, "f:b": {}}}),
        ("the same set", POLICY_FIELDS, POLICY_FIELDS, POLICY_FIELDS),
        ("an empty set", {}, {"f:a": {}}, {"f:a": {}})):
    got = union(a, b)
    check(got == want, label if got == want else f"{label}: {json.dumps(got, sort_keys=True)}, not {json.dumps(want, sort_keys=True)}")

print("what it cannot read stops it")
rc, patch, err = run("not json")
check(rc == 1 and patch is None and "cannot read" in err, f"input that is not JSON: exit 1 (rc {rc})")
rc, patch, err = run({"managedFields": [entry("cmapi-wave1", "Update", {})]})
check(rc == 1 and patch is None, f"metadata with no resourceVersion: exit 1, no patch without its precondition (rc {rc})")
done = subprocess.run([sys.executable, HANDOVER], input="{}", capture_output=True, text=True)
check(done.returncode == 2 and not done.stdout, f"no field manager: exit 2 (rc {done.returncode})")

print(f"{len(fails)} failed" if fails else "all passed")
sys.exit(1 if fails else 0)
