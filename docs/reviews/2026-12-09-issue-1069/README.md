# #1069: each worker pod's loop is alerted on its own, and a long job keeps its heartbeat

Parent: story #16. Severity medium. Written by Opus 5.5 xhigh, implementer. Not reviewed yet.

## What was wrong

`CmapiWorkerNotLooping` read `(time() - max(cmapi_worker_last_loop_timestamp_seconds{namespace="cmapi"})) > 120`, in
`deploy/manifests/environments/crc/50-monitoring.yaml`, `helm/cmapi-instance/files/prometheus-rules.yaml` and
`deploy/helm/cmapi/templates/monitoring.yaml`. Each worker pod sets its own gauge, so `max` read the pod that looped last, and a
stopped loop on one of the profiles' two workers (`worker.replicas: 2`) never fired. The issue's promtool case got `got:[]` for
pod b on the rule as merged.

The issue also names the second half: the worker set the gauge only at the top of each pass of its loop, so the gauge stood
still for as long as a job ran. A rule read per pod would then fire for any job longer than 120 s plus `for: 2m`. One worker
(kind) had that false alert already.

## The research

Read on 2026-12-09.

**An alert is one per label set.** Prometheus, "Alerting rules"
(https://prometheus.io/docs/prometheus/latest/configuration/alerting_rules/):

> Whenever the alert expression results in one or more vector elements at a given point in time, the alert counts as active
> for these elements' label sets.

> In this case, Prometheus will check that the alert continues to be active during each evaluation for 10 minutes before
> firing the alert. Elements that are active, but not firing yet, are in the pending state.

**`max` keeps one element; a comparison keeps each.** Prometheus, "Operators"
(https://prometheus.io/docs/prometheus/latest/querying/operators/):

> Prometheus supports the following built-in aggregation operators that can be used to aggregate the elements of a single
> instant vector, resulting in a new vector of fewer elements with aggregated values

> **Between an instant vector and a scalar**, these operators are applied to the value of every data sample in the vector, and
> vector elements between which the comparison result is false get dropped from the result vector.

So `time() - gauge > 120` with no aggregation keeps one element, with its pod's labels, for each pod whose age is over 120 s.

**`absent()` is the worker that is not there.** Prometheus, "Functions"
(https://prometheus.io/docs/prometheus/latest/querying/functions/#absent):

> This is useful for alerting on when no time series exist for a given metric name and label combination.

**A timestamp, and the time since it in the query.** Prometheus, "Instrumentation", "Timestamps, not time since"
(https://prometheus.io/docs/practices/instrumentation/):

> If you want to track the amount of time since something happened, export the Unix timestamp at which it happened - not the
> time since it happened.

And for offline processing, the same page:

> Knowing the last time that a system processed something is useful for detecting if it has stalled, but it is very localised
> information.

**A value computed when Prometheus scrapes.** Prometheus, "Writing exporters", "Scheduling"
(https://prometheus.io/docs/instrumenting/writing_exporters/#scheduling):

> Metrics should only be pulled from the application when Prometheus scrapes them, exporters should not perform scrapes based
> on their own timers.

prometheus_client, "Gauge" (https://prometheus.github.io/client_python/instrumenting/gauge/), `set_function(f)`:

> Bind a callback function that returns the gauge value. The function is called each time the metric is scraped. All other
> methods become no-ops after calling this.

The docstring of `Gauge.set_function` in prometheus-client 0.24.1, the version in `cmapi/requirements.txt`, read from the
installed package:

> The function must return a float, and may be called from multiple threads.

prometheus_client, "Multiprocess Mode" (https://prometheus.github.io/client_python/multiprocess/) lists "Gauges cannot use
`set_function`". cmapi does not use multiprocess mode: no file under `cmapi/src`, `cmapi/Containerfile`, `deploy` or `helm`
names `PROMETHEUS_MULTIPROC_DIR` (searched). cmapi already binds a gauge this way: `CLUSTER_TOKEN_EXPIRY` in
`core/observability.py`, `set_token_expiry`.

## What "the loop is alive" means during a job

The worker gives a job `MAX_JOB_SECONDS` (1800 s): `worker.py` says "past every timeout a job can add up: a handler still
running is wedged, so stop renewing its lease", and `Worker._heartbeat` renews the lease until then. So the loop is alive
while it is between jobs and passing, or while it runs a job inside that limit. Past the limit the job is wedged, and the
alert should report it.

## Decision

The gauge is computed at each scrape by `Worker.alive_at`:

- between jobs, the start of the loop's newest pass, or the end of its last job;
- while a job runs, the scrape's own time, up to the job's start plus `MAX_JOB_SECONDS`, where it stops.

`Worker.loop` binds it with `LAST_LOOP.set_function(self.alive_at)`. `run_one` notes the job's start, and at its end the time
the job ended and then that no job runs. The order matters: a scrape between the two writes reads the job, not the pass that
began before it.

The rule reads each pod on its own:

```
absent(cmapi_worker_last_loop_timestamp_seconds{namespace="cmapi"})
or
(time() - cmapi_worker_last_loop_timestamp_seconds{namespace="cmapi"}) > 120
```

The threshold, `for: 2m`, the severity and the summary are unchanged. An alert carries the pod's labels (`namespace`, `job`,
`pod`, `instance` and the rest the ServiceMonitor adds). Only the worker exports the gauge: measured, `import cmapi.main` and
the lazy `cmapi.jobs` import of the drift route leave `cmapi.worker` unimported and the gauge out of the API's exposition
(`out-1069/api-exports.txt`). So the rule needs no `job` selector, which would differ between the two charts.

The "Seconds since the worker loop ran" panel (`dashboards/1-service-health.json`, converted by `dashboards/convert.py`)
read `time() - max(...)` too, the newest loop, so it stayed green while the alert fired for the other pod. It reads `min`,
the oldest loop, and says so.

### What is measured, and what is not

- A stopped loop on one pod fires for that pod after 120 s and 2 minutes, while the other pod loops: promtool 3.16.0.
- A job that holds its fence keeps the heartbeat within 1 s of the clock: the service test, on PostgreSQL 16 on this Mac.
- A job past `MAX_JOB_SECONDS` stops the heartbeat at its limit: the service test with the limit at 1 s; the promtool case
  fires at 35 minutes for a 30-minute limit.
- No cluster was used. The panel's change was not looked at in a console.

## The options rejected

1. **`max by (pod)`, or the rule per pod, alone.** The gauge stood still during a job, so the rule would fire for every job
   longer than 120 s plus 2 minutes, on every worker. The issue says so.
2. **The lease thread sets the heartbeat too** (the issue's example). The lease renewal waits on the job's row whenever the
   handler holds `fence()`, which keeps the row locked until the job's transaction ends (`JobRepo.fence`, `assert_lease`'s
   `SELECT ... FOR UPDATE`; `CRC-BUILD-STATUS.md`, item 9, "the heartbeat's `UPDATE` waits on the held row"). Every delivery
   handler fences before its side effect, so a long job would stop the heartbeat after one beat and fire the alert. Measured
   with a throwaway test on the suite's database, lease thread waking every 0.2 s, handler holding the job for 2 s: with
   `fence()`, 1 distinct `locked_until` in 7 reads over 1.75 s; without it, 7 in 7 (`out-1069/experiment/`). It would also
   beat every 100 s (`LEASE_SECONDS / 3`), close to the 120 s threshold with a 30 s scrape.
3. **A thread of its own per job that sets the gauge on a timer.** It works, but adds a thread and a period to tune against
   the scrape interval, and the exporter guide asks for values pulled at the scrape instead.
4. **A second gauge, the job's start, and the limit in PromQL** (`unless on (pod)`). Two series to keep in step, a harder
   rule, and `MAX_JOB_SECONDS` copied into three rule files and the Helm values.
5. **A threshold above `MAX_JOB_SECONDS`.** A loop stopped between jobs would alert after 34 minutes, not 4.

The cost of the decision: during a job the heartbeat says the loop is alive without proof that the handler makes progress.
The limit bounds that: a wedged job fires about 34 minutes after it started (1800 s, then 120 s, then 2 minutes). Before this
change, one worker fired after 4 minutes for a wedged job and for every long healthy one, and two workers never fired.

## Tests

| Test | Before (main's rule and worker) | After |
|---|---|---|
| `deploy/tests/alert-rules/worker-not-looping.test.yaml`, under `deploy/tests/alert-rules-test.py` | the issue's case `got:[]` at 5m and 20m; the wedged-job case fired with no pod's labels | every case passes on both rule files |
| The harness's mutants of `CmapiWorkerNotLooping`: the rule before #1069, `min` over pods, no `absent()`, `>= 120`, `last_over_time(...[15m])` | (new) | each refused by a case, on both rule files |
| `cmapi/tests/service/test_worker_heartbeat_1069.py`, 3 tests | 3 failed: the heartbeat 2 s old during a fenced job; not at the job's limit; the pass start, not the job's end | 3 passed |

The 10-minute job case in promtool holds the rule to the series the worker exports during a job, the scrape's own time; the
service test holds the worker to that series. The before and after outputs are in `out-1069/fail-before/` and
`out-1069/pass-after/` of the implementer's workbench.
