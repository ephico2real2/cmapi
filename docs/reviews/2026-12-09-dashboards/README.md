# The eight dashboards: decisions and sources (#16, #28)

Branch `feat/16-perses-dashboards`, 2026-12-09. Implementer: Opus 5.5 at xhigh. The design is `docs/01`, "Observability, KPIs and dashboards": eight dashboards, "Perses first, Grafana optional", one Grafana JSON source converted in CI with `percli migrate` against a Perses container. This record says what the primary sources and the measurements show, which parts of that design hold as written, and the two corrections the build makes.

## What runs on CRC (read-only, 2026-12-09)

| Fact | How it was read |
|---|---|
| Cluster Observability Operator `cluster-observability-operator.v1.5.3`, its `monitoring` UIPlugin with `perses.enabled: true` | `oc get csv`, `oc get uiplugins` in `openshift-cluster-observability-operator` |
| CRD `persesdashboards.perses.dev` serves `v1alpha1` (deprecated, "perses.dev/v1alpha1 is deprecated; use perses.dev/v1alpha2") and `v1alpha2` (the storage version), with a conversion webhook | `oc get crd persesdashboards.perses.dev -o yaml` |
| The operator's own datasource, `accelerators-thanos-querier-datasource`: `perses.dev/v1alpha2`, `client.tls` with `caCert` `type: file`, `certPath: /ca/service-ca.crt`, and the proxy's `secret: accelerators-thanos-querier-datasource-secret` | `oc get persesdatasource -o yaml` |
| The Perses pod mounts the service CA at `/ca`; the Perses instance uses Kubernetes authentication and authorization | `oc get perses perses -o yaml`, `oc get pod perses-0 -o yaml` |
| The Perses image is `perses-rhel9` labelled `version=v0.54.0`; the operator image `perses-rhel9-operator` is labelled `version=v0.4.0` | The Red Hat container catalog API, by the image digests that the pods run |
| The v1alpha2 schema of perses-operator v0.4.0's CRD (`config/crd/bases/`, tag commit `1d4f3e94`) is byte for byte CRC's, for `PersesDashboard`; for `PersesDatasource` it differs only by the API server's CEL escape (`self.namespace` stored as `self.__namespace__`) | A JSON diff of the two |

## The sources, and the sentences each decision rests on

| Decision | Source, read 2026-12-09 | The sentence |
|---|---|---|
| Ship `perses.dev/v1alpha2`, not the `v1alpha1` of `examples/observability/perses.yaml` | CRC's CRD (above) | "perses.dev/v1alpha1 is deprecated; use perses.dev/v1alpha2" |
| Wrap percli's output into `v1alpha2` ourselves: correction 1 | Perses `internal/cli/cmd/migrate/migrate.go`, v0.54.0 and `main` | `const persesAPIVersion = "perses.dev/v1alpha1"`, the apiVersion of `--format cr` |
| Fail the build on a placeholder, because percli exits 0: correction 2 | Perses `internal/api/plugin/migrate/panel.go` and `variable.go`, v0.54.0 | an unconverted panel becomes Markdown `"**Migration from Grafana not supported !**"`, a query `"migration_from_grafana_not_supported"`, a variable a StaticListVariable `"grafana", "migration", "not", "supported"` |
| Convert online, against the server's own plugins | Red Hat Developer, "Manage observability with the Red Hat build of Perses", 2026-07-07 | "The `--online` flag is critical because it contacts the Perses server to use the latest plug-in translation logic." |
| Lint online too | Perses `docs/cli.md` | "We are providing a flag `--online` that will tell the CLI to use a remote Perses server for additional validation." |
| Perses v0.54.0 in the container | The catalog label of CRC's `perses-rhel9` image | `version=v0.54.0`; the container image `docker.io/persesdev/perses:v0.54.0`, pinned by its index digest `sha256:a0e34dda...` |
| No datasource name in a query; one namespace datasource, `default: true` | Red Hat Developer, 2026-07-07 | Perses "first attempts to find a `PersesDatasource` within the dashboard's namespace", and "falls back to the default `PersesGlobalDatasource`" |
| The proxy names `<datasource>-secret`, and `client.tls` gives it the service CA | perses-operator `config/samples/openshift/thanos-querier-datasource.yaml` (`main`, `54f270f7`) and `internal/perses/common/secret.go` | `secret: thanos-querier-datasource-secret # must be ${name}-secret`; `const SecretNameSuffix = "-secret"` |
| No token in the datasource: the viewer's own token reaches the Thanos Querier | Perses `internal/api/impl/proxy/proxy.go` at v0.54.0 (`d84ec11a`), the version COO 1.5.3 runs; Go `src/net/http/httputil/reverseproxy.go` at go1.26.5, the Go of Perses v0.54.0's `go.mod` | v0.54.0 sets `Authorization` only from the datasource's secret (`setupAuthentication`, line 365), which here holds TLS settings only, and forwards through `httputil.NewSingleHostReverseProxy` (line 303). Go: "Hop-by-hop headers. These are removed when sent to the backend.", a list of `Connection`, `Proxy-Connection`, `Keep-Alive`, `Proxy-Authenticate`, `Proxy-Authorization`, `Te`, `Trailer`, `Transfer-Encoding` and `Upgrade`, not `Authorization`. The first build cited `forwardCallerAuthorization` and its sentence "it is kept as is" from `main`; neither is in v0.54.0 (review correction) |
| The platform metrics a panel may read | Prometheus, "Jobs and instances"; kube-state-metrics `docs/metrics/workload/pod-metrics.md` and `deployment-metrics.md`; Kubernetes metrics reference | "`up{...}`: `1` if the instance is healthy"; `kube_pod_container_status_restarts_total` "The number of container restarts per container"; `kube_deployment_status_replicas_ready` "The number of ready replicas per deployment."; `kubelet_volume_stats_used_bytes` "Number of used bytes in the volume" |
| Strict field validation in the server dry run | `oc apply --help` (oc 4.22.18) | "--validate='ignore': ... "false" or "ignore" will not perform any schema validation, silently dropping any unknown or duplicate fields." So the dry run is run with `--validate=strict` |

