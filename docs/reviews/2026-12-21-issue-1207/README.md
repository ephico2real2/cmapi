# #1207 · Readiness under load

The kind run recorded 11 readiness timeouts and 240 portal 502s at four shares. The pod stayed alive.
The run did not time individual steps inside the probe. Two delays are reproducible locally.

* The limit in `core/loadshed.py:45-52` only covers `/api/`. A synchronous FastAPI dependency and handler
  still need AnyIO workers. With one worker held and the API limit set to one, the old readiness request
  missed its three-second deadline while a second API request immediately got 503. The defaults are
  20 admitted requests and 40 workers, so this alone does not explain the kind run.
* Even with workers available, the old check built two Alembic script directories and read migration
  history on every probe (`core/db/__init__.py`, `older_than_required` and `known_revision`). This is
  the strongest local explanation for the CPU-load result. A local Python 3.12 ASGI experiment ran
  the instrumented health router with five AnyIO workers repeatedly summing `range(1000)` and 35 free.
  Only `ping` and `schema_version` were stubbed to return success and the required revision.
  Two GETs took 24.69 and 28.27 seconds before the fix and 0.44 and 0.38 seconds after it.
  Replacing the whole schema check with a constant in the original code gave 1.84 and 1.96 seconds.
  These are individual samples with no PostgreSQL or network delay.

The async handler reads the context directly and runs both blocking checks together in asyncio's
executor. Each request still pings PostgreSQL and reads its current revision on success. An exact
match requires no ancestry walk. Other revisions keep the existing migration rules. No readiness result
is cached. The API loop and SQLAlchemy pool are still shared. Neither had to be exhausted to reproduce
the delay. Keep the three-second timeout and default three consecutive failures so a genuine outage
is still detected promptly. The threaded metrics listener already serves liveness independently.

Both tests in `cmapi/tests/service/test_readiness_1207.py` failed before and passed after the fix.
The sandbox denied PostgreSQL connections and binding the metrics socket. The remaining proof is the
PostgreSQL and listener tests and a repeat of the four-share kind run with no 502s and a
`Retry-After` header on every overload refusal.

## Primary sources read 2026-12-21

