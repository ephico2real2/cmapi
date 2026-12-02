# #763: cluster-onboard's preflight checks the Thanos retention and the root Application

Part of story #26, criterion 3. The design is docs/02, "Onboarding becomes shorter", step 2: "preflight: the Thanos Route
answers, retention is at least 15 days, and the root Application exists and is Synced". docs/02, "Retention limit", says why:
"Platform Prometheus keeps 15 days by default, and the in-cluster Thanos Querier has no long-term store behind it, so any
window over 14 days silently returns less data". docs/02's operational section adds: "confirm the Thanos Route answers with the
API token, and confirm platform Prometheus retention is at least 15 days". It is built as written. This record holds the
decisions the design left open, each with the source it rests on.

Written by the implementer (Opus 5.5, high) on 2026-12-01. Every source below was fetched that day; copies of the source files
are in the implementer's notes folder (`workbench/cmapi/build-763/sources/`), outside the repository.

## What is built

- `cmapi/src/cmapi/capacity/retention.py`: `platform_retention_seconds`, the shortest time retention of the cluster's
  platform Prometheus replicas, read through the cluster's Thanos Querier. `MIN_RETENTION_DAYS = 15`.
- `cmapi/src/cmapi/ops/__init__.py`, `preflight`: after the import's own checks, `_retention` and `_root_application`. Each
  check passes (`checks`), is a finding (`findings`, and the step is Failed), or does not apply to the instance and cluster
  (`notApplicable`, with the reason). The outputs no longer hold `notChecked`.
- `cmapi/tests/service/test_onboard_preflight_763.py`, and the onboarding test of `test_operations_26.py` updated.

## D1. Retention is Prometheus's own gauge, read by the usage query path

Options weighed:

1. **Thanos Query's `/api/v1/status/flags`.** Thanos registers it (thanos v0.36.1, `pkg/api/api.go`:
   `r.Get("/status/flags", ...)`), but it returns Thanos Query's own flags. Measured on CRC (OpenShift 4.22.14,
   2026-12-01 21:47Z): 81 flags, none naming retention or the TSDB. Rejected: it cannot say what Prometheus keeps.
2. **Prometheus's own `/api/v1/status/flags` (`storage.tsdb.retention.time`).** The thanos-querier Route reaches the Thanos
   Querier only (cluster-monitoring-operator release-4.18, `assets/thanos-querier/route.yaml`: `to: {kind: Service, name:
   thanos-querier}`, "Expose the `/api` endpoints of the `thanos-querier` service via a router"). Reaching Prometheus itself
   needs another Route or a grant on prometheus-k8s that the baseline does not give. Rejected: a new grant and a new path.
3. **The cluster-monitoring-config ConfigMap.** A grant on a ConfigMap in openshift-monitoring that the baseline does not
   give, and it holds what was asked, not what runs: with no `retention` key the default applies (below). Rejected.