## What holds, and what changes

**The one-source design holds.** `percli migrate --online` converted all eight Grafana sources against Perses v0.54.0, `percli lint --online` passed each, and CRC's API server accepted the nine objects. Grafana JSON stays the source because it is the only form that both providers can use. percli converts one way only: "The command `migrate` is for the moment only used to translate a Grafana dashboard to the Perses format" (Perses `docs/cli.md`). A Perses-native source would make `grafana` (#1063) a second source.

**Correction 1: the build wraps the output itself.** `--format cr` writes `perses.dev/v1alpha1` with the dashboard under `spec`. `v1alpha2` keeps it under `spec.config`. `dashboards/convert.py` takes percli's native output and writes `spec.config`.

**Correction 2: the build reads the output, not the exit code.** percli exits 0 after it replaces a panel, a query or a variable with a placeholder. The probe of 2026-12-09 measured it: a heatmap and a nodeGraph panel became the Markdown placeholder, and a target with no `datasource.type` became `migration_from_grafana_not_supported`, all with exit 0. `convert.py` fails on any placeholder, on a count of panels or variables that differs, and on a layout that leaves a panel out.

**What percli drops.** `duration` is always `1h` (`migrate.go`, `Duration: "1h"`), and the Grafana `refresh` and `time` are not carried. The dashboards ship as percli writes them; a viewer sets the range and the refresh in the console.

**The chart's default is `perses`, as docs/01 says: "dashboards.provider is perses (the default)".** The first build made it `none`, because kind has no `perses.dev` CRDs. Reviewer 1 (Codex) found that a departure from the decided design: an OpenShift site that relies on the documented default got no dashboards. The chart defaults to `perses`. The kind profile sets `none`, because kind has no Perses CRDs. The CRC profile sets `perses` explicitly. `helm/tests/compare-plain.py` renders the chart with only its required configuration and expects the eight dashboards and the datasource.

**kubeconform skips the two kinds.** The pinned CRDs catalog has no `perses.dev` schema (HTTP 404, also on its `main`). The command that would make one from the operator's CRD with kubeconform's own script was refused by Claude Code's permission check, and that refusal stands (#1062). `cmapi/tests/service/test_dashboards.py` checks each object against the operator's CRD, kept verbatim in `dashboards/crds/`.

## The measurements

| What | Result |
|---|---|
| `percli migrate --online --use-default-datasource` of the eight sources, Perses v0.54.0 in podman on macOS | 8 converted; 0 placeholders; panels and variables equal on both sides |
| `percli lint --online` of each | "your resources look good", 8 times; a mutant with plugin kind `StatChartX` and one with a field `colourMode` each refused (exit 1) |
| `oc apply --dry-run=server --validate=strict -n cmapi` of the nine objects, CRC, COO 1.5.3 | 9 created (server dry run), exit 0; the server-side form of step 6 (`--server-side --field-manager=cmapi-wave1`): 9 serverside-applied (server dry run), exit 0 |
| The same with a dashboard that has no `layouts` | `spec.config.layouts: Required value`, exit 1 |
| The same with an unknown field `spec.config.panelz` | accepted with oc's default `--validate=ignore` (the field is dropped); refused with `--validate=strict`: `strict decoding error: unknown field "spec.config.panelz"` |
