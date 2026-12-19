# #1126: what one API pod costs and holds, and what it does past that

Parent: #92 (criterion 4); blocks stories #16 and #28. sev:high. The owner's decision 58 (2026-12-17). Written by Fable 5.2
(the implementer): every commit of the pull request. Reviewer 1 is Codex.

This record holds what was measured on a developer Mac, in process. **The budgets themselves are proven only by #92's budget
run on kind**, which the coordinator runs (#1128); nothing here was run on kind or on CRC.

## What was decided (decision 58)

1. **The basis of the budgets is one pod of the prod size with its share of the load.** Prod runs 3 API pods of 2 CPUs. The
   design load is 30 requests a second, so one pod's share is 10: about 3.3 page reads and 6.7 suggestions. There the p95 of a
   page stays under 300 ms and of a suggestion under 150 ms, with no 5xx.
2. **Cost first:** profile the suggestion route and the four page routes at 5,000 namespaces and 15,000 requests, then cut.
3. **Load shedding:** past its capacity a pod answers 503 with `Retry-After` at once, instead of queueing for 10 s.

## The sources the choices rest on

Fetched 2026-12-17 and 2026-12-18.

- **One process per pod, more pods for more load.** FastAPI, "Server Workers"
  (<https://fastapi.tiangolo.com/deployment/server-workers/>): on Kubernetes "you will probably **not** want to use workers and
  instead run **a single Uvicorn process per container**". "FastAPI in Containers"
  (<https://fastapi.tiangolo.com/deployment/docker/>): "handle replication at the cluster level". So the fix is not more
  workers in a pod: a second worker would double the pod's memory (two watch caches) and split its metrics, limits and slots.
- **Sync handlers run on threads of one process.** FastAPI, "Concurrency and async / await"
  (<https://fastapi.tiangolo.com/async/>): a `def` path operation "is run in an external threadpool that is then awaited".
  With Python 3.12's GIL one thread runs Python at a time, so a pod does about 1 CPU of handler work whatever its limit.
- **503 and Retry-After.** RFC 9110, section 15.6.4 (<https://www.rfc-editor.org/rfc/rfc9110#section-15.6.4>): 503 "indicates
  that the server is currently unable to handle the request due to a temporary overload or scheduled maintenance, which will
  likely be alleviated after some delay. The server MAY send a Retry-After header field". Section 10.2.3: `Retry-After =
  HTTP-date / delay-seconds`, and delay-seconds is a whole number.
- **uvicorn's `limit_concurrency` cannot do it** (uvicorn 0.32.1, the installed source): its 503 is a fixed answer with no
  `Retry-After` (`uvicorn/protocols/http/flow_control.py:42-54`); the check is `len(self.connections) >=
  self.limit_concurrency or len(self.tasks) >= self.limit_concurrency` (`httptools_impl.py:265-267`), so it counts idle
  keep-alive connections; and it is taken before any path is read, so `/readyz` is refused too.
- **The garbage collector.** The Python reference, `gc.set_threshold` (<https://docs.python.org/3.12/library/gc.html>): "When
  the number of allocations minus the number of deallocations exceeds *threshold0*, collection starts." CPython 3.12,
  `Modules/gcmodule.c:1450-1461`: a full collection is skipped only while the objects waiting are under a quarter of the
  long-lived ones.

## How it was measured

One uvicorn in a thread of the test process, on the service suite's fixtures (`seeded_world`: fake cluster, real PostgreSQL
16), with `deploy/loadtest/seed.py`'s plan: 5,000 namespaces, 15,000 requests. The base is `main` at `c2d8bb98`, exported
whole; before and after ran on the same seeded rows. MacBook, machine load 8 to 10 from other work, so each number has noise
of some milliseconds; runs at a machine load over 14 were thrown away. The scripts and every raw file are with the
coordinator (`notes-1126/`: `bench/`, `before/`, `after/`, `experiments/`).

## What the profiles showed (before)

Each heavy route built a row for each of the 5,000 namespaces on every call, then filtered and sorted them:

| Route | Where the time went (cProfile, 20 calls) |
|---|---|
| suggest | `quota_rows` 41% (the whole quota list, with 3 database reads, to offer 8 names); `Lister.suggest` 16% |
| quotas | `quota_rows` 36%; `Lister.page` 23%; with `?state=`, `Lister.filtered` ran 8 times, once for each count |
| expirations | `expiration_rows` 48%; `Lister.filtered` 23%, run twice for each call |
| namespaces (the lookup) | `_namespace_view` for all 5,000 namespaces 44%, of which at most 50 are answered |
| requests | 12 ms a call, most of it PostgreSQL; nothing to cut |

And under all of them, the garbage collector. With Python's default threshold (700 new objects) it ran 44 times inside each
quota page. That moved the page's rows up to the oldest generation, so at every fourth page it walked everything the process
holds, the watch cache too: 29 full collections in 120 quota calls, 127 ms each. A request that met one was the slow one:
p50 76 ms, p95 214 ms. At one pod's share of the load the collector ran for 31 s of a 90 s run.

## What changed

| Change | Where | Its test in `test_api_capacity_1126.py` |
|---|---|---|
| A suggestion reads names, teams and applications from the watch cache. No quota row, no SQL | `plugins/quotas/__init__.py`, `suggest_rows` | `test_a_suggestion_reads_no_database_and_builds_no_quota_row`; `test_a_suggestion_is_what_the_quota_rows_gave` (11 texts); `test_a_suggestion_lists_only_what_the_caller_may_read` |
| A quota page with `?state=` filters once for the page and once for the counts (8 before); with none, once | `plugins/quotas/__init__.py`, `quotas` | `test_a_quota_list_with_a_state_filters_its_rows_twice_not_eight_times` |
| An expirations page filters once, or twice with `?state=` (2 before) | `plugins/expiration/router.py` | `test_the_expiry_list_filters_its_rows_once_with_no_state_and_twice_with_one` |
| The namespace lookup builds the full view of the rows it answers only (5,000 before) | `plugins/namespaces/router.py`, `_lookup_row` | `test_the_namespace_lookup_builds_the_view_of_each_row_it_shows_and_of_no_other`; `test_the_namespace_lookup_answers_what_the_full_views_gave` (9 queries) |
| The collector's first threshold is 100,000 in the API process | `main.py`, `run`; `CMAPI_GC_YOUNG_THRESHOLD` | `test_the_api_process_sets_the_collectors_first_threshold_and_keeps_the_other_two` |
| Load shedding: 503 `overloaded`, `Retry-After: 1`, past 20 requests under `/api/` at once | `core/loadshed.py`; `CMAPI_MAX_CONCURRENT_REQUESTS` | `test_past_the_limit_the_next_request_is_503_overloaded_with_retry_after_and_under_it_a_normal_answer`, `test_a_request_that_fails_gives_its_place_back`, `test_a_limit_of_zero_refuses_nothing_and_only_api_paths_count` |

No cache was added. 10 mutants, each taking one change out, were all caught, by 8 distinct tests. The comparison tests (a suggestion and the namespace lookup against what the old code answered) pass on the old code too, as a comparison does: the tests that count SQL statements, quota rows and views are the ones that catch a change taken out (review of PR #1158, reviewer 1, F6).

**The answers are the same.** 18 URLs (the five routes, three sorts, filters, a state, four cursors) answered byte for byte
the same on the base and on this change, on the same rows: the SHA-256 of each body matched.

One behaviour differs, on purpose: a suggestion no longer fails when the database is down or when one ResourceQuota holds
a quantity that does not parse, because it reads neither now.

## Results

One caller, 120 calls a route, ms:

| Route | p50 before | p95 before | CPU a call before | p50 after | p95 after | CPU a call after |
|---|---|---|---|---|---|---|
| quotas | 76.2 | 213.9 | 108.2 | 72.9 | 81.8 | 69.3 |
| suggest | 60.0 | 197.6 | 82.3 | 16.4 | 21.9 | 17.3 |
| namespaces | 53.2 | 194.4 | 67.4 | 35.6 | 43.8 | 32.6 |
| requests | 31.7 | 52.5 | 16.2 | 30.2 | 50.4 | 15.7 |
| expirations | 92.3 | 231.9 | 102.7 | 80.1 | 96.4 | 73.9 |

The after columns are the second of two runs; the first, minutes after heavy other work on the machine, gave quotas 81.8 and
108.9, suggest 17.4 and 24.5, namespaces 37.8 and 50.2, requests 46.8 and 67.8, expirations 83.0 and 108.5.

Under load, 90 s a step, an open-loop generator in its own process, p95 in ms. "Share" is one pod's: 6.67 suggestions and
3.33 page reads a second. "Together" has the four page routes arrive at the same instant, as `deploy/loadtest/reads.js`
sends them; "spaced" has one page read every 0.3 s.

| Run | CPU of the process | suggest p95 | pages p95 | 503 |
|---|---|---|---|---|
| Before, 1 share, together | 0.83 | 417 | 505 | 0 |
| Before, 1 share, spaced | 0.83 | 293 | 327 | 0 |
| **After, 1 share, together** | **0.29** | **85** | **267** | 0 |
| After, 1 share, spaced | 0.30 | 37 | 108 | 0 |
| After, 2 shares, together | 0.56 | 163 | 259 | 0 |
| After, 3 shares, together | 0.81 | 203 | 305 | 0 |
| After, 4 shares, together | 1.03 | 513 | 811 | 146 of 3,600 |
| After, 6 shares, together | 1.03 | 634 | 915 | 2,034 of 5,400 |

- At its share, one process holds both budgets here, with a third of its CPU in use. The margin for pages is thin when the
  four arrive together: 267 ms, and expirations alone 291 ms. An earlier run of the same code gave 217 ms, and one at a
  machine load of 14 to 17 gave 371 ms (thrown away, but it shows how thin). Spaced, the margin is wide. Four page reads
  that arrive together on one process finish one behind the other, and four of 70 to 80 ms each is the budget.
- One process is full between 3 and 4 shares. Past that, the limit holds the answered requests under about 1 s (p95 0.5 to
  0.9 s) and refuses the rest in 0.13 to 0.16 s p95, each with `Retry-After: 1`. Without it each waited 10 s (#1126).
- The collector ran 0 to 2 times in each step after the change, 40 to 80 ms each, and no full collection.

## The two defaults

- **`CMAPI_MAX_CONCURRENT_REQUESTS=20`.** A request of the mix took 29 ms of CPU (0.29 s of CPU for 10 requests), so a
  process is full near 34 requests a second. A request let in when 20 are inside waits for about 20 others, under a second.
  20 leaves room for the validator's 5 plans, which wait without using this process's CPU, and is under AnyIO's 40 threads.
- **`CMAPI_GC_YOUNG_THRESHOLD=100000`.** The most one request held was a quota page's 30,148 new objects; 100,000 is three
  times that. `gc.freeze()` and `gc.disable()` were not taken: the first is for a process that forks, the second would keep
  real cycles for ever.

## Review of PR #1158

Reviewer 1 was Codex gpt-6.3-astra (seven findings, run on SQLite stand-ins). Reviewer 2 was Opus 5.5 (Claude Code), which
checked each finding with a test on PostgreSQL 16 and the suite's app, and wrote the fixes. One model family per reviewer.

| Finding | Ruling | Proof |
|---|---|---|
| F1 core/docs.py imported structlog through core/loadshed.py | Fixed: the problem is in `core/overload.py` | `tests/core/test_config_import_693.py`: 1 failed, 8 passed on the head; 9 passed after |
| F2 a refused body stays alive until a collection | Fixed: `release_frames` in `main.py`; the threshold stays | below |
| F3 `CMAPI_GC_YOUNG_THRESHOLD=2147483648` passed the settings and stopped the start | Fixed: at most 100,000 | `test_a_collector_threshold_past_the_measured_one_is_refused_at_the_settings` |
| F4 a suggestion answered 200 where it answered 422 tier-unknown | Fixed: each tier is resolved once a call | `test_a_suggestion_refuses_a_tier_the_catalog_no_longer_has_as_the_quota_list_does` (4 texts) |
| F5 no operation declared 503 `overloaded` | Fixed: every operation under `/api/` declares it (docs/01, S7) | `test_every_api_operation_documents_the_overloaded_refusal` |
| F6 the tests' claim and a defaults check that could not fail | The claim above corrected; the defaults asserted as numbers | `test_the_defaults_are_the_measured_numbers` |
| F7 the lookup passed its view as a callback | `_namespace_page` takes the holders and builds the view itself | The 9 comparison cases of the lookup |

**F2, measured.** FastAPI raises its refusal of a body from a frame that holds the refusal (`fastapi/routing.py:476-499`,
`validation_error` and `http_error`), so the refusal, its traceback and the request body form a cycle that only the collector
frees. The collector counts objects, not bytes: a 1 MB refusal adds about 140 to its count (2,789 after 20), so at 100,000
it collects after about 720 of them. 800
requests of 1,000,000 bytes, sent one after another with no token to `POST /api/v1/clusters/CRC/namespaces`, each answered
422, through the app as ASGI (`notes-1158-r2/measure_f2.py`), traced by tracemalloc:

| Threshold, code | Body | Peak held (tracemalloc) | Peak RSS of the process | Collections during the 800 |
|---|---|---|---|---|
| 700, the head | JSON that does not parse | 42.5 MB | 0.29 GB | 123 |
| 100,000, the head | JSON that does not parse | 1,482 MB | 1.54 GB | 1 |
| 100,000, the head | bytes that are not UTF-8 | 1,614 MB | 1.95 GB | 1 |
| 100,000, fixed | JSON that does not parse | 2.2 MB | 0.18 GB | 0 |
| 100,000, fixed | bytes that are not UTF-8 | 3.2 MB | 0.18 GB | 0 |

So at the head a caller with no token, sending one request after another, took the process past prod's 1Gi limit before a
collection, in this measurement with no other traffic.
Valid JSON of the wrong shape is checked after the token and answered 401 here, and held nothing. With the fix nothing of
a finished refusal is left for the collector, at either threshold.

**Single caller after the review** (the bench of "How it was measured", first threshold 100,000, ms, two runs each):

| Route | p50 head | p95 head | CPU head | p50 fixed | p95 fixed | CPU fixed |
|---|---|---|---|---|---|---|
| quotas | 67.7, 70.5 | 76.0, 77.5 | 63.1, 64.6 | 70.3, 72.1 | 78.9, 86.4 | 65.3, 67.3 |
| suggest | 15.1, 15.7 | 19.4, 21.2 | 16.0, 16.7 | 18.0, 17.4 | 23.6, 22.2 | 19.2, 18.3 |
| namespaces | 34.5, 34.2 | 39.9, 37.4 | 30.0, 29.6 | 34.8, 34.9 | 38.3, 38.6 | 29.4, 29.8 |
| expirations | 72.3, 70.7 | 104.0, 81.0 | 65.6, 62.6 | 72.2, 81.4 | 79.0, 93.6 | 62.8, 71.0 |

A suggestion costs about 2.5 ms more of CPU, for the tier check of F4; the 18 answers are byte for byte the same.

## Not done, and not tested

- **No run on kind or CRC.** The budget run at one pod's share is #1128's. `helm/values/loadtest.yaml` now has the API pod at
  prod's size (2 CPUs, 1Gi); the harness changes for a third of the load are on the load test's own branch.
- **Whether the four page routes should arrive together** in the budget run is an open choice for the owner: in prod a
  group of four is spread over 3 pods, and the run sends all four to one.
- **No chart value** for the two variables: the defaults are in the image.
- **No dashboard panel or alert** on `cmapi_overloaded_total`.
- **The portal's behaviour on 503 `overloaded`** was not looked at. The front door retries an idempotent request once on
  another pod.
- The full suite was not run locally: CI is its gate. Run here on the final code: this change's test file and 31 test
  files of the code and documents it touches, 883 passed and 1 skipped.
