# #927: the front-door Swagger UI checks, one tag at a time

Implementer: Opus 5.5. Branch `fix/927-front-door-swagger-check`. The design, the sources and the options rejected are in the
pull request and in `docs/09-portal-ui-testing.md`, section "Swagger UI with each operation open, one tag at a time (#927)".

## Evidence

| File | What it is |
|---|---|
| `evidence/ci-front-door-timings.txt` | The browser step of CI's front-door job on main `b8228655` and PR #901 `e0458e95`, from the job logs |
| `evidence/probe-phases-main-390.txt` | Each phase of three tag steps at 390 px on main `53725c25`, and the same tags opened again |
| `evidence/probe-virtualization.txt` | What Swagger UI lists at load: operations, tag headings, Schemas rows, for main `b8228655`, #901 and a 216-operation copy |
| `evidence/probe-virtualization-152.txt` | The same for a 152-row copy, just past Swagger UI's 150 |
| `evidence/probe-schemas-scroll-main.txt` | The Schemas box scrolled through all 224 rows at 390 and 1440 px (#933) |
| `evidence/runs/` | Each run of `front-door.test.mjs`: after (with one line per tag step), before (main's test with its times), and the mutants |
| `evidence/harness/` | The scripts that ran them, never committed as code: `run.sh` swaps in a contract or a mutant and puts it back with git, `gate.sh` waits for load under 16 and no other suite, `mutants.py` holds the mutants |

## Runs

All on this Mac, one at a time, each only when the one-minute load was under 16 and no other suite ran (`gate.sh`); nginx
1.31.10 from Homebrew in the harness's layout (#937), Python 3.13.15 with cmapi's pinned dependencies, Playwright 1.64.1's
Chromium. The results are tabled in `docs/09-portal-ui-testing.md`.

| Run | Test | Contract |
|---|---|---|
| `runs/before-main.txt`, `runs/before-901.txt` | main's test (every operation at once), with each check's time added | main `53725c25`; #901 `e0458e95` |
| `runs/first-limit-60s-after-steps-main.txt` | the first version of the change, 60 s a step | main `53725c25` |
| `runs/after-steps-main.txt`, `after-steps-901.txt`, `after-152-390.txt` | commit `ea2d0f9f`, with one line per tag step (`front-door.after-steps.mjs`; the copy in `harness/` is the one made from `dc2fc7d1`) | main; #901; the 152-row copy, 390 px only |
| `runs/mutant-*.txt` | commit `ea2d0f9f`, one mutant each | main `53725c25` |
| `runs/final-main.txt`, `runs/mutant-no-close-152.txt`, `runs/final-152-390.txt` | commit `dc2fc7d1` (#940, and a comment) | main; the 152-row copy |

Other defects found: #933 (Low, the Schemas section is virtualized past 100 rows, so the width checks read 14 of 224), #937
(Low, the harness and a Homebrew nginx), #940 (Medium, fixed here).

