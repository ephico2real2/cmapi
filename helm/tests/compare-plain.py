#!/usr/bin/env python3
"""The charts render the plain manifests: helm template against deploy/render.sh, object by object, for each site.

For each site (kind, crc), deploy/render.sh renders deploy/manifests/components/ and environments/<site>/ with two image digests,
and helm template renders the five charts with helm/values/<site>.yaml and the same digests. The two sets must hold the same
objects, each equal field by field, after three differences that are the charts' by design and nothing else:

- the labels Helm recommends (helm.sh/chart, app.kubernetes.io/managed-by, app.kubernetes.io/instance) on each object's metadata,
  each with the value its chart and release give it;
- helm.sh/resource-policy: keep on the database's Cluster and ObjectStore and on nothing else, which the plain YAML gets from
  Argo CD's Delete=false alone;
- checksum/config: each side hashes its own source (render.sh the files' bytes, the charts the values), so each must be a SHA-256,
  and is then set aside. compare-plain.py's own cases below prove that the charts' hash moves with the configuration.

Namespaces, and environments/<site>/reader|realm|deliverer, are a person's or the bootstrap's, in no chart (helm/README.md);
any other folder of an environment is compared. An object that either side declares twice fails: the second would replace the
first unseen. A key written twice in one object is kubeconform -strict's to refuse (CI job charts), not this test's.
Then the charts' own behaviour, each a case that fails without it: a changed instance file changes the api's and the worker's
checksum, a changed portal config the front door's; a tag in place of a digest is refused; a restored database may not archive
under the server name it restores from; the chart's default dashboards.provider, perses, renders the eight dashboards, none
renders no Perses object, and perses follows the release's namespace; the profiles of nonprod, staging and prod render; every chart lints.

usage: compare-plain.py. Needs helm 3.x or 4.x and PyYAML. Exit 1 on any failure.
"""
import copy
import difflib
import json
import pathlib
import re
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHARTS = ("cmapi-database", "cmapi-instance", "cmapi-api", "cmapi-worker", "cmapi-portal")
SITES = ("kind", "crc")
IMAGE = "ghcr.io/ephico2real2/cmapi@sha256:" + "a" * 64
PORTAL_IMAGE = "ghcr.io/ephico2real2/cmapi-portal@sha256:" + "b" * 64
HELM_LABELS = ("helm.sh/chart", "app.kubernetes.io/managed-by", "app.kubernetes.io/instance")
# What helm uninstall must leave: the database and the way back to its backups (docs/22-backup-and-restore.md).
KEPT = ("Cluster", "ObjectStore")
NOT_IN_A_CHART = ("reader", "realm", "deliverer")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
failures: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        failures.append(label)


class CommandFailed(RuntimeError):
    """The message names the command; .stderr is what it said alone, which `refused` reads: the words looked for must come from
    the tool, never from the command's own arguments."""

    def __init__(self, cmd: tuple[str, ...], stderr: str) -> None:
        super().__init__(f"{' '.join(cmd)}: {stderr}")
        self.stderr = stderr


def run(*cmd: str) -> str:
    done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if done.returncode != 0:
        raise CommandFailed(cmd, done.stderr.strip())
    return done.stdout


def template(chart: str, *args: str, namespace: str = "cmapi") -> list[dict]:
    out = run("helm", "template", chart, f"helm/{chart}", "--namespace", namespace,
              "--set", f"images.cmapi={IMAGE}", "--set", f"images.portal={PORTAL_IMAGE}", *args)
    return [d for d in yaml.safe_load_all(out) if d]


def charts(site_args: list[str]) -> list[dict]:
    return [o for chart in CHARTS for o in template(chart, *site_args)]


def chart_version(chart: str) -> str:
    return yaml.safe_load((ROOT / "helm" / chart / "Chart.yaml").read_text())["version"]


def plain(site: str) -> list[dict]:
    with tempfile.TemporaryDirectory() as tmp:
        out = pathlib.Path(tmp) / "rendered"
        run("deploy/render.sh", site, IMAGE, "--portal-image", PORTAL_IMAGE, str(out))
        env = out / "environment"
        files = sorted((out / "components").rglob("*.yaml")) + sorted(
            f for f in env.rglob("*.yaml") if f.relative_to(env).parts[0] not in NOT_IN_A_CHART)
        return [d for f in files for d in yaml.safe_load_all(f.read_text()) if d and d["kind"] != "Namespace"]


def key(o: dict) -> str:
    return f"{o['kind']} {o['metadata'].get('namespace', '')}/{o['metadata']['name']}"


