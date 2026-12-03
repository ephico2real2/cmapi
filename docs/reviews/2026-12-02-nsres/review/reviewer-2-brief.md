# Reviewer 2 (Fable) brief: cmapi PR #908, checking reviewer 1's code

Reviewer 1 (Codex gpt-6.2-astra) reviewed PR #908 and wrote `export/codex-report.md` and `export/codex-fix.diff` (against
`head/`). Opus 5.5 wrote the PR. You are reviewer 2: check each finding and **each line** of its fix against the design and the
code, calibrate each severity, update or reject each fix where it is wrong or over-built (owner rule: simplify unless the simpler
version loses a guarantee), and report with full code what reviewer 1 missed. Never the author.

## Files (in `/Users/olasumbo/gitRepos/workbench/cmapi/review-908/`)
- `head/` pristine (never edit); `pr.diff`, `pr-body.md` or `decision-record.md`; `BRIEF.md` (reviewer 1's brief).
- `r2/`: your working copy, a copy of `head/`. Apply reviewer 1's patch there (`patch -p1 -F0 < ../export/codex-fix.diff`) and
  change it there. At the end write the complete final patch `r2-fix.diff` (against `head/`), and give your report as your final
  message (a report file write may be refused; then do not write it another way).

## For each finding
Confirm or refute it with evidence (run what you can, read what you cannot; quote primary sources with URL and date), give its
final severity, and say accepted / changed / rejected and why. Keep the decided design (in the PR's decision record) unless a
finding proves it wrong.

## Tests
Run the tests that cover the changed code, one file at a time, only when `sysctl -n vm.loadavg`'s first value is under 16: wait
with a background until-loop, never give up on the gate. Service tests:
`cd r2/cmapi && PYTHONDONTWRITEBYTECODE=1 CMAPI_MIGRATE_WAIT_SECONDS=0 CMAPI_TEST_DATABASE_URL=postgresql://cmapi:cmapi@127.0.0.1:55432/cmapi_r2_908 PYTHONPATH=src:tests/service /Users/olasumbo/gitRepos/workbench/cmapi/wt-655-outputs/venv-merged/bin/python -m pytest tests/service/<file> -q -W ignore -p no:cacheprovider`
(create the database through the venv's psycopg if missing). For each new test, show it fails on `head/` and passes on `r2/`.
No kind, no cluster, no image builds, no network downloads of tools.

## Rules
No secrets (never a real token, even in a test), no git, no pushes. A refused command is a denial: stop that line and report it.
Work only in this directory.
