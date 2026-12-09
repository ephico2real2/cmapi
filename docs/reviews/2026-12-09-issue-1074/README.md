# #1074: the service tests in CI shards

Parent: story #28. A CI performance change; no product code changes. Written by Opus 5.5 xhigh, implementer.

## What was wrong

The `service` job of `.github/workflows/ci.yml` ran the whole service suite in one pytest process on one runner, and every
landing waited on it.

Measured from the jobs API of the last 40 `ci.yml` runs on `main` (39 with a successful `service` job, read 2026-12-09):

| Job | Shortest | Median | Longest |
|---|---|---|---|
| `service` | 35 min | 47 min | 57 min |
| `manifests` | 21 min | 24 min | 30 min |
| `portal-ui` | 15 min | 18 min | 24 min |

On `main` at `854132b8` (run 48196080993) the job took 57.1 min: 51 s of setup, and a `Test` step of 3,368 s that ended
`4723 passed, 209 warnings, 37 subtests passed in 3316.22s (0:55:16)`. The tests ran one at a time, so the runner's other
cores sat idle.

## The research

Read on 2026-12-09.

**GitHub Actions matrix.** From the workflow syntax reference
(https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax; source
`data/reusables/actions/jobs/section-using-a-build-matrix-for-your-jobs-failfast.md` in github/docs):

> `jobs.<job_id>.strategy.fail-fast` applies to the entire matrix. If `jobs.<job_id>.strategy.fail-fast` is set to `true` or
> its expression evaluates to `true`, GitHub will cancel all in-progress and queued jobs in the matrix if any job in the matrix
> fails. This property defaults to `true`.

> By default, GitHub will maximize the number of jobs run in parallel depending on runner availability.

> A matrix will generate a maximum of 256 jobs per workflow run.

**Jobs that need other jobs, and required checks.** From the same reference (`section-using-jobs-in-a-workflow-needs.md`):

> If a job fails or is skipped, all jobs that need it are skipped unless the jobs use a conditional expression that causes
> the job to continue. ... If you would like a job to run even if a job it is dependent on did not succeed, use the `always()`
> conditional expression in `jobs.<job_id>.if`.

From github/docs `data/reusables/actions/workflows/skipped-job-status-checks-passing.md`:

> A job that is skipped will report its status as "Success". It will not prevent a pull request from merging, even if it is a
> required check.

