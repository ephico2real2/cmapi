# Working on cmapi

## The owner's standing mandate

The owner has given full autonomy on this project. Keep working without asking.

When you reach a point where you would ask, research it instead:

1. Search the web for the options, and read the primary sources.
2. Choose the industry best practice, not the easy solution. Fix the cause, not the symptom.
3. Do it, write the decision and its sources in the repository, and say so in your report.

Every bug gets a GitHub issue, handled by the `fix-defect` skill in `.claude/skills/`: logged with a research mandate, linked to its parent issue, fixed by a background agent, reviewed as usual, then validated and tested by the coordinator as arbiter. Refine the issue until it says what is wrong, where, and how to prove it. Then fix it, with a test
that fails before the fix and passes after, and close the issue from the pull request.

**Research first; never assume.** The owner, 2026-11-20: "You are a large language model and not a guru. You need to
google and use that to improve yourself. Don't just assume", and "you need to fetch and not just google". Before
designing, coding or ruling, and whenever you are not certain, search for the standard, the vendor's current documentation
and what others do. Then read the primary source itself (the RFC, the KEP, the vendor's page, the source code) and quote
the sentence the decision rests on, with its URL and date. A search summary or a model's memory is not a source. Retract,
in so many words, what a fetched source refutes. Every brief says so.

**Research, then ask.** The owner, 2026-11-21: "This is how i want you to research and prompt me questions." For a decision that is the owner's,
fetch the primary sources and quote them, review our own evidence (the rules, what is proven and on which cluster, the risk),
recommend one option, then ask at most four self-contained questions with the recommended option first. Record the answer on
the issue. The method is the diagram-kit skill `/decide`.

**File every defect; fix by severity; stories first.** The owner, 2026-11-20: "any issues faced must be filed but
implemented immediately in that session. This is a mandate for any of our agentic workflow and even in houston-mayday."

The owner amended this on 2026-11-25. Over the two days before, about 75 issues had been opened and 71 closed, with 0 of
the 17 stories closed; the owner said "it seems we are in forever coding war with no movement of issues".

- **File every defect**, found by anyone, at any stage, in the `fix-defect` format. Nothing found goes unfiled.
- **Fix in the same session when the defect is High or Medium, or touches security.** That covers auth, tokens, crypto,
  the supply chain, image builds and migrations. A defect that blocks a story's proof counts as High. Fix it in the
  current pull request when it is in scope, otherwise in a follow-up started at once. A defect that predates the change
  is no exception.
- **A Low defect that is not about security** is filed `sev:low` and `Backlog`. It is fixed with other Low defects in one
  batched pull request when there is room, or at once if it sits in lines the current change already edits. Never start
  one pull request per Low finding in the middle of a session.
- **Stories come first.** The aim is to move stories #13 to #29 to Done with the owner's approval.

Every brief to an implementer, a reviewer or a houston-mayday job says so. A reviewer that cannot write to the repository
returns the full fix and test, and the coordinator lands it.

## How to build: the delivery loop

The owner's required way of working, from `app-architect`, "Delivering the fixes". Every step goes through it:

1. One issue, one branch from `main`, and one pull request whose body starts `Closes #N`.
2. Two independent designs from two model families, arbitrated into one, with the choice recorded in the PR.
3. The implementer builds it (see "Who does what"), and every line is read.
4. A functional test on the running environment, its output saved, and a screenshot for a visible change.
5. An adversarial review (`adversarial-review`): reviewer 1, then reviewer 2 checking reviewer 1's code, each returning the
   full code of the fix and its test (see "Who does what"). Never the author. The owner, 2026-11-25: a small fix needs
   **reviewer 1 only**. A small fix changes about 50 lines or fewer of code and manifests (tests and records not counted)
   and touches no security, auth, token, crypto, supply-chain, image-build or migration code. Everything else keeps both
   reviewers. The coordinator still runs the full suite before it merges any code change.
6. The docs, the testing record and the diagrams updated from measured numbers.
7. Merged only when CI is green and the review passed.

The end-to-end walk on CRC is the gate on calling the whole done. Run it from a clean start, using only the guide. Each
deployment step takes screenshots of the working app through its Route in Chrome, and they go in the PR.

### Who does what

The owner's decision 57, on 2026-12-17 (`workbench/cmapi/decisions/2026-12-01-owner-answers.md`): "i think we are using houston
mayday and opus 5.5 for coding as well and then update codex usage to be gpt 6.3 astra now", and the same day: "hosuton mayday
should use a combination of gpt 6.3 astra and opus 5.5", and then: "pls use fable for complex stuff". The working mode is houston mayday
(`~/gitRepos/diagram-kit/skill/houston-mayday/`): Codex builds and reviews, and the coordinator rules and runs what the Codex
sandbox cannot. Decision 57 replaces the model name and the "Codex writes all the code" of decision 52.

The owner's decision 60, on 2026-12-19 (same file): "Pls use gpt astra 6.3 high in combination with fable as well", and then:
"Tell this astra 6.3 to give you solutions snd you can verify with opus or fable as needed". So Codex gpt-6.3-astra, at `high`,
is the default author of a solution (design, code and tests). Opus 5.5 or Fable 5.2 verifies it. Decision 60 changes decision 57's
`xhigh`, and its pairing of authors and reviewers, as the table below says.

| Role | Who | Does |
|---|---|---|
| Implementer | Default: Codex gpt-6.3-astra at `high`, which gives the solution (design, code and tests). Complex work (across layers, security, auth, tokens, crypto, supply chain, image builds, migrations, or design): Fable 5.2. Opus 5.5 also writes code, and finishes work it has started. The coordinator picks per step, and the pull request says which | Writes the code, tests and manifests of a step |
| Reviewer 1 | Codex gpt-6.3-astra at `high` for code Fable or Opus wrote. For code Codex wrote, Opus 5.5 or Fable 5.2 verifies it: one of them for a small fix, both where two reviewers are asked. Never the author | Designs each step independently, reviews the code, and returns the full code of the fix and test for each finding |
| Reviewer 2 | Fable 5.2 by default, or Opus 5.5: a separate task that wrote neither the step nor reviewer 1's findings | Checks each of reviewer 1's snippets against the design and the code and updates it, and reports with full code what reviewer 1 missed |
| Documentation | Sonnet 5.5, overseen by the coordinator | Reads the as-built code and drafts the docs, the API documentation and the agile issue updates (stories, epics, the proof for each acceptance criterion). Drafts only; never posts or merges |
| Coordinator | The main session, Opus at `high` | Writes the briefs. Runs what the Codex sandbox cannot: the database, the network, tests, git, `gh`, the clusters and merges. Checks each verdict against data, arbitrates, records decisions and lands the accepted fixes. Authors no application code. Oversees Sonnet: checks each draft claim against commits, file:line, tests and run records, then posts it |

**Effort.** Decision 60: Codex gpt-6.3-astra always runs at `high`, for work across layers, security or design as well as work in
one layer, and so does every review it does. This replaces decision 57's `xhigh`. A Codex review that started at `xhigh` is left to
finish.

Every pull request says which model wrote which commits or files, and which model reviewed. A review is never by the author:
Fable- and Opus-written code gets a Codex gpt-6.3-astra review, and Codex-written code is verified by Opus 5.5 or Fable 5.2. A change
Fable wrote gets Codex and Opus.

**Keep it simple.** The owner, 2026-12-17: "pls avoid comoplicated logic that humans cannot underdtand". Code is plain and
readable by a person new to it; a reviewer reports clever or opaque logic as a finding. Every brief says so.

**History, replaced by decisions 57 and 60.** The owner, 2026-12-10, decision 52 (which replaced decisions 23 and 51): "From now on, Codex
Astra writes all the code and does all the reviews. It runs at extra-high effort for work across layers, security or design, and at
high effort for work in one layer. I stay at high effort and run what the Codex sandbox cannot". It named gpt-6.2-astra, and this file then said "Fable and Opus are no longer reviewers". The owner,
2026-11-05: "Let us stop using fable for now", then "Use opus 5.5 high". The owner, 2026-11-30, made Fable available again, for
complex work and as reviewer 2 on security, write-path and delivery pull requests. Until decision 52, Opus 5.5 at `high` wrote the
code and Codex was reviewer 1. The Opus implementers of #92 PR 1, #1110 and #1111 finished their code under decision 52; Codex
reviewed it. Decision 57 (2026-12-17) let Codex gpt-6.3-astra and Opus 5.5 both write, at `xhigh` across layers, security or design;
decision 60 (2026-12-19) moved Codex to `high` and made it the default author.

The owner, 2026-11-05: "each reviwer must produce the full code snippet", and "reviewer 2 will review reviewer 1 code snippet and
update rooted in the design logic and code so that Coordinator can surgically apply the resultant code fix", and "reviewer 2 also
reports what codex missed". These still stand. A finding without its full code does not count. A fix that does not fit when
applied goes back to reviewer 2; the coordinator does not rewrite it.

A reviewer's fix is a proposal. The coordinator applies it only after accepting it. Where the question is whether a fix or finding
is right, a test decides: the failing test stands unless it is shown to be wrong. A finding with a failing test is never dismissed
by opinion, and the coordinator keeps the final call and records it.

Reviewers work on an export, never in a repository. Codex's read and write access covers its export, so it can write and run its
fixes and tests there. The coordinator runs whatever the export cannot: the database, the clusters, git and `gh`.

**Watching agents.** The owner, 2026-11-16: "you are not monitoring things well". The coordinator watches every agent it
starts, cheaply, and catches trouble before the owner does:

- Every brief says: long runs in the background, wait for the notification, never poll in a loop.
- At launch, note when the agent should be back. At that time, one cheap check: its notes folder, its newest log lines, the
  pods it touches. Not its transcript.
- Act at once on a stall, a wait with nothing new in its notes, a poll loop, duplicate work, or a token count that jumps
  between notifications: message the agent with the fix, or stop it.
- No "still waiting" turns to the owner; short replies.

**Stories.** A pull request that delivers part of a story (#13 to #29) says `Part of #N`. A story closes after the owner approves,
with a comment citing the proof for each acceptance criterion and the cluster it ran on. Paperclip is off for now (#6, #93).

To continue the build from a new session, start with [`HANDOVER-AND-RESUME.md`](HANDOVER-AND-RESUME.md) and
[`build-tracker.md`](build-tracker.md).

### What the mandate does not change

- **Report faithfully.** Say what was measured, what was inferred and what was not tested.
- **A permission refusal stands.** If Claude Code refuses an action, do not route around it, and do not edit permission
  settings to get past it. File an issue with the exact command, do everything else, and put the command in your report.
- **Other projects' work stays theirs.** See "Shared services". The mandate covers cmapi, and it does not reach `inkcast`,
  `corp`, group-sync or anything else on this cluster.
- **No secrets** in git, logs, reports or command lines.

## Design comes from the file

Read the actual file in full before writing from it: never memory or truncated output. `mockups/portal/Main.dc.html` is the
source for the portal mockup, and `docs/01` and `docs/02` are the source for the design. Both docs export live Claude Docs.
Edit the live docs first when those tools are available, then the exports.

`docs/GLOSSARY.md` explains cmapi's names and abbreviations; a change that adds a name adds its row.

## Shared services on CRC

cmapi uses an existing Keycloak and an existing LDAP server, and installs neither.
[`docs/11-existing-identity-services.md`](docs/11-existing-identity-services.md) says what cmapi adds to each. Change only
those things. Never restart the VM or a shared service, and do not delete anything you did not create.

Test on a `cmapi-test` kind cluster as often as you like (`KIND_EXPERIMENTAL_PROVIDER=podman`). CRC is the deployment target,
so the final proof runs there. Say which cluster each result came from.

## Skills

These live in `/Users/olasumbo/gitRepos/diagram-kit/skill/`. Read the one that applies before starting.

| Skill | Use it for |
|---|---|
| `app-architect` | The design standard: inventories, twelve factors, observability, security, delivery, scaling |
| `mockup-to-page-react` | The portal, from the mockup to React, TypeScript, Vite and PatternFly |
| `test-ui` | Proving a UI: DOM and pixels against the reference, recorded walks, mutants, the installed browser |
| `fix-defect` (in this repository's `.claude/skills/`) | Any defect or bug found, at any stage: the owner's process from issue to merge |
| `adversarial-review` | Before a change is called ready: two reviewers from other model families, never the author |

## Tests

| Area | Command |
|---|---|
| Portal mockup | In `tests/portal/`: `npm install`, `npx playwright install chromium`, `npm test` |
| React app | In `cmapi-portal-ui/`: `npm install`, `npm test` |
| Reference code | In `examples/`: `PYTHONPATH=src python -m pytest tests -q`, with `local/requirements.txt` installed |
| Service | In `cmapi/`: `PYTHONPATH=src:tests/service python -m pytest tests/service -q -W ignore`, against a PostgreSQL 16 on `127.0.0.1:55432` |
| Plain manifests | `deploy/kind-test.sh <image>` on a `cmapi-test` kind cluster (CNPG 1.30.1, `/readyz`, `/api/v1/version`, the secrets cases); `deploy/secrets-test.sh` alone on any throwaway cluster |

`PW_CHANNEL=chrome` runs the browser suites in the installed Chrome. `docs/09-portal-ui-testing.md` records the method.

Commit messages and pull requests carry no `Co-Authored-By` or "Generated with" lines.
