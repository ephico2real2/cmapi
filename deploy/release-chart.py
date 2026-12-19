"""CRC chart installation for release-crc.sh. Only a successful POST can supply a receipt."""
import json
import os
import re
import subprocess
import sys

import yaml


release, namespace, atomic, *values = sys.argv[1:]
chart = [release, "deploy/helm/cmapi", "--namespace", namespace, *values]
receipts = "deploy/kind-import/receipts.sh"
# Helm's connection must follow the same kubeconfig as oc.
for key in list(os.environ):
    if key.startswith("HELM_KUBE"):
        del os.environ[key]


def run(*args, body=None):
    # Both Helm and a verbose oc can print a whole Secret, even on failure.
    result = subprocess.run(args, input=json.dumps(body) if body else None, capture_output=True, text=True)
    if result.returncode:
        obj = " " + "/".join(target(body)) if body else ""
        # Helm's ownership refusal names only the object and the label or annotation it lacks, and is the usual cause on CRC.
        why = "".join(f"\n  {line}" for line in result.stderr.splitlines() if "cannot be imported into the current release" in line)
        sys.exit(f"ERROR: {args[0]} {args[1]}{obj} failed (exit {result.returncode}). Other client output withheld to protect Secrets.{why}")
    return result.stdout


def receipt(*args):
    # receipts.sh has already said what it refused and the command for a person; stop without a traceback.
    if subprocess.run([receipts, *args]).returncode:
        sys.exit(f"ERROR: receipts.sh {' '.join(args)} failed. Nothing after it was run.")


def previous_release():
    result = subprocess.run(["helm", "status", release, "--namespace", namespace, "-o", "json"],
                            capture_output=True, text=True)
    if result.returncode:
        if "release: not found" in result.stderr:
            return None
        sys.exit("ERROR: cannot read the Helm release")
    previous = json.loads(result.stdout)
    state = previous["info"]["status"]
    if state.startswith("pending-"):
        command = "uninstall" if state == "pending-install" else "rollback"
        sys.exit(f"ERROR: release {release} is {state}. Check the objects and that no Helm is running before "
                 f"manual recovery with helm {command} {release} -n {namespace}")
    if state != "deployed":
        sys.exit(f"ERROR: release {release} is {state}. Check it before upgrading.")
    return documents(previous["manifest"])


def documents(text):
    try:
        return [doc for doc in yaml.safe_load_all(text) if doc]
    except yaml.YAMLError:
        sys.exit("ERROR: cannot read the chart manifests")


def target(doc):
    meta = doc["metadata"]
    return doc["kind"], meta.get("namespace", ""), meta["name"]


def create(doc):
    uid = run("oc", "create", "-f", "-", "-o", "jsonpath={.metadata.uid}", body=doc).strip()
    if not re.fullmatch("[a-zA-Z0-9-]+", uid):
        sys.exit(f"ERROR: missing or invalid uid from create of {'/'.join(target(doc))}")
    receipt("record", "crc", *target(doc), uid)


previous = previous_release()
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
# additions, so only upgrades of the same set may roll back automatically.
action = ["install"]
if previous is not None:
    old, new = set(map(target, previous)), set(map(target, resources))
    if old - new:
        sys.exit(f"ERROR: Helm would delete by name. Check the removed objects: {sorted(old - new)}")
    action = ["upgrade", "--history-max", "0"]
    if old == new and atomic == "true":
        action.append("--atomic")

for doc in resources:
    if run("oc", "get", "-f", "-", "--ignore-not-found", "-o", "name", body=doc).strip():
        continue
    # Helm checks these on install. Only put them on our own create.
    meta = doc["metadata"]
    meta.setdefault("labels", {})["app.kubernetes.io/managed-by"] = "Helm"
    meta.setdefault("annotations", {})["meta.helm.sh/release-name"] = release
    meta["annotations"]["meta.helm.sh/release-namespace"] = namespace
    create(doc)

run("helm", *action, *chart, "--no-hooks")

# The chart's two post-install/post-upgrade Jobs run in weight order. Helm's
# before-hook-creation and hook-succeeded deletes have no UID preconditions.
for job in sorted(jobs, key=lambda j: int(j["metadata"]["annotations"].get("helm.sh/hook-weight", 0))):
    kind, ns, name = target(job)
    receipt("delete", "crc", f"{kind}/{ns}/{name}")
    create(job)
    run("oc", "wait", "--for=condition=complete", f"job/{name}", "-n", ns, "--timeout=10m")
    receipt("delete", "crc", f"{kind}/{ns}/{name}")
