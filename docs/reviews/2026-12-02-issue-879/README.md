# Decision record: #879, a `data-proposed` marker keeps the parity checks on everything built while a mockup is ahead

Part of #150 and #840. Author: Opus 5.5 high (implementer), who also wrote the mockup round of #150 and #840 that this change
lets merge. The owner decided option (a) of #879 on 2026-12-02 (the decision is on #150, #840 and #879).

## The defect

A mockup round is approved before the portal is built (CLAUDE.md, the delivery loop; `cmapi-portal-ui/MOCKUP-CONTRACT.md`).
The `portal-ui` CI job runs `npm test` in `cmapi-portal-ui/`, and three checks there hold the React app to the mockup:

1. `node scripts/extract-model.mjs --check` fails when the mockup's logic class changes and
   `src/model/logic.generated.js` is not regenerated.
2. `tests/api/portal.test.mjs`, check 6 of several tabs, reads `Main.dc.html` as text (`mockupBlock`) and asserts each
   string of a tab's block is on the portal's page.
3. `tests/parity.test.mjs` walks the mockup and the demo build side by side and asserts every string the mockup shows is
   on the page, that their characters, tables, pills, selection, disabled buttons and meters match, and that the page adds
   nothing.

A round that adds what the portal does not build yet fails 2 and 3 by definition, so it cannot merge green.

Measured on `mockup/150-840-actions` with main merged (`93906757`), the model regenerated, macOS, 2026-12-02:

- `npm test` stopped at check 2: `not ok - 6 the Workflow, New namespace and Approvals tabs say what the mockup says`, with
  "Actions on this request", "proposed", "Close", "Event names · what each one means" and four more strings missing
  (`evidence/before-npm-test.txt`). #879 named only checks 1 and 3; check 2 has the same cause and is fixed the same way.
- `node tests/parity.test.mjs` alone on that build: 116 states, 20,845 strings compared, 116 states with a missing string,
  116 states with a structural difference, 1 string added by the page (`evidence/before-parity.txt`).

## Sources (fetched 2026-12-02)

How other visual and parity tests stay green while part of a page is not to be compared:

- Chromatic, Ignoring elements, https://www.chromatic.com/docs/ignoring-elements/: "To ignore specific elements in your UI, add
  the `.chromatic-ignore` class or `data-chromatic="ignore"` attributes to the elements you want Chromatic to skip." and "You
  can specify a list of CSS selectors with the `ignoreSelectors` option to ignore multiple elements simultaneously."
- Chromatic, Disable snapshots, https://www.chromatic.com/docs/disable-snapshots/: "The `chromatic.disableSnapshot` parameter
  can be set at story, component, and project levels."
- Storybook 11, Tags, https://storybook.js.org/docs/writing-stories/tags: "The `dev`, `manifest`, and `test` tags are
  automatically, implicitly applied to every story in your Storybook project." Its example removes `test` with `!test`, with
  the comment "This story should not be tested, but will appear in the sidebar and docs page."
- Playwright, PageAssertions, `toHaveScreenshot`, https://playwright.dev/docs/api/class-pageassertions: `mask`, "Specify
  locators that should be masked when the screenshot is taken."; `stylePath`, "File name containing the stylesheet to apply
  while making the screenshot." Playwright, Visual comparisons, https://playwright.dev/docs/test-snapshots, on `stylePath`:
  "This allows filtering out dynamic or volatile elements, hence improving the screenshot determinism."
- BackstopJS, README, https://github.com/garris/BackstopJS/blob/master/README.md: `hideSelectors`, "Array of selectors set to
  visibility: hidden"; `removeSelectors`, "Array of selectors set to display: none".

The pages carry no date of their own; each was read on 2026-12-02.

## The decision

Two kinds of exclusion exist. A story-level skip (Storybook's `!test`, Chromatic's `disableSnapshot`) drops a whole view from
the comparison. An element-level exclusion (Chromatic's `data-chromatic="ignore"`, Playwright's `mask`, BackstopJS's
`removeSelectors`) drops only the named elements and compares the rest. Our proposed parts sit inside views that are mostly
built (one card of the Workflow tab, one button of a Requests row), so a view-level skip would turn the guard off for the built
rest. The element-level kind is the narrow one, and Chromatic's form of it, an attribute on the element in the source, keeps
the exclusion next to the content, visible in the mockup's diff, rather than in a list in the test.

So: an element that the portal does not build carries `data-proposed="<issue>"`. The checks leave out that element and all
inside it, and hold the page to everything else. Two things go further than the sources, because a marker must not outlive
its reason:

- The marker names its issue, and `MOCKUP-CONTRACT.md` lists each issue a marker names; `tests/parity-proposed.test.mjs`
  fails otherwise.
- The page's side is read whole. A region the page builds while it is still marked reads as added by the page, and fails,
  so the pull request that builds it removes the marker.

The rule is in `cmapi-portal-ui/MOCKUP-CONTRACT.md`, "The `data-proposed` rule (#879)".

## What changed