def helm_metadata(o: dict, chart: str) -> list[str]:
    """Takes the charts' own metadata off a chart's object and returns what is wrong with it: a label of Helm's that is missing
    or names another chart or release, a kept object with no resource-policy keep, or a keep on anything else."""
    meta, wrong = o["metadata"], []
    labels = meta.get("labels") or {}
    expected = (f"{chart}-{chart_version(chart)}".replace("+", "_"), "Helm", chart)   # the release is named after its chart
    for label, value in zip(HELM_LABELS, expected):
        found = labels.pop(label, None)
        if found != value:
            wrong.append(f"{key(o)}: {label} is {found!r}, not {value!r}")
    if meta.get("labels") == {}:
        del meta["labels"]
    policy = (meta.get("annotations") or {}).pop("helm.sh/resource-policy", None)
    if policy != ("keep" if o["kind"] in KEPT else None):
        wrong.append(f"{key(o)}: helm.sh/resource-policy is {policy!r}")
    return wrong


def normalise(o: dict, side: str) -> dict:
    o = copy.deepcopy(o)
    pod = (o.get("spec") or {}).get("template", {}).get("metadata", {})
    checksum = (pod.get("annotations") or {}).get("checksum/config")
    if checksum is not None:
        check(bool(SHA256.match(str(checksum))), f"{side}: {key(o)} carries a SHA-256 in checksum/config ({checksum})")
        pod["annotations"]["checksum/config"] = "<sha256>"
    return o


def compare(site: str) -> None:
    print(f"site {site}: helm template with helm/values/{site}.yaml against deploy/render.sh {site}")
    want_objects = plain(site)
    got_objects, wrong = [], []
    for chart in CHARTS:
        for o in template(chart, "-f", f"helm/values/{site}.yaml"):
            wrong += helm_metadata(o, chart)
            got_objects.append(o)
    check(not wrong, f"{site}: each chart object carries Helm's three labels, and resource-policy keep only on {KEPT} {wrong}")
    for side, objects in (("plain", want_objects), ("chart", got_objects)):
        keys = [key(o) for o in objects]
        twice = sorted({k for k in keys if keys.count(k) > 1})
        check(not twice, f"{site}: the {side} side declares each object once {twice}")
    want = {key(o): normalise(o, "plain") for o in want_objects}
    got = {key(o): normalise(o, "chart") for o in got_objects}
    check(not sorted(set(want) - set(got)), f"{site}: no plain object is missing from the charts {sorted(set(want) - set(got))}")
    check(not sorted(set(got) - set(want)), f"{site}: the charts add no object {sorted(set(got) - set(want))}")
    for k in sorted(set(want) & set(got)):
        a = yaml.safe_dump(want[k], sort_keys=True).splitlines()
        b = yaml.safe_dump(got[k], sort_keys=True).splitlines()
        diff = list(difflib.unified_diff(a, b, "plain", "chart", lineterm="", n=2))
        check(not diff, f"{site}: {k} is the same" + ("\n" + "\n".join(diff) if diff else ""))
    print(f"  {len(want)} plain objects, {len(got)} chart objects")


def pod_checksum(chart: str, kind: str, name: str, *args: str) -> str:
    obj = next(o for o in template(chart, "-f", "helm/values/kind.yaml", *args) if o["kind"] == kind and o["metadata"]["name"] == name)
    return obj["spec"]["template"]["metadata"]["annotations"]["checksum/config"]


def refused(chart: str, *args: str, says: str) -> bool:
    try:
        template(chart, *args)
    except CommandFailed as exc:
        return says in exc.stderr
    return False


def renders(chart: str, *args: str) -> bool:
    try:
        template(chart, *args)
    except CommandFailed:
        return False
    return True


