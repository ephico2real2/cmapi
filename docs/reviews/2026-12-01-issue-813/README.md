# #813: a request lost after its apply is reported, not rebuilt into pending\_approval

Part of #26, after #762. The implementer (Opus 5.5, high) wrote this record and every commit of the change on 2026-12-01.
Every source below was read on 2026-12-01.

## The problem

docs/02, Git delivery (#286), the request states:

```text
apply mode, create or change: pr_open --apply job--> apply_started (event, own transaction)
  --> applied (lock) --merge, pinned to the applied head--> merged --> synced (one transaction)
  apply or read not finished --> sync_failed (lock); :retry applies again
  merge refused, or 5 attempts --> merge_failed (lock); :retry merges
  no CANCEL, PR_FAILED or BASE_CHANGED from applied or merge_failed (core/lifecycle.py)
```

So in apply mode a create or a change is on the cluster before its PR merges. A request that a database restore loses in
`applied`, in `merge_failed`, or in `sync_failed` after its apply started has its change on the cluster and not in main.
#762 rebuilt every such branch into `pending_approval` (its record, D1 and D4). From there a rejection, a cancel or the
approval timeout ends the request and releases the namespace, with the cluster still ahead of Git. That is the state the
design forbids. docs/01, "Git cannot bypass cmapi": "Once a change is applied and not yet merged (applied, merge\_failed), no
event can cancel, fail or supersede the request, so the namespace's lock holds while the cluster is ahead of `main`."

## What the design says

- docs/01, "Database recovery": "a reconcile job rebuilds requests already in Git (pr\_open and later) from the bot's branches
  and PR bodies, which carry the request ID and plan hash". It does not say in which state a rebuilt row lands.
- docs/01, "Approval of record": "cmapi records every approval; Git reviews carry no authority". The #762 record, D1: "A
  rebuilt request is approved again by people. Its approval is never taken from Git".
- The #286 record, section 2.3: apply mode "follows the Atlantis model ... apply, confirm, then merge, so that `main` records
  only what succeeded". After the apply: "The cluster is never rolled back, and the PR is never closed automatically". And why
  `merge_failed` holds the lock: "Without it, `failed` would release the lock while the cluster holds a change that `main`
  lacks, and the next plan, which reads `main` ..., would overwrite it."
- How an applied change that is not merged is undone is still the owner's to decide. `routers/requests.py`, `revert`: "Before
  any merge Git holds nothing to revert, while the cluster may hold part of the plan: the owner decides how that is undone
  (#286, the arbitration's row 15)."

## Outside sources

- OpenGitOps, principle 2, "Versioned and Immutable": "Desired state is stored in a way that enforces immutability,
  versioning and retains a complete version history." Principle 4, "Continuously Reconciled": "Software agents continuously
  observe actual system state and attempt to apply the desired state." <https://opengitops.dev/>. A cluster ahead of main is
  a state that Git does not version, so one of the two must move, and only a person may decide which.
- Atlantis, "Locking": "Because `atlantis apply` is being done before the pull request is merged", and "With locking, you can
  ensure that no other changes will be made until the pull request is merged." <https://www.runatlantis.io/docs/locking>. The
  tool cmapi's apply mode follows keeps the directory held until the merge, for the same reason.
- Terraform, "Use refresh-only mode to sync Terraform state": the old `terraform refresh` "would automatically overwrite your
  state file without giving you the option to review the modifications first", so "it is deprecated, and we encourage you to
  use the `-refresh-only` flag instead". <https://developer.hashicorp.com/terraform/tutorials/state/refresh>. When the record
  and the live system disagree, the tool shows the difference and a person decides; it does not take the live system as the
  record by itself.
- Kubernetes, API concepts, "Semantics for get and list": with `resourceVersion` unset a get is "Most Recent": "The returned
  data must be consistent (in detail: served from etcd via a quorum read)."
  <https://kubernetes.io/docs/reference/using-api/api-concepts/>. The read below reads every object that way (#753 B4).

## The options

**(a) Report the branch and do not rebuild it.** The run fails, so auto-approval stays paused, and a person decides.

**(b) Read the cluster, then rebuild into a state that cannot end with the cluster ahead of Git.** The states that have no way
out but the merge are `applied`, `merge_failed`, and `sync_failed` with no merge. Each was considered:

- `merge_failed` or `applied`. The merge would then put the change in main with no approval of record. Nothing in Git proves
  the approval (#762, D1), and the cluster does not either: anyone with write access to the namespace's objects can make the
  cluster hold what a forged branch states. That takes the approval from the cluster instead of from Git, which D1 rules out
  for the same reason.
- `sync_failed` with no merge sha. Its `:retry` applies the plan again. With the change only partly on the cluster, that
  applies the rest of a plan that nobody approved.
- `pending_approval`, with reject, cancel and the timeout refused for it. A gate that has one answer is not an approval. And a
  rejection must then undo the change on the cluster, which is the owner's open decision (row 15), not this issue's.

**Chosen: (b)'s read, then (a) when the cluster is ahead.** In apply mode, for a create or a change, the rebuild reads the live
cluster against what main holds, after the Git checks of #762 and before the plan is made (`check_not_applied`,
`core/rebuild.py`). When the read finds nothing of the change, the cluster is what main holds, so every way out of
`pending_approval` leaves the cluster and Git in agreement, and the branch is rebuilt as #762 rebuilds it. When the read finds
any difference, the branch is **Failed** with the outcome **`cluster-ahead`** and not rebuilt. No request exists to reject,
cancel or time out, so nothing can release the namespace with the cluster ahead of Git. The PR and the branch are kept
(`git_reconcile` keeps a branch with no row whose head is not in main, #762 D6), and the cluster is not rolled back.

The report names the first three differences and the two ways out:

1. Merge the PR by the break-glass path (docs/01: "A break-glass path (two approver-platform, audited) lets the platform team
   merge in cluster-configs while cmapi is down"). Main then records the change, with two platform approvers on record at the
   Git host.
2. Put the cluster back to what main holds and run reconcile again. The read then finds nothing, the request is rebuilt into
   `pending_approval`, and people approve or reject it as any request. Approved, it is applied and merged on the same PR.

## The read

`read_unapplied` (`core/plan_read.py`) is the read that ends a request (#751), with the two folders swapped: main's folder is
what the cluster must hold, and each object that the plan adds must be absent. A create's Namespace is read on its own, since
`read_plan` leaves a Namespace to a delete's prune. Each object is read live from the API server through the cluster's reader,
never from the watch cache (`_live`, #753 B4), with the same skip rules (`liveOnlyKeys`, the adoption prefixes).

- **The labels and annotations of every object are read**, not the Namespace's alone as in the read that ends a request
  (`child_metadata`; the review of PR #822). The renderer writes `cmapi.net/request-id` and `cmapi.net/tier-hash` on each
  ResourceQuota and LimitRange, so an apply that stopped after an object whose values did not change leaves only those on
  the cluster.
- **A branch document that no request writes is refused before the read** (`refused`, `_foreign_object` in
  `core/rebuild.py`; the review of PR #822). The read comes before `check_rebuilt` holds the branch's files to the
  renderer's, and whoever can push the branch wrote them (#762). So a kind that the renderer does not write, an object in
  another namespace, and a ResourceQuota or LimitRange whose name is not one URL path segment are refused, and the reader
  is never sent for them.
- **Any difference is reported**, not only a part of the change. The read cannot tell a value the change wrote from other drift,
  and a rebuild into `pending_approval` is safe only when the cluster is what main holds. A namespace drifted by hand after a
  restore is a thing for a person to read anyway.
- **An object that cannot be read** is a difference, as in every read of `read_plan`: reported, never taken as absent.
- **A cluster that cannot be read** (no watch cache: 503 `cluster-unreachable`; or `ClusterUnreachable`) raises, and the
  operations engine tries the step again (`retry` of the reconcile template), as for Git outages.
- **Not read**: Argo CD and gitops modes, and every delete. docs/02: "argocd mode, and every delete: pr\_open --merge-->
  merged". Their branch was never delivered while its head is not in main, so #762's behaviour is kept for them unchanged.

## What this does not cover

- While a branch is reported, no row holds its namespace. A new request for that namespace plans from main. Auto-approval stays
  paused, because the run failed, so a person decides it; the report is in the operation's view. Holding the namespace without
  a request would need a new kind of lock, and the restore itself already dropped the lock until reconcile runs.
- A delete merged before the restore and not yet pruned, and a change merged and not yet synced, are #762's D4 (`merged`,
  skipped): the cluster is behind main there, not ahead of it.
- How a person undoes an applied change that is not merged, other than by hand, stays the owner's decision (#286, row 15).

## Proof

`cmapi/tests/service/test_reconcile_applied_813.py`, on real Git (a bare repository through the Git layer), GitHub's PR paths
(`StubGitHub`), the fake cluster and PostgreSQL 16 locally. No real cluster was used. The output before and after the change
is in `before.txt` and `after.txt` beside this file.

- A create in apply mode, lost in `applied`, in `merge_failed`, and in `sync_failed` with two of its objects applied. The
  database is restored without it and reconcile runs. The item is Failed with the outcome `cluster-ahead`, and its note names
  `Namespace/payments-dev: main absent, live 'present'` and the PR. The run is Failed and auto-approval stays paused. No row
  exists, so a rejection by an eligible approver answers 404. The PR is open on the same head, the cluster still holds the
  namespace, and main still lacks it. Before the change each case was rebuilt into `pending_approval`, and the rejection was
  accepted with the cluster ahead of Git.
- The same request, then the cluster put back to what main holds and reconcile run again: rebuilt into `pending_approval`,
  approved by an eligible approver, then applied and merged on the same PR, with one PR opened, and synced.
- Argo CD mode, a create lost in `pr_open`: rebuilt, and the cluster is not read.
- `cmapi/tests/core/test_read_unapplied_813.py`: the read of a create never applied, applied in part and in full; of a change
  never applied, and applied in part (its quota, then its label); of an object the change removes that is gone; and of objects
  that cannot be read, which are differences and never absences.

The service file before the change: 4 failed, 1 passed (the Argo CD case, a control). In each of the three states the
rejection answered 200 with the request `rejected`; the fourth test found the branch `rebuilt` while the cluster held it.
After: 5 passed. The core file: 6 passed. The last assertion of the second test was corrected after `before.txt` was taken:
GitHub reports a merged PR as closed with `merged: true`, not with a state `merged`. That test failed before the change at an
earlier line, the `cluster-ahead` outcome. `cmapi/tests/service/test_reconcile_rebuild_762.py` after the change: 24 passed.

Not tested: a rebuild on CRC or on kind, and a cluster whose reader cannot list ServiceAccounts or RoleBindings.

## The coordinator's ruling (2026-12-02)

Reviewer 1: Codex, gpt-6.2-astra xhigh (4 High, 2 Medium; no test run, its sandbox refused `sysctl`). Reviewer 2: Fable 5.2
(`r2-report.md`). The coordinator read every production hunk of `final.diff` (`_foreign_object` refuses a branch document that
no request writes before any read; `read_unapplied` compares every object's labels and annotations), applied it with
`patch -p1 -F0` and found the five files byte-identical to reviewer 2's tree (`cmp`). Reviewer 2's rulings are accepted:

| R1 finding | Ruling |
|---|---|
| A metadata-only change passes the guard | Narrowed to Medium and fixed (`child_metadata`); the ServiceAccount fields rejected, since no request sets them |
| Private values in the note | Rejected: no Secret or token reaches it; the values already go into request events (#751) |
| Git text picks the reader's targets before `check_rebuilt` | Narrowed to Medium, security, fixed with `_foreign_object`. Measured on head: a quota name `a/../../../../namespaces/kube-system` sent the reader to `GET /api/v1/namespaces/kube-system`, and `a?resourceVersion=0` to the watch cache |
| List and GET identity | Rejected: `_live` predates this PR |
| Stale cache blocks recovery; RBAC defaults in main | Predate this PR, Low: filed in #828 with six more items |