| File | Change |
|---|---|
| `mockups/portal/Main.dc.html` | 14 markers (#150: 7, #840: 7) on the regions of the round marked "proposed"; a `.proposal` wrapper (`display: contents`) where a region has no element of its own; the Events line under a label split into the words around the event's name (marked) and the name itself, which the built list shows. The page looks the same: see "How the mockup looks" |
| `mockups/portal/dist/portal.html` | Rebuilt by `scripts/build-portal.mjs` |
| `cmapi-portal-ui/src/model/logic.generated.js` | Regenerated by `scripts/extract-model.mjs` (see "The demo build") |
| `cmapi-portal-ui/tests/parity-read.mjs` | New: what the parity test reads from the two pages and compares in one state, moved out of `tests/parity.test.mjs` unchanged, then the mockup's side reads without `[data-proposed]` |
| `cmapi-portal-ui/tests/parity.test.mjs` | Uses `compareState` from `parity-read.mjs`; the walk is unchanged |
| `cmapi-portal-ui/tests/proposed.mjs` | New: `withoutProposed`, the mockup's markup with each marked element removed, for the checks that read it as text, and `proposedMarkers` |
| `cmapi-portal-ui/tests/api/portal.test.mjs` | Its three readers of `Main.dc.html` (`mockupBlock`, the Requests block, the KPIs block) go through `withoutProposed` |
| `cmapi-portal-ui/tests/parity-proposed.test.mjs` | New, in `npm test`: the test that fails before and passes after |
| `cmapi-portal-ui/package.json` | `npm test` runs `tests/parity-proposed.test.mjs` after the contract test |
| `cmapi-portal-ui/src/tabs/Workflow.tsx` | The demo's Argo CD card takes its title from the logic (see "The demo build") |
| `cmapi-portal-ui/MOCKUP-CONTRACT.md` | The rule and the table of issues |
| `docs/09-portal-ui-testing.md`, `docs/GLOSSARY.md` | The measured runs; the `data-proposed` row |

## How the mockup looks

`tests/portal/capture.mjs` captured the 13 acceptance views of `dist/portal.html` at `c4f5ad1b` (the round) and with the
markers, and `tests/portal/diff.mjs` compared them: every view the same size, 0.001% of pixels or fewer different. The
difference is 184 pixels in each view, all at x 892-1121, y 185-197: the instance bar's sentence, where the marker splits
it into two spans. Nothing else moved.

## The demo build

Only the demo build runs `src/model/logic.generated.js`. `src/main.tsx` imports `./App` only when
`import.meta.env.MODE === "demo"`; `App` reads the model through `src/model/usePortal.ts`, the one runtime import of the file;
`src/model/types.ts` imports its type only (`import type`), which TypeScript erases. The portal's `vite build` imports
`./portal/PortalApp` instead, and `tests/api/bundle.test.mjs` fails if `dist/` holds `renderVals`, `logic.generated` or one of
the mockup's sample names.

What the regenerated model changes in the demo, measured by running the logic class of `a9f47f20` (before the round) and of
this branch in Node (`evidence/demo-diff.mjs` and `evidence/demo-events.mjs`, each given the two files):

| Where | Before | After |
|---|---|---|
| nonprod scenarios | 5 | 8: "Delete → prune confirm · dev", "Sync failed → retry or revert" and "Rebuilt after a restore" added |
| nonprod Requests | 3 rows | 6: `req-20261103-d4c8` awaiting_prune, `req-20261102-7b1e` pending_approval, `req-20261103-5a19` sync_failed added |
| nonprod Approvals | 2 cards | 3: the rebuilt `req-20261102-7b1e` added, shown with the fields the demo already renders |
| staging Approvals | 1 card (`req-20261103-3d51`) | none: ola requested it, so `approver=me` does not list it (#846, #857) |
| Event names in the Workflow tab | `approval_received`, `awaiting_prune`, `ci_passed`, `pending_approval`, `refused` | the API's names: `approval`, `ci`, `forbidden`, `plan_auto_approved`, `plan_needs_approval`, `prune_pending`, `prune_confirmed`, and those of the new scenarios |

The person is always ola in the demo: `usePortal` builds the logic with `instance` and `startTab` only, and the logic starts
with `who: (props && props.who) || "ola"`. The demo has no "Signed in as" switch.

One line of the demo changed. `src/tabs/Workflow.tsx` drew the Argo CD card's title as `Argo CD · {wf.argo.cluster}`; it now
draws `wf.argo.head`, which the logic sets to the same `"Argo CD · " + cluster` unless a scenario names its delivery. The
new "Delete → prune confirm · dev" scenario runs on a cluster in `apply` delivery, where the card is titled "Delivery ·
OCP_GF15 · apply" and its other lines (from the logic, already rendered) say there is no Argo CD on that cluster. Measured
before this line: 9 states of that scenario and of the Requests banner walk missed "Delivery · OCP_GF15 · apply", and the page
added "Argo CD ·" (`evidence/markers-only-parity.txt`). No marker can fix that state: the demo said something false there. The
portal (`src/portal/`) has no such title and is not changed.

## Proof

Measured on macOS, Chromium (Playwright 1.64.1), 2026-12-02. Each file is in `evidence/`.

| What | Command | Result |
|---|---|---|
| The test that fails before | `node tests/parity-proposed.test.mjs`, with `tests/parity-read.mjs` as committed in `724fa020` (the code of `tests/parity.test.mjs` at `93906757`, moved unchanged) | exit 1: "a proposed region's strings are not asked of the page", with the 8 strings of the fixture's proposed region missing (`before-parity-proposed.txt`) |
| And passes after | the same, with the fix | exit 0, 6 checks (`after-parity-proposed.txt`) |
| The markers alone, before the demo's Argo CD title | `node tests/parity.test.mjs` | 116 states, 19,318 strings; 9 states missing "Delivery · OCP_GF15 · apply"; 1 added, "Argo CD ·" (`markers-only-parity.txt`) |
| The portal suite | `npm test` in `cmapi-portal-ui/` | exit 0 in 19 min 27 s on the head with main at `c295a31c` (20 min 6 s before that merge), 222 checks passed, none failed; parity 116 states, 19,318 strings, 0 missing, 0 that differ, 0 added; layout, axe and console clean (`after-npm-test.txt`) |
| The mockup suite | `npm test` in `tests/portal/` | exit 0 in 25.1 s on the same head (`after-mockup-test.txt`) |
| Mutant: two built strings dropped from the demo, "Why it needs approval" (Approvals, beside the rebuilt card) and the title "Events" (Workflow, around the marked labels) | `vite build --mode demo`, then `node tests/parity.test.mjs` | exit 1: "every string the mockup shows is on the page", both missing, 69 states (`mutant-parity.txt`). Restored and rebuilt after |

The walk is unchanged: `tests/parity.test.mjs` compares the same 116 states with and without the markers. It compares 1,527
fewer strings summed over those states (20,845 before, 19,318 after), the strings of the marked regions, with the Events line
split so that each event's name is still compared.

## Main moved during the pull request

CI's `portal-mockup` job failed on the first push: `tests/portal/logic.test.mjs` (the round's own check that every event name
`cmapi/src` writes has a label) found `merge_started` and `merge_unconfirmed`, which #863 (#858) had added to main after the
branch merged it. Main (`c295a31c`) was merged again; the two names have labels ("Merge sent", "Merge not confirmed yet"), and
Cancel's offer and its 409 follow #858: a request whose merge was sent can no longer be cancelled
(`cmapi/src/cmapi/routers/requests.py`, "its merge was sent to the Git host, so main may hold the change"). Both suites were
run again on that head.

## Not tested

- CI on GitHub runs the same `npm test`; its result is on the pull request, not here.
- The installed Chrome (`PW_CHANNEL=chrome`) was not run.

## Review and the coordinator's ruling (2026-12-02)

Reviewer 1: Codex gpt-6.2-astra xhigh (`review/reviewer-1-codex.md`). Reviewer 2: Fable, checking reviewer 1's code
(`review/reviewer-2-fable.md`). Two reviewers: the PR is over 50 lines and changes the parity guard (test infrastructure).
Opus 5.5 wrote the PR; Codex and Fable are the two other model families on it.

| Finding | Ruling |
|---|---|
| 1. `tests/proposed.mjs` silently removes built markup (`<main><p data-proposed=150><x-y/></p>built</main>` returns `<main>`; a marker name inside a quoted value; a capitalised marker) | **Accepted**, in reviewer 2's smaller form: an offset reader that keeps the source's bytes and throws with the line on a self-closed or mismatched tag inside a marked element. Same 330,763 bytes and 14 markers as head on the real mockup |
| 2. A marked control adds data to the mockup side (`aria-controls` list; a selected marked option) | **Refuted** (reviewer 2): both cases already fail loudly on head ("characters differ"), the list is not inside the marked element so it is built text by the contract, and dc-lite never renders it outside `#dc-root`. `tests/parity-read.mjs` stays as head |
| 3. The mockup offers Cancel after `merge_started` (`offerOf` read no delivery mark; `8e0d5b9b`'s claim was not true of the code) | **Accepted**: `cancelMark` and `cancelConflict` follow `:cancel` and `delivery_mark`; the confirmation's example 409 stays head's, so no approved state changes |
| Reviewer 2: a marker on `<sc-if>`/`<sc-for>`/`helmet` splits the two readers | **Accepted** (in lines this PR adds): the reader refuses it with its line |

New in the PR: `cmapi-portal-ui/tests/proposed.test.mjs` (a step of `npm test`), and the #858 Cancel case in
`tests/portal/logic.test.mjs`. Reviewer 2's runs: the reader test, `parity-proposed.test.mjs` (7 ok, 14 markers),
`extract-model.mjs --check`, `build-portal.mjs --check`, `tests/portal` `npm test` (33 ok); each fails before where stated in
`review/reviewer-2-fable.md`. The full `cmapi-portal-ui` suite runs in CI.
