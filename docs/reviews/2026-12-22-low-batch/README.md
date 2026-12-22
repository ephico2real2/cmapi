# Five Low issues · 2026-12-22

Source lines below refer to the checkout before the changes, `e125b41b`. All primary sources were read on 2026-12-22.

## #1213 · Isolate the transaction test

`cmapi/tests/service/test_kpis.py:164–172` expected zero even when a local writer could be active.
[PostgreSQL 16](https://www.postgresql.org/docs/16/monitoring-stats.html#MONITORING-PG-STAT-ACTIVITY-VIEW)
says “The `pg_stat_activity` view will have one row per server process”. The production query already filters by
database and excludes its own PID (`cmapi/src/cmapi/core/kpi.py:170–172`). A local transaction can legitimately
produce a positive age. The CI value alone cannot identify the session.

Hold a real local write open alongside the foreign transaction. Check that both are visible and the normal query
finds an age. Then run that same SQL with just the foreign and reader PIDs visible. PostgreSQL's
[`SELECT` documentation](https://www.postgresql.org/docs/16/sql-select.html#SQL-FROM) explains that
“the `WITH` query hides any real table of the same name for the purposes of the primary query.”
This tests both exclusions without a timing tolerance. The sandbox denied PostgreSQL access before the assertions,
so the 50-run proof remains outstanding.

## #1218 · Dispose both engines once

`world` requests `monkeypatch` (`cmapi/tests/service/conftest.py:680–683`).
[pytest](https://docs.pytest.org/en/stable/how-to/fixtures.html#teardown-cleanup-aka-fixture-finalization)
tears fixtures down “in the reverse order”. In `test_gauges_unmeasured_1110.py:78–84,126–131`, shutdown
therefore saw the substitute database. The recovery test already restored the original at line 104 on success.
[pytest's guidance](https://docs.pytest.org/en/stable/how-to/monkeypatch.html) is to
“Use `monkeypatch.context` to apply patches only in a specific scope”. Restore the original even on failure,
then dispose the substitute in `finally`.

[SQLAlchemy](https://docs.sqlalchemy.org/en/20/core/connections.html#engine-disposal) says
“It’s generally not a good idea to rely on Python garbage collection”. The application already disposes both
engines (`core/context.py:108`, `core/db/__init__.py:55–57`). Remove the four duplicate calls in
`test_idempotency_caller_592.py:509,524` and `test_idempotency_release2_603.py:230,247`.
Standalone owners now use `Database.dispose()` in the latter file at line 301,
`test_reject_decision_779_780.py:198` and `test_usage_verdicts_310.py:332`. All three stubbed
`schema_version`, so they did not actually open a probe connection through that call.

The offline gauge regression failed on restoration before the fix. It passed through the application lifespan,
checking disposal events and the original pools of all four engines. The three standalone tests also passed.
PostgreSQL-backed gauge and schema round trips could not run.

## #1219 · Load a local build and measure Retry-After

* `deploy/loadtest/up.sh:5,72–89,146` required published digests. For a local API build resolve the tag once
  to Podman's [“Image ID (full 64-char hash)”](https://docs.podman.io/en/stable/markdown/podman-image-inspect.1.html)
  before cluster creation. Use the ID to tag and record the image. Keep published digest checks and the existing
  archive path. [kind](https://kind.sigs.k8s.io/docs/user/quick-start/#loading-an-image-into-your-cluster)
  supports `kind load image-archive`.
* `deploy/loadtest/reads.js:79` counted overloaded bodies only. [k6](https://grafana.com/docs/k6/latest/javascript-api/k6-http/response/)
  says “the header names are in canonical form”. Record one 0 or 1 for `Retry-After` on every 503.
  `checks.py:171–239,242–292` now reports the fraction per measured route and ramp step. Use null when the
  denominator is zero or samples are missing.
* The broad gate was in the external `run-ramp-1207.sh:29` and the tracked `HANDOVER-AND-RESUME.md:762`.
  Apple's [pgrep manual](https://raw.githubusercontent.com/apple-oss-distributions/adv_cmds/main/pkill/pkill.1#L139)
  describes `-f` as “Match against full argument lists.” Anchor the documented pattern at the executable.
  No tracked load runner contained that gate. The external script was left alone.

The offline stack and JavaScript/report regressions failed before and passed after. Five service commands matched
and five unrelated commands were ignored in a command-line sample. Helm rendered locally with stubbed Podman and
kind. There was no live load run.

## #1224 · Compare before rounding

`cmapi/src/cmapi/core/capacity_backend.py:240–243` converted both the worst ratio and the per-resource ratios
to float. [Python](https://docs.python.org/3/tutorial/floatingpoint.html#representation-error) explains that
“IEEE 754 binary64 values contain 53 bits of precision”. At 16 TiB plus 0.001 byte, the decimal ratio
`1.000000000000000056843418861` converted to `1.0`. [Python decimal](https://docs.python.org/3/library/decimal.html)
confirms “Mixed-type comparisons between `Decimal` instances and other numeric types are now fully supported.”
Compare each ratio directly to 1 and the worst to the existing decimal warning threshold (`core/capacity.py:50`).
Preserve three-place display rounding. The two near-boundary cases failed before, and all four cases in
`test_capacity_ratio_1224.py` passed after.

## #1230 · Give startup the readiness timeout

The startup probes at `deploy/manifests/components/cmapi/20-api.yaml:150–153` and
`deploy/helm/cmapi/templates/api.yaml:88–91` omitted the timeout. Kubernetes
[`Probe.TimeoutSeconds`](https://raw.githubusercontent.com/kubernetes/api/master/core/v1/types.go#L2889-L2893)
says “Defaults to 1 second. Minimum value is 1.” The [probe guide](https://kubernetes.io/docs/concepts/workloads/pods/probes/#probe-configuration)
defines it as “Number of seconds after which the probe times out.” The handler allows 2.5 seconds
(`cmapi/src/cmapi/routers/health.py:24,47`). Give both probes 3 seconds and keep the existing periods and
failure thresholds. The manifest assertion failed at 1 second. Helm parity failed with only the plain manifest
fixed. Both passed after the chart change.

## Local verification

The capacity, ledger, manifest, readiness and load-report suites passed 242 tests. Both offline load shell tests,
ShellCheck, the PostgreSQL guide test and `python3 scripts/doc-citations.py --check` passed.

The six files for #1213 and #1218 ran separately against `codex_low`. After the first run waited for PostgreSQL,
the retries used `CMAPI_MIGRATE_WAIT_SECONDS=0`. Eight tests passed. Two direct connections and 62 fixture
setups were blocked by “Operation not permitted” at `127.0.0.1:55432`. The disposal test uses the real application
lifespan with a failed gauge read. It does not establish successful connections to the database.

## Reviewer 1 · Opus 5.5 · 2026-12-22

The six database files the sandbox could not reach ran on the coordinator's machine against `rl_1222` on
`127.0.0.1:55432` (PostgreSQL 16), one file at a time.

| Run | Result |
|---|---|
| `test_kpis.py`, 10 times in a row | 10 × 15 passed |
| `test_kpis.py::test_a_transaction_in_another_database_of_the_server_is_not_cmapis`, 50 times | 50 passed, 0 failed |
| That test with `OLDEST_TRANSACTION` missing `datname = current_database()`, then missing `pid <> pg_backend_pid()` | each failed |
| `test_gauges_unmeasured_1110.py`, `test_idempotency_caller_592.py`, `test_idempotency_release2_603.py`, `test_reject_decision_779_780.py`, `test_usage_verdicts_310.py` | 5, 18, 13, 8 and 12 passed |
| `test_failed_gauge_read_leaves_both_app_engines_for_shutdown` with `database_down` set by `monkeypatch.setattr` (the pattern before #1218) | failed: `ctx.db` was still the substitute |
| `test_capacity_ratio_1224.py`, `test_lowering_over_limit_1223.py`, `test_capacity_302.py`, `test_capacity_check_ledger_1180.py`, `test_capacity_unknown_393.py`, `test_api_capacity_1126.py`, `test_restore_reservation_1221.py` | 4, 15, 29, 28, 11, 41 and 13 passed |
| `test_capacity_ratio_1224.py` and `test_plain_manifests.py` on `e125b41b` | 3 failed: the two near-boundary cases and the startup probe's timeout |
| `test_plain_manifests.py`, `test_loadtest_run_92.py` | 83 and 85 passed |
| `deploy/tests/loadtest-stack-test.sh`, `loadtest-run-test.sh`; the new stack test on `e125b41b`'s `up.sh` | both passed; it failed on `e125b41b` |

**#1213, cause.** A sampler read `pg_stat_activity` 600 times while the capacity files ran, for any backend other than a
client with a transaction open. It found none, so autovacuum is not shown to be the session CI saw. The cause of
0.01134 s stays unknown; the test no longer depends on it.

**#1224, types.** `CapacitySettings._number` returns `Decimal(str(value))`, so `env.warn` is a `Decimal` and the
comparison is `Decimal` with `Decimal`, as `core/capacity.py` `level()` already does for the Capacity tab. `over` and
`status` come from the same exact ratios, so `exceeded` holds exactly when `over` is not empty. The response, the plan's
facts and `refuse_raised` still get floats rounded to three places and a tuple of names; no caller sees a `Decimal`.

**#1219, the local image.** `up.sh` creates only the kind cluster `cmapi-load`, with a kubeconfig of its own, refuses
when that cluster exists, and loads the image into the node it labelled. The chart renders `localhost/cmapi-load/...`
with `imagePullPolicy: Never` or fails. Nothing pushes the image, and no CRC script reads `CMAPI_LOCAL_IMAGE`. A
local build therefore cannot reach CRC (#545). A live run on `cmapi-load` was not done.

**Finding R1-1 (Low): the idle gate's pattern missed suites.** The documented pattern
`^([^ ]*/)?([Pp]ython[0-9.]* (-m |[^ ]*/)?)?pytest .*tests/service` misses a suite started with a flag before `-m`:
`python -W ignore -m pytest`, `python -X dev -m pytest` and `python -I -m pytest` (checked with `grep -E`; Apple's
pgrep man page: patterns "are used as extended regular expressions"). It is also hard to read. The gate now keeps the
processes whose arguments name the suite and whose program (`ps -o comm=`) is Python. On this Mac, with a `node`
process whose arguments were a prompt naming `python -m pytest tests/service`, the old gate listed the node process
and the running suite; the new one listed only the suite.

**Not changed.** The portal gate `pgrep -f "[n]pm test"` matches a prompt that mentions `npm test` in the same way.
To be filed Low by the coordinator.
