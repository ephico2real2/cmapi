# Review record: #803, the server's Content-Type is redacted before it is cut into BadResponse (PR #805)

Author: Opus 5.5 high (implementer). Reviewer 1: Codex, gpt-6.2-astra xhigh (`codex-report.md`, no test run: its sandbox refused
`sysctl`). Reviewer 2: Fable 5.2 (`r2-report.md`). Coordinator: Opus 5.5. The reviewers' files are in the coordinator's workbench
(`review-805/`).

Source: RFC 9110, §8.3 ("Content-Type = media-type"), §5.6.6 (a parameter value is a token or a quoted-string) and §5.6.4
("Recipients that process the value of a quoted-string MUST handle a quoted-pair as if it were replaced by the octet following
the backslash"), https://www.rfc-editor.org/rfc/rfc9110.txt, read 2026-12-01.

| Finding | Ruling |
|---|---|
| R1: a quoted-pair spells the credential so that no form matches (Medium) | Narrowed to Low: a sender following §5.6.4's SHOULD NOT is already covered. Fixed, since its test fails on head: `redact_field_value` (`core/clients/redact.py`) redacts the value as sent, then with each quoted-pair read as its character. R2 corrected R1's pattern, which leaked when the cut fell inside a pair (`\\(.?)`) |
| R1: `BadResponse` chained the decode error, which holds the body (Low, security) | Hardening; accepted: the error is raised outside the handler. No path in cmapi writes the chain. The two other sites are #806 |
| R1: a missing Content-Type's own words were passed through the redactor (Low) | Accepted: "no content type" is cmapi's text |
| R2: the PR's tests did not prove redact-then-cut (a cut-first mutant passed all 8) | Fixed: the test shape "three before the cut" fails on main and on that mutant |

Reviewer 2's run of the final test file (21 tests): main 17 failed, head 8 failed, R1's patch 2 failed, final 21 passed, the
cut-first mutant 3 failed. `test_cluster_token_client_420` 43 and `test_registry_survives_419` 25 passed on head and on the final
tree. The coordinator read every production hunk of `final.diff`, applied it with `patch -p1 -F0` and found the three files
byte-identical to reviewer 2's tree (`cmp`). Reviewer 2 reported one refused command (`rm -rf` of two scratch folders that did not
exist yet); it did not repeat it.
