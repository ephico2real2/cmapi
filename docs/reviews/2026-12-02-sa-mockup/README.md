# PR #906, the Service accounts mockup round: review and ruling (2026-12-02)

Approved by the owner (decisions 15 and 16 in the coordinator's record; review page https://claude.ai/artifact/VHo7gwCPwJUFe778U5DMeC).
Reviewer 1: Codex gpt-6.2-astra (`reviewer-1-codex.md`). Reviewer 2: Opus 5.5, not the author, read every line of reviewer 1's
patch against the API on PR #901 and #890 (`reviewer-2-final-fix.diff`). One reviewer was required (mockup only); the second read
every line of the Codex patch, as the owner requires.

Accepted: all nine of reviewer 1's findings (six Medium: the grant and SCC DELETE routes; the token audiences and their 422; an issued
token panel kept after navigation; invalid team and DL values; the 202 examples; one example request reused by every create; three
Low), with three of its fixes corrected by reviewer 2 to the API as built (the 422 as the API's problem body naming its first error;
the team rule `^[a-z0-9-]{2,40}$` and the DL domain without case, judged by the API as 422 `policy-violation`; the 202's
`remaining` approvals), and six fixes reviewer 1 missed (the approval rules quoted whole, `and action != "remove"`; the contract's
new refusals; the README's status; a panel default). Filed: https://github.com/ephico2real2/cmapi/issues/920 (the portal build maps `managedBy: other`).

Reviewer 2's runs: build-portal and extract-model checks, `proposed`, `parity-proposed`, `contract` tests, `tests/portal` npm test
(33 ok), and a Playwright probe of the card (14 of 14 on the final patch; 9 fail with reviewer 1's patch alone).
