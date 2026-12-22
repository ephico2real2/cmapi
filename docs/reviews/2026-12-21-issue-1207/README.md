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
