"""CRC chart installation for release-crc.sh. Only a successful POST can supply a receipt."""
import json
import os
import re
import subprocess
import sys
import time

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "kind-import"))
from handover import handover_patch  # noqa: E402  (the path above comes first)


release, namespace, atomic, *values = sys.argv[1:]
chart = [release, "deploy/helm/cmapi", "--namespace", namespace, *values]
receipts = "deploy/kind-import/receipts.sh"
# Helm's field manager is the base name of its binary (helm pkg/kube/client.go, getManagedFieldsManager). Our creates use it too.
MANAGER = "helm"
# Helm's connection must follow the same kubeconfig as oc.
for key in list(os.environ):
    if key.startswith("HELM_KUBE"):
        del os.environ[key]


# What may be printed of a failed client: Helm's refusal of an object it does not own, a conflict (the object, the other field
# manager, the fields' paths) and the reason oc was refused. Only the words that match, never their line: Helm joins the errors of
# several objects in one line (pkg/kube/client.go, joinErrors), and an admission webhook's message can hold a Secret's value.
NAME = r"[\w.:/-]+"  # cmapi/cmapi-api, apps/v1, kubectl-edit, 2026-12-19T01:02:03Z
FIELD = r'\.(?:[\w./-]|\[\w+=[\w.,:/="-]+\])+'  # .spec.template.spec.containers[name="api"].image
# conflict with "kubectl-edit" using apps/v1 at 2026-12-19T01:02:03Z:   (the API server, managedfields/internal/conflict.go)
WITH_MANAGER = rf'conflicts? with "{NAME}"(?: with subresource "\w+")?(?: using {NAME})?(?: at {NAME})?:'
# One conflict has its field on the manager's line. Several have one "- field" line each.
FIELDS = rf"(?: {FIELD}|(?:\n- {FIELD})+)"
SAFE = re.compile("|".join((
    # Helm, pkg/action/validate.go:  Secret "cmapi-keys" in namespace "cmapi" exists and cannot be imported into the current release
    # \b: a kind starts at the start of a word. Without it a long run of letters is read once from each of its letters.
    rf'\b\w+ "{NAME}" in namespace "[\w-]*" exists and cannot be imported into the current release',
    # Helm 4, pkg/kube/client.go:  conflict occurred while applying object cmapi/cmapi-api apps/v1, Kind=Deployment: Apply failed
    # with 2 conflicts: and then, for each manager, WITH_MANAGER and FIELDS.
    rf"conflict occurred while applying object {NAME} {NAME}, Kind=\w+: Apply failed with \d+ conflicts?:(?:\s{WITH_MANAGER}{FIELDS})+",
    # oc:  Error from server (Forbidden): ...   Only these reasons: an admission webhook writes its own reason.
    r"Error from server \((?:AlreadyExists|Conflict|Forbidden|Invalid|NotFound)\)",
)))


def run(*args, body=None, conflict_ok=False):
    # Both Helm and a verbose oc can print a whole Secret, even on failure.
    result = subprocess.run(args, input=json.dumps(body) if body else None, capture_output=True, text=True)
    if result.returncode and not (conflict_ok and "Error from server (Conflict)" in result.stderr):
        obj = " " + "/".join(target(body)) if body else ""
        told = dict.fromkeys(SAFE.findall(result.stderr))  # each once: Helm says an error again in its log lines
        why = "".join("\n" + words for words in told).replace("\n", "\n  ")
        sys.exit(f"ERROR: {args[0]} {args[1]}{obj} failed (exit {result.returncode}). Other client output withheld to protect Secrets.{why}")
    return result.stdout


def receipt(*args):
    # receipts.sh has already said what it refused and the command for a person; stop without a traceback.
    if subprocess.run([receipts, *args]).returncode:
        sys.exit(f"ERROR: receipts.sh {' '.join(args)} failed. Nothing after it was run.")


def receipt_uid(doc):
    """The uid that our create of this object recorded, or "" when we hold no receipt of it. receipts.sh uid runs no client, so
    what it says of a receipt it cannot read holds no Secret and is shown."""
    result = subprocess.run([receipts, "uid", "crc", *target(doc)], stdout=subprocess.PIPE, text=True)
    if result.returncode:
        sys.exit(f"ERROR: cannot read the receipt of {'/'.join(target(doc))}. Helm was not run.")
    return result.stdout.strip()


def helm_read(*args):
    """What Helm holds of the release, or None when there is no release. The answer holds whole Secrets: never printed."""
    result = subprocess.run(["helm", *args, release, "--namespace", namespace, "-o", "json"], capture_output=True, text=True)
    if result.returncode:
        if "release: not found" in result.stderr:
            return None
        sys.exit("ERROR: cannot read the Helm release")
    return json.loads(result.stdout)


def previous_release():
    """The objects of the revision Helm will upgrade from, and whether that revision is a deployed one. (None, False) on a first install."""
    last = helm_read("status")
    if last is None:
        return None, False
    state = last["info"]["status"]
    if state.startswith("pending-"):
        command = "uninstall" if state == "pending-install" else "rollback"
        sys.exit(f"ERROR: release {release} is {state}. Check the objects and that no Helm is running before "
                 f"manual recovery with helm {command} {release} -n {namespace}")
    if state == "deployed":
        return documents(last["manifest"]), True
    if state != "failed":
        sys.exit(f"ERROR: release {release} is {state}. Check it before upgrading.")
    # A failed install or upgrade is run again, not left for a person. Helm then upgrades from the last deployed revision, or from
    # the failed one when nothing was ever deployed (helm pkg/action/upgrade.go: v4.3.1 :251-270, v3.19.0 :222-236), so that is the
    # one to compare with.
    deployed = [entry["revision"] for entry in helm_read("history") or [] if entry["status"] == "deployed"]
    if not deployed:
        return documents(last["manifest"]), False
    return documents(helm_read("status", "--revision", str(max(deployed)))["manifest"]), True