4. **Chosen: the gauge `prometheus_tsdb_retention_limit_seconds`, by an instant query on the Thanos Querier**, through
   `ThanosQuerier.query`: the same Route, token, trust, grants (#724), `partial_response=false` and `dedup=true` as the usage
   reads. One query proves "the Thanos Route answers" and reads the retention.

The gauge (prometheus `tsdb/db.go`, main and openshift/prometheus release-4.18, which is Prometheus 2.55.1 per its
`VERSION`):

> `Name: "prometheus_tsdb_retention_limit_seconds", Help: "How long to retain samples in storage."`
> `db.metrics.retentionDuration.Set((time.Duration(opts.RetentionDuration) * time.Millisecond).Seconds())`

The series that count are the platform Prometheus's: `job="prometheus-k8s"` in `openshift-monitoring`. The platform
Prometheus scrapes itself through the ServiceMonitor `prometheus-k8s` with no metric relabelling
(cluster-monitoring-operator release-4.18, `assets/prometheus-k8s/service-monitor.yaml`), behind the Service
`prometheus-k8s` (`assets/prometheus-k8s/service.yaml`), and prometheus-operator sets `job` from the Service's name
(`pkg/prometheus/promcfg.go`: `source_labels: [__meta_kubernetes_service_name]`, `target_label: job`). The matchers are needed,
as measured on CRC the same night (`GET /api/v1/query?query=prometheus_tsdb_retention_limit_seconds`):

| job | namespace | value (seconds) |
|---|---|---|
| prometheus-k8s | openshift-monitoring | 1296000 (15 days) |
| prometheus-user-workload | openshift-user-workload-monitoring | 86400 |
| thanos-ruler | openshift-user-workload-monitoring | 86400 |

Without them the user-workload Prometheus's 24-hour default would fail every cluster with user-workload monitoring on. With
them, CRC answers the one series of `prometheus-k8s-0`. The usage reads (`usage.py`) read platform metrics (cAdvisor and
kube-state-metrics, scraped by the platform Prometheus), so the platform's retention is the one that bounds their window.

A cluster with two replicas answers two series (one per pod; `dedup=true` removes only the replica label
`prometheus_replica`, `assets/thanos-querier/deployment.yaml`: `--query.replica-label=prometheus_replica`). The shortest
counts.

## D2. The 15 days, and what a value of 0 means

`MIN_RETENTION_DAYS = 15` is a constant: no configuration file has a key for it (`docs/18-configuration.md` has none), and
the brief says a constant with its source when no knob exists. The source is docs/02, step 2. It matches the platform's
default:

- OpenShift 4.18 documentation (openshift-docs `enterprise-4.18`,
  `modules/monitoring-modifying-retention-time-and-size-for-prometheus-metrics-data.adoc`): "By default, Prometheus retains
  metrics data for 15 days for core platform monitoring."
- cluster-monitoring-operator release-4.18, `pkg/manifests/config.go`: `DefaultRetentionValue = "15d"`, applied when
  `PrometheusK8sConfig.Retention == "" && PrometheusK8sConfig.RetentionSize == ""`.
- Prometheus `docs/storage.md`: "If neither this flag nor `storage.tsdb.retention.size` is set, the retention time defaults
  to `15d`."

A gauge of **0 passes**, as no time limit. Prometheus runs with a time retention of 0 when only a size is set (release-4.18
`cmd/prometheus/main.go` applies the default only `if cfg.tsdb.RetentionDuration == 0 && cfg.tsdb.MaxBytes == 0`), and then
deletes nothing by age (`tsdb/db.go`, `BeyondTimeRetention`: "Time retention is disabled or no blocks to work with ... `if
len(blocks) == 0 || db.opts.RetentionDuration == 0 { return }`"). The design's check is of the time retention. A size limit
can delete sooner whatever the time retention is (Prometheus `docs/storage.md`: "If both time and size retention policies are
specified, whichever triggers first will be used"), with or without this check; it is not judged here, and the output says
"no time retention limit" rather than a number of days.

## D3. A retention that cannot be read is a finding

As the rest of preflight, it fails closed: no series of the platform job, a query error, a warning, a timeout, or a value
that is not a non-negative number (NaN, an infinity, text) is the finding `the Thanos retention cannot be read: <why>`, and
the step is Failed. Nothing is assumed, the 15-day default included. A transient failure is fixed by starting the run again,
as the import check's failure already is. A cluster whose clusters.yaml entry names a `thanosUrl` is read there, as its usage
is (`ThanosQuerier._base_url`); an endpoint that does not serve the gauge gives the same finding.

The bound is compared in seconds, never on a rounded number of days, and a retention that is not whole days is said in
seconds: 15 days less one second fails as `keeps 1295999 seconds, less than 15 days`.

## D4. Retention applies when the instance reads usage from Thanos

An instance with `capacity.yaml` `usage.source: none` (the default; kind) never reaches a Thanos Querier, and its readers
need no grant for one: the import check reviews the Thanos grants only with `usage.source: thanos` (#724,
`core/registry.py`). Requiring Thanos there would refuse a cluster cmapi never reads metrics from. So the check is listed under
`notApplicable` with "capacity.yaml usage.source is none: cmapi reads no Thanos Querier". CRC reads usage from Thanos
(`deploy/manifests/environments/crc/20-config.yaml`: `usage: {"source":"thanos"}`), so preflight checks it there.

## D5. Which root Application, and when it applies

The name and namespace are those cmapi already reads, not new ones: `integrations.yaml` `delivery.argocd.rootApplication`
(default `cluster-configs-{clusterId}`) in `delivery.argocd.namespace` (default `openshift-gitops`), by
`core/sync.application_name` (docs/18: "The name of the root Application"; "The namespace of the Argo CD root Application:
the gate in `argocd` mode, the signal in `gitops` mode with `delivery.signal: argocd`"). The read is `ArgoCdSignal`, the
one the argocd-mode sync poll uses, with the reader's baseline grant (`examples/baseline/cmapi-reader-rbac.yaml`:
`argoproj.io` `applications`, `get, list, watch`).

The cluster's delivery mode is its clusters.yaml `delivery`, else the instance's `delivery.mode` (`jobs/delivery.mode_of`;
at onboarding clusters.yaml usually does not name the cluster yet). The check applies where cmapi reads an Argo CD Application
for the cluster:

| Mode | Root Application |
|---|---|
| `argocd` | Checked: it is the gate of every request |
| `gitops` with `delivery.signal: argocd` | Checked: it is the deliverer the instance names |
| `gitops` with `delivery.signal` `none` or `flux` | Not applicable: cmapi reads no Argo CD Application (#751: whatever applies Git main, confirmed by the read of the plan) |
| `apply` | Not applicable: the worker applies the folder; CRC, which has no `applications.argoproj.io` CRD (measured 2026-12-01) |

A template with `{namespace}` names one Application per namespace (docs/18), so the cluster has no root Application before
its first namespace: not applicable, with that reason.

"Synced" is Argo CD's `status.sync.status` (argo-cd `pkg/apis/application/v1alpha1/types.go`: `SyncStatusCodeSynced
SyncStatusCode = "Synced"` "indicates that desired and live states match"; the other values are `OutOfSync` "there is a drift
between desired and live states" and `Unknown` "the status of a sync could not be reliably determined"). Only `Synced`
passes. Health is reported beside it and not judged: the design asks for "exists and is Synced". The findings: `does not
exist` (404), `cannot be read: the reader may not get it` (403), `cannot be read: <error>` (another status, the cluster
unreachable, a status of another shape), and `is <sync> (health <health>), not Synced`.

A root Application that Argo CD cannot compare yet, for example a cluster folder not in Git, reports `Unknown`
(docs/reviews/2026-11-05-deployment-design.md measured "app path does not exist", status `Unknown`), so preflight fails there
until the folder exists. That is the design's order: the root Application must be Synced before the cluster is registered.

## D6. Findings together, one step result

Both checks run, and every finding is named in `findings` and in the step's error, so one run says all that is wrong. The
step is Failed, as the import check's failure already was: the operator fixes what is named and starts the run again.

## Tests

`cmapi/tests/service/test_onboard_preflight_763.py`, run one file at a time against PostgreSQL 16 on 127.0.0.1:55432 with
the suite's fakes (no cluster):

- 7 days of retention fails with that finding; 15 days with a Synced root Application passes; an OutOfSync root
  Application fails; a missing one fails (the issue's proof). 15 days less one second fails too.
- A retention that cannot be read fails; a forbidden root Application fails; both findings are named together.
- usage.source none and delivery mode apply list both checks as not applicable; the root Application is checked in exactly
  the modes of D5; 0 passes as no time limit; the shortest replica counts; a value that is not seconds cannot be read.

Each test of the preflight's behaviour fails on main's preflight: the final file, run with main's
`cmapi/src/cmapi/ops/__init__.py` in place, has 14 failed and 5 passed, the five being the tests of the gauge alone, which
test the new module; with this change, 19 passed (the implementer's notes hold both outputs). The test of 15 days less a
second was added after the implementer's second pass of the first version, which compared a number of days rounded to
two places.

Not tested: a cluster with Argo CD (none is available without a cluster write); the reader's own token on CRC's Route for
this query (the measurement above used an administrator's token; the reader's grant for `/api/v1/query` is #724's, proven
there).

## The coordinator's ruling (2026-12-01)

Reviewer 1 was Codex, gpt-6.2-astra xhigh. Its findings are in `codex-report.md`, and it ran no test: its sandbox refused `sysctl`.
Reviewer 2 was a separate Opus 5.5 high agent, which did not write this code; its report is `r2-report.md`. The coordinator read
the production hunk of reviewer 2's `final.diff`. It applied the diff with `patch -p1 -F0`, and the four files are byte-identical
to reviewer 2's tested tree (`cmp`).

| Finding | Ruling |
|---|---|
| R1 F1: the retention check is skipped when the configured usage source has no metrics reader | Accepted, narrowed to Low, and fixed, since the lines are this PR's. A configured source with no reader is now a finding. Only `ctx.usage.configured` decides whether the check applies. No production path reached it (`PromUsage.__init__` always sets `metrics`) |
| R1 F2: catch every exception at the read boundaries | Rejected. Premise checked: `run_step` (`core/operations.py:674-687`) sends an unexpected exception to `_retry_or_fail`, and the template retries 3 times (`cluster-onboard.yaml:13`). R1's catch-all would make a transient closed-client error a terminal failure. Reviewer 2's test fails with that catch-all applied |
| R1 F3: "High, credential disclosure" through sync, health or `BadResponse` text | Rejected: no path exists. Sync and health come from the Application's status. `BadResponse` carries only the Content-Type, cut to 60 characters, and a service-account JWS's protected header alone is longer than that. The missing redact-then-cut in `kube.py:221` is filed as #803 (Low, security) |
| R1 F4: a NUL in remote error text cannot be stored in JSONB | Narrowed to Low and pre-existing. It belongs in `thanos.parse_answer`, which other stores also feed. Filed in #804 with two other Low observations |

Reviewer 2's run, on its tree: `test_onboard_preflight_763.py` 21 passed, `test_operations_26.py` 21 passed. The new F1 test fails on
head (`Succeeded == Failed`).