def behaviour() -> None:
    print("the charts' own behaviour")
    for chart, name in (("cmapi-api", "cmapi-api"), ("cmapi-worker", "cmapi-worker")):
        base = pod_checksum(chart, "Deployment", name)
        check(base != pod_checksum(chart, "Deployment", name, "--set", "config.env.CMAPI_LOG_LEVEL=DEBUG"),
              f"{chart}: a changed cmapi-env changes checksum/config")
        check(base != pod_checksum(chart, "Deployment", name, "--set-string", "config.trustBundle=other"),
              f"{chart}: a changed cmapi-trust changes checksum/config")
        check(base != pod_checksum(chart, "Deployment", name, "--set-string", "config.files.tiers\\.yaml=other"),
              f"{chart}: a changed cmapi-config file changes checksum/config")
        check(base == pod_checksum(chart, "Deployment", name, "--set", "portal.replicas=3"),
              f"{chart}: a value outside the configuration leaves checksum/config alone")
        check(refused(chart, "--set", "images.cmapi=ghcr.io/ephico2real2/cmapi:sha-0123456789", "-f", "helm/values/kind.yaml",
                      says="a deployment is by digest only"), f"{chart}: a tag in place of a digest is refused")
        check(refused(chart, says="config.files.instance.yaml is required"), f"{chart}: no configuration, no render (no restart on a change)")
    base = pod_checksum("cmapi-portal", "Deployment", "cmapi-portal")
    check(base != pod_checksum("cmapi-portal", "Deployment", "cmapi-portal", "--set-json", 'portal.configJson="{}"'),
          "cmapi-portal: a changed config.json changes checksum/config")
    check(base != pod_checksum("cmapi-portal", "Deployment", "cmapi-portal", "--set", "portal.oidcOrigin=https://other.invalid"),
          "cmapi-portal: a changed host value changes checksum/config")
    check(refused("cmapi-portal", "-f", "helm/values/kind.yaml", "--set", "images.portal=ghcr.io/ephico2real2/cmapi-portal:dev",
                  says="a deployment is by digest only"), "cmapi-portal: a tag in place of a digest is refused")
    check(refused("cmapi-instance", says="config.files.instance.yaml is required"), "cmapi-instance: no configuration, no render")
    # The dashboards (#16): none renders no perses.dev object, so a site without the CRDs installs; in another namespace each
    # dashboard and each of its namespace matchers follow the release, and none still reads the cmapi namespace.
    perses = ("PersesDatasource", "PersesDashboard")
    # docs/01: "dashboards.provider is perses (the default)". Only the required configuration is passed, so the provider is the
    # chart's own default: an OpenShift site that relies on it gets the eight dashboards and their datasource.
    config = yaml.safe_load((ROOT / "helm/values/kind.yaml").read_text())["config"]
    default = template("cmapi-instance", "--set-json", "config=" + json.dumps(config))
    boards = sorted(o["metadata"]["name"] for o in default if o["kind"] == "PersesDashboard")
    check(len(boards) == 8 and boards == sorted(p.stem for p in (ROOT / "helm/cmapi-instance/files/dashboards").glob("*.yaml"))
          and [o["metadata"]["name"] for o in default if o["kind"] == "PersesDatasource"] == ["cmapi-thanos"],
          "cmapi-instance: the chart's default provider, perses, renders the eight dashboards and their datasource")
    check(not [o for o in template("cmapi-instance", "-f", "helm/values/kind.yaml") if o["kind"] in perses],
          "cmapi-instance: dashboards.provider none renders no Perses object")
    moved = [o for o in template("cmapi-instance", "-f", "helm/values/crc.yaml", namespace="cmapi-staging") if o["kind"] in perses]
    text = json.dumps([o["spec"] for o in moved])
    check(len(moved) == 9 and {o["metadata"]["namespace"] for o in moved} == {"cmapi-staging"}
          and 'namespace=\\"cmapi\\"' not in text and 'namespace=\\"cmapi-staging\\"' in text,
          "cmapi-instance: in another namespace the dashboards and their queries follow the release")
    check(refused("cmapi-instance", "-f", "helm/values/kind.yaml", "--set", "dashboards.provider=grafana", says="dashboards"),
          "cmapi-instance: a dashboards.provider that is not built (grafana, #1063) is refused")
    # deploy/render.sh's rule (check_image): each image from its own GHCR repository or CRC's internal registry, nothing else.
    digest = "@sha256:" + "c" * 64
    for chart, value, repo in (("cmapi-api", "images.cmapi", "cmapi"), ("cmapi-worker", "images.cmapi", "cmapi"),
                               ("cmapi-portal", "images.portal", "cmapi-portal")):
        site = ("-f", "helm/values/kind.yaml", "--set")
        check(refused(chart, *site, f"{value}=registry.example.invalid/ephico2real2/{repo}{digest}", says="a deployment is by digest only"),
              f"{chart}: a digest of another repository is refused")
        check(refused(chart, *site, f"{value}=ghcr.io/ephico2real2/{'cmapi-portal' if repo == 'cmapi' else 'cmapi'}{digest}",
                      says="a deployment is by digest only"), f"{chart}: the other cmapi image's repository is refused")
        check(renders(chart, *site, f"{value}=image-registry.openshift-image-registry.svc:5000/cmapi/{repo}{digest}"),
              f"{chart}: a digest of CRC's internal registry renders")
    check(refused("cmapi-database", "--set", "database.imageName=ghcr.io/cloudnative-pg/postgresql:17", says="imageName"),
          "cmapi-database: a PostgreSQL image by tag is refused")
    store = ["--set", "database.backup.enabled=true", "--set", "database.backup.objectStore.destinationPath=s3://b/"]
    check(refused("cmapi-database", *store, "--set", "database.recovery.enabled=true", "--set", "database.recovery.objectStore=cmapi-db-backup",
                  "--set", "database.recovery.sourceServerName=cmapi-db", says="must differ from database.recovery.sourceServerName"),
          "cmapi-database: a restored Cluster may not archive under the server name it restores from")
    check(refused("cmapi-database", *store, "--set", "database.recovery.enabled=true", "--set", "database.recovery.objectStore=another-store",
                  "--set", "database.recovery.sourceServerName=cmapi-db", says="must differ from database.recovery.sourceServerName"),
          "cmapi-database: nor under it through an ObjectStore of another name, which may be the same bucket")
    check(refused("cmapi-database", *store, "--set", "database.backup.objectStore.serverName=cmapi-db-r1",
                  says="database.backup.objectStore.serverName must be empty"),
          "cmapi-database: the ObjectStore's own serverName is refused (the plugin's parameter names the server)")
    restored = template("cmapi-database", *store, "--set", "database.backup.serverName=cmapi-db-r1", "--set", "database.recovery.enabled=true",
                        "--set", "database.recovery.objectStore=cmapi-db-backup", "--set", "database.recovery.sourceServerName=cmapi-db")
    cluster = next(o for o in restored if o["kind"] == "Cluster")["spec"]
    check("initdb" not in cluster["bootstrap"] and cluster["bootstrap"]["recovery"]["source"] == "origin"
          and cluster["externalClusters"][0]["plugin"]["parameters"] == {"barmanObjectName": "cmapi-db-backup", "serverName": "cmapi-db"}
          and cluster["plugins"][0]["parameters"]["serverName"] == "cmapi-db-r1",
          "cmapi-database: recovery bootstraps from the archive and archives under its own server name")
    check(refused("cmapi-database", "--set", "database.backup.enabled=true", says="database.backup.objectStore.destinationPath is required"),
          "cmapi-database: backup with no object store is refused")


