# cmapi's Helm charts

One chart per component of a cmapi instance, none for Keycloak or LDAP (the owner, 2026-11-06, on #28). The plain YAML under
[`deploy/manifests/`](../deploy/manifests/README.md) comes first, and the charts follow it: given a site's values, the five charts
render the same objects as `deploy/render.sh` for that site, field by field ([`tests/compare-plain.py`](tests/compare-plain.py)).
The decisions and their sources are in [`docs/reviews/2026-12-02-helm/README.md`](../docs/reviews/2026-12-02-helm/README.md).

| Chart | What it installs | From the plain YAML |
|---|---|---|
| `cmapi-database` | CloudNativePG `Cluster` `cmapi-db`; with `database.backup.enabled` its WAL archive and daily base backup (Barman Cloud Plugin `ObjectStore`, `ScheduledBackup`); with `database.recovery.enabled` the same Cluster restored from that archive. Omit it for an existing PostgreSQL ([docs/12](../docs/12-existing-postgresql.md)) | `components/database-cnpg/` |
| `cmapi-instance` | What the api and the worker share: ConfigMaps `cmapi-env`, `cmapi-config`, `cmapi-trust`; Role `cmapi-imports-reader`; ServiceAccount `cmapi-jobs`; NetworkPolicy `cmapi-metrics`; on OpenShift `cmapi-trusted-ca` and PrometheusRule `cmapi`; with `dashboards.provider: perses` PersesDatasource `cmapi-thanos` and the eight PersesDashboards (`files/dashboards/`, written by `dashboards/convert.py`) | `environments/<site>/` 10, 20, 30, 35, 50, 55, 56; `components/cmapi/` 00, 10, 40 |
| `cmapi-api` | ServiceAccount, Services `cmapi-api` and `cmapi-api-pods`, Deployment `cmapi-api`; optional PodDisruptionBudget and ServiceMonitor | `components/cmapi/20-api.yaml` |
| `cmapi-worker` | ServiceAccount, Role `cmapi-imports-renewer`, Service and Deployment `cmapi-worker`; optional PodDisruptionBudget and ServiceMonitor | `components/cmapi/30-worker.yaml`, `10-imports-reader.yaml` |
| `cmapi-portal` | The front door: Service, Deployment, ConfigMap `cmapi-portal-config`, NetworkPolicy `cmapi-front-door`; on OpenShift Routes `cmapi` and `cmapi-mockup` | `components/portal/`, `environments/<site>/` 40 and 60 |

Not in a chart: the namespaces (`cmapi` and the imports namespace, a person's or the bootstrap's), the Secrets
(`deploy/secrets.sh` writes them; CloudNativePG writes `cmapi-db-app` and `cmapi-db-ca`), and CRC's `reader/`, `realm/` and
`deliverer/` folders, which `docs/13` applies by name. The CloudNativePG operator (1.30) is a prerequisite, and for backups
cert-manager and the Barman Cloud Plugin v0.16.0 in the operator's namespace.

## Values

| File | What | How it is kept |
|---|---|---|
| `values/kind.yaml`, `values/crc.yaml` | A site: the instance's configuration files, environment and trust, the front door's hosts and `config.json`, and on CRC the Routes, the monitoring objects and the injected trust | Generated from `deploy/manifests/environments/<site>/` by `python helm/tests/plain-values.py --write`; CI fails when they differ |
| `values/nonprod.yaml`, `staging.yaml`, `prod.yaml` | An instance's profile: replicas, disruption budgets, database size and instances, backups to its own bucket | Written by hand; `compare-plain.py` renders and lints each over a site |

The images are passed at install, by digest only, each from its own GHCR repository or CRC's internal registry: a tag fails the
render, and so does a digest of any other repository, as both fail `deploy/render.sh`.

## Install an instance

The order of a first install, each chart its own release in the instance's namespace, all given the same values files:

```sh
NS=cmapi                         # the instance's namespace; the imports namespace exists too
VALUES="-f helm/values/crc.yaml -f helm/values/nonprod.yaml"
IMAGES="--set images.cmapi=ghcr.io/ephico2real2/cmapi@sha256:<digest> --set images.portal=ghcr.io/ephico2real2/cmapi-portal@sha256:<digest>"
deploy/secrets.sh --namespace "$NS" ...                     # the Secrets, as docs/13 runs it
for chart in cmapi-database cmapi-instance cmapi-api cmapi-worker cmapi-portal; do
  helm upgrade --install "$chart" "helm/$chart" --namespace "$NS" $VALUES $IMAGES
done
```

Give `cmapi-instance`, `cmapi-api` and `cmapi-worker` the same values: the api and the worker hash the `config` values into
`checksum/config`, so a changed configuration file restarts them on the upgrade that changes it. An upgrade of
`cmapi-instance` alone changes the ConfigMaps and restarts nothing; upgrade the three together. The front door's checksum is
its own chart's `cmapi-portal-config`.

`helm uninstall cmapi-database` leaves the `Cluster` and the `ObjectStore` in place (`helm.sh/resource-policy: keep`): the
database is never removed by an uninstall. Restoring it is [docs/22-backup-and-restore.md](../docs/22-backup-and-restore.md).

## Tests

| Test | What it proves | Where it runs |
|---|---|---|
| `tests/plain-values.py --check` | The site values are the plain manifests' | CI job `charts` |
| `tests/compare-plain.py` | `helm template` equals `deploy/render.sh` for kind and CRC; a changed configuration value moves each checksum; a tag is refused; a restore cannot archive under the server name it restores from; each profile renders and passes `helm lint --strict` | CI job `charts` |
| `tests/negative-controls.py` | The tests above can fail: an object declared twice, a database that an uninstall would delete, a missing Helm label, a folder of an environment left out, a kind cluster deleted by a run that did not create it, a front door that answers an error | CI job `charts`; needs no helm and no cluster |
| `tests/render-all.sh` and kubeconform | Every object of every site and profile against the Kubernetes 1.35 schemas and the CRD catalog | CI job `charts` |
| `tests/kind-charts.sh` | On kind, two instances side by side (the kind site in `cmapi`, the staging profile in `cmapi-staging`), each with its own database and Secrets: ready, `/readyz` 200, the version through the front door; a `helm upgrade` of a value restarts the pods that read it; `helm uninstall` keeps the database | CI job `charts`; on this Mac with `KIND_EXPERIMENTAL_PROVIDER=podman CMAPI_KIND_WITHOUT_NETPOL=true` |
| `../deploy/tests/restore-test.sh` | A database backed up, destroyed and restored, with the instance answering on it after | CI job `charts`; on this Mac as above |

On pull requests, both kind runs load the two images built by `images-pr` and install them by their local manifest digests. On pushes to `main`, `charts` runs after the `images` job and `tests/ghcr-images.py` supplies the digests GHCR holds for that commit; where `images` is skipped (a fork), it selects the newest commit of the history with both images.
