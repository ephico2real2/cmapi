# cmapi: handover and resume

**Resume here.** The top section is the current state, updated 2026-12-22 from `gh`, `git`, the run records and owner decisions. It supersedes
every section below it, which is kept as history. The tracker is [`build-tracker.md`](build-tracker.md), the issues are
[`issue-register.md`](issue-register.md), and the rules are [`CLAUDE.md`](CLAUDE.md).

## State on 2026-12-22

The documentation drafter (Sonnet 5.5) wrote this section from `gh` and `git` on origin/main (read-only), the PR bodies and the issue comments, read at 10:07Z; the coordinator checks it. Tables and sources are in the tracker's section "Current: 2026-12-22". This section wins where the ones below differ.

- **`main`** is `e125b41b` (PR #1226, 2026-12-22T10:04:18Z). **No pull request is open.** Merged since `3f072d8d`, in order: #1208 (closes #1059), #1214 (records), #1215 (closes #1209), #1199 (closes #1189, #1174, #1196), #1217 (closes #1207), #1220 (closes #1216), #1222 (closes #1221; migration 0022), #1225 (closes #1211), #1229 (closes #1228), #1226 (closes #1223, #1227). The push runs for `9e3fe38a` to `750affed` are `success`; the one for `e125b41b` was `in_progress` at 10:04Z.
- **What changed for a user or an operator.** An unreadable quota affects its own namespace only (#1199), and a Git folder whose quota cmapi cannot read is refused 409 when read (#1225). `/readyz` uses its own database pool and answers 503 itself after 2.5 s (#1217). A revert's hold and reservation are counted from its target (#1220, #1222). A change is refused for capacity only for a resource it raises that does not fit (#1226). The rest are tests and the load harness (#1208, #1215, #1229).
- **Decision for the owner, not yet answered (#1226).** When no approval rule reads `capacity` for `exceeded`, the engine adds one approver of `defaults.group`. The shipped rules add one for `warn` only. The owner may drop the fallback. Source: the body of PR #1226.
- **Filed since #1212:** #1213, #1218, #1219, #1224, #1230 (all Low, Backlog), and #1216, #1221, #1223, #1227, #1228 (closed by the PRs above).
- **Stories: 15 of 17 closed.** **#16:** the alert fired on CRC and resolved on 2026-12-22 (`workbench/cmapi/out-16-proof/`); two console screenshots (the Alerts page with `CmapiWorkerNotLooping`, and the "cmapi: Fleet dependencies" dashboard) need Chrome signed in to the OpenShift console; then the owner's approval. **#28:** the owner's read-only deploy key for `cmapi-cluster-configs` and two answers; then the bootstrap install (`--environment crc`), the v1 freeze, the final walk and the owner's approval.
- **CRC imports** (recovered 2026-12-22T02:22Z by the manual recovery of docs/02) are valid to **2026-12-29T02:22Z**. Renew by **2026-12-27** with `deploy/crc-reader-import.sh` and `deploy/crc-issuer-import.sh`. `KIND_CMAPI_TEST` is unreachable: its kind node has been stopped for 10 days.
- **#952** (the live Claude Doc "Technical Design v2" behind its export `docs/02`) is open: re-sync it.
- **Counts** of `issue-register.md` (2026-12-22T10:06Z): 838 issues, 306 open, 0 open without exactly one work tag. Open `sev:high`: #35, #60, #157, #764, #770, #1147.
- **Before migration 0021 reaches a real instance**, measure the write pause on a production-sized copy (#1122). Migrations now run to 0022.

**What a new session does first.**
1. Read `CLAUDE.md` and this section. `git fetch origin`; check `git log origin/main -1` against `e125b41b`; `gh pr list --state open` (expect none).
2. `gh run list --branch main --event push --limit 3` for the push run of `e125b41b`.
3. `crc status` before any CRC step; do not export `KUBECONFIG` to CRC's file. Name a unique outputs folder in every brief; run long jobs in the background and wait for the notification.

**Next, in order (the coordinator's plan; not an owner decision).**
1. The owner's answer on the #1226 fallback.
2. #16's two screenshots, then the owner's approval.
3. #1203, then the Low batches.
4. #952.
5. By 2026-12-27: renew the CRC imports.
6. #28: the deploy key and two answers, then `--environment crc` and the Argo CD walk, the v1 freeze and the final walk.
7. Migration 0021's write pause (#1122).


## State on 2026-12-21 (superseded by the section above)

The documentation drafter (Sonnet 5.5) wrote this section from `gh` and `git` on origin/main (read-only), the PR and issue comments, the owner's decisions file, `workbench/cmapi/out-92-pr3/` and the review notes; the coordinator checks it. Tables and sources are in the tracker's section "Current: 2026-12-21". This section wins where the ones below differ.

- **`main`** is `3f072d8d` (PR #1206, 2026-12-21T22:55:10Z). Merged since `2b0b32a4`, in order: #1177 (closes #1175), #1187 and #1188 (records and docs of 2026-12-19), #1193 (`a38da8b2`, closes #1180), #1173 (`497a748d`, closes #1153), #1194 (`6d1e7812`, closes #1156, #1183, #1185), #1128 (`8a5a0a44`, the #92 load-test harness), #1206 (closes #1202). At 23:11Z the push runs for the last two were still running; the three before were `success`. One push run, for `9aa4ed2f`, failed once in `service-shard (4)` on `test_kpis.py::test_a_transaction_in_another_database_of_the_server_is_not_cmapis`; no issue for it exists yet.
- **#1126 is closed, with proof** (2026-12-21T22:54:14Z). The counting run of 2026-12-20, on kind with CRC stopped and harness `b5324336` (evidence `workbench/cmapi/out-92-pr3/budget.1OFIvg`): one API pod of 2 CPUs and 1Gi, at one pod's share of the design load, with 5,000 namespaces. p95: quotas 147.1 ms, requests 72.2, expirations 124.5, namespaces 71.4, all pages 123.4 (budget 300), suggest 36.6 (budget 150). 0 errors, 0 overloaded, 0 dropped, no restart, OOM 0. The ramp stays within budget up to 1 share; the first 503 `overloaded` comes at 4 shares.
- **Closed with proof the same minutes:** #1129, #1130, #1146, #1148, #1190, #1191. **#1147 stays open**: the cause of the failing `kind create` is not proven.
- **Open PRs (two).** #1199 (draft, head `cd5e3bc7`; closes #1189, #1196, #1174): Codex's review requests changes, R1 and R2 High on the submit and restore path, R3 Low (`workbench/cmapi/review-1189/codex-review-2.md`); Fable 5.2 is fixing them (from the coordinator's brief; not in `gh`). #1208 (ready, head `3a00a0d2`; closes #1059): merges on green CI; blocked by queued checks when read.
- **Filed 2026-12-19 to 21:** #1185 to #1212 (the issues among them). Open Mediums: #1189, #1196, #1203, #1207 (`In-Progress`), #1209, #1211 (no work tag: tag them), and older #1174 (Backlog). #1207: at 4 shares the pod's readiness probe (3 s) failed, the Service had no endpoint and nginx answered 502; the cause is measured, the fix is to be researched. The rest are Low and in the Backlog; the tracker lists each.
- **Decision 60** (2026-12-19, `workbench/cmapi/decisions/2026-12-01-owner-answers.md`): "Pls use gpt astra 6.3 high in combination with fable as well", and "Tell this astra 6.3 to give you solutions snd you can verify with opus or fable as needed". Codex gpt-6.3-astra runs at `high`, is reviewer 1 and the default author of a solution; Fable 5.2 is reviewer 2 and writes complex work; Opus 5.5 also writes and verifies; nobody reviews their own code. `CLAUDE.md`, "Who does what", is updated in this records PR.
- **CRC** was stopped 2026-12-20T05:04Z for the load runs, on the owner's word (decision 61), and started again by about 06:39Z. After the start: 116 pods `Running` and 31 `Completed`, as before the stop (`out-92-pr3/crc-before-stop3.txt`, `crc-after-start3.txt`). Argo CD Core is installed in `cmapi-argocd` and syncs nothing.
- **Stories: 15 of 17 closed.** The load proof that #16 and #28 both needed is done. **#16** needs one fired alert and the fleet-dependencies picture on CRC, then the owner's approval. **#28** needs the owner's read-only deploy key for `cmapi-cluster-configs` and two answers (proof namespace `abc-argoproof-dev`; adopt the `cmap-live-*` folders), then the bootstrap install (`--environment crc`), the v1 freeze, the final walk and the owner's approval.
- **Lessons.** "Part of #92" in a PR body closes nothing: the issues were closed by hand, each with a comment. A PR body written as a draft goes stale at merge (#1128's still says "Draft"). A reviewer's finding on a PR can predate it: file it (#1211).
- **Before migration 0021 reaches a real instance**, measure the write pause on a production-sized copy (#1122).

**What a new session does first.**
1. Read `CLAUDE.md` and this section. `git fetch origin`; check `git log origin/main -1` against `3f072d8d`; `gh pr list --state open` (expect #1199 and #1208, or less).
2. `gh pr view 1199` for Fable's fixes of R1 to R3 and `gh pr view 1208` for its checks. Check the push runs on main (`gh run list --branch main`) for the two that were running.
3. `crc status` before any CRC step; do not export `KUBECONFIG` to CRC's file. Name a unique outputs folder in every brief; run long jobs in the background and wait for the notification.

**Next, in order (the coordinator's plan; not an owner decision).**
1. Land #1199 after the fixes and a re-review; land #1208 on green CI.
2. #1207 with research, then #1209 and #1211, then #1203.
3. #1147: keep the evidence of the next failed `kind create`.
4. The Low batches.
5. The owner's deploy key and two answers; then `--environment crc` and the Argo CD walk (#28), #16's alert and picture, the v1 freeze and the final walk.
6. Migration 0021's write pause (#1122).


## State on 2026-12-19 (superseded by the section above)

The documentation drafter (Sonnet 5.5) wrote this section from `gh` and `git` on origin/main (read-only), the PR and issue comments, the owner's decisions file, `workbench/cmapi/notes-1173-kind/` and the Argo CD install log; the coordinator checks it. Tables and sources are in the tracker's section "Current: 2026-12-19". This section wins where the ones below differ.

**Late addition by the coordinator, about 08:00Z on 2026-12-19 (it wins over the rest of this section).**
- **Argo CD applies Git to CRC: shown with a smoke test.** A throwaway branch of the public `cmapi` repository, with its own AppProject and Application, delivered one namespace and one quota (`workbench/cmapi/notes-argocd-smoke/`). Run 2 had 0 failures: the first sync took 6 s, a new commit arrived after a requested refresh, a change by hand was put back, and deleting the Application removed the namespace. Run 1 had one failure: the first sync stayed `Unknown` because the controller timed out reading the API server's OpenAPI schema; it synced after a refresh. Whether it recovers alone was not seen. Everything the test made was deleted. This does not replace #64's proof, which goes through cmapi's approval and the private configuration repository and still needs the deploy key and the two answers.
- **#1173: run4 finished with 0 failures over the 10 steps** (`notes-1173-kind/run4.log`, real Helm v4.3.1 on kind). **Codex's review of `9f37d724` requests changes** (`workbench/cmapi/review-1173b/codex-review.md`): two High findings (client error text can show a Secret's value; the handover can touch an object that replaced ours), six Medium and two Low. No one has ruled on them yet. Next: a second reviewer who wrote neither checks them and looks for the plainest fix. The PR stays a draft.
- **#1156 and #1183 are written, not pushed:** branch `fix/1156-local-delete-by-uid`, `ab937ada` and `fadcd282`, in `workbench/cmapi/wt-1156`; the PR text is `notes-1156/PR.md`. Both reviews are still to do. Found there: #1185 (Medium, the local worker applies over a namespace cmapi does not manage) and #1186 (Low, Backlog).
- **#1180 and #1183 now have the In-Progress tag.**
- **#1177 merged** (`21373c61`, after this section was drafted) and closed #1175; `main` is now at that commit or later. **#1180 is written** (`57adfd94`, branch `fix/1180-capacity-check-ledger`) and **#1128's harness is ready for its kind run** (`49b8b37a`, `test/92-run`); both still need their reviews. Where the tables below call #1177 open, this line wins.

- **`main`** is `2b0b32a4` (PR #1172, 2026-12-19T05:06:20Z). Merged since `c2d8bb98`, in order: #1149 and #1150 (records, docs as built), #1155 (#1051, #1052), #1163 (#1140), #1158 (Part of #1126), #1164 (#1144), #1151 (#1044, #1145, #1152, #1161), #1169 (#1157, #1165), #1172 (#1159, #1167, #1171). The last four push runs on main are `success`. No image was built from these merges (not verified; the images in "State on 2026-12-11" are the last recorded).
- **Open PRs (three).** #1177 (ready, closes #1175; CI nearly done when read). #1173 (draft, closes #1153): a real-Helm run on kind found Helm 4's server-side-apply conflict with the script's own creates; fix `9f37d724` is pushed; the harness's check for the hook Jobs was corrected with the owner's approval and run4 is running (0 `FAIL` up to step 5 when read); a Codex review is running (not verified). #1128 (draft, head `05735b0f`, CI green): an Opus agent is merging main and applying decisions 58 and 59 locally; nothing is pushed; the kind run that proves #1126 has not happened.
- **In progress, no PR:** #1180 (Opus); #1156 with #1183 (Opus). #1180 and #1183 have no work tag: tag them.
- **#1126 (High) is open.** #1158 delivered the cuts and load shedding; the issue closes only when the kind run at one pod's share passes (decisions 58, 59).
- **CRC is up** (since 2026-12-17; health check passed). **Argo CD Core was installed on 2026-12-19** in `cmapi-argocd`, without `--environment`: no AppProject or ApplicationSet, nothing synced. It waits for the owner's read-only deploy key and two answers (proof namespace `abc-argoproof-dev`; adopt the `cmap-live-*` folders). Log `workbench/cmapi/argocd-install-crc-20261219.log`; 39 receipts in `~/.local/state/cmapi/receipts/argocd-crc`; remove with `argocd-bootstrap.py --target crc rollback --yes`.
- **Stories: 15 of 17 closed.** #16 needs #92's load proof, one fired alert and the fleet-dependencies picture on CRC, and the owner's approval. #28 needs #92's proof, Argo CD synced on CRC (the deploy key and two answers), the v1 freeze, the final walk and the owner's approval.
- **Decisions 58 and 59** (`workbench/cmapi/decisions/2026-12-01-owner-answers.md`): 58, the budgets hold per pod in prod's shape, cost cut first, overload shed with a 503; 59, the kind proof spreads the four page scenarios 0/300/600/900 ms apart.
- **Filed 2026-12-18 and 19:** #1152 to #1184 (the issues among them). Open Mediums: #1153, #1156, #1174, #1175, #1180, #1183. The rest are Low and in the Backlog. The tracker lists each.
- **Lessons.** A stub client cannot show a real Helm or API-server conflict (483 stub cases passed; real Helm 4 failed). An export for Codex must include the targets of symlinks (`examples/` links into `cmapi/`) and lie where its sandbox can write (the second from the coordinator's brief, not verified). A closing keyword inside "does not close" or "closes it once" still closes: #1126 was closed by #1158 and reopened.
- **Before migration 0021 reaches a real instance**, measure the write pause on a production-sized copy (#1122).

**What a new session does first.**
1. Read `CLAUDE.md` and this section. `git fetch origin`; check `git log origin/main -1` against `2b0b32a4` (#1177 may have merged); `gh pr list --state open` (expect #1177, #1173, #1128).
2. Read `gh pr view 1177`, then `notes-1173-kind/run4.log` (`grep -c '  FAIL'`; its last lines say `rc=`) and ask whether the Codex review of #1173 finished. Check the local branch of #1128 before touching it.
3. `crc status` before any CRC step; do not export `KUBECONFIG` to CRC's file. Name a unique outputs folder in every brief; run long jobs in the background and wait for the notification.

**Next, in order (the coordinator's plan; not an owner decision).**
1. Land #1177. Finish #1128's changes (decisions 58 and 59), run the kind load run at one pod's share, then the full profile, mutants M1 to M3 and reviews; land #1128 and close #1126 when the run passes.
2. #1173: a second reviewer rules on Codex's ten findings; fix; run the kind harness again; land it.
3. #1180, #1156 and #1183: PRs, reviews, merge.
4. #1148 and #1174 (Medium); then the Low batches.
5. The owner's deploy key and two answers; then `--environment crc` and the Argo CD walk (#28), #16's alert and picture, the v1 freeze and the final walk.
6. Migration 0021's write pause (#1122).


## State on 2026-12-17 (superseded by the section above)

The documentation drafter (Sonnet 5.5) wrote this section from `gh` and `git` on origin/main (read-only), the run records in `workbench/cmapi/out-92-pr3/`, the owner's decisions file and the 2026-12-17 comments on the issues; the coordinator checks it. The tables, the run list and the issue list are in the build tracker's section "Current: 2026-12-17". The sections below are history; this section wins where they differ.

- **`main`** is `c2d8bb98` (PR #1142, merged 2026-12-11T20:44:19Z). Nothing has merged since 2026-12-11. Merged after #1127: #1131 (`5e94694e`, 2026-12-11T16:28:04Z), #1143 (`aa638f59`, 17:42:01Z, closes #1132 to #1137), #1142 (`c2d8bb98`, 20:44:19Z). The images are those of #1127 (`df0f83fc`) in the section "State on 2026-12-11"; no image was built since.
- **Open PR: draft #1128** (`test/92-run`, head `8736eb3b`). Its CI (run 48873990185) fails in `service-shard (1)` (two `test_doc_citations.py` tests; `docs/14-authorization.md:327` cites `checks.py` and now fits two files), `service-shard (2)` (`deploy/loadtest/probe.sh is 100644`, not executable) and `service` (follows from the shards). Not triaged yet. It carries the fixes for #1129 (`dca6d304`), #1130 (`d6ce38bd`), #1146 (`20a56b13`) and #1147 (`b63b75e0`, `8736eb3b`).
- **#92 on kind.** Run `issue-1146.DiuIbc` (2026-12-11, 16:29 CST, with `20a56b13`): `/livez` 600 of 600 samples, 0 restarts, while `/readyz` timed out 532 times and every read route sat at p95 of about 10,000 ms. The run aborted in P2 on an HTTP 502, as did kpi4 and kpi5. So #1127 (#1125) is proven on kind, and #1126 (High) stays open: one API pod with 1 CPU misses the p95 budgets. It needs a capacity decision before the full profile, the mutants M1 to M3 and the reviews. No kpi run has a verdict other than `aborted`.
- **Open defects filed 2026-12-11:** #1129 (medium), #1130 (high), #1146 (high), #1147 (high), #1148 (medium) under #92; #1140 (medium, parent #15) and #1144 (medium, parent #25); #1145 (label `sev:low`, parent #28, security-relevant: to be reproduced); #1138, #1139 and #1141 (low, Backlog). Closed: #1132 to #1137 (medium) by #1143.
- **Stories: 15 of 17 closed.** #16 needs the #92 load proof, one fired alert and the fleet-dependencies picture on CRC, and the owner's approval. #28 needs the #92 proof, Argo CD on CRC (the owner's read-only deploy key on `cmapi-cluster-configs` and two answers: the proof namespace `abc-argoproof-dev` and adopting the `cmap-live-*` folders), the v1 freeze, the final walk and the owner's approval.
- **CRC.** Off by decision 56 until 2026-12-17, when the owner asked to turn it on. After the Mac's reboot `crc status` printed `level=error msg="crc does not seem to be setup correctly, have you run 'crc setup'?"`: the launchd agent `com.redhat.crc.daemon` was not loaded. `launchctl bootstrap user/501 ~/Library/LaunchAgents/com.redhat.crc.daemon.plist` loads it (the `gui/` domain fails: the plist is `Background`-only). `crc start` ran with `KUBECONFIG` unset; the health check against `out-92-pr3/crc-before-stop2.txt` **passed** at about 06:05Z on 2026-12-18 (12 minutes after `crc start` exited 0): node Ready; all pods, counted as the snapshot counted them (running and Completed), equal: cmapi 4 (all ready), keycloak 9 (5 running, 4 Completed; `keycloak-0` restarted while `postgres-0` came up), ldap-testing 3, inkcast-prod 2, inkcast-staging 1, inkcast-seaweedfs 1 (Completed jobs only: inkcast's Deployments are at 0 replicas with CronJobs suspended since the coordinator's scale-down of 2026-11-26, `workbench/cmapi/scale-down-inkcast-restore-20261126T143524Z.sh`); no pod not ready. The Podman machine is 4 CPUs, 8GiB (`podman machine list`). The Mac cleanup of 2026-12-11 took free space from 8.2 GiB to 74 GiB (`cleanup-2026-12-11/README.md`).
- **Owner decisions 53 to 57** (`workbench/cmapi/decisions/2026-12-01-owner-answers.md`). 53: "Pause cmapi-test during runs (Recommended)". 54: "I give you the freedom permission to nanage this macbook 100% . It is a dev macbook" (CRC and its shared services excluded). 55: "Pause CRC for one run (Recommended)" (one run only). 56: "Should we turn off crc for now so that the macbook ran rest", then "I.e by running crc stop". 57 (2026-12-17): "i think we are using houston mayday and opus 5.5 for coding as well and then update codex usage to be gpt 6.3 astra now", then "hosuton mayday should use a combination of gpt 6.3 astra and opus 5.5": Codex gpt-6.3-astra and Opus 5.5 both write code and the PR says which; the reviewer is the other model (the coordinator's reading of "a combination"); reviewer 2 is a separate task of either model; xhigh across layers, security or design, high in one layer. Amended the same day: "pls use fable for complex stuff" (Fable 5.2 writes complex work, Codex gpt-6.3-astra reviews it) and "pls avoid comoplicated logic that humans cannot underdtand". `CLAUDE.md`, "Who does what", is updated in this records PR.
- **In flight:** #1051 and #1044 (Medium, security), each written by Fable 5.2 on its own branch (`fix/1051-prune-uid`, `fix/1044-rollback-receipts`), to be reviewed by Codex gpt-6.3-astra.
- **Before migration 0021 reaches a real instance**, measure the write pause on a production-sized copy (#1122).

**What a new session does first.**
1. Read `CLAUDE.md` and this section; `git fetch origin`; check `git log origin/main -1` against `c2d8bb98`; `gh pr list --state open` (expect draft #1128 only).
2. Read `crc status` first. If it prints the setup error, the daemon is not loaded: run the `launchctl bootstrap user/...` line above. After any `crc start`, run decision 56's health check against the before-snapshot.
3. Name a unique outputs folder in every brief; run long jobs in the background and wait for the notification.

**Next, in order (the coordinator's plan; not an owner decision).**
1. Land #1051 and #1044 after their reviews. Fix #1128's CI failures: `chmod +x deploy/loadtest/probe.sh` and a full path for `checks.py` at `docs/14-authorization.md:327`.
2. #1126's capacity decision: research, then ask the owner.
3. The full kpi profile, mutants M1 to M3 and the reviews; land #1128 (closes #1129, #1130, #1146, #1147).
4. #1148; then the Mediums #1140 and #1144; verify #1145 (security).
5. On CRC (started 2026-12-17): #16's alert and picture and #28's Argo CD walk (the owner's deploy key and two answers); then the v1 freeze and the final walk.
6. Measure migration 0021's write pause before any real instance (#1122).


## State on 2026-12-11 (superseded by the section above)

- **Main and images.** Resume at `df0f83fc` (#1127). The images are `ghcr.io/ephico2real2/cmapi@sha256:30d03320b8a8b0910100f131904b8919c698106115de0b7871c26162fda46365` and `ghcr.io/ephico2real2/cmapi-portal@sha256:fa994a1a2ff73c34d706f05174cab277e7831d38a97c51c1664c0d691b1e2412`. On its Mac, the coordinator verified SLSA v1 provenance for both images from `df0f83fc` on main with `gh attestation verify --repo ephico2real2/cmapi`. Attempts 1 to 5 of CI run 48760263600 failed at attestation with `error creating tlog entry - (500)` during Sigstore’s Rekor incident on 2026-12-11. Attempt 6 published both images. #1124's kind stack is on main. The run harness (#1128) is still a draft.
- **Next kind run (#92).** #1125 reopened after kpi5. Its sampler stopped before the measured window and the abort lost the pod’s restart evidence (#1129). On the same images, kpi6 measured node saturation on the 5 GiB VM. Neither run settles liveness under load. The VM now has 4 CPUs and 8 GiB. Main's stack check still requires 4 CPUs and 5120 MiB; draft #1128 changes it at `d6ce38bd` (every load-stack container has a memory limit, a preflight refuses a stack that does not fit, and the design machine is 4 CPUs and 8192 MiB), and a live proof run is queued for when no other test suite is running. Use the same images, retain probe and restart evidence even on abort, and require node load well below the CPU count throughout the measured window. #1126 remains open for latency. The full profile, three mutant checks and independent reviews remain.
- **Dev Mac.** Pause the other kind node for the run and restart it afterwards (decision 53). Decision 54 gives the coordinator management of the Mac and Podman VM, now 4 CPUs and 8 GiB. The CRC guard stop and shared-service restart restrictions still apply.
- **v1 stories (#13–#29): 15 of 17 closed.** #16 still needs the fleet-dependencies dashboard picture, one fired alert on CRC and the #92 load proof against the 21-KPI catalog. #28 needs Argo CD on CRC (the owner's read-only deploy key and answers on the proof namespace and adoption), #92, the v1 freeze, the final walk and owner approval (#16, #28, decisions 32 and 46).
- **Before migration 0021 reaches a real instance**, measure the write pause on a production-sized copy (#1122). Codex implements and independently reviews each step (decision 52, #1123).

## State on 2026-12-10 (evening, superseded)

The documentation drafter (Sonnet 5.5) wrote this section from `gh` and `git` on origin/main (read-only), the PR bodies, the owner's decisions file and `workbench/cmapi/design-92/ARBITRATION.md`; the coordinator checks it. The table and the lessons are in the build tracker's section "Current: 2026-12-10, evening". The sections below are history; this section wins where they differ.

- **`main`** is `fc8d0483` (PR #1122, 2026-12-11T02:00:32Z). Five PRs merged after #1108, in order: #1114 (`bde16440`, closes #1110 and #1112), #1117 (`49540f9e`, closes #1111 and #266), #1120 (`eb7bbcc0`, closes #1115), #1119 (`d139d692`, #92 PR 1: the stand-in, seeding and oracle), #1122 (`fc8d0483`, closes #1118 and #1116, adds migration 0021). Codex wrote #1120 and #1122 and reviewed all five; Opus wrote #1114, #1117 and #1119 (from the coordinator's brief).
- **Migration 0021 caution:** before it reaches a real instance, measure its write pause on a copy of production size (PR #1122's body): both indexes build in one transaction and a writer to `change_requests` can wait until the commit.
- **Roles now (decision 52):** Codex gpt-6.2-astra writes all code and does all reviews, at xhigh across layers, security or design and at high in one layer; the coordinator (Opus, high) runs what the sandbox cannot and arbitrates. See `CLAUDE.md`, "Who does what".
- **#92:** decisions 47 to 50 and the arbitration in `workbench/cmapi/design-92/ARBITRATION.md`; PR 1 merged; **PR 2, the kind stack, is in progress with Codex** (no PR open yet; the job's state was not verified).
- **Stories: 15 of 17 closed.** Open: #16 (the fleet-dependencies picture, #92) and #28 (Argo CD on CRC, which waits for the owner's deploy key and two answers; #92; the v1 freeze; the final walk).
- **Defects:** #1104, #1106, #1107, #1113 and #1121 filed today, all `sev:low` and Backlog; #1094 parked by the owner. #1110 (high), #1111 (medium), #1115 and #1118 (high) and #1116 (medium) are closed.
- **CRC:** unchanged since the section below: run 50c's guard stop file still stands.
- **Lessons:** a `pgrep -f` queue matches its own command line; a Codex agent that returns before its detached job finishes needs a watcher.

**What a new session does first.** Read `CLAUDE.md` and this section; `git fetch origin`; check `git log origin/main -1` against `fc8d0483`; `gh pr list --state open`. Do not touch CRC while its stop file stands.

**Next, in order.** (1) #92 PR 2, then PRs 3 and 4. (2) The deploy key and two answers for #28. (3) #16's picture and alert. (4) The write-pause measurement for migration 0021.


**Roles (decision 52).** Codex gpt-6.2-astra writes all the code and does all the reviews. It runs at xhigh for work across layers, security or design, and at high for work in one layer. Each review is a separate Codex task, never the author's. Decision 38's separate Opus validation is replaced: the coordinator runs every test that needs the database, git, gh or a cluster, checks each verdict against data, and lands. A Codex agent that returns before its detached job ends needs a watcher on the job's state file.

## State on 2026-12-10 (superseded by the section above)

The documentation drafter (Sonnet 5.5) wrote this section from `gh` and `git` on origin/main (read-only), the PR bodies, `workbench/cmapi/ob1-run50/resume.md` and the owner's decisions file; the coordinator checks it. The tables, the issue list and the page links are in the build tracker's section "Current: 2026-12-10". The sections below are history; this section wins where they differ.

- **`main`** is `2cfbff58` (PR #1108, 2026-12-10T13:12:04Z). Five PRs merged, in order: #1096 (`50a53ac8`, 2026-12-09T23:53Z), #1097 (`7ad75761`), #1100 (`69f1696f`), #1105 (`33e0bef1`), #1108 (`2cfbff58`).
- **What they delivered:** CmapiWorkerNotLooping per pod (#1069); the three instance gauges read by the worker (#1075, #1070); `apply-in-order.sh`'s handover of the field manager (#1099); the token issuer's binding on every access write (#1103); the docs as built (#1093), drafted by Codex gpt-6.2-astra and validated by an Opus non-author.
- **Stories: 15 of 17 closed.** #26 closed 2026-12-10 with CRC run 50c's proof; #24 has its live token record (comment, 2026-12-10). Open: #16 (the fleet-dependencies picture, one fired alert, load test #92) and #28 (Argo CD on CRC, #92, the v1 freeze, the final walk).
- **CRC run 50:** 50a deployed `87d390b6`; 50b stopped at step 7 (#1099); 50c deployed `69f1696f`, proved #26 criterion 3 and one live #24 token, using the Actions read the owner added to the token `cmapi-crc` (decision 42). **50c's guard stop at 09:29:48Z** (inkcast-prod did not answer for 10 s during the Chrome picture of fleet-dependencies) **stays in place**: `wt50-deploy/deploy/rendered/wave1-run/stop`. Clear it only as docs/13 l.667 says, on the owner's go, when a CRC step needs it.
- **Owner decisions 42 to 46** (`workbench/cmapi/decisions/2026-12-01-owner-answers.md`): 42 the token's Actions read and Commit statuses; 43 resume run 50; 44 cmapi checks none of the bot's permissions (#1094 parked in the Backlog); 45 resume after step 7's stop; 46 "go ahead" on the remaining work, starting with #92's design.
- **Issues filed 2026-12-10:** #1093, #1094, #1098, #1099, #1101 to #1104, #1106, #1107. Closed: #1093, #1099 (high), #1103 (medium). The rest are low and in the Backlog.
- **Rendered pages** (register: `workbench/cmapi/pages/REGISTRY.md`; v4, built from main `2cfbff58`, light only). Technical Design v2: https://claude.ai/artifact/UkAvqRh3hNkX3to6v3objb. Design and Architecture: https://claude.ai/artifact/JtiRpnGJYwyXViBHRFfzrq. Usage from Thanos: https://claude.ai/artifact/NJeNjAMqos6nGVgMFkBhpd. Links go in records only, never in a docs file.
- **#92's design step** started on 2026-12-10: two designs, Opus and Codex, run on kind with seeded data. **Open owner question** (from the coordinator's brief; not in `gh` or `git`): moving host CI reporting into the config repository's CI file, so that cmapi reads plain commit statuses. **Open owner actions** from 12-09 still stand: the read-only deploy key on `cmapi-cluster-configs`; the proof namespace `abc-argoproof-dev` and whether Argo CD adopts the `cmap-live-*` folders.

**What a new session does first.**

1. Read `CLAUDE.md`, this section and the tracker's "Current: 2026-12-10".
2. `git fetch origin`; check `git log origin/main -1` against `2cfbff58`; `gh pr list --state open`; `gh run list --branch main --limit 3`.
3. Follow `feature-push/RULES.md`. Validate every Codex-written line with a non-author Opus 5.5 at `xhigh` before it lands (decision 38). Do not touch CRC while its stop file stands.

**Next, in order.** (1) Arbitrate #92's two designs and run it on kind. (2) The deploy key and two answers for #28. (3) #16's picture and alert once CRC's stop is cleared. (4) Redraw the stale figures with /visual, light only.

## State on 2026-12-09 (evening) (superseded by the section above)

The documentation drafter (Sonnet 5.5) wrote this section from `gh` (read-only), `git` on origin/main, the PR bodies and the owner's decisions file; the coordinator checks it. Details, the issue table and the page links are in the build tracker's section "Current: 2026-12-09 (evening)". The sections below are history; this section wins where they differ.

- **`main`** is `87d390b6` (PR #1079, 2026-12-09T18:07:29Z). Eight PRs merged on 2026-12-09, in order: #1054 (`9c56b4c7`), #1038 (`27664abc`), #1073 (`f166beb3`), #1047 (`505ba802`), #1066 (`e28b646d`), #1092 (`c3c5544c`), #1078 (`8d69d851`), #1079 (`87d390b6`). The last four push runs on main are `success`.
- **What they delivered:** all-or-nothing apply and the YAML reader (#1048); the token issuer import (#895); the CmapiWorkerBacklog alert (#1065); the cluster-onboard smoke test, shipped switched off, with its merge deadlock fixed (#765); the eight Perses dashboards (#16); docs/01, 02 and 21 as built (#1091); the CI service job in 6 shards, about 11 minutes against a median of 47 (#1074); Argo CD Core 3.5.9 on kind with the narrowed controller role (Part of #64, #65).
- **#64 was closed by mistake** by #1079's description ("does not close #64" was read as a closing keyword). It is reopened; its criteria are on CRC. #65 and #84 are open.
- **Stories: 13 of 17 closed.** Open: #24 and #26 (CRC run 50: a token issuance, the smoke test enabled); #16 (dashboards deployed on CRC, an alert fired on CRC, load test #92); #28 (Argo CD on CRC, load test #92, v1 freeze, final walk).
- **Owner decisions 40 and 41** (`workbench/cmapi/decisions/2026-12-01-owner-answers.md`): 40 authorizes Argo CD's cluster-wide objects on CRC, exactly those listed there, installed by `deploy/argocd-bootstrap.py install --environment crc`; 41 says the owner adds a read-only deploy key, loaded with `repo-credential --key-file`.
- **Rendered pages** (register: `workbench/cmapi/pages/REGISTRY.md`; built from main `c3c5544c`, light only). Technical Design v2: https://claude.ai/artifact/UkAvqRh3hNkX3to6v3objb. Design and Architecture: https://claude.ai/artifact/JtiRpnGJYwyXViBHRFfzrq. Usage from Thanos: https://claude.ai/artifact/NJeNjAMqos6nGVgMFkBhpd. Links go in records only, never in a docs file.
- **Issues filed 2026-12-09:** #1061 to #1064, #1067 to #1072, #1074 to #1077, #1080 to #1083, #1086 to #1091 (24). Closed: #1074, #1076, #1087, #1091. Open mediums: #1069 and #1075. The rest are low or Backlog.

**Open owner actions.** (1) The read-only deploy key on `cmapi-cluster-configs`. (2) The Argo CD CRC proof namespace `abc-argoproof-dev`, and whether Argo CD adopts the existing `cmap-live-*` and `cmapi-live-*` folders. (3) Whether to cancel a PR's older CI runs on a new push (#1086). (4) Sharing the live Claude Docs of docs/01 and docs/02 with this account. (5) The re-run of the rollback's kind e2e without `rm -rf`. Items 2 to 5 are from the coordinator's brief, not verified against `gh` or `git`.

**What a new session does first.**

1. Read `CLAUDE.md`, this section and the tracker's "Current: 2026-12-09 (evening)".
2. `git fetch origin`; check `git log origin/main -1` against `87d390b6`; `gh pr list --state open`; `gh run list --branch main --limit 3`.
3. Follow `feature-push/RULES.md` as in the section below. Validate every Codex-written line with a non-author Opus 5.5 at `xhigh` before it lands (decision 38).

**Next, in order.** (1) Fix #1069 and #1075 (medium). (2) CRC run 50. (3) Redraw the stale figures (architecture, capacity-data-flow, observability-flow, thanos-usage) with /visual, light only. (4) The load test #92.

## State on 2026-12-08 (evening) (superseded by the section above)

The documentation drafter (Sonnet 5.5) wrote this section from `gh` (read-only), `git` on origin/main, the PR bodies, the owner's decisions file and `workbench/cmapi/ob1-run49/resume.md`; the coordinator checks it. Details and sources are in the build tracker's section "Current: 2026-12-08 (evening)". Anything the drafter could not read is marked "not verified". The sections below are history; this section wins where they differ.

- **`main`** is `854132b8` (PR #1040, merged 2026-12-09T00:26:45Z). Seventeen PRs merged since `baa43b73`: #1004, #1003, #1000, #1001, #1005, #1011, #1009, #1019, #1017, #1026, #1029, #1025, #1031, #1032, #1045, #1042, #1040. `REQUIRED_REVISION` is `"0020"` (migrations 0019 and 0020 are new since 2026-12-06); the contract has 112 operations.
- **CRC run 49 passed on 2026-12-08, at main `4ff330a3`.** It deployed main (migrations 0013 to 0018), applied the policy bundle (PR #35 in `cmapi-cluster-configs`, merge `c55475d8`), ran the realm sync (step 20) and the reader grants, and proved #15 (every read 200 with the right `clusterId`, on CRC and on kind) and #16 (`up` = 1 for both targets, 16 alerts inactive, `GET /api/v1/admin/kpi` 200 with 21 KPIs). CRC was stopped and started 15:21Z to 15:27Z under the owner's authorization. Not run: an alert fired on purpose, Argo CD, adoption, operations.
- **Main's CI:** 11 success and 3 failure in the last 14 push runs (`front-door` on #1011's merge, which is #1021 and is fixed; `portal-ui` on `7397db94` and `2d662b50`, cause not verified).
- **Stories:** 13 of 17 closed on 2026-12-08 (#15, #23, #25, #27 and #29 closed that day, decision 39). Open: #24 (waits for PR #1038), #26 (waits for PR #1047 and a CRC run of the operations), #16 and #28 (dashboards, Argo CD, load test, v1 freeze, final walk).

**What is open, and its next step.**

| Item | State | Next step |
|---|---|---|
| #1038 (closes #895; Part of #24) | Head `dd02f8d9`; `BLOCKED`, 5 jobs in progress. The token issuer's import for the CRC and kind baselines | Land it. Then #1044 (security, found in this PR): five more scripts leak Secret bodies under a verbose `oc` |
| #1047 (closes #765; Part of #26) | `DIRTY`. Ships with `operations.smokeTest.enabled: false` (owner decision 37). Per the coordinator, a merge-only deadlock between #1040's row lock and #1047's birth record was found by the Opus validation of the merge and fixed in the merge; regression test `test_smoke_birth_lock_1047.py` | Land it with the merge fix. Follow-ups: #1052, #1055 |
| #1054 (closes #1048) | Head `adb210fc`; `BLOCKED`; one job failing, 5 in progress | Read the failing job; land it. Follow-ups: #1056, #1057 |

**The owner's open items: none pending.** Decisions 34 to 37 are recorded in `workbench/cmapi/decisions/2026-12-01-owner-answers.md`: 34 MCP stories are not v1; 35 #27 and #29 criterion 2 close at launch on the tested mechanism; 36 the coordinator may run the remaining CRC proofs; 37 the smoke test ships switched off. The owner's rule of 2026-12-08, from the body of PR #1026: "review things with opus 5.5 xhigh for validating works built by codex"; the working rule is that a non-author Opus 5.5 at `xhigh` validates every Codex-written line before it lands. The decisions file has no entry with this text (not verified there).

**Landing tooling (workbench, not the repository; changed 2026-12-08).** Each landing now gets a fresh database, and `regen-and-test.sh` has a guard for the migration head in docs/16. `remerge.sh` refuses to commit symbolic links or `node_modules` (the cause of #1018).

**What a new session does first.**

1. Read `CLAUDE.md`, this section and the tracker's "Current: 2026-12-08 (evening)".
2. `git fetch origin`; check `git log origin/main -1` against `854132b8`; `gh pr list --state open` (expect #1038, #1047, #1054); `gh run list --branch main --limit 3`.
3. Land #1038, #1047 and #1054, each after a green CI on its own head; validate every Codex-written line with a non-author Opus 5.5 at `xhigh` first.
4. Follow `feature-push/RULES.md` as in the section below.

**Next, in order.** (1) CRC run 50: fire an alert for #16, a refused import for #15, the token issuer for #24, and the smoke test enabled for #26. (2) Implementers for #1044 and #1051 (both security). (3) The #16 and #28 dashboards, Argo CD (#64, #65, #84), the load test #92, the v1 freeze and the final walk. The order the coordinator chooses: not verified.

## State on 2026-12-06 (after 15:20Z) (superseded by the section above)

The documentation drafter (Sonnet 5.5) wrote this section from `gh` (read-only), `git` on origin/main, the PR bodies and review-record comments, the owner's decisions file and `workbench/cmapi/feature-push/RULES.md`; the coordinator checks it. Details, sources and the story table are in the build tracker's section "Current: 2026-12-06". Anything the drafter could not read is marked "not verified". The "Resume here" sections below are history; this section wins where they differ.

- **`main`** is `baa43b73` (PR #990, merged 2026-12-06T13:48:59Z). Seventeen PRs merged since #945: #959, #948, #936, #953, #978, #960, #979, #982, #964, #987, #985, #980, #988, #991, #994, #981, #990. `REQUIRED_REVISION` is still `"0018"`; the contract has 112 operations. Nothing built since 2026-12-01 has run on CRC or kind, as far as the PR bodies say (#991's body: not verified).
- **Main's CI is red on its last two pushes.** `d23fdac6` (#981): `service` failed on `test_policies_302.py::test_a_refusal_is_stored_with_the_username_only` (open issue #850 names this check; same cause: not verified). `baa43b73` (#990): `portal-ui` failed on check C-A of `portal-quotas.test.mjs`, which is #1002 (sev:medium, open). The 12 runs before them succeeded.
- **The portal is complete against the mockup.** All 12 mockup tabs are built (`TABS` in `cmapi-portal-ui/src/portal/PortalApp.tsx` lists 13, with Namespaces). One region stays `data-proposed`: #840 (waits for #915). Every portal result is against the stand-in API.
- **Stories:** 8 of 17 closed; #15, #16 and #23 to #29 are open. 21 of 30 criteria proven, 4 built-not-proven, 2 in flight (#27 criterion 3 in #1001, #29 criterion 3 in #1000), 3 not built (#16 criterion 1, #28 criteria 4 and 5). Eight of the nine stories need CRC for their last proof; #27 needs it in part. None may close without the owner's approval.

**What is open, and its next step.**

| Item | State | Next step |
|---|---|---|
| Fix for #1002 | Branch `fix/1002-ca-wait` is local only: `git ls-remote --heads origin fix/1002-ca-wait` returns nothing. Content not verified | **Land it first.** Push it, open the PR, wait for CI. It unblocks `portal-ui` on every branch |
| #1000 (closes #996; Part of #29; decision 30) | Head `c6c021db`; `BLOCKED`; only `portal-ui` is red (#1002). Reviewed by Fable 5.2 and Codex; C1 High, C2, C3, F1 Medium, F2 Low fixed | After the #1002 fix lands, merge main into the branch (`git merge origin/main`, no rebase, no force-push), wait for green, then land. Review of the head: not verified |
| #1001 (closes #997, #998, #236; Part of #27; decision 33) | Head `4d309162`; `CLEAN`; all jobs green. Reviewed by Codex and Opus 5.5; 2 Medium and 2 Low fixed | Land it (merge main in first if the #1002 fix lands before it) |

**The owner's open items: none pending.** Decisions 24 to 33 are recorded in `workbench/cmapi/decisions/2026-12-01-owner-answers.md` (28 superseded 25 to 27; 29 removed the RBAC findings; 30 opt-in automatic rnd and qa decreases; 31 #24 criterion 3 met; 32 21 KPIs; 33 email links open the request). The owner's approval to close any story is still needed and has not been asked.

**What a new session does first.**

1. Read `CLAUDE.md`, this section and the tracker's "Current: 2026-12-06".
2. `git fetch origin`; check `git log origin/main -1` against `baa43b73`; `gh pr list --state open` (expect #1000 and #1001, and the #1002 fix if pushed); `gh run list --branch main --limit 3`.
3. Land the #1002 fix, then #1000 and #1001, each after a green CI on its own head.
4. Follow `feature-push/RULES.md`: no force-push, no hook bypass, `portal.html` is generated (take main's copy and rebuild), run tests behind the shared gate, and after a merge run the portal test files the merge touched.

**Known follow-ups** (all filed; read from `gh`, 2026-12-06):

- #952 (low, Backlog): the live Claude Doc "Technical Design v2" lags docs/02. Mirrored live by the coordinator: #987's decision-29 sentences (rev 399) and #1001's #236 sentence (rev 400); the live docs/01 has #1001's email-link wording (rev 198) and #1000's answer to the rightsizing opt-in question (rev 199). Still missing from the live docs/02: #979's and #982's sentences and the whole delivery-modes section (#751, #988's 'Who writes in apply mode'); re-sync them together.
- #989 (low, Backlog): docs/13:301 lists too few deliverer verbs.
- #999 (low, Backlog): an opted-in decrease on a cluster with `writes: false` is never applied nor sent to the team; it matters once #1000 turns the loop on.
- #949 (medium, Backlog) and the rest of the Medium backlog: #882 and #917, #883, #891, #895, #915. The Low backlog: #951, #957, #962, #963, #965, #969, #972, #975, #977, #984.
- #850 (the flaky `test_policies_302` check) and #1002.

## Resume here: 2026-12-04, afternoon (after 17:31Z)

The drafter (Sonnet 5.5) wrote this section from `gh` (read-only), `git log origin/main`, the PR bodies and review-record comments, the issue bodies, `workbench/cmapi/feature-push/RULES.md` and `cmapi/contract/openapi.json`; the coordinator checks it. It adds to the 11:10Z section below, which is still true for everything this section does not change. Anything the drafter could not read is marked "not verified".

### 1. Where it stands

| Item | State |
|---|---|
| `main` | `64c12298` (PR #945, merged 2026-12-04T17:31:34Z). Four PRs merged since the records PR #928 (`041e059e`, 11:45:31Z): `git log --first-parent 041e059e..origin/main`. `REQUIRED_REVISION` is still `"0018"` (`cmapi/src/cmapi/core/db/__init__.py:87`): none of the four adds a migration, so main still needs **migrations 0013 to 0018** |
| CRC | Last recorded run is 48b on `0030e34` (2026-12-01). Not verified since. Nothing built after it has run on CRC |
| Stories | **8 of 17 closed** (unchanged; `gh issue view` of #13 to #29 gives 8 CLOSED, 9 OPEN). **None may close without the owner's approval and a proof comment** (CLAUDE.md) |
| Open PRs | **#936** (mockup round) and **#948** (#935). Both show `DIRTY` against main now (`gh pr list`) |
| The contract | `cmapi/contract/openapi.json` on origin/main has **112 operations**; the portal map says the mockup has no action for **80** of them (section 5). Both are unchanged since 11:10Z |

### 2. Merged since PR #928 (merge order; times are `mergedAt` from `gh`)

The check rollup of each shows successes and one skipped job. "Reviewers" is what the PR's own review-record comment says.

| PR | Merge commit, time | What it delivered | Reviewers |
|---|---|---|---|
| #919 (closes **#898**, sev:high; Part of #23) | `aca21b65`, 14:42Z | In `delivery.mode: apply` the worker may bind ServiceAccounts in managed namespaces (`cmapi.net/managed=true`) and nothing more: ClusterRole `cmapi-deliverer` and the ValidatingAdmissionPolicy `cmapi-deliverer-managed-only` admit a RoleBinding only if every subject is a ServiceAccount of the binding's own namespace and the role is a Role of that namespace, a ClusterRole that `access.yaml` allowlists (`access.clusterRoles`, default `view`, `edit`, `admin`) or `system:openshift:scc:<scc>` for an allowlisted SCC. `cluster-admin`, users, groups, other namespaces' ServiceAccounts and ClusterRoleBindings stay refused. `access.yaml` may not name cmapi's own ClusterRoles | Fable 5.2 (R1, one Low, fixed: `deliverer-policy-test.sh` now needs the `rbac` refusal for `cluster-admin` and `scc:privileged`) and Opus 5.5 (R2, F1 accepted, two hardening items ruled in). The coordinator's run: `test_deliverer_policy_script` 2, `test_review_g_chart` 49, `test_plain_manifests` 75 passed. Not run: kind locally, CRC |
| #947 (closes **#924**, medium; Part of #23) | `6915c1d3`, 15:39Z | Apply mode writes and prunes only the kinds cmapi writes. `WRITTEN_KINDS` (`core/render/manifests.py`) is built from the renderer's own tables; `_not_written` refuses any other kind with `kind-not-written` (409). `check_plan` checks every write and every removal before the first write, in both job paths (`jobs/apply.py`, `jobs/watch_sync.py`). Before: a Pod in a folder was applied, and a hand-written `pod.yaml` was deleted at the next change (PR body, measured on PostgreSQL) | Fable 5.2 (R1, two Low, fixed) and Opus 5.5 (R2, both accepted). Its measured recovery gap is filed as #949 |
| #946 (closes **#930**, medium; Part of #22) | `debc95a2`, 16:37Z | The Namespaces tab sends its labels-only change to `PATCH .../metadata` (`hooks.ts`), so the `team-metadata` auto-approval applies (owner decision 24, answer 3). Where `plugins.yaml` turns the metadata plugin off, the tab reads `GET /admin/plugins` and falls back to the namespace PATCH | Fable 5.2 (R1 only: one Medium regression, the fallback, and one Low, both fixed after the coordinator read the fix). Not run: installed Chrome, any cluster |
| #945 (closes **#923**, medium; Part of #23) | `64c12298`, 17:31Z | ServiceAccount routes re-check the replay's permission (`_write` passes it to `_replay`) and apply the unmapped-cluster read rule (`_read` calls `require_read`), reusing #908's helpers. 9 tests fail on main's router and pass at head | Fable 5.2 (R1, no findings) and Opus 5.5 (R2, no findings, probed on the head) |

### 3. What is open

| Item | State |
|---|---|
| **#948** (closes #935, sev:medium, security; Part of #23) | Open, not merged. Head `4391e749`; the rollup shows success and one skipped job; `DIRTY` against main. The drift read (`GET .../namespaces/{ns}/drift`) lists the namespace's live Roles and RoleBindings and reports each one Git does not hold (`core/plan_read.py` `unheld_rbac`; `core/access.py` `is_platform_binding` leaves out OpenShift's three per-namespace bindings). Reviewed by Fable 5.2 (R1, no findings) and Opus 5.5 (R2, one Low, fixed: `removal` is never true on an object Git does not hold, because a namespace admin can set `cmapi.net/managed`). The coordinator mirrored its two docs/02 edits into the live Claude Doc (#952). **It lands next** (not verified that it merged after this was written) |
| **#936** (mockup round, Part of #15, #25, #26, #27, #29; closes #932) | Head `999f9aa1`; CI green (success and one skipped job); `DIRTY` against main. **Waits for the owner's approval of the screens.** The screenshots are on its branch `mockup/live-reads-analysis-round` under `docs/reviews/2026-12-03-api-mockup-round/screenshots/` (72 files, `git ls-tree`). Fable R1 fixes are applied. Its counts (99 operations) are older than main's 112; whether the map needs a re-run after merging main is not verified |

### 4. Issues filed since #928 (read from `gh issue view`, 2026-12-04)

| # | State | Severity | What |
|---|---|---|---|
| #949 | open, Backlog | **medium** | Apply mode, merged path: after a refused write the request has no way out but a different change (`:retry` refused, the revert's own request fails with `kind-not-written`), so the cluster stays behind main. Measured by Fable 5.2 in the review of #947 |
| #950 | open, Backlog | low (an owner decision) | An adopted namespace's RoleBindings make its drift read "drift" for good since #948; record them at adoption? Raised by R2 of #948 |
| #951 | open, Backlog | low | `docs/02:2549` says the drift view uses the watch cache; the drift route reads live. Fix the live Claude Doc first, then the export |
| #952 | open, Backlog | low | The live Claude Doc "Technical Design v2" has fallen behind its export docs/02 (for example plugins/sync is "Specified" live, "Built (story #15)" in the export). The coordinator mirrored #948's two edits at rev 393 to 394 |

Closed by the four PRs: #898, #923, #924, #930. #935 closes when #948 merges. **The register's "must be 0" row is 0** (`issue-register.md` line 19, regenerated in this records PR with `bash scripts/issue-register.sh`: 648 issues, 9 milestones).

### 5. Portal map and the contract

`python3 -c "import json;d=json.load(open('cmapi/contract/openapi.json'));print(sum(1 for p in d['paths'].values() for m in p if m in ('get','put','post','delete','patch','head','options')))"` on origin/main (`64c12298`) prints **112**. `docs/diagrams/portal-architecture/README.md` line 147 says "The mockup has no action for these 80 operations", and line 5 says 112. `test_portal_map.py` holds both to the contract.

### 6. Tooling lessons (`workbench/cmapi/feature-push/RULES.md`)

- **2026-12-04 addendum, quoted:** "(#919): after applying a reviewer's fix that edits code a doc cites, run `scripts/doc-citations.py --relocate` and `test_doc_citations.py` before pushing. #919's fix added 8 lines to core/access.py; CI's 43-minute service job failed on that one test (4428 passed). merge-on-green re-runs a failed job once, which cannot help with a real failure."
- **Never edit a script while a run of it is live** (the coordinator's lesson). Not verified: `RULES.md` holds only the one 2026-12-04 addendum above, so the drafter could not quote this one.

### 7. Next, in order (from the coordinator)

a. Land #948 (closes #935); merge main into it first (`DIRTY`).
b. The Medium backlog: #949, #882 and #917, #883, #891, #895, #915. Each is a fix-defect with a failing test first.
c. Then #952: diff the live doc against docs/02 and bring the live doc up to date.
d. Owner: approve or change the #936 screens. Story closes need the owner's approval and a proof comment; **CRC has not run any of this**.

## Resume here: 2026-12-04, 11:10Z (superseded by the section above)

The drafter (Sonnet 5.5) wrote this section from `gh` (read-only), `git log origin/main`, the PR bodies, `workbench/cmapi/decisions/2026-12-01-owner-answers.md` (decisions 22 to 24), `workbench/cmapi/localci/` and the portal map; the coordinator checks it. It adds to the 2026-12-03 section below, which is still true for everything it says that this section does not change. Anything the drafter could not read is marked "not verified".

### 1. Where it stands

| Item | State |
|---|---|
| `main` | `06568806` (PR #943, merged 2026-12-04T11:03:20Z). Seven PRs merged since the 2026-12-03 section (`git log b8228655..origin/main --first-parent`). `REQUIRED_REVISION` is `"0018"` (`cmapi/src/cmapi/core/db/__init__.py:87`): main needs **migrations 0013 to 0018** (0018 `component_samples` and `kpi_exports`, #909) |
| CRC | Last recorded run is 48b on `0030e34` (2026-12-01). Not verified since. Nothing built after it has run on CRC |
| Working mode | Owner decision 23 (2026-12-03): Opus 5.5 at xhigh builds, Fable reviews. It lifts "Codex builds" of houston mayday for those streams |
| Stories | **8 of 17 closed** (unchanged; read from `gh`: #13, #14, #17, #18, #19, #20, #21, #22 closed, #15, #16, #23 to #29 open). **None may close without the owner's approval and a proof comment** (CLAUDE.md) |
| Open PRs | **#936** (mockup round, below), **#919** (#898; `UNKNOWN` merge state, last updated 2026-12-02), **#928** (these records) |
| The contract | `cmapi/contract/openapi.json` on main has **112 operations**; the portal map says the mockup has no action for **80** of them (below) |

### 2. Merged since the 2026-12-03 section (merge order; times are `mergedAt` from `gh`)

The check rollup of each shows 11 successes and 1 skipped job.

| PR | Merge commit, time | What it delivered |
|---|---|---|
| #929 (closes #926) | `bc4ecc5c`, 12-03 17:13Z | The `charts` job installs a PR's own images on kind: `images-pr` exports both images as an artifact `pr-images`, `charts` loads them with `kind load image-archive` and refers to them by digest. A push keeps the GHCR lookup. Unblocked #901 |
| #909 (Part of #27; closes #147, #311, #304, #889) | `53725c25`, 12-03 18:15Z | Reports (`/reports/namespaces`, `quota-efficiency`, `unmanaged-namespaces`, `kpis`), the monthly KPI export job, `GET /admin/kpi`, `GET /requests?decidedSince=`, the portal's KPIs tab and "Recently decided" card. Migration renumbered to **0018**. #889 fixed here |
| #939 (closes #927, #940; Part of #23) | `a0bf3758`, 12-04 06:48Z | The front-door Swagger UI check opens one tag at a time, each step under a limit from its operations. Before: every operation at once timed out at 300 s with 108 operations (CI run 47124249974) |
| #922 (closes #150; Part of #840, #18, #19, #20) | `f4350c7c`, 12-04 07:54Z | The portal actions: Cancel, Retry, Revert, Confirm prune, Delete namespace; the event labels; the rebuilt request's card. One `data-proposed="840"` marker stays, for #915 |
| #901 (Part of #23) | `85270eb9`, 12-04 08:48Z | ServiceAccount routes: `serviceaccounts`, `sa-grants`, `scc-grants` and `metadata` plugins, `access.yaml` allowlists, approval facts `serviceAccount`, `clusterRoles`, `roleKind`, `scc` |
| #934 (Part of #23, #24; closes #920) | `86f46d95`, 12-04 10:09Z | The portal's Service accounts card: list, create, role and SCC grants, removals, delete, Issue token |
| #943 (closes #942) | `06568806`, 12-04 11:03Z | One true row and one current citation where merges kept both sides (docs/08, 14, 15, 16, 21); docs/14's citations 274 before, 124 after (PR body) |

### 3. What is open

| Item | State |
|---|---|
| **#936** (mockup round, Part of #15, #25, #26, #27, #29; closes #932) | Head `999f9aa1`. CI green on the head (11 successes, 1 skipped). The PR body says 75 of 99 operations had no mockup action, and 7 have none after it, so 92 got a proposed screen; three new tabs (Clusters, Access, Admin). Fable R1 fixes are applied (commit "#936 review fixes (Fable R1)"). **It waits for the owner's approval of the screens** (the four layout questions are answered: decision 24). `gh` shows it **`DIRTY`** against main now: main has moved by seven PRs and the PR's counts (99 operations) are older than main's 112. Not verified: whether the counts and the map need a re-run after the merge of main |
| **#919** (#898) | Not merged. Needs a review (RBAC and admission code: both reviewers). #898 stays open, sev:high |
| Fixes in progress (Opus builders, **no PR yet**; not verified on GitHub, from the coordinator's note) | #923 (SA routes: replay permission and unmapped-cluster read rule), **#935 (security)**, #924 (apply scope), #930 (labels-only change goes through the PATCH, so `team-metadata` auto-approval never applies in the portal) |

**Portal map and the contract.** `python3 -c` over `cmapi/contract/openapi.json` on origin/main (`sum(1 for p in d['paths'].values() for m in p if m in ('get','put','post','delete','patch','head','options'))`) gives **112**. `docs/diagrams/portal-architecture/README.md` line 5 says 112, and its section "Built endpoints that no mockup action calls" (line 147) says **80**. Both are the file's own words on main; the test `test_portal_map.py` holds them to the contract.

### 4. Issues filed since #926 (read from `gh issue view`, 2026-12-04)

| # | State | Severity | What |
|---|---|---|---|
| #930 | open, no work tag | medium | The Namespaces tab's labels-only change goes through the namespace PATCH, so the team-metadata auto-approval never applies in the portal |
| #931 | open, Backlog | low | docs/03 names `POST /api/v1/analysis/recommendations/{id}:apply`; the built route is `.../namespaces/{ns}/recommendations/{rid}:apply` |
| #932 | open (fixed in #936) | low | The portal map had no rows for the #150/#840 and #23/#24 rounds |
| #933 | open, Backlog | low | front-door test: the Swagger UI width checks read 14 of 224 schema rows (Swagger UI virtualizes past 100) |
| #935 | open, no work tag | medium, security | The drift read does not report Roles and RoleBindings made outside Git, which the approved admin-grant risk says it does |
| #937 | open, Backlog | low | `front-door-test.py`: a Homebrew nginx fails `nginx -t` (`mime.types` is looked for at `prefix/conf`) |
| #938 | open, Backlog | low | The portal check "310 Quotas at 1440 and 390 px" fails in installed Chrome 158 (screenshot protocol error), also on unchanged code |
| #940 | **closed** 12-04T06:48Z (fixed in #939) | medium | front-door test: "Swagger UI renders the operations" counts `.opblock > 10`, which fails once Swagger UI virtualizes at 150 rows |
| #941 | open, Backlog | low | Mockup: older accessibility patterns (tablebox not focusable, h1 to h3, empty th, focus to body after a confirmation) and the cluster-onboard sample's `propose-registry` step |
| #942 | **closed** 12-04T11:03Z (fixed in #943) | medium | docs/08 and docs/14 on main kept both sides' rows and citations after merges |
| #944 | open, Backlog | low | The KPI placement-accuracy says the 30-day placement backtest is not built, but `jobs/placement_backtest.py` exists (#29) |

Also closed since: **#926** (12-03T17:13:46Z, by #929) and **#927** (12-04T06:48:22Z, by #939). #923 and #924 (medium, Backlog) are the fixes in progress. **The register's "must be 0" row is 10** (regenerated 2026-12-04T11:06Z): #882, #883, #891, #895, #898, #915, #917, #930, #932, #935 have no work tag. The coordinator tags them (the drafter does not change GitHub).

### 5. Owner decisions 22 to 24

The full text is in `workbench/cmapi/decisions/2026-12-01-owner-answers.md`.
- **22 (2026-12-03): "Use local ci if github ci slow."** Run every job local CI can run (`localci/run-pr.sh`) and the `charts` job's static steps locally. The image jobs need images, which the Mac must not build: read their failed step from the GitHub API.
- **23 (2026-12-03, after the account switch): "opus 5.5 xhigh to build them in one go and then use fable to review it."** Opus 5.5 at xhigh builds the portal Service accounts card (#23, #24), the mockup round for the built operations with no screen, and #927. Fable reviews each, and #922 and #929.
- **24 (2026-12-03): the four layout questions of #936, each answered with the recommended option.** (1) Three new tabs: Clusters, Access, Admin. (2) The Quotas detail's recommendation card (Apply, Dismiss with the API's plan and evidence) replaces "Use this size". (3) Labels and annotations are read-only in the Quotas detail; the Namespaces tab is the one editor (#930 moves its labels-only change to PATCH `.../metadata`); `PUT .../quota`, `PATCH`/`PUT .../metadata` and `GET .../approval-status` stay for API clients and CI. (4) The Admin tab is shown to everyone with `clusters:read`, and each card and action is gated by its own permission. The mockup stays light-only (its contract). The mockup PR still needs its review and the owner's approval of the screens before the portal is built.

### 6. Tooling lessons (`workbench/cmapi/localci/`; read from the scripts)

- **`land.sh`** stops (rc 10) after Codex resolves a conflict and saves a combined diff to `resolve-<pr>.diff`. The coordinator reads it, then runs `land.sh` again. Its brief asks for **one true row** where both sides changed a row, never two copies. Cause: #901's landing kept both sides of docs rows (#942, fixed in #943).
- **`merge-on-green.sh`** stops (exit 3) when a PR turns `DIRTY` after CI, as it already did when it was `DIRTY` before CI. It then does not merge and does not clean up.
- **`regen-and-test.sh`** regenerates the portal's event labels (`node scripts/event-labels.mjs`) and sets the portal map's "no action for these N operations" count from the contract.
- **`scripts/doc-citations.py --write`** no longer replaces a recorded text without `--accept DOC:LINE` (#943); an accepted place with no changed citation also stops the write.

### 7. Next, in order

a. Owner: approve or change the #936 screens. Then merge main into #936 (`DIRTY`) and re-run its checks.
b. Fix #935 (security, medium) and #923; then #924 and #930. Each is a fix-defect with a failing test first.
c. Review and land #919; then #898 closes.
d. Tag the ten issues with no work tag.
e. Story closes need the owner's approval, each with a proof comment. Stories whose last open PRs merged today (#23, #24 portal card) still need the CRC proof: **CRC has not run any of this** (run 49 and after).

## Resume here: 2026-12-03, 15:00Z (superseded by the section above)

The drafter (Sonnet 5.5) wrote this section from `gh` (read-only), `git log origin/main`, the PR bodies, `workbench/decisions/2026-12-01-owner-answers.md` (decisions 13 to 22), `workbench/localci/` and `workbench/feature-push/RULES.md`. It supersedes the 2026-12-02 11:45Z section below. Every path under `workbench/` is `/Users/olasumbo/gitRepos/workbench/cmapi/`. Every number is from a PR, an issue or git; what could not be read is marked "not verified".

### 1. Where it stands

| Item | State |
|---|---|
| `main` | `b8228655` (PR #900, merged 2026-12-03T13:11:43Z). Since the last records PR (#862, merged 2026-12-02T12:10Z) **15 PRs** have merged (`git log 82d25b7f..origin/main --first-parent`); the list is in the tracker. Main needs **migrations 0013 to 0017** (0016 `recommendations_and_capacity_reports`, #910; 0017 `adoption_scans`, #900; `REQUIRED_REVISION` is `"0017"` in `cmapi/src/cmapi/core/db/__init__.py:87`) and the realm sync for the bot role. `contract/openapi.json` on main has 95 method and path pairs (counted by script; the merge commits of #900, #908 and #910 name 58, 62 and 64 on their own branches) |
| CRC | Last recorded run is 48b on `0030e34` (2026-12-01). Not verified since. Nothing built after it has run on CRC |
| Working mode | **Houston mayday** (owner, 2026-12-02: "We are almost out of token. Can we resume houston mayday"; decision 21). Codex builds and reviews (gpt-6.2-astra for complex work, sol for simple); Opus coordinates and runs what Codex's sandbox cannot (git, tests, CI, the database, the browser). Section 3 says how |
| Stories | **8 of 17 closed** (unchanged): #13, #14, #17, #18, #19, #20, #21, #22. Open, with the PRs that were merged "Part of" them: #15 (#907), #23 (#906; #901 open), #24 (#906, #890), #25 (#908), #26 (#900), #27 (#910; #909 open), #28 (#902), #29 (#910). #16 has no PR today. **None may close without the owner's approval and a proof comment** (CLAUDE.md) |
| Open PRs | **#901** (#23, section 2), **#909** (#27), **#922** (#150, #840), **#919** (#898), **#793** (an outside contributor's: do not run its code without the owner's say; `DIRTY` against main, last updated 2026-12-01) |
| Open High defects | #764 (accepted lab risk), #770 (CRC router, Blocked), **#898** (the CRC deliverer cannot apply ServiceAccount grants; PR #919 closes it), **#926** (the `charts` CI job tests a PR's configuration with main's images; blocks #901). **#925 is closed** (fixed in #900) |
| Open Medium defects | #882 and #917 (portal mutants whose text is stale; two issues for the same fault, not verified that they are one), #883 (479-P9-P11 timed out once in 90 throttled runs, not diagnosed), #889 (the approval turnaround KPI counts the wait for `:retry`), #891 (a cluster ID is checked at no entry point: 500), #895 (the CRC and kind baselines write no token-issuer import), #915 (`approver=me` cannot show what it left out), **#923** and **#924** (security follow-ups for after #901, Backlog). Closed today: #668 (PR #884), #851 (#857), #855 (#860), #858 and #861 (#863), #879 (#880) |
| Work tags | The register's "must be 0" row is **9** on its regeneration of 2026-12-03T15:02Z. The nine open issues with no work tag: #882, #883, #889, #891, #895, #898, #915, #917, #926. The coordinator tags them (the drafter does not change GitHub) |
| Reviewers | Houston mayday: Codex is reviewer 1 and reviewer 2 on most PRs; Fable is owed a review on each PR labelled `review:fable` ("Done in /houston-mayday ... awaits a Fable review"). **Only #900 carries that label on GitHub today** (read from `gh pr view`); the review records of #908 and #910 show a Fable patch, and #907's shows a reviewer-2 patch, not named: not verified |

### 2. What is open, in order

| PR | State on 2026-12-03 |
|---|---|
| **#901 (#23 ServiceAccounts)** | Head `e0458e95`, merged with main locally and pushed. CI run 47124249974: `charts` **fails** (step "The charts on kind, two instances"), cause **#926**: the job installs main's images with the PR's configuration, and main's code refuses `scc` in the approval rules (`approval-rules.yaml: ... unknown fact scc`, measured 2026-12-03 on the issue). `front-door` **fails** at the step "The pages through the front door, in a browser": `Swagger UI at 390 px, every operation open ... timed out after 300 s`, and the same at 1440 px (the job log, read 2026-12-03); every other front-door case passed. Cause filed as **#927** (High): the check opens all 102 operations under one 300 s limit. `service`: success. All the other jobs passed (api-contract, dependency-audit, images-pr x2, manifests, portal-mockup, portal-ui, reference-code, sdk). **A plugin collision with #908:** both register `metadata`. They were merged into one `metadata` plugin, as docs/02 line 198 says (one row: `GET, PATCH, PUT /namespaces/{ns}/metadata; GET, PATCH, PUT /namespaces/{ns}/serviceaccounts/{sa}/metadata`). The readers' verbs on roles are now get, list and watch, as #23 and #15 both need. #23's PR body says the CRC deliverer cannot apply these RoleBindings in apply mode until #898 lands (PR #919) |
| **#909 (#27 reports and KPIs)** | Not landed. `CONFLICTING` with main. Its migration is `0016_component_samples_and_kpi_exports.py`; #910 took 0016 and #900 took 0017, so it must become **0018** (with `down_revision` 0017; `test_models_match_migrations.py` and docs/16's schema section are regenerated after the renumber). Its PR body says "renumbers to 0017 after #910": superseded by #900 |
| **#922 (#150, #840 portal actions)** | Needs a **Codex review**. The Opus builder stopped midway. The PR body lists the five actions, the kebab menu (D5), the event labels (D6) and the rebuilt request's card; one `data-proposed="840"` marker stays, for #915 |
| **#919 (#898 deliverer)** | Needs a review. It lets the apply-mode deliverer bind only the ClusterRoles of `access.yaml`'s allowlist, Roles of the namespace and `system:openshift:scc:<scc>` for allowlisted SCCs; `cluster-admin` stays refused. It touches RBAC and admission code, so CLAUDE.md's rule gives it both reviewers |
| **#793** | An outside contributor's PR ("fix(git): skip commit statuses for state-only PR reads", for #775). No CI ran on it. Do not run its code without the owner's say |

**#926 is the first step**, because it blocks #901. Codex astra is building its fix on the branch `fix/926-charts-pr-images` (no PR yet). The issue's design: on a PR, `images-pr` exports the two images it builds as an artifact; `charts` needs `images-pr`, downloads them and loads them into kind with `kind load image-archive`, with a tag that is not `latest` or `imagePullPolicy: IfNotPresent`; on a push to main the job keeps GHCR images by digest; `restore-test.sh` the same. Sources on the issue: Docker, "Share built image between jobs with GitHub Actions"; the kind quick start.

### 3. Houston mayday: how a change lands

Roles (the owner's memory notes and decision 21): Codex builds and reviews; Opus writes briefs, runs git, tests, CI, the database and the browser, arbitrates, and records. The landing tooling is in `workbench/localci/` (each file's header says what it does):

| Script | What it does |
|---|---|
| `localci/land.sh <pr> <worktree> <database> [test files]` | Lands one PR after main moved: re-merge (`remerge.sh`); on hand-written conflicts, regenerate the contract and have Codex sol resolve them keeping both sides with the true operation count; re-merge again; merge on green CI |
| `localci/remerge.sh <worktree> <database> [test files]` | Merges `origin/main` into a PR worktree. Generated files take main's side and are regenerated; any other conflict stops the script. Runs the standard tests, then commits and pushes. A merge left in progress by an earlier stopped run is finished locally first, so the pushed head always contains `origin/main` |
| `localci/regen-and-test.sh <worktree> <database> <test file>...` | After a merge of main: regenerates the generated files with the repository's own steps, then runs the given test files one at a time under the load gate. The operation counts of docs/08 and the portal map are set from the contract; the portal map's list of unused operations still needs a hand or Codex |
| `localci/run-pr.sh` | Local CI for one PR (owner, 2026-12-02: "use our local ci"). Clones the PR branch, moves the service job's PostgreSQL off the Mac's 55432 in the clone only, and runs the six jobs act can run here, one at a time under the load gate. `front-door`, `images`, `images-pr` and `manifests` need a container engine or an image build on the Mac, which the owner's rules forbid: they wait for GitHub |
| `localci/ci-fails.sh` | Prints the failing lines of each failed job of a PR's newest `ci` run |
| `merge-on-green.sh PR HEAD_SHA WORKTREE [SCRATCH...]` (one level up, `workbench/`) | Waits for every CI run on HEAD_SHA, re-runs failed jobs once, merges with `--match-head-commit`, and removes the worktree and scratch only when GitHub reports the PR as MERGED. A PR that conflicts with main (`DIRTY`) gets no pull-request CI, so it stops instead of waiting |

Lessons of 2026-12-02 and 2026-12-03 (`feature-push/RULES.md`, its addenda):
- **The load gate** (1-minute load under 16) opens intermittently. Never end a run because it is closed: wait with a background until-loop and continue on its notification; report only if 60 minutes pass with it never open.
- **A GitHub Actions outage** (2026-12-02, from 17:03Z): do not wait on CI and do not re-trigger it (no empty commits, no close and reopen). Push the head, finish the rest, report "CI: not run", and the coordinator re-triggers CI once Actions works. PRs #902, #904, #900 and #880 had no run for their heads when their bodies were written; CI ran on each later (the check rollup of every merged PR below now shows only successes, 10 to 12, and one skipped job, from `gh`).
- **Never `pgrep -f "<text>"` for text that is in the waiter's own command line** (2026-12-03): `while pgrep -f "land.sh 901"; do sleep 30; done` matches its own shell and never exits; two waiters hung two hours. Chain the steps in one background task (`a; b`), wait on a pid, or wait on a status that is not text of the waiter.
- **Owner decision 22 (2026-12-03): "Use local ci if github ci slow."** Run every job local CI can run (`run-pr.sh`: api-contract, dependency-audit, reference-code, portal-mockup, service, portal-ui) and the `charts` job's static steps locally instead of waiting about 35 minutes for GitHub. The image jobs (`front-door`, `images`, `images-pr`, `charts` on kind) need images, which the Mac must not build: read their failed step from the GitHub API while the run is going, and their log when it ends.
- A reviewer that cannot write to the repository returns the full fix and test; the coordinator lands it (CLAUDE.md). Codex's sandbox runs no tests: the Mac does.

### 4. Owner decisions 13 to 22 (2026-12-02 and 2026-12-03)

The full text is in `workbench/decisions/2026-12-01-owner-answers.md`. Decisions 1 to 12 are in the sections below and the tracker.

| # | Decision, in one line |
|---|---|
| 13 | "Complete the whole app today": eight Opus 5.5 builders, one stream each (`sa` #23, `tok` #24, `read` #15, `nsres`, `cap` #27 and #29, `rep` #27, `core` #26, `helm` #28), briefs in `workbench/feature-push/`. Not doable today, and said so: the owner's approval of each story, the CRC walk and proofs, #92's load test at scale, #28's month of KPI data |
| 14 | `serviceaccounts:token` (#24): the owner chose "Keep it for requesters". Reviewer 2's finding M1 (any requester can mint a token of any team's ServiceAccount in a managed namespace of its environment, with no approval) is a **residual risk the owner accepted**, bounded by the admission policy (declared ServiceAccounts only, at most 86400 s) and the audit record; revisit when team scopes exist |
| 15 | Service accounts mockup round (#23, #24): approved as shown (a Service accounts card in the Quotas tab's namespace detail, regions marked `data-proposed`); D1 `grants` and `sccs` in the list items; D2 role or SCC is free text and the dry run refuses and names the allowed values; D3 token lifetime presets 10 min, 1 hour (default), 8 hours, 24 hours |
| 16 | ServiceAccount role grants include `admin` (supersedes docs/05's block of `admin` only): the default allowlist is `view`, `edit`, `admin`; an `admin` grant needs one more approval; `cluster-admin` and any role with RBAC writes, escalate, bind, impersonate or SCC use stay refused. Recorded risk: an `admin` ServiceAccount can create Roles and RoleBindings in its namespace outside cmapi's Git |
| 17 | ClusterRole grants stay namespace-scoped ("Ok. I like that"): a RoleBinding in the ServiceAccount's own namespace; no ClusterRoleBinding is offered |
| 18 | Live reads (#15, PR #907): Argo CD Application messages stay in `GET .../sync` for `objects:read` (docs require the Argo CD versions that fixed GHSA-47g2-qmh2-749v); reporting live-only objects as drift is not built unless asked. Lows are on #914 (decided by the coordinator by precedent, not by the owner) |
| 19 | Where `clusters.yaml` lives (#761): the owner chose "Instance config repo"; it stays instance configuration. The coordinator wrongly moved #761 to Backlog and retracted that the same day |
| 20 | Adding a cluster is always a manual request: a branch, the stanza, a merge, `helm upgrade` or an Argo CD sync. `clusters:propose` is not built; **#761 is closed as not planned** (`state_reason: not_planned`, read from the API). `propose-registry` keeps refusing with the manual steps |
| 21 | Houston mayday resumed (tokens low): all Claude agents stopped; Codex builds and reviews; the coordinator writes briefs and runs git and CI |
| 22 | Local CI when GitHub CI is slow (2026-12-03): see section 3 |

Decisions 11 (Codex astra builds the next batch of Low defects, a trial) and 12 (the portal actions mockup round: all five actions, Confirm prune only on apply-mode clusters, a confirmation on Retry, the typed namespace name only on Confirm prune, `data-proposed`) are dated 2026-12-02 and are not in the tracker's table of decisions 1 to 10; the tracker now lists them.

### 5. Issues filed #911 to #926

Read from `gh issue view`, 2026-12-03. Two of the numbers are pull requests, not issues: **#919** (the PR for #898) and **#922** (the PR for #150 and #840).

| # | State | Severity | What |
|---|---|---|---|
| #911 | open, Backlog | low | Worker: an error text with a NUL or a lone surrogate defeats failure recording and its fallback |
| #912 | open, Backlog | low | Charts and deploy tests: unhashed pip installs in the manifests job, tag-only operator images in kind prerequisites, the old archive never pruned after a restore |
| #913 | open, Backlog | low | Gitea `list_branches` can skip a branch at a page boundary while cmapi deletes or pushes branches (same class as #868) |
| #914 | open, Backlog | low | Kube client: `get_object` does not quote the name; drift says "match the plan" when it drifts; a short watch stream reconnects at once |
| #915 | open, **no work tag** | medium | `approver=me` gives no way to show which pending requests are not the caller's, or why (#840's Approvals foot) |
| #916 | open, Backlog | low | A rebuilt request's view does not carry the requester its commit names |
| #917 | open, **no work tag** | medium | Portal mutants: nine mutants' text is not in their source exactly once, so `npm run test:mutants` stops before it builds |
| #918 | open, Backlog | low | Deliverer admission policy: type-checking warnings on the four kinds that are not RoleBindings |
| #919 | PR, open | | #898: the apply-mode deliverer may apply ServiceAccount grants, and nothing more |
| #920 | open, Backlog | low | Portal build of the Service accounts card: map `managedBy` 'other' (the mockup's dataset says 'hand') |
| #921 | open, Backlog | low | Namespace sub-resource Lows from PR #908's review |
| #922 | PR, open | | #150 #840: the approved actions round in the portal |
| #923 | open, Backlog | **medium** | ServiceAccount routes: apply the replay permission check and the unmapped-cluster read rule (as #908 does for namespaces). Security follow-up, after #901 |
| #924 | open, Backlog | **medium** | Apply scope: only the kinds cmapi writes may be applied or pruned (Pod, PVC, PolicyReport in a folder pass today). Security follow-up, after #901 |
| #925 | **closed** (completed, 2026-12-03T13:11:45Z) | high | PR #900: a cluster without Kyverno's policies API read state drift, not ok with hash unknown. Fixed in #900 (commit `79e39876`) |
| #926 | open, **no work tag** | **high** | The `charts` CI job tests a PR's configuration with main's images. Codex astra builds the fix on `fix/926-charts-pr-images` |

### 6. Next, in order

a. **Finish #926.** Test it (the job itself on PR #901: red before, green after; plus a check that the charts job on a PR names the PR's images, not GHCR's), two reviewers (it is supply-chain and CI image code), then merge.
b. **Fix #927** (front-door: Swagger UI with every operation open times out at 300 s with 102 operations; research the check's design first, prove it with a mutant). Then re-run #901's CI and land #901 with `localci/land.sh 901 <worktree> <database>`.
c. **Renumber #909's migration to 0018**, regenerate `test_models_match_migrations.py` and docs/16's schema section, then land #909 (`land.sh`).
d. **Codex reviews of #922 and #919**, then land each.
e. **#923 and #924** (the security follow-ups, Medium), after #901.
f. **The Fable reviews owed**, each PR labelled `review:fable` (today #900 only; the coordinator decides whether to label #902, #907, #908, #910 and #890 too: not verified that they were owed one).
g. **Story closes need the owner's approval**, each with a proof comment; then the **CRC proofs** (run 49 and after). CRC needs a deploy with migrations 0013 to 0017 and the realm sync for the bot role, and the owner's **Actions: Read** on the `cmapi-git-bot` token (the standing item in the 2026-12-02 section below, still open).

Also open from before: the owner's items of the 2026-12-02 section (the Secret `cmapi-git-webhook`, the bot-role rollout order, and the questions still unanswered), the batched Low issues, and the as-built list for the live Claude Docs (docs/01 and docs/02 exports were edited directly in #870 because the live docs refused this account's agent; their rendered pages are https://claude.ai/artifact/JtiRpnGJYwyXViBHRFfzrq and https://claude.ai/artifact/UkAvqRh3hNkX3to6v3objb, from #870's body).

## Resume here: 2026-12-02, 11:45Z (superseded by the section above)

The coordinator (Opus 5.5) wrote this section from `gh`, `git`, the review records and the owner's answers of 2026-12-01. It supersedes the 2026-11-25 00:55Z section below. Every path under `workbench/` is `/Users/olasumbo/gitRepos/workbench/cmapi/`.

### 1. Where it stands

| Item | State |
|---|---|
| `main` | `fb823b4a` (PR #844, merged 2026-12-02T10:55:39Z). Open PRs: #793 (`fix(git): skip commit statuses for state-only PR reads`; an outside account's, for #775; no CI has run on it; the owner's call), and two in review: #857 (#851) and #860 (#855) |
| CRC | Runs `0030e34` (OB1 run 48b, 2026-12-01 16:25Z to 16:38Z; `workbench/ob1-run48/resume.md`). Migration `0012` is applied. Main is ahead by the 24 PRs of the tracker's table and **three migrations: 0013 (operations), 0014 (approval decision), 0015 (webhook deliveries)**, and, since #847, **the realm sync for the bot role `cmapi-automation`** (section 6, step 2, says the order). CRC needs a deploy with them: run 49. The Route fault of run 48a (#770, the shared OpenShift router's reload) is open and Blocked |
| Stories | **8 of 17 closed:** #13, #14, #17, #20 (2026-11-25 and 26), #21, #22 (2026-11-27), #18 (2026-12-01, owner approval) and #19 (2026-12-02, owner approval; proof comment 7329132777 on main `290e7f26`, CI 46763751234) |
| Open stories | See section 2 |
| Reviewers | Codex (gpt-6.2-astra, xhigh) is reviewer 1. Fable 5.2 is available again (the owner, 2026-11-30) and is reviewer 2 on security, write-path and delivery PRs; a separate Opus 5.5 at high was reviewer 2 on #795 and #821. `CLAUDE.md` "Who does what" says so since the records PR of 2026-12-02 |
| Owner decisions of 2026-12-01 and 2026-12-02 | Ten, in `workbench/decisions/2026-12-01-owner-answers.md`: (1) one throwaway live request on CRC (run 48); (2) #60: GitHub Actions runs the checks; (3) B4 of #753: always read live; (4) F7: informational only; (5) #227: stay free, accept the risk; (6) one delete of the router pod; (7) #18 closed; (8) #789: `identity.clientOwners`; (9) #19 closed; (10) 2026-12-02: a separate bot role `cmapi-automation`, and "the greater permission should supersede" (PR #847) |
| Accepted lab risks | #60 (last part) and #764 (a request PR can rewrite the config repository's workflow): the owner chose "Stay free, accept the risk" on #227, so cmapi-cluster-configs has no branch protection |
| Open High defects | #764 (accepted risk) and #770 (CRC router, Blocked). **#834 is closed** (PR #844, `fb823b4a`, with #836, #838, #839 and #849) |
| Open Medium defects | #668, #851 (`approver=me` costs two statements per pending row; PR #857 in review), #855 (after a restore the ID of a lost request with no branch is given again; PR #860 in review), #858 (a merge job that gives up with its PUT sent and the PR unreadable ends the request `failed`; In-Progress, no PR yet) and #861 (a `:cancel` after a merge whose answer was lost releases the lock and deletes the branch; In-Progress; filed after the brief's list, title only read: not verified). **Closed today:** #797 (PR #848), #841 (PR #847). #840 part 1 is merged (PR #846); #840 stays open, Low. #835 is Low: ruled from docs/01:258 (comment on #835) |
| Backlog | The Low issues, batched (the tracker's table lists them; the 2026-12-02 additions are #843, #845, #850, #852, #853, #854, #856 and #859). Every open issue has one work tag (the register's "must be 0" row is 0, regenerated 2026-12-02T11:42Z) |

### 2. What is open, per story

The drafter did not re-audit stories that today's PRs did not touch. Their lines come from the audit of 2026-11-25 (`workbench/story-audit/audit.md`) and are marked.

| Story | What is open |
|---|---|
| #15 Cluster imports and live reads | Audit of 2026-11-25: "needs a CRC proof". Not re-audited |
| #16 Operational telemetry and KPIs | Audit of 2026-11-25: "needs build work". CRC cluster and user-workload monitoring are on again (2026-11-26). Not re-audited |
| #23, #24 ServiceAccounts, token issuance; #29 rightsizing | Not started (audit of 2026-11-25) |
| #25 Expiration and controlled deletion | The daily `expire_check` merged in #699 (2026-11-26). Open: a real write to prove its notices (tracker, questions for the owner). Not re-audited |
| **#26 Adoption, policy visibility and recoverable operations** | Criterion 1 (adoption): built (#733, #742, #750, #760); proven by tests, and by dry runs on CRC in run 46 (`cmapi-adopt-demo`); no real adoption has run on CRC. Criterion 2 (policies): built under #302 and #384; the proof is to be cited. Criterion 3 (operations), first slice built: #774 (engine, API, tiers-rerender, rebuild-verify), #795 (preflight), #802 and #822 (reconcile). **Not built: #761 (`POST /api/v1/admin/clusters:propose`) and #765 (smoke-test); the Argo Workflows and Tekton adapters; adoption-sweep and bulk-migrate templates.** The proof draft is `workbench/asbuilt-1202/story-26.md` |
| #27 Reports and notifications, #28 Releases, SDK and readiness | Audit of 2026-11-25: "needs build work". Not re-audited |

### 3. How a change ships now (practised 2026-12-01 and 2026-12-02)

The loop of `CLAUDE.md` ("How to build") as the coordinator ran it for #769 to #832. The folder of each review is `workbench/review-<PR>/`.

1. **One issue, one branch from `main`, one PR whose body starts `Closes #N` or `Part of #N`.** The implementer (Opus 5.5 at high) writes every commit, in a worktree. The PR body says who wrote what.
2. **A pristine head.** The coordinator makes `review-<PR>/head/` with `git archive` of the PR head, read-only. `export/` is the copy the reviewers may change. `final.diff` is always made against `head/` (records-pr-todo, 2026-12-01).
3. **Reviewer 1: Codex.** It reads `BRIEF.md`, writes `codex-report.md` and `codex-fix.diff` (the full code of the fix and its test for each finding). Its sandbox refused `sysctl`, so the records say it ran no test on #763, #783, #802, #805, #807, #809, #811, #812, #813, #815 and #818. The tests run on the Mac against PostgreSQL 16.
4. **Reviewer 2: Fable 5.2, or a separate Opus 5.5 at high.** It checks each of reviewer 1's snippets against the design and the code, writes `r2-report.md` and `final.diff`, and runs the tests on its own tree (`r2/`), one file at a time. It also reports what reviewer 1 missed.
5. **The coordinator reads every production hunk of `final.diff`.** It applies it on the PR branch with `patch -p1 -F0` and compares the files with reviewer 2's tested tree with `cmp`. The records say "the N files byte-identical to reviewer 2's tree (`cmp`)". A fix that does not apply goes back to reviewer 2.
6. **Targeted tests, one file at a time**, in the coordinator's own PostgreSQL database. `scripts/doc-citations.py --check` must show 0 problems. The full suite is CI's.
7. **Merge `origin/main` into the branch** (never a force-push), then `merge-on-green.sh PR HEAD_SHA WORKTREE [SCRATCH...]`. It waits for every CI run on the head, re-runs a failed run once, merges with `gh pr merge --merge --match-head-commit`, and removes the worktree and scratch only when GitHub reports the PR as MERGED.
8. **One reviewer for a small fix.** #773 and #784 had reviewer 1 only: about 20 lines of code, or tests only, and no security, auth, token, crypto, supply-chain, image-build or migration code. #805 was called small in its PR body, and reviewer 2 still ran (its record has both).

Rules learned on the way (records-pr-todo, 2026-12-01 and 2026-12-02):
- A brief says that a refused command is a permission or sandbox denial. A tool that cannot serve a path (tokensave outside its index) is not one: Codex stopped on PR #810 for that.
- A reviewer brief copied from another PR by `sed`: check that the test list was replaced. The R2 briefs of #822 and #826 first named #812's tests. Write each brief's test list by hand.
- Give each agent its own database and its own outputs folder (2026-11-23 and 2026-11-24 lessons).

### 4. The citation merge procedure

Every PR that touches `approvals.py`, `pipeline.py` or `registry.py` conflicts in `docs/14`, `docs/21` and `citations.lock.json` on line numbers only (#771, #772 and #774 three times, 2026-12-01). The procedure that worked on #785 (records-pr-todo):

1. Take the union of both sides' `citations.lock.json`, ours over theirs.
2. Run `scripts/doc-citations.py --relocate`.
3. Run `scripts/doc-citations.py --check`. It must show only "which no document cites" (stale entries).
4. Run `scripts/doc-citations.py --write` **as its own step**. It drops the stale entries.
5. Compare the span of each moved citation by eye.

The rule from the #771 slip (2026-12-01): `--write` runs only after the check shows nothing but "which no document cites", or after each "changed" citation was read and fixed. The slip: `--write` chained after a `--check` that reported two "changed: the cited code is not in the file any more" problems recorded them unread. One was still right (`main.py:204-208`); one was wrong (`docs/14:316`, `pipeline.py:288`, should be 298) and was corrected by hand. A Low tooling issue (a merge driver, or a CI step that relocates) is to be filed: not verified that it exists.

### 5. The owner's standing items

1. **Actions: Read on the `cmapi-git-bot` token (PR #769).** The worker now reads CI from the config repository's Actions (`GET /repos/{o}/{r}/actions/runs` and `.../jobs`). A fine-grained token needs the permission **Actions: Read**, and it needs **Commit statuses: Read and write** to post `cmapi/check`. There is no "Checks" permission (the permissions page of GitHub's docs, read 2026-12-01). Without Actions: Read, every request fails at `pr_checks` with a 403 that is recorded on the request (docs/13, docs/19; the PR body of #769). **Do this before the next CRC deploy (run 49).** Nothing has run against GitHub with the bot's token.
2. **The `cmapi-onboarding` consequence of #811 (PR #826): settled by the owner's decision 10 and PR #847 (`2a38a855`).** A decision is a person's: `:approve` and `:reject` refuse a service client and an automation account with 403 `person-required`. Since #847 an automation account is only a holder of a role of `identity.automationRoles`, whose default is the bot role `cmapi-automation` (`core/identity/claims.py:24`, `:115`), granted only to the service accounts of automation clients. `cmapi-onboarding` is a person's role: it no longer exempts a person from `employee_id`, lets them send `onBehalfOf`, or stops them from deciding. CRC's `identity.automationRoles` is `["cmapi-automation"]` on main (`deploy/manifests/environments/crc/20-config.yaml:28`). An instance that names its own `automationRoles` keeps it (docs/18, "Upgrading to the bot role"). Not verified: that no bot of a site that added its own holds only `cmapi-onboarding`. A token with no `preferred_username` claim (a client without the `profile` scope) is still refused.
3. **Other open owner items.** #227 is decided (stay free). The earlier questions of 2026-11-26 (#737 B1, #736 B-10, delete undo, a real write for #25's notices, #728) are not answered in the records read: not verified. #835 needed no owner decision: `synced` is the full-plan read (docs/01:258), ruled on the issue. New: whether rebuilt requests may skip the fresh approval by signing the bot's commits (#762, D1).

### 6. Next, in order

1. **The open Medium defects**, in the loop above: #857 (#851) and #860 (#855) are in review; #858 and #861 are in progress (the same merge job and delivery states as #844). Then the Low batch.
2. **Run 49 on CRC**, after the owner's item 1: deploy `fb823b4a` or later with migrations 0013 to 0015, and prove on the real cluster what only the Mac has shown: the webhook (needs the Secret `cmapi-git-webhook`, `deploy/secrets.sh --git-webhook`, and a webhook on the config repository that sends the events `routers/webhooks.py:112` names; no document I read says who sets it up: not verified), the Operations API, a reconcile after a real restore, `person-required`, #769's CI read, and the bot role. **The bot-role rollout order (docs/18, "Upgrading to the bot role"):** (a) grant the role `cmapi-automation` to each bot's account by hand, never through a group a person can join; (b) wait one access-token lifetime (`accessTokenLifespan` is 300 s in cmapi's realm, plus the API's 30 s leeway) so that no token from before the grant is in use; (c) then roll out the API; (d) then run the Job `cmapi-realm-sync`, so the sync runs after the API. The sync creates the role, grants it to the service accounts of `cmapi-automation` and `svc-payments-ci`, and only then takes back their `cmapi-onboarding`; the other order leaves the API from before #841 answering those bots 403. The chart's post-upgrade hook already runs the sync after the API. Keep each bot's other roles until the new API serves. **CRC still runs `0030e34`; main now needs migrations 0013 to 0015 plus the realm sync for the bot role.** Not verified: any of this on CRC.
3. **Story #26:** #761 and #765 (criterion 3), then the owner's approval with the proof comment.
4. **The stories that need only a proof or build work** (#15, #16, #25, #27, #28): re-audit first.
5. **Records:** the build tracker, this file and the register are current as of 2026-12-02 (the records PR of that day). Still to do: the as-built list for both live docs (`workbench/cmapi/asbuilt-1202b/docs-live-asbuilt.md`, which replaces `asbuilt-1202/docs02-asbuilt.md`), in the live Claude Docs first and then the exports. docs/01's two paragraphs ("Roles" and "Onboarding and automation accounts") are already edited in the export by #847; the live doc must be edited the same way. The live doc refused an agent's access earlier.
6. **Batched Low issues** (the tracker lists them), one PR when there is room (`CLAUDE.md`: never one PR per Low finding mid-session).

## Resume here: 2026-11-25, 00:55Z (superseded by the section above)

The coordinator (Opus 5.5) wrote this section from `gh`, `git`, the review folders and the story audit. It supersedes the
2026-11-24 12:40Z section below. Every path under `workbench/` is `/Users/olasumbo/gitRepos/workbench/cmapi/`.

### 1. Where it stands

| Item | State |
|---|---|
| `main` | `39dd4a8` (PR #658). **No open PRs.** |
| CRC | Runs `aceaded` (OB1 run 38, `workbench/ob1-run38/resume.md`): migration `0009` applied, and every change proven read-only. `main` is ahead by #642, #645, #647, #652, #654, #658 and #659. These include the FastAPI 0.162.2 and Starlette 1.10.0 upgrade, PyJWT 2.15.1 and the hashed image lock. CRC needs a deploy: run 39. |
| Stories | None of the 17 core stories (#13 to #29) is closed. The story audit is in `workbench/story-audit/` (`audit.md`, `plan.md`, `close-13.md`): <ul><li>Need only a CRC proof: #13, #14, #15, #17, #18, #20.</li><li>Need build work: #16, #19, #21, #22, #25, #26, #27, #28.</li><li>Not started: #23, #24, #29.</li></ul>Across 60 criteria: 9 proven on CRC, 18 proven in part, 10 proven in CI only, 22 not built. |
| Milestones | 111 of 181 issues closed, or 61%. Read on 2026-11-24, before today's later merges. |
| Reviewers | Codex reached its usage limit until 2026-11-25 14:19 local. Until then reviewer 1 is a separate Opus agent. The owner chose Fable 5.2 as reviewer 1 for #655 and #640. |
| Owner decisions | <ol><li>Run 39 with real writes on `cmap-live-g-dev`, to prove #17, #18 and #20.</li><li>Turn CRC monitoring back on (stage C, #16).</li><li>Auto-approval on CRC: it is on now, but the plan's phase 2 exit says off (#18).</li><li>#627, the lookup's sync state. #628's rows 4 and 8 and #643 wait on it.</li><li>Approve #481.</li><li>Share the live docs with this account, or apply `workbench/LIVE-DOCS-PENDING.md` from the old account.</li></ol> |
| Housekeeping | 174 merged worktrees removed, which freed 18.6 GB. Their uncommitted scratch is in `workbench/worktree-archive-2026-11-24/`. The `workbench/review-*` export folders remain. |

### 2. Merged since 12:40Z (8 PRs)

Each PR was reviewed by reviewer 1 and reviewer 2. The coordinator then applied the patch, ran the full service suite on the merged head in its own database, and merged on green CI. The review records are in `docs/reviews/2026-11-24-issue-N/`.

| PR | Merge | Closes | What | Suite |
|---|---|---|---|---|
| #642 | `a2a55f3` | #628 | `design.md` of epic #481 matches the build; a test checks it against `NamespaceView` and `undeclared_edits`. | doc tests |
| #645 | `5962830` | #644, #646 | The framework's own 404, 405, 400 and other refusals are RFC 9457 problems, chosen by cause. | 2663 passed; the failures were PostgreSQL connection contention, and they passed when run alone. |
| #647 | `0bba9ea` | #626 | A folder holding a name or a manifest that is not UTF-8 gets 409 `folder-not-utf8`. A merged PR is never recorded `failed`. | 2684 |
| #652 | `b97ebb5` | #648, #653 | An internal ValueError is answered with 500 and no text. A NUL character is refused where it enters. Quantities and expiry dates are bounded. | 2725 |
| #654 | `ff5a443` | #651, #662 | FastAPI 0.162.2 and Starlette 1.10.0: no advisory left. Each app's engine is disposed. | 2776, on the new pins |
| #659 | `f906776` | #640 | The Keycloak realm is decoded once and encoded once. Non-issuers are refused, including a query or fragment that sent the client secret to another realm. | 2826 |
| #658 | `39dd4a8` | #655, #656, #657, #660, #661 | PyJWT 2.15.1. A hashed lock for the image, and a `dependency-audit` CI job: OSV, three sets, every venv on the lock's pip. JWKS: RS256 public keys only. | 2898 |

The open defects filed today and not yet fixed:
- #643: the namespace read's served description; waits on #627.
- #649: `/static` ignores Range. Its CVE is cleared by #654.
- #650: a file that can be stat-ed but not opened answers 200.
- #663: the CI base-image pull has no retry.

### 3. Next, in order

1. **#663, #649 and #650.** The defect loop, run as before.
2. **Run 39**, by the audit's plan stage A. It deploys `main` and closes the cheap gaps on #13, #14, #15, #17, #18 and #20. It needs owner decision 1.
3. **Each story to the owner** as soon as its criteria are proven, with a closing comment in the style of #483's.
4. **Stages B to G of `story-audit/plan.md`**:
   - B: Argo CD, on kind and then on CRC (W5).
   - C: monitoring and telemetry.
   - D: lifecycle.
   - E: capacity and quotas.
   - F: the rest of the product work.
   - G: W9 and the final walk.

### 4. Lessons of the second half of 2026-11-24

- **Give each agent its own PostgreSQL database.** Shared ones caused lock waits and "too many clients" failures.
- **Two gates do two jobs.** A whole-suite gate waits only for other whole-suite runs; a targeted run is kept apart by its own database instead.
- **Keep every FAILED and ERROR line** in a suite script's output, and run failing files alone before you call a failure real.
- **Never run `doc-citations --relocate` then `--write` unattended.** It put 8 citations on the wrong code (#662).
- **When you merge docs, resolve each hunk, never a whole file.** `git checkout --theirs` dropped #658's citation updates; they were caught and redone.
- **A new CI audit finds what a laptop hides.** The runner's bundled pip had six advisories.

## Resume here: 2026-11-24, 12:40Z (superseded)

The coordinator (Opus 5.5) wrote this section from `gh`, `git` and the review folders. It supersedes the 2026-11-23
23:59Z section below. Every path under `workbench/` is `/Users/olasumbo/gitRepos/workbench/cmapi/`.

### 1. Where it stands

| Item | State |
|---|---|
| `main` | `aceaded` (PR #639). |
| CRC | Runs `365b4b9` (run 37). **OB1 run 38 is deploying `aceaded`**, brief `workbench/run38-brief.md`, notes `workbench/ob1-run38/resume.md`. The deploy carries migration `0009`, and run 38 checks `0009`'s refusal preconditions before step 21. After step 21 it proves the following, read-only: the `migrated` log event, HEAD and conditional requests on the wire, 405 `Allow`, the quota export, the whole-folder delete by dry run only, and the GitHub folder read. |
| Open PRs | None. |
| Open defects to fix next | #640 (the Keycloak realm is encoded twice; not yet proven, needs a disposable Keycloak), #626 (a non-UTF-8 file name), #628 (`design.md` of epic #481 is out of date), #629 (`docs/01` and `docs/02` on epic #481; needs the live docs). #627 waits for the owner: the lookup shows only `pending` or `unknown`, as implementer decision D1 in PR #492 says. |
| Live docs | The new account cannot reach either live doc: Technical Design v2 `5bgLa3ztSoXBMmjKZGm4St` (rev 393) and Design and Architecture `SNkGderWDTB9tx6pfQc8F3` (rev 196). The edits for #621, #622, #630 and #605 wait in `workbench/LIVE-DOCS-PENDING.md`. The owner shares the docs with this account, or applies the edits from the old account. |
| Owner items | Yes or no on the diagram-kit `/agile` update. Run `~/.claude/tools/sweep-stale.py --sweep`: six stale Codex brokers hold about 930 MB. Approve #481. |

### 2. Merged on 2026-11-24 (8 PRs)

Each PR had reviewer 1 (Codex `gpt-6.2-astra` xhigh) and reviewer 2 (a separate Opus 5.5 high agent). The coordinator
applied reviewer 2's patch, ran the full service suite on the merged head, and merged on green CI. The review records are
in `docs/reviews/2026-11-2[34]-issue-N/`.

| PR | Merge | Closes | What | Coordinator's full suite |
|---|---|---|---|---|
| #617 | `cb59e19` | #614, #615 | The migrator logs one JSON `migrated` event at INFO, with `from_revision`, `revision`, `applied` and the times. `migrate_failed` carries only the error class and the SQLSTATE. | In its review record |
| #621 | `dd702a4` | #604, #619, #620 | Static files honour If-Match, If-Unmodified-Since and If-Modified-Since. `http_date` refuses invalid dates: the day name, a year before 1900, and `:60` except at a month's last minute. | In its review record |
| #622 | `f4c7145` | #616, #623 | A delete removes the whole folder. `:retry` refuses while files remain, and the PR checks verify the head. | In its review record |
| #636 | `ea17cd1` | #605 | HEAD on every GET. | 2578 passed |
| #630 | `d1ff934` | #603 | Migration `0009`, release 2 of the Idempotency-Key caller: the caller's index only, and `ck_cr_idempotency_caller`. The models now declare every constraint, and a test compares them with `pg_get_constraintdef`. | 2594 passed |
| #631 | `baa932b` | #625, #632 | GitHub `read_folder` reads the folder's tree, found through one Contents request, and each blob. Live, the Contents API lists a symlink or a submodule as `"file"`, gives no content past 1 MB, and stops at 1,000 entries. | 2597 passed |
| #637 | `68fd8e7` | #633, #634, #635 | The quota export validates before it audits. HEAD neither filters nor sorts. A 405 lists every method of the path. A request read takes no `:action`. The export documents its 400. | 2602 passed |
| #639 | `aceaded` | #638 | Branch names, refs and paths are quoted in URLs. This covers git-bootstrap, where a re-run exited 1 for `team/main` and `release#2` on Gitea 1.25.5. The unused `GiteaProvider.protect_default_branch` is deleted. | 2630 passed |

Spike #482 is closed with a verified audit, which Fable drafted and the coordinator checked. One correction to earlier
sections of this file: the design files reached `main` in PR #490 (`6131c54`), not in #492. Epic #481 now has open
children #626 to #629 and #640. The handover's 2026-11-22 rows that say "one open child" are history.

### 3. Next, in order

1. **Run 38's report.** For each failure, run fix-defect.
2. **#640.**
   - An implementer proves it on a disposable Keycloak 26.x in podman, never the shared one.
   - The fix: decode the issuer's realm segment once, then quote it once on every path.
   - Reviewer 1 is Codex astra, then reviewer 2.
   - Run it only after run 38 ends: one heavy job at a time.
3. **#626, then #628.** #628 is text only: Codex `gpt-6.1-sol` reviews it.
4. **#629, and the live docs,** when the owner gives access.

### 4. Lessons of 2026-11-24

- **Reviewer 2 earns its place.** On three of the four PRs, it found what Codex missed, and it measured each one live:
  - a symlink read as a manifest (#631);
  - an export 400 that the API document did not list (#637);
  - git-bootstrap failing on a re-run (#639).
- **Delete dead code rather than grow it.** Codex proposed a larger `protect_default_branch`, but no caller used it, so
  reviewer 2 deleted it. This follows the owner's rule: over-build only when it is the only solution.
- **Mocks shaped by memory hide host behaviour.** Codex's GitHub mock typed a symlink `"symlink"` and answered a large
  file with 403. Real GitHub does neither. Probe the host, read-only and with no credentials, before trusting a mock.

## Resume here: 2026-11-23, 23:59Z (the owner is switching accounts; superseded)

Written by the coordinator (Opus 5.5) from `gh`, `git`, the run records and the review folders. Supersedes the
2026-11-22 07:50Z section below. Every path under `workbench/` is `/Users/olasumbo/gitRepos/workbench/cmapi/`.

### 1. Where it stands

| Item | State |
|---|---|
| `main` | `78ec33e` (PR #618) |
| CRC | Runs `365b4b9` (OB1 run 37, `workbench/ob1-run37/resume.md`). api and worker `cmapi@sha256:885dac5838dc…`, portal `cmapi-portal@sha256:9795fd146d2d…`, both from CI by digest. alembic `0008`. keycloak-0 0 restarts during the run. Import token expires 2026-11-30T22:51:48Z. `main` is ahead only by #618, which changes `examples/` and is not in the image, so CRC needs no deploy for it |
| Open PRs | #617, #621, #622 (each has reviewer 1's report; all three are "request changes"). Branch `fix/605-head` is pushed, its PR is not open yet |
| Local jobs left running at the switch | #605's full service suite (writes `workbench/wt-605-outputs/full-suite.txt` when done), then `workbench/review-617/r2-outputs/queue-coordinator.sh` (the rest of reviewer 2's #617 runs; it prints `QUEUE-DONE`). If either is gone (`pgrep -fl "[p]ytest.*tests/service"` empty and the file empty or no `QUEUE-DONE` in the outputs), run it again |
| Owner items | Say yes or no to the diagram-kit `/agile` update with this week's Sonnet lessons. Run `~/.claude/tools/sweep-stale.py --sweep` yourself: Claude Code refused it for the agent; it ends stale Codex brokers (about 860 MB) |

### 2. Merged on 2026-11-22 and 23 (18 PRs)

| PR | Closes | What |
|---|---|---|
| #557 | | Records of 2026-11-22 |
| #559 | #556, #558, #561 | Swagger UI fits 390 px |
| #562, #564, #566, #572, #576, #577 | #560, #563, #565, #567-#570, #574, #575 | Docs: docs/14 routes without a token; the namespace ETag; `docs/GLOSSARY.md` (new); docs drift; docs/08 database KPIs |
| #579 | #571, #578, #580 | If-Match: a list passes, `*` is 428 (the owner's decision), a weak tag never matches |
| #588 | #583, #584, #585 | If-None-Match lists; unambiguous folder ETags (v2 hash); complete caData blocks |
| #589 | #581, #582, #586, #587 | The If-Match surface says and does what the code does |
| #599 | #591, #594, #595, #597 | caData with a non-ASCII line loads |
| #598 | #590, #593, #596 | Conditional reads: If-Match first (412 before 304); CORS reads every Vary line |
| #601 | #592, #611, #612 | An Idempotency-Key belongs to its caller: migration 0008, expand then contract (the owner's decisions) |
| #607 | #602, #606 | DELETE `?dryRun=true` is a dry run; a write with no dry run refuses `dryRun` (400); a repeated `dryRun` is 422 |
| #608 | #600 | Portal check 20 waits for the filtered rows |
| #610 | #609 | Every CI and image download retries |
| #618 | #613 | `examples/local` refuses `dryRun` on writes with no dry run, after sign-in |

Deployed: run 35 (`9876fee`), run 36 (`8d74f1a`, migration 0008 applied), run 37 (`365b4b9`). Run 37 proved #602 and
#606 live with no real write: requests 19 → 19, the `change_requests` md5 unchanged.

Live docs (edit them first, then the exports): Technical Design v2 rev 393, Design and Architecture rev 196.

### 3. Next, in order

Each PR follows the delivery loop in `CLAUDE.md`. Reviewer 1 is Codex `gpt-6.2-astra` xhigh. Reviewer 2 is a separate
Opus 5.5 high agent: it checks reviewer 1's snippets on the real database and returns one patch. The coordinator applies
it with `patch -p1 -F0`, runs the tests, commits the review record under `docs/reviews/2026-11-23-issue-N/review/`, posts
the rulings and merges on green.

1. **PR #617** (#614 the migrator's `migrated` event, #615 the lock test). Worktree `workbench/wt-614`.
   - Reviewer 1: `workbench/review-617/codex-result.txt`. It found three things:
     - the event depends on `CMAPI_LOG_LEVEL` (with `WARNING`, a successful run is silent);
     - docs/12 overstates what the times measure;
     - the #615 test has a scheduling margin and accepts exit 0.
   - Reviewer 2: `workbench/review-617/r2-report.md` and `r2-outputs/fix.diff`. Its rulings:
     - the migrator always logs at INFO, and a `migrate_failed` event carries only the error class and SQLSTATE;
     - the docs/12 text is replaced with a shorter one;
     - a real-database timing test replaces reviewer 1's mock test;
     - the #615 test is narrowed.
   - **Not finished:** the report still has `__NAME__` blanks (`__NOFAIL__`, `__LEAK__`, `__EXIT0HEAD__`, `__MARGIN__`, `__HEADRUNS__`, `__R1RUNS__`, `__EXIT0R1__`, `__R2RUNS__`, `__EXIT0R2__`, `__N__`). They are filled from the outputs of `queue-coordinator.sh`: `mutants.txt`, `after-r2-614-secondpass.txt`, `repeat615.txt` and `after-r2-migrate-related.txt`.
   - **The runs finished at about 01:25Z on 2026-11-24** (`QUEUE-DONE`). Fill the blanks from them:
     - `__NOFAIL__`, `__LEAK__`: both mutants killed (`mutants.txt`, exit 1).
     - `__EXIT0R2__`, `__EXIT0R1__`: the exit-0 mutant is killed by reviewer 2's and by reviewer 1's test.
     - `__EXIT0HEAD__`: it **passes** on head, so head misses it, as reviewer 1 said.
     - `__HEADRUNS__`, `__R2RUNS__`, `__R1RUNS__`, `__N__`: 5 of 5 each (`repeat615.txt`, load 8.0 to 9.0).
     - `__MARGIN__`: connect plus `SET`, over 50 runs: median 0.0228 s, p90 0.0242 s, max 0.0297 s.
     - On reviewer 2's copy, `test_migrate_log_614.py` and `test_second_pass.py` gave 38 passed (`after-r2-614-secondpass.txt`). The related migration tests gave 60 passed (`after-r2-migrate-related.txt`).
   - Then the coordinator applies `fix.diff`.
2. **PR #621** (#604 static files and If-Match, #619 If-Unmodified-Since, #620 If-Modified-Since). Worktree `workbench/wt-604`.
   - Reviewer 1: `workbench/review-621/codex-result.txt`, "request changes". There are two defects in `http_date`: it accepts invalid dates, which can turn a 200 into a 304 or a 412, and its RFC 850 two-digit-year cutoff is wrong.
   - Next: reviewer 2.
3. **#605** (HEAD on every GET). Branch `fix/605-head` is stacked on #621; worktree `workbench/wt-605`.
   - Reviewer 1 has reviewed it before the PR exists: `workbench/review-605/codex-result.txt`, "request changes". Two findings matter:
     - an authenticated HEAD on the quota export writes the same audit row as a GET;
     - HEAD on POST-only paths that share a GET's path (`:approve`, `:reject`, `:cancel`, `:retry`, `:revert`) answers 401 from the GET route, not 405.
   - **The coordinator's full suite fails one test** (2026-11-24 01:14Z, `workbench/wt-605-outputs/full-suite.txt`: 1 failed, 2530 passed). The failing test is `test_review_c_authz.py::test_declared_permission_is_the_enforced_one_and_every_route_answers`. It lists HEAD on public GET routes as routes that answer without a token: `/api/v1/version` 200, `/docs` 503, `/docs/swagger.css` 200 and others. Decide in the review whether the test's public set should take HEAD wherever it takes GET (RFC 9110 §9.3.2), or whether the code is wrong. Fix it in this branch before the PR, with the failing test as the proof.
   - Next: reviewer 2, then open the PR with `workbench/wt-605-outputs/pr-body.md`. Fill its blanks:
     - BEFORE and BEFORE_FULL: `before.txt`, 9 of 9 failed;
     - AFTER and FULLSUITE: `full-suite.txt`, after the authz fix above (it was 1 failed, 2530 passed);
     - MUTANTS: `mutants.txt`, M1 to M5 killed;
     - CONTRACT: `openapi.json` unchanged, 0 diff lines;
     - CITATIONS: 0 problems.
   - Retarget the PR to `main` when #621 merges.
4. **PR #622** (#616 a delete removes the whole folder, #623 the contract README). Worktree `workbench/wt-616`.
   - Reviewer 1: `workbench/review-622/codex-result.txt`, "request changes", 7 findings. The blocker: the pre-merge checks (`jobs/pr_checks.py`, `workspace.py` merge check) still read the direct-manifest `tree_files`. A file added to `main` before the merge survives, and it is found only after the merge (`jobs/merge.py`).
   - Next: reviewer 2.
5. **#603** (#592 release 2: migration 0009, refuse while pairs are live, invert the window test). Start it after #617 merges: both touch the migration code.
6. **Deploy run 38** after 1 to 4 merge. Use run 37 as the template (`workbench/ob1-run37/resume.md` and its tools). Gate on load and on no running suite.
   - Prove #605 and #621 on the wire with curl HEAD and conditionals on `/openapi.json` and `/static/swagger/...`.
   - Prove #617: the `migrated` line in `oc logs <api pod> -c migrate`.
   - Prove #622 with a dry run only. Never a real delete.

### 4. How to run things here (lessons of 2026-11-23)

- **The idle gate.** Start a test run when no other suite is running and the 1-minute load is under **16**.
  A service suite is running when `pgrep -f 'pytest .*tests/service' | xargs -n1 ps -o comm= -p | grep -qi python`
  succeeds: the processes whose arguments name the suite, kept only when their program is Python. A Codex prompt that
  mentions `pytest tests/service` runs in node, so it no longer blocks the run, and a flag before `-m pytest`
  (`python -W ignore -m pytest`) still counts (#1219). Check the portal with `pgrep -f "[n]pm test"`. The old limit
  of 8 sat below the CRC VM's own floor (9 to 12 with no suite running), so three agents waited 50 to 108 minutes.
  Check each agent at its due time; a gate wait longer than one suite (about 35 minutes) is a stall.
- **The Bash tool is zsh:** `for x in $LIST` and `set -- $b` do not word-split. Use arrays, or a script file run with bash.
- **Codex jobs.** Look up a job from the folder it started in. The companion script is
  `~/.claude/plugins/cache/*/codex/*/scripts/codex-companion.mjs`, used as `status <job>` and `result <job>`.
  `workbench/codex-wait-3.sh` is a working waiter.
- **One scratch folder per agent**, named in the brief. Never the shared scratchpad.
- **Codex cannot reach PostgreSQL**, open sockets or write to git. Reviewer 2 (Opus) or the coordinator runs those parts.

### 5. For Sonnet 5.5, resuming its work

Sonnet drafts the records and the agile updates from what is built. The coordinator checks every line before it posts or merges. Its jobs:

1. **After each merge:**
   - add the PR to the tracker's "Current" table, with its proof (CI run, suite counts, CRC run);
   - label the issues it closes `Done`, and `Local-Deploy` once a CRC run proves them;
   - regenerate `issue-register.md` with `scripts/issue-register.sh`. Never edit it by hand.
2. **After a CRC run:** copy the version, digests, alembic revision and each live table from `workbench/ob1-runN/resume.md` into this section and the tracker. Copy them; do not round or summarize.
3. **Stories (#13 to #29) and epic #481:** an issue closes only after the owner approves. The closing comment cites the proof for each acceptance criterion and the cluster it ran on.
4. **Sources:** read the code, `gh` and the run records, never memory. Say what was measured, what was inferred and what was not tested. Commits carry no `Co-Authored-By` or "Generated with" lines.

## Resume here: 2026-11-22, after 07:50Z (superseded by the section above)

Drafted by Sonnet 5.5 from `origin/main`, `gh` and the live `/api/v1/version` answer; checked by the coordinator. Supersedes the 05:05Z section below.

| Item | State |
|---|---|
| `main` | `5c01876` (PR #555). No open PRs |
| CRC | Runs `5c01876` (`/api/v1/version` answered `{"version":"0.2.0","commit":"5c01876086","component":"api"}`; the #484 closing comment calls it run 33) |
| Stories #483, #484, #485 | Approved by the owner on 2026-11-22 through `/decide`, and closed (07:46:58Z, 07:47:01Z, 07:47:03Z) |
| Epic #481 | Open. Its one open child is #482 (spike, In-Progress); #483, #484 and #485 are closed. #486 (the rollout window, In-Progress) belongs to #13, not #481 |
| New defect | #556: "Swagger UI (/docs) scrolls sideways by 149 px at 390 px". Open, `bug`, `sev:low`, a sub-issue of #485 |

**What the owner decided (the last comment of each story, quoted):**
- #483: "Prove 428 live, then approve".
- #484: "Approve #484".
- #485: "Approve, file the 390 px scroll".

**428, proven live on CRC** (`5c01876`, 2026-11-22 07:46:23Z, as `cmapi.requester`, from the #483 closing comment):
- `PATCH /api/v1/clusters/CRC/namespaces/cmap-live-g-dev?dryRun=true`, without `If-Match`.
- The answer: HTTP 428, `code: precondition-required`.
- `GET /api/v1/requests` total: 19 before and 19 after. It was a dry run, with no Git change.
- The check is `core/pipeline.py:217` (`require_if_match`), just before the 412 at :218-219.

**The "Waiting for the owner" list of the 05:05Z section is answered.** Nothing waits for the owner now.

**Next, in order:**
1. #556: fix the 149 px sideways scroll of Swagger UI at 390 px. Located on CRC on 2026-11-22 (the #556 comment): the overflow appears only with the PATCH operation open, and it is the Extensions table, whose cells hold the long `x-codeSamples` JSON with no wrap (`scrollWidth` 539 at 390). Fix it in the page cmapi serves, not in the vendor bundle. The proof opens the PATCH operation at 390 px and asserts `scrollWidth <= clientWidth`; it fails today and passes after; 1440 px stays at 0.
2. #482 (the spike, the last open child of #481; #481 closes when it is done) and #486 (the rollout window, part of #13). Both are open and In-Progress.
3. The other open defects (`gh issue list -R ephico2real2/cmapi --state open --label bug`). Each goes through `fix-defect`, in the session it is found.

Observed on #485, not defects: neither Swagger UI nor ReDoc has a dark theme, and ReDoc's logo is refused by cmapi's CSP on purpose (`main.py` l.313-316).

## Resume here: 2026-11-22, after 05:05Z (superseded by the section above)

Drafted by Sonnet 5.5 from `origin/main`, `gh` and OB1's run 32 record (`workbench/cmapi/ob1-run32/resume.md`); checked by the coordinator. Supersedes the 2026-11-21 08:30Z section below.

| Item | State |
|---|---|
| `main` | `8f387bf` (PR #553). No open PRs |
| CRC | Runs `4999dee` (OB1 run 32, steps 0 to 22 between 22:47Z and 22:57Z on 2026-11-21). api and worker `cmapi@sha256:67f43526...`, portal `cmapi-portal@sha256:a18734ce...`, both imported from GHCR by digest (#545). alembic `0006`. keycloak-0 restarts unchanged (4). Import token expires 2026-11-28T22:55:21Z |
| Not yet deployed | #550, #553 (migration `0007`, run by step 21) and #554 (test-only). Run 33 deploys `8f387bf` |
| CRC policies | The dev bundle is 40/40, `hashState: current`, hash `a2603db2...`, no bundle apply needed (run 32, `logs/clusters-hash-after.txt`) |
| Test namespace | `cmap-live-g-dev` (protected, cost-center `cc-4410`, team `cmapi-live`), kept. `cmapi-live-a` to `-f` untouched. 0 open requests |
| Keycloak | CPU request 2 (was 1); memory 1 Gi request, 2 Gi limit. Ready 23:42:07Z with all five realms at 200 |
| Monitoring | Off (the owner, 2026-11-20). Steps 23 to 25 wait for it (#489) |
| Guard | Step 5 no longer builds on the Mac (#545). The watch must be read before each live scenario: run 32 ran scenarios after its stop file (23:11:29Z) |

**What happened on 2026-11-21 evening (facts, with sources):**
- Run 31 and run 32's first attempt were stopped by the guard in step 5, the local image build. In the first attempt, 58 containers in 42 namespaces had a last termination between 18:03Z and 18:31Z (resume.md, "STOP"). #545 (PR #548, `4999dee`): CI builds and attests both images; step 5 imports the digest. Second attempt: step 5 rc 0, no build, no restart outside cmapi.
- Keycloak CPU: the owner asked for more resources. First patch 23:30:13Z; **the coordinator's watcher bug (zsh word splitting) rolled it back**, so the five realms had **two outages, not one**. Re-applied 23:41:12Z, Ready 23:42:07Z, all five realms 200 (`tasks/bu7aebp1k.output`, `bhsovz54t.output`).
- The guard's stop at 23:11:29Z, one missed 3-s check of realm inkcast-prod: scenario 1's revert and scenarios 2 to 4 ran after it. All ended clean (#484 comment, 23:30Z).
- Defect found live and fixed: #551 (`request_events.at` was the transaction's start), PR #553, migration `0007`.

**Merged since the last tracker update (`2997652`, PR #539):**
- #541: the project rules: Sonnet 5.5 drafts documentation and the coordinator oversees it; "Research, then ask". diagram-kit PR #82 is merged (the `/decide` skill and the `agile` as-built method).
- #542 (#485): Swagger and ReDoc docs for the namespace-change operations.
- #544 (#543): the secrets mutation harness runs scripts through Bash (ETXTBSY).
- #540 (#537, #538): the Policies tab, collapsible and paged.
- #547 (#546): docs/13's test namespace names follow CRC's name rule.
- #548 (#545): CI builds the images; step 5 imports by digest.
- #550 (#549): owner secret steps prompt for the token (`deploy/owner-secret.py`).
- #554 (#552): portal checks wait for what an action renders.
- #553 (#551): request events record their own time.

**Waiting for the owner (each comment is a draft posted 2026-11-22T04:12Z):**
1. #484: approval of the Namespaces tab, and whether the gaps (axe, 820 px, keyboard, Remove and Undo, a Submit-side 412 on CRC) may stay on the stand-in and CI.
2. #483: approval of the PATCH contract, and whether 428 may stay CI-proven or needs a live request without `If-Match`.
3. #485: approval of Swagger and ReDoc, and whether the three observations (no dark theme, Swagger UI sideways scroll at 390 px, ReDoc logo refused by the CSP) are accepted or need a follow-up.

**Next, in order:**
1. The owner's approvals above. A story closes only after the owner approves, with a comment citing the proof for each acceptance criterion and the cluster it ran on.
2. Run 33: deploy `8f387bf` on CRC (step 21 runs migration `0007`), with the watch read before each live scenario. Steps 23 to 25 wait for monitoring.
3. The open defects (`gh issue list -R ephico2real2/cmapi --state open --label bug`, 53 on 2026-11-22). In-Progress: #509, #507, #504, #493, #489, #487, #486, #235, #149, #62. Blocked on the owner: #157, #36, #35. In-QA: #169. The rest are Backlog: #474, #473, #461, #376, #373, #372, #321, #315, #314, #309, #292, #291, #287, #276, #273, #266, #265, #264, #263, #260, #259, #258, #257, #256, #250, #248, #243, #237, #236, #220, #207, #189, #170, #167, #150, #147, #60, #59, #33. Each goes through `fix-defect`, in the session it is found.

**Keycloak rollback time (coordinator's measurement):** the watcher started at 23:30:13Z with a 600 s limit, so it patched the CPU request back at about 23:40:13Z; the replacement pod started at 23:40:19Z (read with `oc` at 23:40:45Z). The zsh cause is the coordinator's own diagnosis (memory `feedback-zsh-word-splitting`). This section is written after 05:05Z, the merge of #553.

## Resume here: 2026-11-21, 08:30Z (superseded by the section above)

Supersedes the 2026-11-20 10:15Z section below.

| Item | State |
|---|---|
| `main` | `9ad4de8` (PR #499); PR #525 (#524) merging on green CI |
| CRC | Runs `cd01af1` (OB1 run 30, `workbench/cmapi/ob1-run30/resume.md`), since 05:13:23Z. api and worker `cmapi@sha256:2ef25696...`, portal `cmapi-portal@sha256:4c3b1ec6...`. keycloak-0 restarts unchanged (4). Import token expires 2026-11-28T05:13Z |
| CRC policies | The dev bundle at cmapi `cd01af1` is applied (cmapi-cluster-configs #19, merge `b1a5a35ade`): 40 policies, `hashState: current`, 84 pass and 0 fail; the Policies tab reads "0 failing · 0 clusters off the bundle" (`ob1-run30/screens/p2-after510-policies-1440-light-chrome.png`). The stale `cmapi-metadata-dev-label-cmapi-net-rightsizing-pattern` was deleted by name |
| Monitoring | Off (the owner, 2026-11-20, Mac memory). Steps 23 to 25 of each run wait for it (#489) |
| kind | Deleted |
| Open | Story #484 (Namespaces tab): the implementer (Opus 5.5 high) is building it from the epic-481 design §6 |

**Live on CRC (run 30, installed Chrome, `cmapi.requester`, nothing submitted):** a namespace name with an empty
middle is `abc-dev`, and `payments` gives `abc-payments-dev`; both dry runs answer 200. The middle `-x` is refused at
the field ("Start and end with a letter or digit."), and no request is sent (#511, #512).

**Merged on 2026-11-21:**
- #514 (#512): a namespace middle starts and ends with a letter or digit, in the API, the Kyverno rule, the stand-in and the portal.
- #517 (#516), and cmapi-cluster-configs #20: `ci/kyverno` fails an audit violation only in the namespace folders a pull request changes; others warn; with no first-parent diff, every folder counts as changed.
- cmapi-cluster-configs #19 and #515 (#510): CRC's bundle re-rendered for the metadata keys of #505, and docs/13 says that a change to the configuration needs its bundle pull request before the deploy.
- #519 (#518), #522 (#508, #521): portal check timing. The P9 cause was in the product: the pattern time limit also timed the worker's start-up. Check 7 and the workflow check are split by view.
- #520 (#513), #525 (#524): tests that needed the Kyverno CLI on PATH, or that ran another checkout's `cmapi-tools`.
- #499 (#491, #494, #495, #496, #497, #501, #523): the review defects of #492, reviewed by Codex `gpt-6.2-astra` xhigh, then Fable; `clusterTokens.duration` is at most 2^32 seconds.

**Next, in order:**
1. #484: the coordinator's checks, then Codex `gpt-6.2-astra` high, then Fable; merge on green.
2. Run 31 on CRC with #484 and everything merged since `cd01af1`, with screenshots of the Namespaces tab.
3. #485 (Swagger and ReDoc for the namespace-change operations), #486, #487, #489, #493.
4. The owner chooses the calm mockup variant or the approved one (artifact `9atTm9MrQBFcDCnWMxQLwm`).

**Lessons recorded today:**
- A merge of `main` into a branch, never a rebase of a pushed one: Claude Code refused a `--force-with-lease`.
- A draft PR's red CI is still a finding: #499's service job had failed on a pinned hash before the review.
- A reviewer's "fails on main too" is checked on `main` before it is accepted (retracted for `test_bundle_hash_244`).

## Resume here: 2026-11-20, 10:15Z (superseded by the section above)

Supersedes the 2026-11-19 19:40Z section below.

| Item | State |
|---|---|
| `main` | `fb727b5` (PR #478) |
| CRC | Runs `fb727b5` (OB1 run 27, `workbench/cmapi/ob1-run27/`). api and worker `cmapi@sha256:170d838a...`, portal `cmapi-portal@sha256:272e5224...`, 0 restarts. Live checks 1 to 6 passed. #477: CRC `hashState` current. **Step 23 stopped rc 1** on the first Thanos query: `openshift-monitoring` was scaled to 0/0 at 08:31:47Z during the CRC recovery (a shared service; not touched; #489). Steps 23 (its last line deletes `cmapi-system/cmapi-reader-token`), 24 and 25 (deletes the Keycloak backup) wait for monitoring to come back; then run steps 12, 13, 14, 23, 24 and 25 (docs/13 line 622). Earlier, at about 08:28Z, CRC went down: all cmapi pods' probes timed out and keycloak-0 restarted (4 restarts, last at 08:25:56Z). Another agent recovered it |
| kind | **Deleted.** The owner shut it down ("shut down the kind for now"; `podman stop` at 08:14Z). docs/13 step 2 refuses a deploy while any kind cluster exists, and Claude Code refused `down.sh` for the agent (#487), so the owner ran `deploy/kind-import/down.sh --stale` themselves. Verified: no kind cluster, no `cmapi-imports/cmapi-cluster-kind-cmapi-test`. `cmapi-test-pg` (the test database) still runs. Recreate with `up.sh` only when the owner asks |
| Open PRs | #488 (#479 Phase 1, draft, `review:fable`): implementer's report in; next are the coordinator's checks and the Codex astra xhigh review, after run 27 |

**Merged since run 26:**
- #469 and #478 (#398): CRC's import uses a TokenRequest token; cmapi renews import tokens itself. `clusterTokens {duration, renewBefore | renewBeforePercentage}` is set per instance and per cluster; the rule is halfway at the earliest and 10 minutes before expiry at the latest; the manual path is kept as the fallback. Fable reviewed it, by the owner's exception.
- #471 (#470), #472 (#407), #475 (#429).
- #476 (#244 design) and #477 (#244 S1: bundle hash and `hashState`, Fable-reviewed).

**#398 proven live on CRC** (comment on #398; `workbench/cmapi/token-test-20261120/`):
- a 20m import written by the manual fallback at 09:54:21Z;
- the worker renewed it at 10:05:08Z (due 10:04:20Z) with a 7d token, `renewals_total` success 1;
- the api and worker held it by 10:09:12Z.

**Designed today (owner's requirements):**
- **#479, namespace contract and form:** `docs/reviews/2026-11-20-issue-479/` in PR #488.
  - The name is `<mnemonic>-<name>-<env>`, with both ends locked.
  - The required company keys are added, and the mnemonic fills the team by default.
  - Extra keys go in a closed toggle, empty by default.
  - The expiry calendar is optional, with `enabled: false` for prod. `maxLifetimeDays` never sets a date.
  - The Swagger and ReDoc standard is #480.
- **Epic 8 (#481), change the metadata of existing namespaces:** `docs/reviews/2026-11-20-epic-481-metadata-patch/` (this PR), with stories #483 to #485.

**Next, in order:**
1. When monitoring is back: finish run 27 (steps 12, 13, 14, 23, 24, 25).
2. #488: the coordinator's full suite and contract gate; Codex `gpt-6.2-astra` xhigh review; ruling; merge. Then #479 Phases 2 to 5 (Phase 5 needs the owner's answers on design §8).
3. #483, #484, #485.

**Owner items:** design §8 of #479; the live Claude Docs of docs/01 and docs/02; Kyverno audit → enforce; #244 S2 to S8; #473, #474, #486, #487, #489; restoring CRC's `openshift-monitoring`.

## Resume here: 2026-11-19, 19:40Z (after OB1 run 26; superseded)

Supersedes the 18:00Z section below. Since then: PRs #465 (#396, #397) and #467 merged with every GitHub check passed; OB1
run 26 deployed `main` `7122ec6` on CRC.

| Item | State |
|---|---|
| `main` | `7122ec6` (PR #467) |
| CRC | Runs `7122ec6` (OB1 run 26, `workbench/cmapi/ob1-run26/`): every step rc 0, 25 proof lines passed, watch 0 breaches; api/worker `cmapi@sha256:058da740...`, portal `cmapi-portal@sha256:1b6c8c92...`; keycloak-0 0 restarts; alembic 0006 |
| kind | `KIND_CMAPI_TEST` re-imported by up.sh. **Token expires 2026-11-26T19:27:14Z; rerun `deploy/kind-import/up.sh <cmapi-cluster-configs checkout>` by 2026-11-25T09:51:14Z** |
| Open PRs | None. Nothing running |

**Proven live on CRC (run 26):** `GET /api/v1/clusters` shows `statusSince`, `secretName`, `tokenExpiresAt`, `lastProbeAt`
and `trust` for both clusters (CRC's `tokenExpiresAt` null: #398); `POST /api/v1/clusters/{id}:probe` 200 for operator,
403 for viewer and requester, 404 for an unknown cluster; `cmapi_cluster_token_expiry_seconds` has a KIND_CMAPI_TEST
series and none for CRC; Policies and Capacity render for both clusters (31/31 policies on each; screenshots in
`ob1-run26/screens/`). **Not tested live:** the Git delivery changes (#453, #457 to #460), #455, and a finding appearing
and clearing (#462).

**Next, in order:** mayday job i398 (#398, briefed: see the 18:00Z section for the launch command), then #407, #429 and
#244; then records. Waiting for the owner: the live Claude Docs of docs/01 and docs/02; Kyverno audit → enforce; Fable
reviews of #462 to #465.

## Resume here: 2026-11-19, 18:00Z (stopped by the owner; superseded by the section above)

The owner stopped work at 17:56Z ("Stop current job and do an handover and resume docs"). Read this, then the 17:30Z
section below it, which still holds for how work ships (/houston-mayday) and today's lessons.

| Item | State |
|---|---|
| `main` | `3db1fa8` (PR #466, records) |
| CRC | Still runs `b8ee59e` (OB1 run 25). **Not deployed:** #443, #453, #455, #457 to #460, #462 to #464, #466 |
| kind | `KIND_CMAPI_TEST` (rnd), imported. **Token renew by 2026-11-24T17:30Z** (`deploy/kind-import/up.sh <cmapi-cluster-configs checkout>`) |
| Running | Nothing. The merge waiter of #465 was stopped; no Codex job, no test suite, no deploy is running |

**Stopped mid-way: PR #465 (#396, #397), head `2e5b2f5`, ready for review, labelled `review:fable`, NOT merged.**
- Ruled: round 2's F1, F2 and F4 to F7 accepted; F3 refused (`tlsServerName` is public by the owner's D3 of #434).
- The coordinator's full service suite found two faults; Codex sol fixed both, and the coordinator accepted them:
  `68132a7` (F2 masked raw import values below #420's 8-character minimum, so a 1-character test token turned
  `invalid caData` into `invalid caDa***a`) and `2e5b2f5` (the probe operation added to `MOCKUP-CONTRACT.md` and the
  portal-architecture README).
- Full service suite at `2e5b2f5` on this Mac: **1711 passed, 6 failed**. The 6 are `test_contract_report_337`, which fail
  only here (the `workbench/cmapi/ob1-run/venv` has an old `cmapi-tools` without `openapi render`); CI passes them.
- CI on `2e5b2f5` was running when work stopped (api-contract and portal-mockup passed; the rest pending).
- **To resume:** check `gh pr checks 465`. If every check passed and the head is still `2e5b2f5`, merge it
  (`gh pr merge 465 --merge`), then close #397 by hand if GitHub closed only #396 (it closes only the first `Closes` line).
  If `portal-ui` failed, re-run it once (known flake #347/#410); any other failure goes back to a mayday fix job.

**Briefed, not started: mayday job i398 (#398, CRC's own import token never expires).**
- Briefs pass `brief_check`: `workbench/cmapi/mayday/i398-r1/brief.md` and `i398-r2/brief.md`; plants in `workbench/cmapi/mayday-plants/i398-r*.md`. #398 has `review:fable`.
- Round 1 moves `deploy/crc-reader-import.sh` to a TokenRequest token with both annotations, removes the legacy
  `cmapi-reader-token` Secret if nothing reads it, and records the renewal path. No cluster access in the job; the CRC
  deploy applies it later.
- **To start** (after #465 merges, from an updated `main`): rebuild both briefs with `make_brief.py`, then
  `DRAFT_REPO=ephico2real2/cmapi CODEX_MODEL=gpt-6.2-astra LABELS=review:fable run-pair.sh workbench/cmapi/mayday i398 high high <cmapi-design> cmapi fix/398-crc-import-token main`.

**Next after that, in order:** mayday #407 (portal paged tabs), #429 and #244 (cluster-configs CI); then one CRC deploy
of everything merged since `b8ee59e` (`down.sh` first, `up.sh` after, which renews kind's token); then records.

**Housekeeping for a quiet moment:** `git worktree list` shows 76 worktrees under `workbench/cmapi/`, most for merged
branches. Prune by the Border rules (merged, no open PR, checked just before removal, logged with the SHA).

**Waiting for the owner:** the live Claude Docs of docs/01 and docs/02; Kyverno audit → enforce, per environment; Fable
reviews of every `review:fable` PR (#462, #463, #464, #465) when Fable resumes.

## Resume here: 2026-11-19, 17:30Z (superseded by the section above)

Read this, then the 03:30Z section below it. Sections 4 and 6 to 10 of 2026-11-16 still hold.

| Item | State |
|---|---|
| `main` | `fcb49bb` (PR #464) |
| CRC | Still runs `b8ee59e` (OB1 run 25). **Not deployed:** #443, #453, #455, #457 to #460, #462 to #464 |
| kind | `KIND_CMAPI_TEST` (rnd), imported. **Token renew by 2026-11-24T17:30Z** (`deploy/kind-import/up.sh <cmapi-cluster-configs checkout>`) |
| Podman VM | 4 CPU / 5 GiB (was 8 / 8; the owner chose "Shrink Podman VM" for the Mac's load) |
| In flight | PR #465 (#396 + #397, mayday job i396, astra high): both rounds done, round 2's F1, F2 and F4 to F7 accepted, F3 refused (`tlsServerName` is public by the owner's D3 of #434). The coordinator's full service suite is running; then ready, merge on green CI |

**How work ships now: /houston-mayday** (the owner, 2026-11-19: "use houston may day skills from diagram kit ... codex
astra high and sol (for not complex task)", "Tag all work done with houston mayday with further fable review", "We are
going to merge it and we will just review them later"):
- Claude writes the mission heads (`workbench/cmapi/mayday/heads/<job>-r1.md`, `-r2.md`) and planted answers outside
  the job folder (`workbench/cmapi/mayday-plants/`), builds each brief with `make_brief.py` and checks it with `brief_check.py --plants`.
- `run-pair.sh` with `DRAFT_REPO=ephico2real2/cmapi`, `CODEX_MODEL=gpt-6.2-astra` (complex) or `gpt-6.1-sol` (simple), and `LABELS=review:fable`.
  Round 1 builds and round 2 reviews adversarially; the result is a draft PR.
- Opus (the coordinator) rules from `status.txt` and round 2's `verdicts.md`, checks each round against its plants, runs the
  database and socket tests the sandbox cannot, rewrites the PR body (who wrote what, the ruling), marks it ready and merges on
  green CI at the pinned head. The `review:fable` label marks the PR and issue for a later Fable review. It does not block the merge.

**Merged today by /houston-mayday:**

| Issue | PR | What | Ruling |
|---|---|---|---|
| #417 | #463 | The cluster status `environment-not-served` (never set) removed; a test checks that every listed status has a producer. The 422 problem code is unchanged | Round 2's F1 refused and reverted: its test started a nested pytest that exits on the shared test-database lock |
| #456 | #462 | A cluster import finding is logged once when it appears and once when it clears; recovery at info; first import silent; serialized transitions | F1 to F3 accepted. CI then failed: the tests used `capture_logs()`, blind once structlog caches the logger (`cache_logger_on_first_use`, `core/observability.py:86`). `d351e5e` (Codex sol) replaces the registry's `log` instead |
| #403 | #464 | `statusSince` on `GET /api/v1/clusters` (additive); Capacity and Policies date a disconnected cluster from it | F1, F2 accepted. CI then failed #393's test: F2 moved `read_quotas` off `quota_watch`, the `cache()` seam. `b3980fd` (Codex sol) restores main's lookup |

**Also merged since run 25:** #443 (records), #453 (#424, Git clients' response bodies redacted), #455 (#421, a list without
`items` no longer retires every cluster), #457 to #460 (the Codex review of Git delivery, #444 to #452).

**Next, in order:**
1. Merge #465 (#396, #397).
2. Mayday jobs, one at a time, each `review:fable`: #398 (CRC's import token, astra), #407 (portal paged tabs, astra),
   #429 and #244 (cluster-configs CI and render-on-change, astra).
3. One CRC deploy of everything merged since `b8ee59e`: `down.sh` first, `up.sh` after (renews kind's token).
4. Records after the deploy.
5. Fable reviews of every `review:fable` PR, when the owner resumes Fable.

**Waiting for the owner:**
- the live Claude Docs of docs/01 and docs/02;
- Kyverno audit → enforce, per environment.

**Lessons recorded today:**
- Run the **full** service suite (about 20 minutes, `suite.sh` with no file list) before pushing a mayday branch. Both CI
  failures today were in tests outside the targeted set.
- Test log events by replacing the module's `log`, never with `structlog.testing.capture_logs()`.
- A test must not start a nested pytest: it takes the shared test-database lock (exit 75).
- On this Mac, 6 `test_contract_report_337` tests fail because `workbench/cmapi/ob1-run/venv` has an old `cmapi-tools`
  without `openapi render`. CI passes them. Refresh that venv before relying on a local full run.
- Codex's sandbox cannot create `.git/index.lock` in a worktree. The coordinator commits its change unchanged and says so.

## Resume here: 2026-11-19, 03:30Z (superseded by the section above)

Read this, then the 2026-11-18 sections below it. Sections 4 and 6 to 10 of 2026-11-16 still hold.

| Item | State |
|---|---|
| `main` | `b8ee59e` (PR #435) |
| CRC | Runs `b8ee59e` (OB1 run 25, `workbench/cmapi/ob1-run25/`): 25 proof lines passed; keycloak-0 0 restarts; cmapi's Kyverno bundle applied (31 dev, audit, pass 84) |
| kind | `KIND_CMAPI_TEST` (rnd): Kyverno and 31 rnd policies; import with `tlsServerName: host.crc.testing`. **Token renew by 2026-11-24T17:30Z** (`up.sh <cmapi-cluster-configs checkout>`); every CRC deploy runs `down.sh` first and `up.sh` after |
| Cluster TLS trust | Live (#434): `insecure` allowed per environment by `instance.clusterTLS.environments.<env>.insecureSkipTLSVerify` (default false, prod may set it); `caData`; else the system store + `CMAPI_TRUSTED_CA_FILE` (the OpenShift-injected `cmapi-trusted-ca`, 147 CAs, plus an operator ConfigMap) |
| diagram-kit | #64 (contracts first) and #72 (light only) merged by the owner |

**Next, in order:**
1. Records: issue work tags set by the `/agile` rules (2026-11-19).
2. #424 (SEC: Git client response bodies unredacted) and #421 (a list answer without `items` retires every cluster).
3. A Codex review of #288/#299 (Git delivery code, Opus-only so far).
4. A story: #21 snapshots, for the Capacity tab's usage side.

**Waiting for the owner:**
- the live Claude Docs of docs/01 and docs/02;
- Kyverno audit → enforce, per environment (now possible).

**Lessons recorded:**
- A merge waiter pins the reviewed head and needs every check passed.
- fstrim and image builds are #157 load; resume without rebuild when the images are already pushed.
- Codex runs with its working directory inside the review folder (its sandbox writes only there).

## Resume here: 2026-11-18, 18:00Z (superseded by the section above)

Read this, then the 07:00Z section below it. Sections 4, 6 to 10 of 2026-11-16 still hold.

| Item | State |
|---|---|
| `main` | `721cb64` (PR #423) |
| CRC | Runs `721cb64` (OB1 run 24, `workbench/cmapi/ob1-run24/`). Steps through 22 passed; **step 23 stopped** on `cmapi-db-1` restarted at 15:44:56Z, before the run, caused by the cleanup's fstrim (#157). The stop file is in place, the step-13 backup is kept, and steps 24 and 25 are not run. The owner chose: fix the proof (#425, PR #426), then resume from step 12 |
| kind | **Down** (down.sh ran in run 24). `up.sh` after step 24 re-imports it and renews the 7-day token |
| Portal | All nine tabs on the API; story #302 closed by the owner |
| diagram-kit | #64 (contracts first) and #72 (light only): CI green, the owner merges |

**Next, in order:** review and merge #426; resume run 24 from step 12 (new watch), then 22, 23, the live checks (Quotas
pager, Capacity, Policies, clusters, Swagger), 24, `up.sh`, 25. Then the open defects (#396, #397, #398, #403, #407, #410,
#417, #418, #421, #424) and the #413 leftovers (docs/08 section 4, a not-imported sample, figures #418 and #209).

**Lessons recorded today:**
- A merge waiter checks every check passed and pins the reviewed head.
- fstrim of the Podman VM is heavy load for CRC (#157).
- Agents run local tests only through `suite.sh`, never whole suites.

## Resume here: 2026-11-18, 07:00Z (superseded by the section above)

Start the next session as section 1 of the 2026-11-16 state says, then read this section, then the earlier 2026-11-18
section below it, then "State on 2026-11-17". Sections 4, 6 to 10 of 2026-11-16 still hold.

### Where it stands

| Item | State |
|---|---|
| `main` | `1537977` (PR #400) |
| CRC | Runs `1537977` (OB1 run 23, `workbench/cmapi/ob1-run23/`). `crc-proof.sh` all passed (25 lines, now with the reader's report and node grants). Alembic 0006; 4 pods Ready, 0 restarts; keycloak-0 0 restarts (one probe timeout during the image build). `kyvernoVersion` v1.20.0 (#388 fixed live) |
| Portal | **All 9 tabs on the API.** Capacity added (#400): CRC's group shows 56 % CPU and 45 % memory against the simulated 64 cores / 256 Gi, the node's 7.8 cores / 19.1 Gi beside it, every figure matching `oc`. Policies (#384) shows CRC "off the bundle" (cmapi's bundle is not delivered) and kind "Kyverno not installed" |
| kind | `cmapi-test` on this Mac (podman), imported into CRC as `KIND_CMAPI_TEST`: environment `rnd`, `writes: false` (#399). Reached at 192.168.86.110:16443; pf anchor `com.apple/cmapi-kind` blocks the port from the LAN (lab-only, lost on reboot). **Token expires 2026-11-25T06:22:52Z: rerun `deploy/kind-import/up.sh` before 2026-11-23T20:46Z.** Every CRC deploy runs `down.sh` first and `up.sh` after (owner) |
| Kyverno on CRC | v1.20.0, scoped to managed namespaces, failing open (#386) |
| Agents | None running |

### What was done since the earlier 2026-11-18 section

| Issue | PR | What | Proof |
|---|---|---|---|
| #388 | #390 | `KYVERNO_VERSION` as a global ARG, so the image sets `CMAPI_KYVERNO_VERSION` | CI; podman build; review OB3 (no findings); CRC run 23 |
| #387 | #391 | The CRC proof reads the served report group and checks the reader may list each report kind | CI; review OB3 (1 fix); CRC run 23 |
| #393 | #394 | Unknown or refused committed quota is `unknown`, never `fits` and fresh; `cpu`/`requests.cpu` counted once | CI; review OB3 (1 fix) |
| #302 (Capacity) | #400 | `GET /api/v1/capacity` and the tab: a ledger per cluster, a Node watch, simulated basis with allocatable beside it, stale kept and marked. Two designs, arbitrated, with the owner's four answers (`docs/reviews/2026-11-18-issue-302-capacity/`) | CI; review OB3 (4 findings fixed: a cache-rebuild race that read fits, three config faults); CRC run 23 |
| #15 | #399, #401 | kind imported as a second cluster (scripts `deploy/kind-import/`); docs/02 says the hub-to-cluster network path is a site prerequisite cmapi consumes | CI; review OB3 (3 fixes); run 22 and 23 |

**The owner's decisions (2026-11-18):** Capacity's check stays on `simulatedCapacity` with allocatable shown beside it;
`nodes` read for cmapi-reader everywhere; ship Capacity live without snapshots (#21 later); stale clusters keep their
last figures, marked; kind reached on the LAN with a pf rule; delete kind before each CRC deploy, re-create after.

### What is next, in order

1. **#347** (portal CI flake, three re-runs in two days) and #392.
2. Story #302: all its tabs are live; the owner approves its closure (proof per criterion on the issue).
3. Open defects: #395 (pin substring), #396 (TLS mode and expiry in `/clusters`), #397 (probe route), #398 (CRC's import
   token never expires), #402 (Policies double read), #403 ("unreachable since"), #404 (empty not-imported detail), and the
   earlier list (#353, #357, #360 to #364, #372, #373, #375 to #377, #379 to #381); deferred #382, #383; follow-up #365.
4. Deliver cmapi's policy bundle to CRC (not asked yet).

## Resume here: 2026-11-18 (earlier; superseded by the section above)

Start the next session as section 1 of the 2026-11-16 state says, then read this section, then "State on 2026-11-17"
below it for the #328 program and the owner's decisions of that day. Sections 4, 6 to 10 of 2026-11-16 still hold.

### Where it stands

| Item | State |
|---|---|
| `main` | `6565d9d` (PR #384). CI green on its head 39aa002 (one re-run of `portal-ui` for the known flake #347) |
| CRC | Runs `6565d9d` (OB1 run 21, `workbench/cmapi/ob1-run21/`): `crc-proof.sh` all passed (24 lines); alembic 0006; 4 pods Ready, 0 restarts; keycloak-0 0 restarts. The run stopped once at step 22 when realm `corp` missed one 3 s watch poll during the rollout (no restart, snapshot equal to s0; evidence on #157); the owner said resume |
| Kyverno on CRC | **Installed** 2026-11-17 at the owner's request: v1.20.0 (chart 3.10.0), namespace `kyverno`, `deploy/kyverno/crc-values.yaml`, docs/13 "Kyverno" (#386). Webhooks see only `cmapi.net/managed=true` namespaces and fail open; background and cleanup controllers off. cmapi's policy bundle is **not delivered** to CRC, so the Policies tab shows CRC "off the bundle", 31 missing |
| Portal | 8 of 9 tabs on the API: Policies added (#384). Capacity is next (#302) |
| Agents | Implementer on #388 and #387 (two PRs) |

### What was done on 2026-11-17 and 18

| Issue | PR | What | Proof |
|---|---|---|---|
| #337 | #370 | Report-only API contract diff of a Helm values change (`cmapi-tools openapi render`, reusable workflow) | CI; review OB3 |
| #366, #374 | #378 | Operators protect a namespace from deletion from the portal (`namespaces:protect`, `/me` operator, `protectedBy`); removing protection needs approver-platform; `do-not-delete` operator-only | CI; review OB3; CRC run 20 (req-20261117-0004 and -0005, cluster-configs PRs #15, #16; delete refused 422 `namespace-protected`) |
| #302 (Policies) | #384 | `GET /api/v1/policies/results` and `/rejections`; the Policies tab; migration 0006 `policy_rejections` (username only, retention 90 days by default); `cmapi.net/policy-digest`; the `Policy` schema. Two designs, arbitrated (`docs/reviews/2026-11-17-issue-302-policies/`) | CI; kind with Kyverno v1.20.0 audit; review OB3 (4 findings, fixed: unknown counts null, chunked list memory 276 to 71 MiB, drift totals, an unused gauge); CRC run 21: results, a stored refusal (username only), the tab at 1440 and 390 px |
| — | #386 | Kyverno on CRC: the values and what was measured | CRC: a no-op probe policy showed the scoped, fail-open webhook |
| #385 | in #384 | A migration test named 0004 "a later release" | CI |

**The owner's decisions:** `do-not-delete` is operator-only; the contract report runs where the Helm values live; stored
refusals show the username only (never email, employee ID or justification); deploy, then Policies; install Kyverno on CRC.

### What is next, in order

1. #388 (the image's `CMAPI_KYVERNO_VERSION` is empty, so the pinned-CLI start check is off and the tab says no CLI is
   pinned) and #387 (docs/13 claims a proof line `crc-proof.sh` lacks): PRs being built, then review, merge, deploy.
2. **Portal slice 4, Capacity** (#302).
3. Deliver cmapi's policy bundle to CRC through cluster-configs, so the Policies tab shows real results (not yet asked).
4. Open defects: #347, #353, #357, #360 to #364, #372, #373, #375 to #377, #379 to #381; deferred: #382, #383; follow-up #365.

### Waiting for the owner

- The live Claude Docs of docs/01 and docs/02: this account cannot read them. Open the doc's "Start chat", or share edit
  access. docs/02 still says "cmapi-operator and above" and lacks `do-not-delete`.

## State on 2026-11-17 (superseded by the section above)

Start the next session as section 1 of the 2026-11-16 state below says, then read this section first: it replaces that
state's sections 2, 3 and 5. Sections 4, 6 to 10 still hold, with the changes listed here.

### Where it stands

| Item | State |
|---|---|
| `main` | `7ba5d78` (PR #368). CI green on every merge of the day (last full run on `main`: c7ab6c4, all 7 jobs) |
| CRC | Runs `7ba5d78` (deployed 2026-11-17, OB1 run 19, `workbench/cmapi/ob1-run19/`): `crc-proof.sh` all passed; Swagger shows the required keys; `/api/v1/metadata-keys` 200 + 304; the New namespace form refused a Team DL outside the domain on its field and created `cmapi-live-f` (req-20261117-0003, cluster-configs PR #14, synced in 25 s). keycloak-0 0 restarts. **Kyverno is not installed on CRC**, so the audit default and PolicyReports are not checked there, and the cluster-configs bundle was not re-rendered. The first build stalled the node for 29 s (#157) and a test user was locked during the proof (#373) |
| Portal | 7 of 9 tabs on the API: Expiration added (#318). New namespace now builds its fields from the instance's metadata config (#336). Policies and Capacity are next (#302) |
| Agents | #337 (step 7 below): two designs, then the build |

### What was done on 2026-11-17: required labels and annotations (#328)

The owner asked for #328 to be designed before it was built (2026-11-16). Two designs, one model family (Codex out of
quota until 2026-11-18 14:09, Fable paused), arbitrated in `docs/reviews/2026-11-16-issue-328/arbitration.md`. Built in
this order, each PR reviewed by OB3 (Opus 5.5), each review's fixes applied unchanged after the coordinator re-ran their
tests, each review record in `docs/reviews/`:

| Step | Issues | PR | What it does |
|---|---|---|---|
| 1 | #330, #331 | #340, #341 | The validator refuses a key with an empty prefix (`/foo`); `*` no longer admits unprefixed keys. A held invalid key can still be removed |
| 2 | #335 | #339 | Helm values `metadata:` (the whole file), with `values.schema.json`; `configFiles` stays as a fallback |
| 2b | #342, #343 | #344 | **Kyverno defaults to audit** (owner); cmapi's own checks refuse, with or without Kyverno; the 422 lists Kyverno's findings beside cmapi's |
| 3 | #332, #338 | #346 | The loader refuses patterns outside the common subset of Python `re`, RE2 and ECMA-262; one anchored pattern shared by validator, Kyverno and schema; config shape checks |
| 4 | #328, #334 | #350 | Required labels and annotations are schema fields in `/openapi.json` and Swagger, generated per instance; generated examples; 14 accepted breaking lines |
| 5 | #333, #345, #356 | #354 | Kyverno covers allowOther prefixes and limits; no false `fail` in background scans; policy names within 63; OLM and Pipelines prefixes reserved |
| — | #348, #349 | #351, #352 | Values matched with RE2 (linear time; `google-re2` added); curl samples accepted |
| — | #358 | #359 | Company profile (owner): line of business free text, critical level 0 to 6, mnemonic 3 or 4 letters |
| — | #355 | #367 | YAML written so Kubernetes tools read every string as a string (`y`, `n`, timestamps) |
| 6 | #336 | #368 | `GET /api/v1/metadata-keys`; the New namespace form from the config, pattern checks in a Web Worker |
| 7 | #337 | open | A report-only contract diff in the cluster-configs CI |

**The owner's decisions of 2026-11-17** (also in memory):

- Kyverno runs in **audit** by default for its detail; cmapi's core logic holds every rule and refuses, and works with
  `policy.engine: none`. The portal's Policies tab shows the clusters' PolicyReports (#302).
- The keys are set through the Helm values (#335). The read path for Git hosts is **Git with the bot's key** (host-neutral);
  a PR adapter per host is still needed for open, status and merge (section 6, item 1 of the 2026-11-16 state: decided).
- Sample values (`abc`, `amgsst`) are examples, never rules. Company LOB is free text, CL 0 to 6, mnemonic 3 or 4 letters.
- The five #328 questions: accept the 14 breaking lines; the portal form from the config; refuse a required key with no
  `example`; a report-only diff in the config repo's CI; clients generated from each instance's own `/openapi.json`.

### What is next, in order

1. **#337** (PR #370, in review) and **#366** (protect from deletion, building; with #374), then deploy them to CRC.
2. **Portal slice 4, Policies** (#302 and its comments: PolicyReport results, plan-time Kyverno warnings, the mode of each
   environment), then **Capacity**.
3. **Open defects from today:** #347 (portal flake: PatternFly tab scroll-button transitions), #353 (a lone surrogate in an
   annotation with no rule), #357 (CI does not build the API image), #360 to #364, #362 (the "any value" wording).
4. **Follow-ups:** #365 (editor for allowOther keys), #366 (operator flag on `/me`, owner to confirm).
5. Then the 2026-11-16 list from its item 2 on: portal fixes, Git follow-ups, GitLab and Bitbucket adapters, the queue.

### Waiting for the owner

- The live Claude Docs of docs/01 and docs/02 (the exports in the repository are updated; the live docs are not in this
  account's list or not owned by it).
- #366: may operators set `cmapi.net/protected` from the portal?
- Titles for the company keys in the New namespace form (none today; the keys show).
- From 2026-11-16: the leaner process (mutants once per slice), a Gitea validation, `cmapi-live-a`'s expiry.

## State on 2026-11-16, 19:33Z (sections 2, 3 and 5 superseded by the section above)

### 1. How to start the next session

Open Claude Code in `/Users/olasumbo/gitRepos/cmapi-design` and say:

> Read `HANDOVER-AND-RESUME.md` and `build-tracker.md` on `main` (section "Resume here"), check the state with the commands
> in section 9, then continue with the first item of section 5.

The coordinator's memory notes in `~/.claude/projects/-Users-olasumbo-gitRepos-cmapi-design/memory/` load by themselves and
hold the standing rules (section 7).

### 2. Where it stands

| Item | State |
|---|---|
| `main` | `0c0fcb0` (PR #316). No PR open except this records PR, which merges with this update |
| CRC | cmapi `525ca27` runs on CRC: api, worker, portal and cmapi-db. `crc-proof.sh` passed there. keycloak-0 has had 0 restarts since the CR fix of 2026-11-15 |
| Git delivery | The Git layer over **SSH** with the bot's key, plus a thin PR adapter for GitHub (#286). Proven with real requests |
| Portal | 6 of 9 tabs on the API and live on CRC: Requests, New namespace, Approvals, Workflow, Quotas, KPIs. Expiration, Policies and Capacity are next (#302) |
| Agents | None running |

### 3. What was done (2026-11-14 to 2026-11-16)

**The full request flow on CRC.**
- #269 (full flow, apply mode) and #270 (BUG-64, backup) merged.
- #272 (BUG-65, one test session per database) merged.
- #277 (crc-proof fixes: BUG-67, BUG-68, BUG-70) merged.
- docs/13 was run from a clean start (OB1 run 9), and every proof passed on CRC.

**Git delivery redesigned (#286).**
- **Why:** the owner's fine-grained token could not read GitHub's Checks API (BUG-69 #279), so the bot's PRs never merged. The owner then said Git delivery must not depend on GitHub features: "a token or ssh keys", always a PR, never a push to `main`.
- **Design:** Fable 5.2 and OB1 (Opus 5.5) each designed it alone, and the coordinator arbitrated. The record is the comment on #286 and `docs/reviews/2026-11-15-issue-286/`.
- **What was built:** PR #288 (`21a7f47`):
  - a Git layer: a bare partial clone in an emptyDir, a worktree per request at `<workdir>/<cluster>/<requestId>`, and branch `cmapi/<cluster>/<requestId>`;
  - a thin PR adapter;
  - apply before merge, with the new states `applied` and `merge_failed`;
  - the sweeper and `git_reconcile`;
  - structured `git_op` logs.
- **Review:** 7 findings fixed, among them a cancel-versus-merge race. BUG-74 #293 (job-claim order) was found and fixed while validating.
- **Superseded:** #285 (GitHub statuses) and cmapi-cluster-configs#3 are closed.

**The identity is the machine user `cmapi-git-bot`.**

| Object | Holds | Mounted in |
|---|---|---|
| Secret `cmapi-git-bot` | The API token, for the PR only | api and worker |
| Secret `cmapi-git-bot-ssh` | `kubernetes.io/ssh-auth`, the private key | worker only |
| ConfigMap `cmapi-git-bot-known-hosts` | GitHub's ed25519, ecdsa and rsa host keys | worker only |

- The owner made the SSH key on 2026-11-16, and CRC has used SSH since PR #299 (`0a805b0`). Fingerprint: `SHA256:R7En1nykzQtx0+6OB46qo+i8B+PK1m3ZaWmkMRPw+gY`.
- `/etc/passwd` stays `0644`: CRI-O adds the pod's UID. nss_wrapper is used only where no runtime adds it.

**The portal.**
- **Slice 2** (#300, PR #305): New namespace, Approvals and Workflow. The review found 4 defects, among them the Idempotency-Key per body and a submit of an unplanned form.
- **Slice 3** (#301, PR #313): Quotas and KPIs. The review found 1 defect: a 412 did not lead to reading the namespace again.
- Both are proven live on CRC with Playwright through the real Keycloak sign-in. Screenshots: `cmapi-portal-ui/screenshots/slice-2-crc/` and `slice-3-crc/`.

**Docs.**

| Doc | What it holds |
|---|---|
| docs/19 | How to connect cmapi to Git: bot, token, SSH, known_hosts, rotation, troubleshooting |
| docs/14, "Who a request is from" | The RBAC figure, in its light theme; the test users |
| docs/04 | How to choose an Idempotency-Key |
| docs/18 | Where `emailDomains` is set |
| Figures | `docs/diagrams/git-delivery/` and `docs/diagrams/rbac-identity/` |

**Requests proven live on CRC.**

| Requests | Config repo PRs |
|---|---|
| req-20261115-0001, req-20261115-0003 | #5, #6 |
| req-20261116-0001, over SSH | #7 |
| req-20261116-0002 to req-20261116-0005, from the portal | #8 to #11 |

Namespaces `cmapi-live-a` to `cmapi-live-e` exist and are the proof; leave them.

**Cleanup.**
- Secret `cmapi-git` (the owner's token) is deleted; nothing read it.
- 72 merged branches deleted. The two closed-PR branches are kept at `refs/pull/285/head` and `refs/pull/165/head`.
- 78 worktrees removed.

### 4. The direction (decided, do not reopen)

**Delivery.**
- Plain Git with one credential: SSH key or token.
- A thin PR or MR adapter for each host: GitHub (built), Gitea (built), GitLab and Bitbucket (next).
- Always a PR; cmapi never pushes to `main`.
- The gate is cmapi's own plan-time kubeconform and Kyverno checks plus approval. Host CI is off by default; when on, cmapi reads commit statuses only, never GitHub's Checks API.
- In apply mode: apply, confirm by a read, then merge, pinned to the applied sha. In argocd mode, and for every delete: merge first.

**Storage.** Git stays the store of desired state; PostgreSQL holds the workflow state. The owner's alternatives were weighed and rejected for now: a PVC, PostgreSQL as the store, OCI, SeaweedFS.

**Identity.**
- A person submits as themselves: the request records the token's `sub`, username and employee_id.
- A tool submits for a person with `onBehalfOf` (built: `core/identity/checks.py`). A person sending `onBehalfOf` is refused.
- Token exchange (RFC 8693) is the proposed stronger form.

**Diagrams.** diagram-kit `/visual`, rendered with `~/gitRepos/diagram-kit/.venv/bin/diagram-render`. Both themes are rendered, and **only the light theme is embedded and published** (the owner's choice).

### 5. What is next, in order

1. **Portal slice 4 (#302): API first, then each tab.** Start with **Expiration**: a list endpoint of namespaces by expiry, since `expiresAt` and `:extend` exist. Then **Policies** (Kyverno results and rejections), then **Capacity** (the snapshots). Each endpoint goes through the contract gate: OpenAPI, samples and docs/04.
2. **Portal fixes:** #309 (the text says Argo CD and host CI in apply mode), #307 (the Workflow scenario button keeps its first status), #306 (ProgressStep warnings).
3. **Git delivery follow-ups:** #289 (the chart mounts the Git layer), #273 (the chart's CRC values), #294 (BUG-75, event timestamps out of order), #295 (BUG-76), #291 (BUG-72, a mode switch stalls), #292 (BUG-73, the citation tool).
4. **GitLab (#286 PR-B), then Bitbucket (PR-C).** The owner's read-path decision (section 6, item 1) comes before PR-B.
5. **The rest of the queue:** #282 (Idempotency-Key in Swagger, CLI and SDK), #283 (Swagger token lifetime), #276 (PERF, the first plan took 27.7 s), #287, #303, #304, #310, #311, #312, #314, #315, #225 (2-3 replicas), #228, #236, #237, #248, #249, #256-#260, #263-#266, #207-#209, #200.

### 6. Decisions only the owner can make

1. **Before PR-B:** how the API pod reads the repository at plan time. Through Git with the bot's credential (host-neutral), or each host's read API (as PR-A does for GitHub).
2. **#290:** a revert of a change that was applied and never merged. Fable proposed a `restore_apply` job.
3. **Real people.** Realm `cmapi`'s LDAP users filter `(uid=cmapi.*)` admits only the 13 test users. Widening it to the real directory is a decision for each environment.
4. **The bot's own token.** Secret `cmapi-git-bot` still holds a copy of the owner's token, so PRs show `ephico2real2` as author; the commits already name `cmapi-git-bot`. To change it, make a fine-grained token as `cmapi-git-bot` (docs/19, section 2) and load it with that section's `oc apply` lines.
5. **Earlier, still open:** diagram-kit PR 64 (merge), #227 (branch protection needs GitHub Pro), the KPI targets, #149, #150, #167, 409 vs 422 for an idempotency replay, the problem type host.

### 7. Who does what, and how a change ships

| Role | Who |
|---|---|
| Implementer | Opus 5.5 at `high`, a fresh background agent per task, briefed with the issue, files and claims |
| Designs | Two independent designs (two model families when Fable has quota), arbitrated by the coordinator, for anything structural |
| Review | One adversarial review per PR, by a separate Opus 5.5 or Codex (interchangeable). Every finding has its full fix as a patch and a test that fails before and passes after |
| Coordinator | Applies the accepted fixes, runs the before and after tests itself, merges when GitHub CI is green on the exact head, deploys to CRC through a briefed agent, and keeps these records |
| Docs | Sonnet 5.5 |

Fable is paused unless the owner asks; the owner used it on 2026-11-15 with about 6% of its quota left. CI is **GitHub Actions only**; local CI is not used.

**Standing rules, learned this session (also in memory):**
- Don't idle on an owner input: check what it really gates, and run the rest.
- Never a "quick fix" on a hypothesis: find the true layer, and run the proof before and after.
- Before a delete, prove it is merged. A branch from a closed PR is listed, not deleted.
- Order-dependent tests mean the full suite is not proof: run the failing files alone.
- Never trust a tool's "fix" hint: read the diff. `doc-citations --write` once recorded the wrong text.
- Read a figure's PNGs before calling it done, and render with the kit's own renderer.
- No Co-Authored-By or "Generated with" lines, ever.

### 8. Rules that do not bend

- **CRC is shared.** Change only realm `cmapi` and `cmapi-*` LDAP entries. Test namespaces on CRC use `cmapi-` names only.
- Never restart the VM or a shared service. Delete only what cmapi created.
- No secrets in git, logs or command lines: tokens go from the clipboard on stdin, and passwords from the Secret on stdin.
- TLS verification is always on.
- A permission refusal stands.

### 9. Check the state before acting

```bash
git -C /Users/olasumbo/gitRepos/cmapi-design fetch -q && git -C /Users/olasumbo/gitRepos/cmapi-design log --oneline -1 origin/main
gh pr list --state open
curl -s https://cmapi.apps-crc.testing/api/v1/version          # expect commit 525ca27 (or newer, if deployed since)
oc get pods -n cmapi
oc get pod keycloak-0 -n keycloak -o jsonpath='{.status.containerStatuses[0].restartCount}'   # 0
oc logs deploy/cmapi-worker -n cmapi | grep -m1 ssh_key_fingerprint
```

**Where things are.**
- **The repository:** `/Users/olasumbo/gitRepos/cmapi-design` (`main`).
- **The records:** these three files, on `main`.
- **Agent notes and logs:** `/Users/olasumbo/gitRepos/workbench/cmapi/ob1-run*` and `review-*`. The CRC runs are `ob1-run9`, `ob1-run11`, `ob1-run13` and `ob1-run15`; each has a `resume.md`, `run.sh` and `live-ui.mjs`.
- **The test DB lock:** `/Users/olasumbo/gitRepos/workbench/cmapi/ob1-run5/tools/suite.sh` (one service-suite session at a time).
- **The diagram renderer:** `~/gitRepos/diagram-kit/.venv/bin/diagram-render`.

### 10. The stories (#13 to #29) and which need a Fable review

A story closes only on the owner's approval, with the proof for each acceptance criterion (CLAUDE.md). None is closed yet. Read from GitHub on 2026-11-16: the sub-issue counts are closed of total.

| Story | Subject | Sub-issues | Built and proven | Left |
|---|---|---|---|---|
| #13 | Production service, durable request store | 20 of 23 | Service, PostgreSQL (CNPG), API docs; CRC | 3 open sub-issues |
| #14 | OIDC identity, directory, roles | 5 of 8 | PKCE, client credentials, `onBehalfOf`, RBAC; 13 LDAP users on CRC | Realm users filter for real people (owner); token exchange (proposed) |
| #15 | Cluster imports, live read endpoints | 0 of 0 | Not started as a story | Not broken into issues |
| #16 | Telemetry and KPI baseline | 6 of 7 | `/admin/kpi`, KPIs tab live on CRC | #147 (30-day window), #311; KPI targets (owner) |
| #17 | Namespace plans, metadata, submission | 2 of 2 | Plans, metadata (#215), LimitRanges; New namespace tab live | Owner approval to close |
| #18 | Approval decisions, protected Git delivery | 6 of 13 | Approvals; Git delivery #286 live over SSH; #61 closed today | #286 PR-B and PR-C, #289-#291, #59, #60, #200, #227, #228, #249 |
| #19 | Worker recovery, Argo sync, history | 1 of 2 | Recovery, apply mode on CRC | Argo CD mode not run on CRC (Wave 5) |
| #20 | Signed-in portal | 12 of 23 | 6 of 9 tabs live on CRC | #302 (slice 4), #304, #306, #307, #309 and older UX items |
| #21 | Capacity snapshots, safe placement | 0 of 2 | Capacity snapshots in the API | #303 (placement API), the Capacity tab (#302) |
| #22 | Quota plans, usage, auto-approval | 4 of 7 | Quota plans, custom tier, Kyverno modes; Quotas tab live | #211, #232, #287, #310 |
| #23 | ServiceAccounts, allowlisted grants | 0 of 0 | Not started | Not broken into issues |
| #24 | ServiceAccount token issuance | 0 of 0 | Not started | Not broken into issues |
| #25 | Expiration, controlled deletion | 0 of 0 | `:extend` and prune exist | Expiration list API and tab (#302) |
| #26 | Adoption, policy visibility, recoverable ops | 0 of 3 | Adoption design (#239, Fable-reviewed) | Build (#250 D17 and on), Policies tab (#302), #290 |
| #27 | Reports, efficiency, notifications | 0 of 0 | Not started | Not broken into issues |
| #28 | Releases, SDK, operational readiness | 0 of 7 | Plain manifests and CRC runbook (docs/13) | Chart (#289, #273), CLI and SDK, #225 replicas |
| #29 | Rightsizing, placement backtests | 0 of 0 | Not started | Not broken into issues |

**Which work needs a Fable review.** CLAUDE.md wants a second model family on each change. Fable reviewed everything up to PR #245 on 2026-11-14, and #286's design (D1, D2 and D4). Since then, Codex reviewed #247 and #255, which counts as a second family. **Opus alone reviewed work that Opus wrote** in the PRs below, so those have had no review from another family. Ranked by risk:

| Rank | Story | PRs (Opus wrote, Opus reviewed) | Why | Size |
|---|---|---|---|---|
| 1 | #18 (#286) | #288 Git layer and PR adapter (+5,661 lines), #299 SSH | Delivery to Git and to the cluster: the lock, `applied` and `merge_failed`, leases, secrets handling. Fable reviewed the design, not the code | Large |
| 2 | #20 and #22 | #305 portal slice 2, #313 portal slice 3 | Writes from the browser: Idempotency-Key, plan then submit, If-Match. The Opus reviews found 4 and 1 real defects, so another family may find more | Medium |
| 3 | #18 | #269 full flow (deliverer ClusterRole and VAP), #272 test-DB lock | RBAC of the worker on the cluster | Small |
| 4 | #13 and #94 | #270 backup checks, #277 crc-proof | Scripts; proven on CRC many times | Small, low risk |

No Fable review needed: the docs-only PRs (#274, #284, #296, #297, #298, #308, #316), and #247 and #255 (Codex).

**Brief for Fable,** with the precise-artifact rule (CLAUDE.md): give it the exact PR, the file and line ranges, and the claims to confirm or refute. For #288, reuse the 11 claims of the Opus review (`workbench/cmapi/review-288/`); Fable checks them independently and adds its own. For #305 and #313, reuse C1-C9 and C1-C8 (`review-305/`, `review-313/`). Every finding needs its full fix and a test that fails before and passes after. Fable's quota was about 6% on 2026-11-15: run rank 1 first, narrowly, writing findings to a file as it goes.

---

## History: the states before 2026-11-16 (superseded by "Resume here")

## State on 2026-11-15, 05:00Z: read this first

This section supersedes the older sections below where they differ. In particular, "Local CI is the merge gate" and the #157 stop are no longer in force.

**The current rules** (the owner, 2026-11-14):

| Rule | The owner's decision |
|---|---|
| CI | GitHub Actions is the only CI and the merge gate ("Ok great dont use it", "Use github"). Local CI is not used. PR #165 was closed for this reason |
| Who codes | Opus 5.5 at `high` codes and designs. Fable is stopped |
| Review | One adversarial review per PR, by Codex `gpt-6.1-sol` or a separate Opus 5.5 at `high`. The two are interchangeable. The reviewer writes the full fix and a test for each finding |
| Applying the review | The coordinator applies the review's fixes, validates them with a before run and an after run, and merges ("You do the change yourself after 1st review and validate it") |
| Docs | Sonnet 5.5 writes the docs |

**Keycloak (#157).** With the owner's approval, the shared Keycloak CR now has a 1000m cpu request and a liveness `failureThreshold` of 10. Before that, the liveness probe killed Keycloak when CPU starved it. The patch restarted Keycloak once for every realm. Since then, keycloak-0 has had 0 restarts through OB1 run 9's steps 0 to 10, measured before and after each step. Add these CR values to any repository that manages that CR.

**Merged since the table below:**

| PR | Commit | What |
|---|---|---|
| #234 | `72b5094` | #215: configurable metadata |
| #240 | `20500db` | #213: Kyverno engine and mode for each environment, CLI v1.20.0 |
| #245 | `6f8ec6d` | #212: Kyverno policies rendered from the configuration |
| #239 | `62cbffd` | The adoption design for story #26 (D1 to D19), docs/02 "Adoption", the figure |
| #238 | `7ddfd10` | #226 PR-A: the nginx front door. Closes #206 |
| #247 | `f11d2b4` | #226 PR-B: the front door in the plain manifests. The Route has `haproxy.router.openshift.io/timeout: 130s`, because nginx's worst case is 2 tries × (2 s + 60 s) = 124 s |
| #255 | `1e67e64` | #253: separate CPU and memory LimitRanges (`<ns>-limits-cpu`, `<ns>-limits-memory`). The storage LimitRange is off by default and turned on by `storageLimitRange.enabled: true`. The review's F1 to F5 are applied, with tests |
| #254 | `9407d8e` | Docs pass: `docs/18-configuration.md`, data-model columns. The gaps it found are filed as #256 to #260 and #263 to #266 |
| #270 | `379dea8` | BUG-64 #268: the backup's checks read the dump to its end, so `oc exec` ends cleanly on CRI-O |
| #269 | `a91ffdc` | #267, #97: the full request flow on CRC (GitHub, `writes: true`, `delivery.mode: apply`), a least-privilege `cmapi-deliverer`, and a separate CA trust for the Git provider. The review's F1 is applied by the coordinator: its test went from 1 failed to 1 passed, and the full service suite passed 897 |
| #272 | `08f7fe5` | BUG-65 #271: one service-test session per database, by an advisory lock. A second session exits with 75. The review's five fixes are applied by the coordinator: its test went from 5 failed to 7 passed. The proof rows were run again and their logs saved in `workbench/cmapi/ob1-run8/logs/` |
| cmapi-cluster-configs#1 | (merged) | The config repository's CI posts `ci/kubeconform` and `ci/kyverno` |

**CRC: OB1 run 9, on `main` 08f7fe5** (`workbench/cmapi/ob1-run9/resume.md`, run from the worktree `workbench/cmapi/crc-run9`):
- **Rollback.** Run 8's objects stopped step 3. The coordinator ruled for a clean slate, so OB1 ran `deploy/crc-rollback.sh --yes` (exit 0). It removed only cmapi's objects, plus the 13 test users, the 10 groups and their Secret from LDAP. The digest of the rest of the directory, `e924078d4c39`, was the same before and after. The other realms showed no difference.
- **Steps 0 to 10** of docs/13 then passed on the empty slate, with images `cmapi@sha256:ef422cd1…` and `cmapi-portal@sha256:0bc6a847…`.
- **Step 11 waits for the owner** to load Secret `cmapi/cmapi-git` (key `token`). The token is fine-grained, for `ephico2real2/cmapi-cluster-configs` only, with an expiry. Its permissions are Contents RW, Pull requests RW, Commit statuses RW, Checks R and Metadata R. OB1 checks for the Secret every 5 min until 06:35Z.
- **Not run yet:** steps 11 to 25 and all the live tests.

**Filed this round:** #273 BUG-66 (low, Backlog): `deploy/environments/crc.yaml` still names the Gitea stand-in and `delivery.mode: argocd`. Only the Helm path reads it.

**Next:**
1. The CRC run completes, then the live tests: sign-in, Requests, the namespace flows ending in a bot PR and an apply, the LimitRanges with the D19 pod-defaults proof, metadata, Kyverno, KPIs, ReDoc and Swagger, the Route timeout. Each gets a screenshot through the Route.
2. Then the queue: D17 (#250), #228, #225, #236, #237, #220, #248, #249, #256 to #260, #263 to #266, #273, Wave 6, #207 to #209, #200.

**The owner's open items:**
- diagram-kit PR 64 (merge)
- #227 branch protection (needs GitHub Pro)
- the KPI targets
- #149, #150 and #167
- 409 or 422 for an idempotency replay with another body
- the host for the problem type base

## Where these files are

This file and `build-tracker.md` are at the root of the repository, on `main` from PR #89. Keep them current on the working branch. The auto-memory note `project-cmapi-resume-point` points here.

To start the next session, paste this:

> On branch `ldap-rbac-names`, in the worktree `/Users/olasumbo/gitRepos/cmapi-design-crc`, read `HANDOVER-AND-RESUME.md`, `build-tracker.md` and `docs/reviews/2026-11-06-pr112/README.md` in full, then continue from the next action in the tracker. Check the state
> first. Update both documents as you go.

## The goal

Build all of cmapi and deploy it on CRC (OpenShift Local) on this Mac: the service, the portal on the real API, the `cmapi`
CLI and `cmapi-sdk`, with a full end-to-end walk from a clean start and screenshots of the running app.

## State on 2026-11-13, at the end of OB1's run: read this first

OB1 (Fable 5.2) ran as a background agent of the coordinator from about 08:45 UTC on 2026-11-13. It had two stops, and lost nothing at either: from 09:45 to 10:24 UTC (`403 authentication_failed`), and from about 11:45 to 13:53 UTC (Fable's 5-hour usage limit). At each resume OB1 read `git status`, `podman ps`, `pgrep` and the pull requests' checks before it went on. Its resume file is `/Users/olasumbo/gitRepos/workbench/cmapi/ob1-run/resume.md`, and its reports are in that folder, outside git.

### The shared Keycloak restarted: #157 (PERF-01). The owner decides what comes next

`keycloak-0` was killed at 08:58:42 UTC (exit 137) and ran again from 08:59:37 UTC. OB1's first kind run for #91 was running on this Mac at that time, with other test jobs, at a load average of 13 to 16. OB1 found the restart at 11:10 UTC, in the read-only checks before the CRC run. Later kind runs gave failed probes and no restart. Each realm answered 200 at 11:10 UTC. cmapi wrote nothing to namespace `keycloak`.

As the prompt says for a Keycloak restart, OB1 stopped all CRC work, took no action on Keycloak and reports it. So **the Wave 1 run on CRC did not start.** OB1 also runs no kind cluster on this Mac again. The owner decides two things:

1. Whether the CRC run starts after this restart.
2. How kind proofs run while CRC is up on the same Mac. The options are in #157.

### Local CI is the merge gate, from 14:57 UTC on 2026-11-13

The owner: "use local ci for all work and forget the githiub", and "tell ob1 to use this going forward". The rule is in `OB1-PROMPT.md`, "Local CI is the merge gate". Each pull request that OB1 merged before that time had GitHub Actions green on its exact head. From then on the gate is `act-ci.sh` of `/setup-local-ci`, with each job at exit 0 on the exact head, and the pull request says so.

### What is done

| Item | State |
|---|---|
| PR #112 | Merged as `99093d8`: #118, the second pass by Codex `gpt-6.1-sol` with three fixes (#136, #137, #138), CI green on the exact head |
| The `/agile` sweep | Done for each open issue. Milestones `W1` to `W9`. `issue-register.md` has 0 open issues without a work tag |
| The API documentation of `docs/01` (#127 to #134) | PR #135, merged: tags and groups, curl samples, ETag, `/docs/changelog`, the CI job `api-contract` with oasdiff, `docs.public`, no CDN |
| `docs/14`, `docs/15`, `docs/16`, #141 (BUG-30) | PR #153, merged. Codex read the fix of #141 and found no defect. The figures of `docs/14` and `docs/16` are drawn |
| #139 (BUG-29), #142 (BUG-31) | PR #140 and PR #152, merged |
| `docs/04` and the OpenAPI examples from a run, #154, #155 | PR #156, merged as `30f29bb`. `test_api_samples.py` records a real request and response for each operation, and `docs/04`, Swagger UI and ReDoc show the same ones. The token recipes of the old `docs/04` are in `docs/15` |
| #91 (SEC-04) | PR #158, merged as `513ea67`, CI green on its head. Proven on kind; not on CRC |
| The architecture figures from the mockup | PR #160, merged as `0cd0d57`: five figures, light and dark, in `docs/diagrams/portal-architecture/`, and the system figure in `docs/08`. They say "realm cmapi: not on CRC yet" |
| #87 (BUG-11) | PR #162, merged as `c66a249`: `pr_status` reads check runs, with Codex's two passes ruled in `docs/reviews/2026-11-13-issue-87/README.md`. Proven on a mock of GitHub only (#61) |
| #151 (BUG-36) | PR #161, merged |
| #145, #146, #164 (BUG-32, BUG-33, BUG-39) | PR #163, merged as `48920d5`, GitHub's six jobs green on head `9101c47`. Local CI exit 0 for reference-code, portal-mockup, portal-ui and api-contract (with the #169 fix: "Job succeeded"); service ran natively at `2c628f2` (557 passed); manifests not run locally |
| #148 (UX-02) | PR #168, merged as `290ac5f`, GitHub's six jobs green on `efd2d2d`, `manifests` among them. No local CI (paused). #149 stays open for the owner's choice of the mockup's sample names |
| The KPI review (story #16) | PR #177, merged as `b83391c` (#173 to #176 closed): `docs/17-kpis.md` with 21 KPIs (7 live, 3 built, 11 designed after #171; 7, 4, 10 after #172), each with its question, formula, source, proposed target, alert and status; Rebuild recovery removed with the owner's words, and Docs coverage, Stability, Event-loop health, Validation reject rate and the mixed lead time removed with reasons. `GET /admin/kpi` typed in OpenAPI; `test_kpis.py` ties the response to docs/17 (4 of 5 failed before). Service suite 562 passed natively. Live Claude Docs edited: Design and Architecture rev 165, Technical Design v2 rev 294. Filed under #16: #171 (self-service rate not computable), #172 (drift and namespaces metrics never fed), #173 to #176 (close with #177). The null CPU and memory of the macOS sample is not a bug: macOS has no cgroup v2 files |
| #144 plugins.yaml (OB1 run 2) | PR #180, merged as `8afac6d`, GitHub six jobs green on `bf23abd`; `test_plugins_switch.py` 23 failed on main, 41 pass; service suite 588 passed natively; Codex rulings in `docs/reviews/2026-11-13-issue-144/`. New: `GET /api/v1/admin/plugins`, problem `plugin-disabled`, metric `cmapi_plugin_disabled_total` |
| #143 Spectral lint | PR #188, merged as `da1dfdf` (GitHub green on `3ddc4a1`); its first lint run found 334 errors in the served document, #179 (BUG-48), fixed in the same PR |
| #183, #178 | PR #191 (`b07b2fa`): the samples test compares status, media type, method, path and problem fields exactly. PR #192 (`ea955c0`): `scripts/doc-citations.py` and `docs/citations.lock.json`, run by the service suite; 28 of 89 citations were stale on `8afac6d`. A branch that moves a cited line runs `python scripts/doc-citations.py --relocate` |
| #181 SEC-06, #185, #186 | Merged: PR #190 (`8071d9d`; no client takes the password grant; the realm test passed on a real Keycloak in GitHub's manifests job, run 43511671215), PR #193 (`fc30854`, alembic check), PR #194 (`a29e683`, the UI map test). Codex reviewed #181 (five fixes accepted) |
| #184 SEC-07, #196 | PR #195, merged as `9a5a9d6`: `typ: at+jwt` in the JOSE header (RFC 9068); the realm test passed on a real Keycloak in GitHub's manifests job (run 43521078691 on `079ecf4`); Codex's five findings applied |
| Live docs, old group names | Fixed by OB1 run 3: Design and Architecture rev 183 (14 names), Technical Design v2 rev 327 (22 names) and 328 (#182); 0 hits for `-leads` and `-approvers` |
| #182, #187, #171 | Merged: PR #197 (`c28d504`: `/problems/<code>` pages, `problems.typeBase`, CRC base is the API Route), PR #201 (`f0decd0`: spike #187, decision in `docs/reviews/2026-11-13-spike-187/`, a contract test of the adapters against the providers' descriptions, no mock server now), PR #198 (`ae62d3a`: `approvals.counted_for`, migration 0004, self-service rate is live; docs/17 is 7 live, 3 built, 11 designed). The required database revision is 0004 |
| #199, #172 | Merged: PR #202 (`188f69c`, GitHub's compare lists at most 300 files; Codex found no defect), PR #203 (`89ecb07`: `cmapi_namespaces` fed by a collector over the watch caches; the unfed `cmapi_sync_drift_total` removed until Argo CD's view exists). docs/17 is 7 live, 4 built, 10 designed. For #198, #202 and #203 main had moved after the green run: OB1 ran the full suite on the merged tree locally and checked the tree hash; GitHub's checks ran on main after the merge |
| Filed for later | #200 (task, W3: the adapters' contract test in the suite), #204 (task, W6: the first slice of Wave 6, sign-in with OIDC PKCE and the Requests tab on `GET /requests`) |
| #204, the first slice of Wave 6 (OB1 run 4) | PR #210, merged as `418e934`, GitHub six checks green on `762d7ae`. `cmapi-portal-ui` has two builds (`dist/` on the API, `dist-demo/` the mockup's stand-in); sign-in by Authorization Code with PKCE through `cmapi-portal`, tokens in memory; the frame and the Requests tab run on `GET /me` and `GET /requests` with types from the contract; the other tabs say they are not on the API yet. Proven only on this Mac against a stand-in issuer and API: browser suites in Chromium 156 and Chrome 157, 36 of 36 mutants killed, screenshots at three widths in both themes. Codex: ten findings applied. Not proven on a real Keycloak, kind or CRC. Filed under #20: #205 SEC-09 (wildcard redirect URIs), #206 (no CORS: the portal cannot call a deployed API), #207, #208, #209 |
| Owner decisions on 2026-11-13, evening | #211 custom LimitRange gated by approval, with extra approval for anything beyond the tier; #212 Kyverno policies generated from the configuration, messages filled from it; #213 Kyverno optional (enforce, audit, off per environment), cmapi works without it; the clusters run the latest Kyverno (v1.20.0) with the `policies.kyverno.io/v1` types, and the CLI pin moves to match. All under story #22 |
| Owner decisions on 2026-11-14 | #215 configurable metadata (requiredLabels, requiredAnnotations, extraLabels, extraAnnotations, adoptionLabels; keep both `cmapi.net/env` and `company.net/app-environment`); keep **three** instances (nonprod rnd/dev, staging qa/uat, prod); #222 email links hard-code `#nonprod` (bug), and `prod` is the one environment name with meaning in code; #217 Argo CD server-side diff and ignoreDifferences (W2); #225 resilience: 2 or 3 replicas of the API and worker per instance, shared state in PostgreSQL, a native multi-process test; #226 keep **nginx** as the single front door (one origin, settles #206 without CORS), configured to best practice by research |
| cmapi-cluster-configs | Created 2026-11-14 and renamed by the owner to `ephico2real2/cmapi-cluster-configs` (the organisation's existing `cluster-configs` is left alone; rename everywhere: #228), private, `main` (README, `clusters/`, `policies/metadata-keys.yaml`). Branch protection refused on the free plan (HTTP 403): owner step #227 (GitHub Pro or an organisation recommended). Adoption (story #26): read namespaces labelled `cmapi.net/adopt` from the cluster and import their Namespace, ResourceQuota and LimitRange as raw YAML, as-is, under tier `custom`, not mapped to a named tier; test plan on #26 |
| OB1 run 5 (Fable), handed back 2026-11-14 when Fable usage ran out | Merged: PR #223 (`073f776`, #221: main was red for `418e934` in portal-ui; the axe check now waits for the theme transition), PR #224 (`a5fe2e6`, #214 and part of #211: custom LimitRange and overridable quota keys on the custom tier, facts `beyondTier`, `beyondTierKeys`, `networkExposure`, decision record `docs/reviews/2026-11-14-issue-211/`, Codex's five defects fixed). Open: PR #218 (#205, exact redirect URIs, head `33a39fa`) and PR #219 (#216 and part of #206: CORS off unless `cors.allowedOrigins` lists an origin, head `968f01f`), both reviewed by Codex, both need main merged in and a new GitHub run; merge #218 then #219. Unfinished: branch `configurable-metadata` holds only #222's fix. Filed #220 (SEC-10, Keycloak's own clients keep wildcard redirects). The Kyverno v1.20.0 CLI is verified on this Mac at `workbench/cmapi/ob1-run5/tools/bin/kyverno` (applies v1, messageExpression and variables work offline, ignores validationActions). `workbench/cmapi/ob1-run5/resume.md` |
| Who codes, from 2026-11-14 | Opus 5.5 at high (Fable out of usage). Fable reviews that work when it has quota, and designs the adoption strategy (#26) |
| OB1 run 6 (Opus 5.5 high), task 1 | Merged: PR #218 (`31e1cb3`, #205 exact redirect URIs; GitHub run 43573177299 green on `338143d`), PR #219 (`962d7f8`, #216; CORS off unless listed; GitHub run 43575167086 green on `ea53de1`). Found while building #226 through a native nginx 1.30.6: #229 BUG-57 (/redoc empty: the ReDoc 3.0.1 bundle is an ES module loaded as a classic script) and #230 SEC-11 (ReDoc 3.0.1 bundles DOMPurify 3.4.16, GHSA-cg2g-xh64-v4q7; pin moves to ReDoc 3.1.0), both on branch `redoc-module`. #206 stays open for the front door (#226) |
| OB1 run 6, later | Merged: PR #233 (`0c70b0e`, #222 email links; Fable approved after one round). Open, green, in Fable review: #231 (ReDoc; #229, #230, #235 telemetry off and a CSP on /redoc), #238 (nginx front door PR-A, closes #206, #241), #239 (adoption design for #26), #240 (#213 Kyverno modes, CLI v1.20.0, v1 policies), #245 (#212 policies rendered from configuration; stacked on #240 and #234). #234 (#215) has Fable's F1 to F4 applied; the owner moved the two optional contact keys to annotations. #247 (#226 PR-B, plain manifests) has a Codex security review to apply. Filed: #236, #237, #242 (owner choice: PolicyException per approved beyond-tier value), #243, #244, #246 |
| Fable reviews, 2026-11-14 | #231 merged as `f0b143d` after Fable's second pass. Fable found: #240 F1 high (in audit, the worker's PR check failed and closed an approved request's PR), F2, F3 (unquoted `mode: off` read as false); #245 F2, F3; #238 F1 to F7 (gzip on API answers, an auth code in the error log, the Route's 30 s timeout, header size, Ingress exposure, ReDoc CSP directives, old hosts); #239 A1 to A10. All accepted and applied by OB1; short Fable checks follow. Filed: #248 (adoption in enforce mode needs the approved snapshot as base), #249 (audit on the config repo's external CI), #250 (two-document resourcequota.yaml crashes updates). Owner decisions on #26: `cmapi.net/adopt` stays and is ignored; a missing required key is never forced, only reported; adoption reads only the live namespace, and the old `cluster-configs` repository does not exist for cmapi |
| Contracts findings (diagram-kit PR 64) | Filed by OB1 run 2: #181 SEC-06 password grant (sev:high, W1; in progress: client credentials for cmapi-automation, no client keeps direct access grants, bot-user removed, test users signed in by authorization code with PKCE), #182 to #187. Also #178 (stale file:line citations in docs/14 to 16) |
| #167 (UX-04) | Filed by OB1, Backlog, W6: a pending request is on the Approvals and Expiration tabs and not in the request list. Not fixed: the new row needs a scenario link |
| Filed for later waves | #143, #144, #147, #149, #150 |

### What is not done

- **Wave 1 on CRC, and each wave after it.** No cmapi workload is on CRC. The read-only checks of 11:10 UTC: `oc whoami` is `kubeadmin`, namespace `cmapi` has no workload, both `cmapi-ldap-bind` Secrets are there, the CloudNativePG CRD is there, and node memory requests are 15,525 Mi (79%).
- `docs/15` has no real token, no sign-in sequence figure and no CRC result. Each is marked in the document.
- The CRC screenshots of `/docs` and `/redoc`, which also need the owner's keychain step.
- The stories #13 to #29 have no new proof comment.

### Order from here

1. The owner reads #157 and decides.
2. Local CI and kind stay paused: keycloak-0 restarted a third time at 15:38:00Z under container load (#157, title widened to container load). The owner decides #157. The first OB1 run handed back after PR #177 (14 PRs merged on 2026-11-13; its report is `workbench/cmapi/ob1-run/resume.md`). OB1 run 2 handed back at 22:40Z (7 PRs merged; main `a29e683`; `workbench/cmapi/ob1-run2/resume.md`). OB1 run 3 handed back (6 PRs merged, main `89ecb07`; `workbench/cmapi/ob1-run3/resume.md`). OB1 run 4 handed back after PR #210 (`workbench/cmapi/ob1-run4/resume.md`). OB1 run 6 (Opus 5.5 high) order: merge #218 then #219; #222 (on branch configurable-metadata); #226 (nginx, closes #206); #215 with #213 and #212; #228 (rename); #225; #220; the portal items of #211; the rest of Wave 6; #207 to #209; #200. Not adoption (Fable designs it). Owner choices also open: the real host for the problem type base. New: #189 SEC-08 (the local demo still uses the password grant; W9). Owner to note: the live Design and Architecture document says group path `/cmapi/cmapi-onboarding` where the export says `/cmapi/app-cmapi-rbac-onboarding`; with no containers on this Mac. diagram-kit PR 64 (/app-architect contracts) waits for the owner's merge. diagram-kit PR 62 is merged (`dc86877`); PR 63 waits for the owner's merge (Claude Code refused the coordinator's). Owner choices also open: the status of an idempotency replay with another body (409 today, the IETF draft says 422) The owner decides each KPI target (all proposed), #149, #150 and #167. diagram-kit PR 62 (#169) and PR 63 (#170) wait for the owner's merge.
3. The CRC run from `docs/13`, from a clean checkout of `main`.

**A refusal that stands.** Claude Code refused the download of the oasdiff binary to this Mac ("Code from External"). So oasdiff runs in CI only. The exact command is in OB1's `recommendations.md`.

**A lesson for the documents.** `docs/14`, `docs/15` and `docs/16` cite code as `file:line`. PR #152 moved lines in `core/db/repo.py`, and the citations of `docs/16` were wrong until this update. Check them after each change to a cited file.

## Where it stopped

- `main` is at `5dfdea3`: PR #40, #89, #95, #98, #111 and #114. Nothing from them is on CRC yet.
- **Wave 1 (#94): code merged, not run on CRC.** Realm `cmapi` does not exist yet. PR #112 (draft, branch `ldap-rbac-names`, worktree `/Users/olasumbo/gitRepos/cmapi-design-crc`) sets the group names `app-cmapi-rbac-<role>` and the `cmapi.<role>` test users, the owner's decision, and must land before the one-shot import. Until it merges, **this file and the tracker on that branch are the current ones; `main`'s are older.**
- **Exactly where the review stands:** `docs/reviews/2026-11-06-pr112/README.md`. Reviewer 2's eleven patches are validated, accepted and on the branch, one commit each, `47ddb4f` to `0bde88c`. CI was green on all 5 jobs at `0bde88c`, and again at `9535ad2`, read on 2026-11-07. At `5f041b3`, which changed only documents, `manifests` failed in its "Tools" step: `curl: (22) ... 503`, downloading a tool before any test ran. The failed job was re-run on 2026-11-13, with the result not read yet. Any later commit needs its own run before CI is cited.
- **What PR #112 still needs, in order:**
  1. **#118:** apply `docs/reviews/2026-11-06-pr112/night/118/118.patch`, unchanged, one commit, with `Closes #118`. Opus 5.5 wrote it. Codex and the coordinator proved it, and the record gives each result. Its timing claim H5 did not finish, and Linux is left to CI.
  2. **The second pass:** the owner stopped it before it began, on the night of 2026-11-06. **Ask the owner whether it still runs.** Its brief is `second-pass-brief.md`, with `@@HEAD@@`, `@@COMMITS@@` and `@@GRAPH_ROOT@@` to fill. It was planned as Codex and Cursor. Codex finished #118's proofs, so name that in the brief or give #118's claim (C8) to Cursor.
  3. Mark the draft ready, CI green on the exact head, merge.
- **The first CRC run: the owner's go-ahead is given,** on the night of 2026-11-06: "go ahead with the CRC run after #112 merges". So once #112 merges, follow `docs/13` from a clean checkout of the merged commit. Nothing else may be running on the Mac, and no kind cluster. The owner still has to do the Chrome steps, and has reported no keychain result yet.
- **Merging:** the owner, 2026-11-06: "i want you to merge once all things clear". Merge when CI is green on the exact head and the review has passed.
- **Tokens:** the owner: "pls make sure we are NOT wasting claude token". Put long work on Codex and Cursor, and let the main session wake on a waiter, not poll. Report only what changed. One Claude agent at a time, only on what blocks the next step.
- **Other issues run alongside, on Codex and Cursor:** the owner, 2026-11-06: "you also need to continue working on other issues". #87 and #91 are no longer parked. Both were stopped midway:
  - **#87:** reviewer 1's answer is in `night/87/`. **Two findings, not yet re-checked by the coordinator:** C1, `neutral` and `skipped` read as failures, unlike GitHub's required checks; C3, a commit with 1,001 check suites hides a failure. Patches `C3.patch` and `C5.patch` are saved. C5, C6 and C7 were not reached, and its baseline log was contaminated by overlapping runs, so run it again serially. It needs its own empty database in `cmapi-test-pg`.
  - **#91:** Codex's continuation of the WIP on branch `fix-cnpg-verify-full` is `night/91/91-on-top-of-wip.patch`, which includes a new test file. It removed a measurement the WIP had claimed in `docs/08` without having run it. H1, H2 and H4 are PLAUSIBLE until the kind proof runs (K1). Its commands were not written before the stop, so write them from #91's "How to prove it". The coordinator has to run it, since Codex's sandbox has no container runtime. Never during a CRC step. It changes how the app connects to the database, so decide whether it goes before or after the first CRC run.
- **Defects:** the owner's process is `.claude/skills/fix-defect/SKILL.md`. Every defect gets an issue, including on an unmerged pull request.
- **The owner's keychain step:** commands in `LOCAL-DEV-TRUST.md`. No result reported yet. Keycloak's certificate has no Extended Key Usage, so Chrome may refuse it.
- **Branch protection requires CI, not a review.** GitHub will show a pull request as mergeable with its review unfinished. The review gate is held by the delivery loop alone, so do not merge on GitHub's word.
- No cmapi workload on CRC, and `/realms/cmapi` answers 404 (read earlier on the night of 2026-11-06). Check before trusting this: `oc get all -n cmapi`. No agent, test or kind cluster was running at this update, and `cmapi-test-pg` is the only container, up for the service tests. `keycloak-0` was still at 1 restart.
- **Pending: an automatic handover, from diagram-kit.** The owner asked on 2026-11-07 for the handover, the resume and the build tracker to run by themselves and survive `/compact`, auto-compact and `/clear`: through Claude Code hooks (Stop, PreCompact, SessionStart) in this project's `.claude/settings.json`, a note per topic at `claude-resumes/`, kept out of git, and a self-check script. This project has no such skills: the only project skill is `fix-defect`, and these two files are kept by hand. The owner then said another session builds the skills in diagram-kit: **diagram-kit PR #38**, "Make the handover automatic: handover, build-tracker and resume-work, with four hooks", **merged on 2026-11-10**. The local `main` in `/Users/olasumbo/gitRepos/diagram-kit` has the skills at `skill/handover/` (with `scripts/`), `skill/build-tracker/` and `skill/resume-work/`. **Not applied here yet:** read the three in full, then apply them. Show the owner the settings diff before saving it, and confirm each hook against the official hooks documentation. Until then, keep these two files current by hand, as before.
- **Not in this repository, for the owner to decide:** `claude-config` PR #3 (the tokensave entries in its settings) is open. A restore from that repository's `main` removes tokensave's hooks and permissions, and sets `model` to Fable. `~/.tokensave-fork-backup-20261106` holds copies of the agents' configs, `.claude.json` among them: delete it once the setup is settled.
- **CRC runs on this Mac, `olas-MacBook-Pro.local`,** and `crc status` here shows it running OpenShift 4.22.14. The owner's "remote MacBook" is this same Mac, as seen from the one they developed on before moving here. There is no second machine to plan around.

## Resume

1. Check the state, read-only:
   ```bash
   gh pr list --state open
   gh pr checks 112
   git log --oneline -5 origin/main
   oc get all -n cmapi
   oc get pod keycloak-0 -n keycloak
   oc describe node crc | grep -E '^\s+memory\s'
   KIND_EXPERIMENTAL_PROVIDER=podman kind get clusters
   ```
2. Read `docs/reviews/2026-11-06-pr112/README.md`, then carry on from the tracker's next action through the delivery loop in `CLAUDE.md`.
3. In the present order: Wave 1 on CRC, then the remaining waves.

## Who does what

The owner's latest words decide. On 2026-11-05: "Let us stop using fable for now", then "Use opus 5.5 high". On the night of 2026-11-06: "we won't use fable tonight but use opus and codex and cursor agent for review", "we can move codex to gpt-6.1-sol", and, about #118, to hand it to Codex. Whether Cursor stays a reviewer after that night is the owner's to say. The roles and the rest of this table are `CLAUDE.md`'s.

| Role | Who |
|---|---|
| Implementer | Opus 5.5 at `high`: a fresh `general-purpose` agent with `model: opus`, `effort: high`, working in the worktree |
| Reviewer 1 | Codex (`codex exec -m gpt-6.1-sol`, CLI 0.167.0, with read and write access to its export; 0.144.1 answered `model_not_found`). Returns the full code of each fix and test |
| Another reviewer, that night | Cursor's agent, `cursor agent -p`, planned on `grok-4.7-high` for a third family. Probe the name first: only its default model has answered here so far. Its job folder has no network or container runtime |
| Reviewer 2 | A separate Opus 5.5 agent at `high` that did not write the step, on an export. Checks each of reviewer 1's snippets against the design and the code and updates it, and reports with full code what reviewer 1 missed |
| Coordinator | The main session: briefs, re-checks every verdict, arbitrates, records, merges. Applies reviewer 2's resulting fixes narrowly, and sends back any that do not fit. Authors no application code |

Agents do not survive a session, so a new session starts fresh ones with a full brief. Codex's run script shape: `cd "$W" && codex exec --skip-git-repo-check -m gpt-6.1-sol -c model_reasoning_effort="high" -s workspace-write -c sandbox_workspace_write.network_access=true -C "$W" "$(cat "$W/brief.md")"`, with stdin from `/dev/null`, in the background, with one waiter on its pid. The scratchpad is not kept, so anything worth keeping goes in the repository.

**Every brief, from `agent-report` in diagram-kit:** paste the brief standard, because the owner requires agents to write structured reports as they go. Two lessons from that night: give the report folder as an **absolute path**, since a job working inside `head` wrote `head/report/`, which looked like no report at all; and say that new files go in the patch, since a plain `git diff` misses them. Also from there: `fix-defect`, `adversarial-review` and `codex-arbiter`'s lessons for the arbiter. `sweep-stale` reports leftover processes, and `--sweep` is asked for first. The agents' graph is tokensave: `.tokensave/` is in both checkouts, excluded through `.git/info/exclude`, and this session's own tools load only in a new session.

## Decisions that bind the work

- **Plain YAML first.** One Helm chart per independently running component comes later under `helm/`, none for Keycloak or LDAP.
- **CloudNativePG** (open source, 1.30.1 on CRC) by default, with `docs/12-existing-postgresql.md` for an existing server.
- **GitHub, Actions and GHCR, no Gitea.** Actions pushes the image, tests that digest and commits it to branch `deployed/crc`. Argo CD follows that branch, since Argo CD does not watch registries.
- **Argo CD Core 3.5.6** in `cmapi-argocd`, one Application per namespace through an ApplicationSet, with `Prune=confirm,Delete=confirm` on the Namespace, not one root Application. Measured on kind.
- **`cluster-configs-nonprod` is public.** GitHub refuses branch protection on private repos on this account (403). Requester names and emails there are world-readable, which is acceptable only because CRC's directory is fake.
- **The worker posts `cmapi/check`; Actions posts `ci/*`,** each pinned by `app_id`. Codex's signed permit is the recorded next step on #60.
- **Wave 1 is interim:** `oc apply` with the image in CRC's internal registry. Argo CD adopts those objects in Wave 5.
- **Stories close on the owner's approval,** with the proof for each criterion cited. Paperclip is off for now. A load test (#92) proves the KPIs; a month of data is a later check. See the tracker's "Stories and epics".

The full reasoning is in `docs/reviews/2026-11-05-deployment-design.md`, with the coordinator's nine rulings at its end. Those rulings change some of the tables above them, so read them.

## Rules that do not bend

- Autonomy: research and choose best practice instead of asking. Every bug gets an issue, then a fix with a test that fails before and passes after.
- A Claude Code permission refusal stands. Do not route around it or edit permission settings. Report the exact command.
- No secrets in git, logs, reports or command lines. TLS verification never off.
- **The other realms must stay unaffected and undeleted, and a restart must not bleed long** (the owner, 2026-11-06). See the tracker's risks. Before the first import, take the `pg_dump` of the Keycloak database the owner approved: outside git, deleted once verified, restored only on the owner's decision.
- **CRC is shared.** Never restart the VM or a shared service, no `crc stop/delete/config set`. Do not touch `inkcast`, `corp` or group-sync. In `keycloak`, only realm `cmapi` and its import resources, with no master admin credential. In LDAP, only `cmapi-*` additions. Delete only what cmapi created.
- kind clusters are named with the `cmapi-` prefix and use `KIND_EXPERIMENTAL_PROVIDER=podman`, an explicit `--kubeconfig`, node image v1.35.8. **Never run one during a CRC step.**
- Reviewers work on an export, never in a repository. Keep Codex's briefs narrow: its Wave 1 design cost 401,608 tokens and its narrow code review 174,046, and the owner does not want them wasted. Throwaway containers need a bind check, a marker guard, their own ports and an explicit `--kubeconfig`.
- Cite CI only from a run whose `headSha` equals the head, after it finished.
- No Co-Authored-By or "Generated with" lines. Never force-push or rewrite history.
- Report what was measured, what was inferred and what was not tested. Say which cluster each result came from.

## Steps only the owner can take

| When | What |
|---|---|
| Any time | Apply the automatic handover: the four hooks and the three skill links. See "The automatic handover: checked, and waiting for the owner" |
| Wave 1 | For the Chrome proofs: trust the two CAs in the login keychain ([`LOCAL-DEV-TRUST.md`](LOCAL-DEV-TRUST.md)), and sign in once as an LDAP person |
| Wave 3 | Create the GitHub App from the manifest flow, and install it on `cluster-configs-nonprod` only |
| Wave 4 | Make each GHCR package public, after its first push |
| Wave 8 | Decide #35 and #36 (LDAP) |

### The automatic handover: checked, and waiting for the owner

OB1 checked diagram-kit's four hooks against the hooks reference (<https://code.claude.com/docs/en/hooks>, read on 2026-11-13). Each one matches it:

| Hook | The skill's block | The reference |
|---|---|---|
| Stop | `handover.py stop`, timeout 10 | "`decision: "block"`, `reason`"; the inputs `stop_hook_active` and `background_tasks`; "Claude Code applies an 8-consecutive-continuation cap" |
| PreCompact | matcher `manual\|auto`, `handover.py precompact`, timeout 10 | Matcher values "`manual`, `auto`"; "Claude Code uses its stdout as instructions for the compaction summary. Keep that stdout under 10,000 characters per hook" |
| SessionStart | matcher `startup\|resume\|clear\|compact`, `handover.py session-start`, timeout 10 | Values "`startup`, `resume`, `clear`, `compact`, `fork`"; "The `additionalContext` field passes a string from your hook into Claude's context window" |
| PostToolUse | matcher `Bash`, `handover.py post-tool`, timeout 5 | The matcher filters on the tool name; `timeout` is "Seconds before canceling." |

OB1 did not apply them. The change is to Claude Code's configuration: a new `.claude/settings.json` with hooks in this repository, and three links in `~/.claude/skills`. OB1 runs as a background agent, and its rules do not let an agent's message authorize a configuration change. The decision to apply without showing the diff reached OB1 through the coordinator, not from the owner directly. So this is an owner step:

1. Make the links: `for s in handover build-tracker resume-work; do ln -s /Users/olasumbo/gitRepos/diagram-kit/skill/$s ~/.claude/skills/$s; done`. On 2026-11-13, `~/.claude/skills` has none of the three.
2. Create `.claude/settings.json` in this repository with the `hooks` block of `/Users/olasumbo/gitRepos/diagram-kit/skill/handover/SKILL.md`, section 5, unchanged. The repository has no `.claude/settings.json` today, so the diff is that whole block.
3. Add `claude-resumes/` to `.gitignore`.
4. Start a new session, and check `/hooks`.

Until then, keep this file and `build-tracker.md` current by hand.

## Environment facts

- CRC: OpenShift 4.22.14, Kubernetes 1.35.6. Node requests 15,525 Mi of 19,543 Mi allocatable. 277 listable kinds.
- Keycloak: namespace `keycloak`, RHBK 26.6.7, `KeycloakRealmImport` is `k8s.keycloak.org/v2beta1`. One instance. Route passthrough, certificate from ClusterIssuer `enterprise-ca`, so its public CA is `ca.crt` in Secret `keycloak-tls`, not the ingress CA. LDAP: namespace `ldap-testing`, base `dc=ephico2real,dc=com`.
- Internal registry route: `default-route-openshift-image-registry.apps-crc.testing`.
- Mac: hostname `olas-MacBook-Pro.local`, Intel Core i9-9980HK (`x86_64`), macOS 15.8.1, Homebrew in `/usr/local`, 32 GiB, podman machine at 8 GiB, Docker off. `cmapi-test-pg` on port 55432 is the service tests' database. The tokensave fork was updated on 2026-11-13 to `9455c2a`, built with Homebrew's rust 1.98.1, and checked by `/tokensave-fork`'s steps. Its database is now at schema 3, with the copy from before the update at `~/.tokensave/global.db.before-update-20261113T080610Z`. Installed on 2026-11-06: the tokensave fork at `~/.cargo/bin`, pandoc 3.12.1 at `~/.local/bin`, Codex CLI 0.167.0 with `model = "gpt-6.1-sol"` as its default. Python 3.12 is `/usr/local/bin/python3.12`, as CI uses.
- zsh does not split words, and a bare `=====` or `echo ===` fails there, which stopped three commands that night. Use bash for scripts.

## Not proven anywhere yet

Real Argo CD on CRC, RHBK's import of the realm, kubelet and SCC admission on CRC, Routes, the GitHub adapter against GitHub, LDAP federation login, Prometheus scraping, network policies on OVN-Kubernetes, the rollback on a real run.

## Keep this current

Update this file and `build-tracker.md` in the pull request that changes what they say. Before ending a session, re-read both against `git`, `gh` and `oc`.