From the expressions reference (https://docs.github.com/en/actions/reference/workflows-and-actions/expressions):

> Avoid using `always` for any task that could suffer from a critical failure, for example: getting sources, otherwise the
> workflow may hang until it times out. If you want to run a job or step regardless of its success or failure, use the
> recommended alternative: `if: ${{ !cancelled() }}`

From the contexts reference (https://docs.github.com/en/actions/reference/workflows-and-actions/contexts):

> `strategy.job-total` | `number` | The total number of jobs in the matrix.

> `needs.<job_id>.result` | `string` | The result of a job that the current job depends on. Possible values are `success`,
> `failure`, `cancelled`, or `skipped`.

The reference does not say how a matrix job's result combines its entries' results. The design below does not rely on it
(see "The required check").

**Concurrency.** From the limits reference (https://docs.github.com/en/actions/reference/limits, source
`content/actions/reference/limits.md`): standard GitHub-hosted runners allow 20 concurrent jobs on the Free plan, 40 on Pro,
60 on Team. `gh api user` does not show this account's plan.

**Artifacts.** `actions/upload-artifact` at the pinned `cf430e03` (v7.0.2), `action.yml`: `overwrite`: "If true, an artifact
with a matching name will be deleted before a new one is uploaded. If false, the action will fail if an artifact for the given
name already exists." `actions/download-artifact` at the pinned `9000827c` (v8.0.2): `pattern`: "A glob pattern matching the
artifacts that should be downloaded"; `merge-multiple`: "If true, the downloaded artifacts will be in the same directory
specified by path"; `github-token`: "If this is not specified, the action will attempt to download artifacts from the current
repository and the current workflow run."

**pytest-xdist** (https://pytest-xdist.readthedocs.io/en/stable/distribution.html and `how-to.html`): "To send tests to multiple
CPUs, use the `-n` (or `--numprocesses`) option"; `--dist loadfile`: "Tests are grouped by their containing file";
`--dist loadgroup`: "Tests are grouped by the `xdist_group` mark"; the `worker_id` fixture and `PYTEST_XDIST_WORKER` ("The name
of the worker, e.g., "gw2"") identify a worker. The how-to says xdist "does not have a builtin support for ensuring a
session-scoped fixture is executed exactly once"; its database example makes one database per run (`testrun_uid`), not per
worker.

**pytest-split** (https://github.com/jerry-git/pytest-split): "Pytest plugin which splits the test suite to equally sized "sub
suites" based on test execution time." Durations are stored with `--store-durations` and committed; for a test with none it
"assumes average test execution time". Its two algorithms split the list of tests: `duration_based_chunks` gives each group
"all tests between the start and end boundary", and `least_duration` "walks the list of tests and assigns each test to the
group" with the least so far. The README names no option that keeps a file's tests in one group.

**Longest processing time first.** https://en.wikipedia.org/wiki/Longest-processing-time-first_scheduling: "Order the jobs by
descending order of their processing-time, such that the job with the longest processing time is first", then "Schedule each
job in this sequence into a machine in which the current load (= total processing-time of scheduled jobs) is smallest." Its
largest load is at most 4/3 - 1/(3m) of the optimum (R. L. Graham, "Bounds on Multiprocessing Timing Anomalies", SIAM J. Appl.
Math. 17(2), 1969, 416-429).

## What the suite shares

Read in `cmapi/tests/service/conftest.py` and the test files:

- **One database per session, on purpose.** `fresh_db` truncates the request tables before each test, and since #271 a
  session holds a session-level advisory lock (`SESSION_LOCK_KEY`) on its own connection and exits 75 when another session
  holds it. Two pytest sessions on one database refuse each other by design.
- **Session state.** The `database` fixture sets `os.environ["CMAPI_DATABASE_URL"]` for the rest of the session and migrates
  to head once. `keys` and `test_config` are session-scoped.
- **Fixed ports.** The PostgreSQL service is on 55432 of its runner; the SSH tests start a throwaway sshd.
- **Imports between test files.** Several files import from others (`from test_flow import NS, OLA, auth`).
- **Order.** Each test file that reads `CMAPI_DATABASE_URL` sets it with `monkeypatch.setenv` or passes it to its
  subprocess; the three that clear the `settings` cache or set `os.environ["TZ"]` put them back themselves, one of them
  (`test_review_h_tools_migrate.py`) only when its call returns (#1080, Low). A static read found no file that depends on
  another having run first; the shards' CI runs below are the proof.
- **Collection is deterministic.** Two collections of `tests/service` on `854132b8`, with `PYTHONHASHSEED` unset and `12345`,
  gave the same 4,723 node IDs in the same order (`diff` exit 0).

## The choice

A matrix of six shards, split by file, each on its own runner; the required check `service` aggregates them.

| | |
|---|---|
| `service-shard` | `strategy.matrix.shard: [1, 2, 3, 4, 5, 6]`, `fail-fast: false`. Each entry is the old job, step for step, with `-p shard_plugin --shard "$SHARD" --shard-record "$RECORD"` added to the one pytest command; `SHARD` is `${{ matrix.shard }}/${{ strategy.job-total }}`, so the number of shards is the length of the list alone. It uploads its record as `service-shard-<n>`. |
| `cmapi/tests/service/shard_plugin.py` | Collects the whole suite, keeps the files of its shard and deselects the rest (`pytest_deselected`), so a shard runs whole files in the order of a whole run. It records what it collected, kept and ran, its exit status, and each file's seconds, timed around each test's whole protocol. |
| `cmapi/tests/service/shards.py` | The split (longest processing time first on `shard-durations.json`; a file with no recorded seconds weighs the mean; ties by file name, and no hash or set order, so every runner computes the same split) and the check. Standard library only. |
| `service` | `needs: service-shard`, `if: always()`. Downloads this run's records and runs `shards.py check`: it fails unless `needs.service-shard.result` is `success`, there is one record per shard with exit status 0, every shard collected the same suite, and every collected test was kept and run by exactly one shard with each file whole. It writes a table of the shards to the job's summary and uploads the measured seconds as `service-durations`. |

Why each part:

- **A matrix, not xdist.** Each shard has its own runner, PostgreSQL, ports, files and environment, so nothing in the list above
  is shared between shards, and each shard runs its tests one at a time exactly as the single job did. xdist in one job would
  put several sessions on one database, which #271's lock refuses by design; it needs a database per `worker_id`, a
  migration per worker, a change to `conftest.py`, and the PostgreSQL service's connection limit shared by every worker's pool
  (parallel suites have exhausted PG clients before). It is not rejected for good: inside a shard it could add speed later,
  with a database per worker.
- **By file, not by test.** A file's tests keep their order and module fixtures, as in a whole run. pytest-split splits the list
  of tests and names no option that keeps a file together; it is also one more package for the hashed locks. The split here is
  about thirty lines.
- **Recorded seconds, not a hash of the file name.** In run 48275399121 the files took from under 0.1 s to 99.7 s, and 65 of
  the 278 under a second; a hash gives balance only on average. Stale seconds unbalance the shards and cannot lose a test.
  One run's seconds vary by file, so `shard-durations.json` is the mean of two runs (`shards.py average`).
- **Six shards.** The longest measured `service` job, 57 min, makes about 9.5 min of tests a shard, plus about a minute of setup
  and half a minute of collection. Five would be about 13 min on that run and leave little room for the suite's growth. Any
  count above one makes a run start more jobs than before (15 for a pull request instead of 10). This account runs at most 20
  jobs at once, the Free plan's limit for standard runners: measured over every run created from 08:30 to 10:40 on
  2026-12-09, the account held 20 from 09:56 to 10:32, and jobs queued behind them (run 48278123291 below).
- **`fail-fast: false`.** The default would cancel the other shards on the first failure, and a run would report fewer
  failures than the single job did.
- **The required check.** Branch protection on `main` requires `service` (below), and a skipped job counts as passed, so
  `service` runs `always()` and fails on anything but every shard passing. It does not rest on how GitHub combines a matrix's
  result, which the docs do not state (measured since as `failure` for one failed entry of six, run 48285514297 below): a
  shard that fails uploads no record, and a record with a non-zero exit status fails the check, so a failed shard turns
  `service` red two ways. `always()` rather than `!cancelled()`, because a job skipped on cancel would report "Success";
  the docs' warning about `always()` is a hang on a critical failure, and this job's steps are a checkout, a download and a
  standard-library script.
- **No new package or action.** The two artifact actions are the ones the workflow already pins by full SHA.

## Branch protection

`gh api repos/ephico2real2/cmapi/branches/main/protection`, read-only, 2026-12-09:
`required_status_checks.contexts: ["reference-code", "service", "portal-mockup", "portal-ui", "manifests"]`, each with
`app_id` 15368 (GitHub Actions), `strict: false`. `gh api repos/ephico2real2/cmapi/rulesets` and `.../rules/branches/main`
are both `[]`. The aggregating job keeps the name `service`, so protection needs no change.

## The guards

- `deploy/tests/ci-guard.py` (the `manifests` job) now checks the shard matrix (1 to N, `fail-fast: false`, no `if` or
  `continue-on-error`), the one pytest command and its environment, the record upload, and the `service` job's `needs`,
  `always()`, download, check command and `RESULT`, with every action pinned by full SHA. Its install check moved from
  `service` to `service-shard`.
- `deploy/tests/ci-guard-mutants.py` adds eleven mutants, each caught by the check that names it: fail-fast left on, a shard
  number missing, `--shard` of a larger total (a seventh of the suite runs nowhere), a `--deselect`, a shard with
  `continue-on-error`, an optional record, `service` without `always()`, `service` without `needs`, a constant `RESULT`, a
  download from another run, and `|| true` after the check.
- `cmapi/tests/service/test_shards_1074.py` (61 tests since the review's M2, no database) proves the split on this suite for 1 to 8 shards (each
  file once, collection order kept, the same under three hash seeds, within list scheduling's bound), the check against fifteen
  mutants of a whole run's records (a test lost from kept, from ran, kept twice, run but not collected, another collection, a
  record missing, twice or out of range, totals that disagree, a non-zero exit, no records, a torn file, and the results
  `failure`, `cancelled`, `skipped`), and the plugin end to end on a suite of its own: three shards that pass the check with a
  module fixture run once per file, a skip and an xfail; and the check failing when a shard never ran, when one shard splits on
  other seconds (a file lost), and when a shard fails; and `shards.py average`.

## Measured

All from GitHub Actions on pull request #1078, read from the jobs API and the jobs' logs.

**Run 48275399121** (`304490d6`, the split on seconds estimated from the progress lines of `main`'s run 48196080993):

| Job | Job time | pytest's summary |
|---|---|---|
| `service-shard (1)` | 8.7 min | `672 passed, 4103 deselected, 1 warning in 418.90s` |
| `service-shard (2)` | 9.2 min | `952 passed, 3823 deselected, 208 warnings in 457.10s` |
| `service-shard (3)` | 8.8 min | `807 passed, 3968 deselected, 1 warning in 420.42s` |
| `service-shard (4)` | 11.2 min | `824 passed, 3951 deselected, 2 warnings, 37 subtests passed in 587.05s` |
| `service-shard (5)` | 7.1 min | `827 passed, 3948 deselected, 1 warning in 328.44s` |
| `service-shard (6)` | 8.0 min | `693 passed, 4082 deselected, 1 warning in 387.98s` |
| `service` | 17 s | `service shards: 6 records, problems: 0` |

- **Wall time:** the first shard started at 09:53:22 and `service` ended at 10:05:32: **12.2 min**, against 35 to 57 min (median
  47) for the single job. `service` waited 42 s for a runner after the last shard ended, and shard 3 waited 81 s to start.
- **Counts:** 4,775 passed and 37 subtests passed across the six shards, no failure, no skip. `main` at `854132b8` passed 4,723
  and 37 subtests; the 52 more are `test_shards_1074.py`. Every shard deselected the other 3,951 to 4,103, and the check found
  each of the 4,775 collected node IDs kept and run by exactly one shard.
- **Warnings:** 214 against `main`'s 209. The five more are one `StarletteDeprecationWarning`, raised once per process when
  `conftest.py` imports `fastapi.testclient`: once in the single job, once in each shard.
- **Balance:** the estimated seconds left the shards between 321 s (shard 5) and 577 s (shard 4) of tests. The next commit
  split on the shards' own measurement, 2,545 s of tests in all.
- **Each shard's fixed cost:** 39 to 55 s of setup before pytest, about 10 s of collection, and 21 to 37 s between pytest's
  summary line and the end of the step. That last cost is in the single job too (its step took 3,368 s for pytest's 3,316 s).

**Run 48278123291** (`4fb0579e` merged into `main` at `9c56b4c7`, the split on run 48275399121's measured seconds). The account
was at its 20 concurrent jobs, so the shards queued 506 to 929 s before they started:

| Job | Queued | Job time | pytest's summary |
|---|---|---|---|
| `service-shard (1)` | 929 s | 10.9 min | `853 passed, 3994 deselected, 208 warnings in 553.57s` |
| `service-shard (2)` | 591 s | 10.4 min | `761 passed, 4086 deselected, 1 warning in 524.19s` |
| `service-shard (3)` | 506 s | 8.3 min | `1123 passed, 3724 deselected, 2 warnings in 390.55s` |
| `service-shard (4)` | 897 s | 10.7 min | `844 passed, 4003 deselected, 1 warning, 37 subtests passed in 540.33s` |
| `service-shard (5)` | 772 s | 11.4 min | `673 passed, 4174 deselected, 1 warning in 581.09s` |
| `service-shard (6)` | 895 s | 11.2 min | `593 passed, 4254 deselected, 1 warning in 555.50s` |
| `service` | 2 s | 13 s | `service shards: 6 records, problems: 0` |

- **Against the single job on the same commit, in the same hour.** `main`'s push run 48275806927 at `9c56b4c7`, created
  09:55:43: its `service` job queued 9.7 min, ran 35.9 min and ended `4795 passed, 209 warnings, 37 subtests passed in
  2045.66s`, 45.6 min after the run was created. This pull request's run 48278123291, created 10:09:02 on `main` at
  `9c56b4c7` plus this branch, ended `service` at 10:35:39: **26.6 min** after it was created, of which up to 15.5 min was
  queueing, and **11.4 min** for the longest shard.
- **Counts:** 4,847 passed and 37 subtests passed across the six shards, no failure: `main`'s 4,795 at `9c56b4c7` plus the 52
  of `test_shards_1074.py` at that commit.
- **Runner speed varies between runs.** The same suite's single job ran pytest for 3,316 s on `854132b8` and 2,046 s on
  `9c56b4c7`, and the shards' tests took 2,545 s in all in run 48275399121 and 3,143 s in run 48278123291.
- **Balance:** on run 48275399121's seconds the shards of run 48278123291 ran 390 to 581 s, shard 3 light. A file's seconds vary
  from run to run (`test_git_layer.py` took 71.9 s, then 48.5 s in a run whose files took 21% longer in all), so
  `shard-durations.json` is now the mean of the two runs' seconds, `shards.py average`. Split on that mean, each of those two
  runs' fullest shard would have been 3.5% (run 48278123291) and 6.2% (run 48275399121) over its shards' mean, against 10.9% and
  5.3% on the other run's seconds; that is in-sample. Out of sample, run 48287702286 below ran its fullest shard 15.5% over.

**The loss check, by a mutant in CI.** Draft pull request #1084, closed once it reported, was this branch at `4fb0579e` with one
line changed: `SHARD: ${{ matrix.shard }}/7`, so six shards each ran their seventh of the suite and the seventh part ran
nowhere. Run 48283683026: the six `service-shard` jobs passed, each pytest summary showing only passed and deselected tests,
and `service` failed:

```
  FAIL no record from shard 7/7
  FAIL no shard kept 534 of the collected tests: tests/service/test_add_missing_key_732.py::test_a_request_adds_the_missing_mnemonic_with_the_start_of_the_name_and_the_finding_goes, ...
  FAIL no shard ran 534 of the collected tests: ...
service shards: 6 records, problems: 3
```

`manifests` failed on the same line statically, in `deploy/tests/ci-guard.py`: `service-shard: each shard runs the suite's one
command with its own --shard of the matrix's total, and records what it ran`.

Locally, by collection only (no database, behind the load gate): the six shards' kept sets partitioned the 4,775 collected node
IDs. Collected again on other seconds (`--shard-durations` an empty object), shard 6 left 559 tests that no shard kept and kept
721 that another shard also kept; the check named both.

**A failing shard, by a mutant in CI.** Draft pull request #1085, closed once it reported, was `4fb0579e` plus one test that fails
(`test_mutant_fails_1074.py`). Run 48285514297: `service-shard (1)` ended `1 failed, 1091 passed, 3756 deselected` and its
upload step was skipped; the other five passed. `service` ran, read `RESULT: failure`, and failed:

```
  FAIL the service-shard jobs' result is 'failure', not 'success': a shard failed, was cancelled or did not run
  FAIL no record from shard 1/6
  FAIL no shard kept 1092 of the collected tests: ...
  FAIL no shard ran 1092 of the collected tests: ...
service shards: 5 records, problems: 4
```

So, measured: with one matrix entry failed and five passed, `needs.service-shard.result` is `failure`, which the docs do not
state; and the missing record fails the check on its own.

**Run 48287702286** (`ce23e860` merged into `main` at `9c56b4c7`, the split on the mean of the two runs' seconds). No queueing:
all six shards started 3 s after the run was created. Every job of the run passed.

| Job | Job time | pytest's summary |
|---|---|---|
| `service-shard (1)` | 7.7 min | `819 passed, 4029 deselected, 1 warning in 363.97s` |
| `service-shard (2)` | 9.5 min | `910 passed, 3938 deselected, 208 warnings in 447.20s` |
| `service-shard (3)` | 9.5 min | `686 passed, 4162 deselected, 1 warning, 37 subtests passed in 480.45s` |
| `service-shard (4)` | 10.6 min | `601 passed, 4247 deselected, 2 warnings in 543.82s` |
| `service-shard (5)` | 9.7 min | `739 passed, 4109 deselected, 1 warning in 492.75s` |
| `service-shard (6)` | 10.0 min | `1093 passed, 3755 deselected, 1 warning in 495.07s` |
| `service` | 13 s | `service shards: 6 records, problems: 0` |

- **Wall time:** created 11:04:52, `service` done 11:15:49: **11.0 min**.
- **Counts:** 4,848 passed and 37 subtests passed: `main`'s 4,795 at `9c56b4c7` plus the 53 of `test_shards_1074.py`.
- **Balance:** 357 to 533 s of tests a shard, the fullest 15.5% over the mean of 461 s. For the files of 5 s or more, with each
  run scaled to the same total, a file's seconds differ between two of these three runs by a median of 11 to 19%, and by 44 to
  48% at the 90th percentile; recorded seconds cannot balance closer than that noise allows. Averaging more runs on `main`
  into `shard-durations.json` steadies it.

## Review

Reviewer 1 (Codex) on `24f83c9c`: no High, two Medium, one Low. The coordinator's rulings, applied here.

**M2, accepted: a skipped test passed the gate.** The plugin put a skipped test in `ran`, and the check asked only that every
collected test ran once with pytest exiting 0, which it does on a skip. So a tool missing from one shard's runner would pass
`service` with that tool's tests unrun: `test_bot_role_841.py:204-205` skips without `jq`, and `test_review_g_chart.py:18`
skips the whole module without `helm` (`pytestmark = pytest.mark.skipif(shutil.which("helm") is None, ...)`). `main`'s single
job reported no skip: `4723 passed, 209 warnings, 37 subtests passed` on `854132b8` (run 48196080993) and `4802 passed, 209
warnings, 37 subtests passed` on `27664abc` (run 48287796712), so no test is legitimately skipped in CI today and there is no
allowlist. The fix makes "every test passed" the gate's invariant:

- `shard_plugin.py` records each test's outcome as pytest's own summary counts it (`pytest_report_teststatus`: `passed`,
  `skipped`, `xfailed`, `xpassed`, `failed`, `error`), with the reason of any outcome but a pass (a skip's message, an
  xfail's reason, the first line of a failure's exception), and every file or class skipped at collection
  (`pytest_collectreport`), which has no test to record.
- `shards.py check` fails when a test ran with no outcome recorded, when any test's outcome is not `passed`, naming each test
  with its outcome and reason (`... skipped (Skipped: told to skip)`), and when anything was skipped at collection.
- `test_shards_1074.py`: four mutants of a whole run's records (a skip, an xfail, a test with no outcome, a module skipped at
  collection), and end to end on its own suite, a skip in a test's body, a skip in its fixture, an xfail and a module skipped
  at collection, each with every shard exiting 0 and the check failing on it alone. On the code before the fix (`24f83c9c`)
  these fail; after it they pass (below). The end-to-end suite now passes every test by default, as the service suite does.

**M1, rejected: records from different attempts.** Codex proposed naming each record by its run attempt, so that `service` would
read only records of its own attempt. Every record of a run is of the same commit. The check already requires the shards'
result `success`, one record per shard, the same collection in every record, and every collected test run, and now passed,
exactly once with pytest exiting 0. A partial "re-run failed jobs" therefore proves the whole suite passed on that commit:
the re-run shard's new record replaces its old one (`overwrite: true`), and the shards that passed keep theirs. Names scoped to
the attempt would make every partial re-run fail for want of the records of shards that were not re-run.

**Low, fixed:** `ci-guard-mutants.py` had no mutant that deletes the verifier step outright; it has one now, caught by the check
that `service` runs `shards.py check` (73 mutants, none missed).

Run locally on `test_shards_1074.py`'s 13 tests that M2 added or changed: on `24f83c9c`'s `shards.py` and `shard_plugin.py`,
`11 failed, 2 passed`; on the fix, `13 passed`; the whole file, `61 passed`.
