# #850: the stored-row check of test_policies_302 no longer matches a timestamp

**Severity:** Medium (raised from Low on 2026-12-06: it turned `main`'s CI red and blocked merges). Parent: story #19. A
test defect; the product was right.

## What was wrong

`test_a_refusal_is_stored_with_the_username_only` (`cmapi/tests/service/test_policies_302.py`) proves the rule of #302 that
a stored refusal names who asked by username only, never the email, the employee ID or the justification
(`core/db/models.py`, `PolicyRejectionRow`; `docs/14-authorization.md`, "List refusals"). It printed the whole row with
`str({c.name: getattr(row, c.name) ...})` and asserted that `"1001"`, the employee ID of the test token
(`conftest.py`, `Keys.token`, `employee_id="1001"`), was not in the printout. The printout also holds generated values in
the same alphabet: `first_at` and `last_at` print their microseconds as digits, and `fingerprint` is 64 hexadecimal
digits. When one of them held `1001`, the test failed with nothing stored.

Measured in CI, both times in the microseconds of `first_at` and `last_at`:

| CI run | Date | pytest's "is contained here" |
|---|---|---|
| 46832377715, attempt 1 (PR #844) | 2026-12-02 | `datetime.datetime(2026, 12, 2, 7, 45, 33, 191001, ...)` |
| 47642941986 (`main`, `d23fdac6`) | 2026-12-06 | `datetime.datetime(2026, 12, 6, 11, 46, 6, 210013, ...)` |

Counted exactly, by listing every value and by an exact automaton over 64 hex digits: 300 of the 1,000,000 microsecond
values contain `1001`, so the check could fail on about 0.03% of runs; a random 64-digit hex string contains it with
probability 0.093019%. This test's
fingerprint does not change between runs, its inputs being fixed by the test: read from the database here it is
`1bfe481017329cede69c0c68ba32255b25850e3ee713081949496966a03aae75`, which holds no `1001`, and both CI logs show the same last
ten digits. So the timestamps were the live cause. `ci.yml` had 895 runs with 954 attempts from 2026-11-17 to 2026-12-06,
not all of which ran this test; 0.03% of 954 predicts about 0.3 failures, against the 2 seen. That gap is not explained
here; the fix removes the dependency whatever the rate.

## The fix

All in `cmapi/tests/service/test_policies_302.py`; no product code changes.

| Change | Why |
|---|---|
| The token carries `EMPLOYEE_ID = "EMP-QX7K"` instead of the default `"1001"` | `M`, `P`, `Q`, `X` and `K` cannot occur in a digit, a lower-case hex digit or a timestamp's punctuation, so no generated value can hold it |
| The check runs per column and names the columns that hold a secret: `assert not held, f"{secret} is stored in {held}"` | The failure says where; the old message printed a truncated row and the column had to be dug out of the CI log |
| The row's id is set to 1001 before the POST (`setval(pg_get_serial_sequence('policy_rejections', 'id'), 1000)`), and the test asserts it | The old failure mode, a generated value holding the old ID's digits, is now present on every run: whoever brings a numeric ID back gets a failure at once, not about once in 3,300 runs |
| The listed item (`GET /policies/rejections`) is checked for the same secrets | It printed the item but looked only for `justification`, `ola@` and `employee`, never the employee ID itself |

## Decisions

**D1: a sentinel employee ID outside the alphabet of every generated value, plus a check per column.** Sources, each
fetched on 2026-12-06:

- Martin Fowler, "Eradicating Non-Determinism in Tests", 14 April 2011,
  <https://martinfowler.com/articles/nonDeterminism.html>: "A test is non-deterministic when it passes sometimes and fails
  sometimes, without any noticeable change in the code, tests, or environment." and "Once you start ignoring a regression
  test failure, then that test is useless and you might as well throw it away."
- Google Testing Blog, Kai Kent, "Testing on the Toilet: Prefer Narrow Assertions in Unit Tests", 4 April 2024,
  <https://testing.googleblog.com/2024/04/prefer-narrow-assertions-in-unit-tests.html>: "Broad assertions are an easy way
  to accidentally create brittle tests - tests that fail when anything about the system changes, and need frequent fixing
  even though they aren't finding real bugs." and "Broad assertions should only be used for unit tests that care about all
  of the implicitly tested behaviors". This test does care about every column (the rule is "never anywhere in the row"),
  so it keeps one check over all of them, but each column is checked on its own and named.
- Python documentation, `hashlib`, <https://docs.python.org/3/library/hashlib.html>: `hexdigest()` returns "a string object
  of double length, containing only hexadecimal digits" (`core/rejections.py`, `_fingerprint`, uses `sha256(...).hexdigest()`).
- PostgreSQL 16 documentation, "Date/Time Types", Table 8.9,
  <https://www.postgresql.org/docs/16/datatype-datetime.html>: `timestamp with time zone` has a resolution of "1
  microsecond", and "By default, there is no explicit bound on precision" (`first_at` and `last_at` are
  `DateTime(timezone=True)` with `server_default=func.now()`).
- Python documentation, `unittest.mock.sentinel`, <https://docs.python.org/3/library/unittest.mock.html#sentinel>: "The
  `sentinel` object provides a convenient way of providing unique objects for your tests." The same idea, for a string: a
  value that only the code under test can put where the test finds it.

Options rejected:

- **Check the text columns only, keep `1001`.** `fingerprint` is a text column (`String(64)`) of hex digits, so the check
  stays random (0.093% for a new fingerprint); leaving `fingerprint` out, and keeping a list of columns, lets a new text
  column go unchecked.
- **Freeze the clock.** `first_at` is the database's `now()` (`server_default`), not Python's clock, so freezing it needs a
  change in the product or the database session for a test of something else; it would also leave the fingerprint.
- **Print the row as JSON and look for `"1001"` with its quotes.** It depends on how each type is printed; a stored
  `employee 1001` inside a finding's message would be missed.

What this check cannot see: a hashed copy of the employee ID. `_fingerprint` hashes the username, never the employee ID
(`core/rejections.py`), and no substring check can find a hash.

## Proof

PostgreSQL 16 on `127.0.0.1:55432`, database `cmapi_fp_850`, this Mac; `main` at `baa43b73`. Each run is this one test after
the shared gate, and the last is the whole file. Each variant is the test with one exact insertion inside it, and each
mutant one exact replacement in `_store_refusal`, restored after its run.

| Run | Tree | Result |
|---|---|---|
| Before, CI timestamps | `main`'s test, with `first_at` and `last_at` set to run 47642941986's `2026-12-06 11:46:06.210013+00` after the POST | `1 failed`: `AssertionError: 1001 is in the stored row`, with no secret stored |
| Before, seeded id | `main`'s test, with the row's id set to 1001 | `1 failed`: `AssertionError: 1001 is in the stored row`, `{'id': 1001...` |
| After | this branch | `1 passed` |
| After, CI timestamps | this branch, with the same timestamps set after the POST | `1 passed` |
| A numeric ID brought back | this branch with `employee_id` `"1001"` again | `1 failed`: `1001 is stored in ['id']` |
| Mutant M1 | this branch; `core/rejections.py` stores `action=f"{action} {who.employee_id}"` | `1 failed`: `EMP-QX7K is stored in ['action']` |
| Mutant M2 | this branch; `core/rejections.py` appends `{"source": "cmapi", "message": who.employee_id}` to `findings` | `1 failed`: `EMP-QX7K is stored in ['findings']` |
| The whole file | this branch, `tests/service/test_policies_302.py` | `32 passed` |

## Who wrote what

Opus 5.5 (xhigh) wrote the test change and this record. Codex gpt-6.2-astra (xhigh) reviews it.
