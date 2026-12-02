# PR #884 (#668): review and the coordinator's ruling

**Reviewer 1:** Codex gpt-6.2-astra xhigh, on an export of head `b7aa66b5` (`reviewer-1-codex.md`, `reviewer-1-codex-fix.diff`).
One reviewer: the change is about 55 lines of portal code and touches no security, auth, token, crypto, supply-chain,
image-build or migration code (CLAUDE.md, the owner's 2026-11-25 rule). Opus 5.5 wrote the PR; Codex is the one outside
model family that worked on it.

## What reviewer 1 confirmed
- `focusAfter` (`src/components/ui.tsx`) commits the update and then focuses; all five callers run from click handlers, never
  from a render or an Effect. Quoted: react.dev `flushSync`, "flushSync in event handlers is safe".
- PatternFly 6.7.0 `ExpandableSection` (default variant) only toggles `hidden` on its region, so a revealed input is
  focusable in the same commit.
- Playwright 1.64.1 `fill` focuses, then `insertText` into the active element with no second lookup: the race the issue
  describes.
- Behaviour against main: same ids, state values and setter order; only the commit and focus timing change.

The coordinator checked the react.dev sentence the PR quotes ("This will instruct React to update the DOM synchronously right
after the code wrapped in flushSync executes", https://react.dev/learn/manipulating-the-dom-with-refs, read 2026-12-02).

## Rulings
| Finding | Severity | Ruling |
|---|---|---|
| A Missing-metadata field's problem link focuses nothing (`NamespacesTab.tsx:345`) | Medium, on main before this PR | Filed #885, batched (owner's 2026-11-26 rule: pre-existing edge cases are batched) |
| A removed row keeps its problem link (`NamespacesTab.tsx:229`) | Medium, on main before | Filed #886, batched |
| `on-call` and `on_call` get one field id (`NamespacesTab.tsx:309`) | Medium, on main before | Filed #887, batched. Checked: line 309 maps every non-alphanumeric character to `_` |
| A late refusal takes the focus (`NewNamespaceTab.tsx:415-420`) | Medium, on main before | Filed #888, batched |
| The check's frame stub ignores `cancelAnimationFrame` (`tests/api/portal.test.mjs`) | Low, in lines this PR adds | **Accepted and applied** (CLAUDE.md: a Low in lines the change edits is fixed at once), with reviewer 1's self-check of the stub |

The proposed patch for #885 to #888 is kept in `reviewer-1-codex-fix.diff` for the batch; its browser checks have not been run.

## Proof after the applied fix (Mac, Chromium 156, built portal and stand-ins; no cluster)
- `CHECK=668 node tests/api/portal.test.mjs`: 3 of 3 runs pass (2.2 to 2.8 s).
- The three `668:` mutants, run one by one with the builder's runner (`evidence/run-668-mutants.mjs.txt`): baseline passes,
  3 of 3 killed (`evidence/mutants-668-after-review-stub.txt`).