def profiles() -> None:
    print("the instance profiles, each over the kind site's values")
    for profile in ("nonprod", "staging", "prod"):
        args = ["-f", "helm/values/kind.yaml", "-f", f"helm/values/{profile}.yaml"]
        objs = charts(args)
        by = {key(o): o for o in objs}
        replicas = {name: by[f"Deployment cmapi/{name}"]["spec"]["replicas"] for name in ("cmapi-api", "cmapi-worker", "cmapi-portal")}
        check(all(n >= 2 for n in replicas.values()), f"{profile}: two or more replicas of each Deployment {replicas}")
        check(all(f"PodDisruptionBudget cmapi/{name}" in by for name in replicas), f"{profile}: a PodDisruptionBudget for each Deployment")
        check("ScheduledBackup cmapi/cmapi-db-daily" in by and "ObjectStore cmapi/cmapi-db-backup" in by, f"{profile}: backups are on")
        wrong = [w for o in template("cmapi-database", *args) for w in helm_metadata(o, "cmapi-database")]
        check(not wrong, f"{profile}: helm uninstall keeps the Cluster and the ObjectStore, and nothing else {wrong}")
        for chart in CHARTS:
            lint = subprocess.run(["helm", "lint", "--strict", f"helm/{chart}", *args, "--set", f"images.cmapi={IMAGE}",
                                   "--set", f"images.portal={PORTAL_IMAGE}"], cwd=ROOT, capture_output=True, text=True)
            check(lint.returncode == 0, f"{profile}: helm lint --strict {chart}" + ("" if lint.returncode == 0 else "\n" + lint.stdout + lint.stderr))


def versions() -> None:
    print("each chart's appVersion is cmapi's version")
    version = re.search(r'^version = "(.+)"$', (ROOT / "cmapi/pyproject.toml").read_text(), re.M).group(1)
    for chart in CHARTS:
        meta = yaml.safe_load((ROOT / "helm" / chart / "Chart.yaml").read_text())
        check(meta["appVersion"] == version, f"{chart}: appVersion {meta['appVersion']} is cmapi {version}")


def main() -> int:
    for site in SITES:
        compare(site)
    behaviour()
    profiles()
    versions()
    print(json.dumps({"failures": len(failures)}))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