def documents(text):
    try:
        return [doc for doc in yaml.safe_load_all(text) if doc]
    except yaml.YAMLError:
        sys.exit("ERROR: cannot read the chart manifests")


def target(doc):
    meta = doc["metadata"]
    return doc["kind"], meta.get("namespace", ""), meta["name"]


def create(doc):
    uid = run("oc", "create", f"--field-manager={MANAGER}", "-f", "-", "-o", "jsonpath={.metadata.uid}", body=doc).strip()
    if not re.fullmatch("[a-zA-Z0-9-]+", uid):
        sys.exit(f"ERROR: missing or invalid uid from create of {'/'.join(target(doc))}")
    receipt("record", "crc", *target(doc), uid)


def hand_over(doc):
    """Our create's managedFields entry (helm, Update) becomes Helm's own (helm, Apply), as apply-in-order.sh does for its creates
    (#1099). The API server tells managers apart by operation too, so without this Helm 4's server-side apply conflicts with our
    own create, on a field the server completed or the chart changed. Helm 3 patches client-side and does not read these entries.
    Only for the object our receipt names by its uid: one that someone else made, or made again, is left to Helm's own checks.
    The patch holds the names of fields and list items, never a Secret's value, and the version read. When the object changed since
    (OpenShift writes each new Namespace and ServiceAccount right after its create), the API server answers 409: it is read again."""
    uid = receipt_uid(doc)
    if not uid:
        return
    for patches in range(6):  # five patches at most, and a sixth read to see whether the fifth was taken
        metadata = json.loads(run("oc", "get", "-f", "-", "--show-managed-fields", "-o", "jsonpath={.items[0].metadata}", body=doc))
        if metadata["uid"] != uid:
            return  # another object of this name: not ours
        patch = handover_patch(metadata, MANAGER)
        if patch is None:
            return  # no Update entry of ours: handed over already, or never ours to hand
        if patches == 5:
            sys.exit(f"ERROR: {'/'.join(target(doc))} still has our create's Update entry after 5 patches: something keeps changing "
                     "the object. Helm was not run. Run this again.")
        run("oc", "patch", "-f", "-", "--type=json", "-p", json.dumps(patch), "-o", "name", body=doc, conflict_ok=True)


def wait_for_job(name, ns):
    """Until the Job is Complete. A Failed Job stops the release at once, as Helm's own hook wait did: oc wait --for=condition=complete
    would sit out its whole timeout. The Job stays for a person to read; the next run deletes it by its receipt."""
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        conditions = run("oc", "get", "job", name, "-n", ns, "-o", 'jsonpath={.status.conditions[?(@.status=="True")].type}').split()
        if "Complete" in conditions:
            return
        if "Failed" in conditions:
            sys.exit(f"ERROR: Job {name} failed. It is kept: oc logs job/{name} -n {ns}")
        time.sleep(5)
    sys.exit(f"ERROR: Job {name} is not complete after 10 minutes. It is kept: oc logs job/{name} -n {ns}")


previous, deployed = previous_release()
# Server lookup reuses the chart's existing credentials. Never print the render or put it on argv.
mode = ["--is-upgrade"] if previous is not None else []
rendered = documents(run("helm", "template", *chart, *mode, "--dry-run=server"))
resources, jobs = [], []
for doc in rendered:
    meta = doc["metadata"]
    if "helm.sh/hook" in meta.get("annotations", {}):
        if doc["kind"] != "Job":
            sys.exit("ERROR: expected a Job hook")
        jobs.append(doc)
    else:
        resources.append(doc)
if not resources:
    sys.exit("ERROR: empty chart")

# Helm prunes removed objects by name. Its automatic rollback can do the same to
# additions, so only upgrades of the same set may roll back automatically, and only
# when there is a deployed revision to roll back to.
action = ["install"]
if previous is not None:
    old, new = set(map(target, previous)), set(map(target, resources))
    if old - new:
        sys.exit(f"ERROR: Helm would delete by name. Check the removed objects: {sorted(old - new)}")
    action = ["upgrade"]
    if old == new and deployed and atomic == "true":
        action.append("--atomic")

for doc in resources:
    if not run("oc", "get", "-f", "-", "--ignore-not-found", "-o", "name", body=doc).strip():
        # Helm checks these on install. Only put them on our own create.
        meta = doc["metadata"]
        meta.setdefault("labels", {})["app.kubernetes.io/managed-by"] = "Helm"
        meta.setdefault("annotations", {})["meta.helm.sh/release-name"] = release
        meta["annotations"]["meta.helm.sh/release-namespace"] = namespace
        create(doc)
    # Also when it was there: an earlier run may have stopped between its create and this.
    hand_over(doc)

run("helm", *action, *chart, "--no-hooks")

# The chart's two post-install/post-upgrade Jobs run in weight order. Helm's
# before-hook-creation and hook-succeeded deletes have no UID preconditions.
for job in sorted(jobs, key=lambda j: int(j["metadata"]["annotations"].get("helm.sh/hook-weight", 0))):
    kind, ns, name = target(job)
    receipt("delete", "crc", f"{kind}/{ns}/{name}")
    create(job)
    wait_for_job(name, ns)
    receipt("delete", "crc", f"{kind}/{ns}/{name}")