* [Kubernetes probe configuration](https://kubernetes.io/docs/tasks/configure-pod-container/configure-liveness-readiness-startup-probes/)
  says an unready pod “does not receive traffic through Kubernetes Services.” In the liveness example,
  “If the liveness probe fails, the container will be restarted.”
* [Kubernetes probe fields](https://kubernetes.io/docs/concepts/workloads/pods/probes/#probe-configuration)
  defines `timeoutSeconds` as “Number of seconds after which the probe times out.” The threshold counts
  failures “in a row” and defaults to three.
* [Amazon Builders' Library, Implementing health checks](https://builder.aws.com/content/3Ev53O39izHCtWLzp4XU6t8PC1O/implementing-health-checks)
  recommends “Especially in overload conditions, it is important for servers to prioritize their health checks over their regular work.”
* [FastAPI](https://fastapi.tiangolo.com/async/#dependencies) explains that a synchronous dependency
  “is run in the external threadpool.” [AnyIO](https://anyio.readthedocs.io/en/stable/threads.html#adjusting-the-default-maximum-worker-thread-count)
  documents that “AnyIO’s default thread pool limiter does not affect the default thread pool executor on asyncio.”

## Reviewer 1 (Opus 5.5): the shared pool, and a server that does not answer

Codex's change kept `/readyz` on the API's shared SQLAlchemy pool: 5 connections and 5 overflow (`core/db/__init__.py`,
`make_engine`), and SQLAlchemy's default `pool_timeout` of 30 s. Up to 20 API requests are admitted at once
(`settings.py`, `MAX_CONCURRENT_REQUESTS_DEFAULT`), so the pool can be empty under load; the #695 review measured that
case (`test_pool_starvation_695.py`). Two tests on PostgreSQL 16 showed the remaining waits, on Codex's commit:

* With the pool's 10 connections checked out, `/readyz` did not answer within the probe's 3 s (`TimeoutError` in
  `test_readyz_answers_while_api_requests_hold_every_pooled_connection`).
* Against a listener that never answers, `Database.ping()` gave no answer within 3 s: psycopg 3.3.8 waits 130 s when
  `connect_timeout` is not set (`psycopg/conninfo.py`, `_DEFAULT_CONNECT_TIMEOUT = 130`).

`ping` and `schema_version` now use a pool of their own: 1 connection and 1 overflow, a 1 s pool wait and a 2 s
`connect_timeout`, psycopg's minimum. A busy API no longer makes the pod unready, and a server that never answers the
connection fails the probe within 3 s. At most two probe connections are checked out at once; while both are held, the
next probe waits 1 s for one and answers 503 `TimeoutError`. An api pod holds up to 2 more connections; docs/12, the CNPG
`cluster.yaml` and the Helm values say so. Reviewer 2 found that these settings do not bound a connection that is
established and then stalls; see below.

Sources read 2026-12-21:

* [SQLAlchemy, Connection Pooling](https://docs.sqlalchemy.org/en/20/core/pooling.html), `QueuePool` `timeout`: “The
  number of seconds to wait before giving up on returning a connection. Defaults to 30.0.” `max_overflow`: “the total
  number of simultaneous connections the pool will allow is pool_size + max_overflow”.
* [PostgreSQL, libpq connection parameters](https://www.postgresql.org/docs/current/libpq-connect.html),
  `connect_timeout`: “Maximum time to wait while connecting, in seconds ... Zero, negative, or not specified means wait
  indefinitely.” psycopg enforces it itself, at least 2 s (`psycopg/conninfo.py`, `timeout_from_conninfo`, 3.3.8).
* [Kubernetes, Liveness, Readiness, and Startup Probes](https://kubernetes.io/docs/concepts/configuration/liveness-readiness-startup-probes/):
  “Readiness probes determine when a container is ready to accept traffic.” and “If the readiness probe returns a failed
  state, the EndpointSlice controller removes the Pod's IP address from the EndpointSlices of all Services that match the Pod.”
* [Python, concurrent.futures](https://docs.python.org/3/library/concurrent.futures.html): the default `max_workers` is
  `min(32, os.cpu_count() + 4)` (3.8 to 3.12; the image runs 3.12). `asyncio.to_thread` calls
  `loop.run_in_executor(None, ...)` (CPython `asyncio/threads.py`), the loop's default executor of that size.

## Reviewer 2 (Codex gpt-6.3-astra) on `ddb3b5df`, and the coordinator's rulings

The report is in `workbench/cmapi/notes-1207/codex-review-r2.md`. Reviewer 1 applied each accepted fix with its test.

1. **Medium, accepted. The role's limit in docs/12 was too low.** `CONNECTION LIMIT 45` (4 × 10) no longer covered a
   rolling update of one api pod (12 connections) and one worker pod (10). docs/12 now says 49: 2 × 12 + 2 × 10 = 44, and
   5 to spare. The arithmetic was checked against `make_engine` and `Database.__init__`. Only the API calls `ping` and
   `schema_version` (`routers/health.py`), and no manifest or chart sets `CMAPI_DATABASE_POOL_SIZE`.
   `test_plain_manifests.py::test_existing_postgres_role_limit_covers_rollout_and_margin` failed on 45. The CI check
   `deploy/tests/doc12-test.py` now uses the same arithmetic and fails on the old guide.
2. **High, accepted; this PR caused it. `/healthz` could answer 500.** The ping went through the probe pool, but the
   oldest-due-job read still used the API's pool. With that pool exhausted, the read's `TimeoutError` became a 500. Before
   `ddb3b5df` the ping had failed first, so the answer was 200 `degraded`. `_health` now catches `SQLAlchemyError` and
   answers 200 `degraded` with `oldestDueJobSeconds` null.
   `test_readiness_pool_1207.py::test_healthz_degrades_when_only_the_request_pool_times_out` failed on `ddb3b5df` (500).
3. **Medium, accepted. A stalled connection was not bounded.** `pool_timeout` bounds the wait for a pooled connection,
   and `connect_timeout` bounds connecting. Neither bounds the pre-ping or a query on a connection that is already
   established. `/readyz` now waits at most 2.5 s (`asyncio.timeout`) and then answers 503 `TimeoutError`. The deadline
   ends the wait, not the thread: a stalled database call keeps running in its thread until the driver returns, and the
   probe pool still caps checked-out probe connections at two. A `connect_timeout` in the URI is overridden for the
   probe pool only: SQLAlchemy 2.1.8 merges `connect_args` over the URI's arguments (`engine/create.py:619`, read
   locally), and psycopg's keyword arguments "override the ones specified in `conninfo`"
   ([psycopg, Connection.connect](https://www.psycopg.org/psycopg3/docs/api/connections.html#psycopg.Connection.connect)).
   docs/12 says so. `test_readiness_pool_1207.py::test_readyz_times_out_when_schema_read_stalls` failed on `ddb3b5df`
   (no answer in 3 s).
4. **Low, split.** In this PR:
   - The session fixture `database` in `conftest.py` now disposes both engines. A one-off listener on `engine_disposed`
     recorded nothing before the change and both engines after it. It is not committed, because no test inside a
     session can see the session's teardown.
   - The #654 regression in `test_framework_upgrade_651.py` now checks the probe engine too. It passes on `ddb3b5df` and
     fails when `AppContext.shutdown` disposes the API's engine alone (mutation run).

   The rest goes to a `sev:low` Backlog issue: the gauge test's monkeypatched `ctx.db`, the double `dispose` calls, and
   `db.engine.dispose()` to `db.dispose()`.
