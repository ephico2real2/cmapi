# #762: reconcile rebuilds a request from the bot's pull request

Story #26, criterion 3. The design is docs/01, "Database recovery": after a restore "the auto-approval kill switch starts
paused, and a reconcile job rebuilds requests already in Git (pr\_open and later) from the bot's branches and PR bodies, which
carry the request ID and plan hash". This record holds the decisions that sentence leaves open, each with the source it rests
on. Every source was fetched on 2026-12-01.

The implementer (Opus 5.5, high) wrote it on 2026-12-01.

## The threat

A rebuilt row is a request made from text in Git. Anyone who can push a branch named `cmapi/<cluster>/<requestId>` can write
that text, and the commit's identity proves nothing about who wrote it:

- git-commit(1), "COMMIT INFORMATION": "Author and committer information is taken from the following environment variables,
  if set: GIT\_AUTHOR\_NAME, GIT\_AUTHOR\_EMAIL, GIT\_AUTHOR\_DATE, GIT\_COMMITTER\_NAME, GIT\_COMMITTER\_EMAIL, GIT\_COMMITTER\_DATE".
  On the names: "This name has no effect on authentication". <https://git-scm.com/docs/git-commit>
- Trailers are lines that anyone writes in a message. git-interpret-trailers(1): "A trailer in its simplest form is a key-value
  pair with a colon as a separator", and "The trailer block is by definition at the end of the commit message".
  <https://git-scm.com/docs/git-interpret-trailers>
- The plan hash is sha256 over the files (`plan_hash`, `core/render/manifests.py`), with no secret in it. Anyone can compute it
  for files they wrote.
- The bot does not sign its commits. `GitWorkspace` commits with `git commit -F -` and no signing configuration. GitHub's REST
  commit object carries a `verification` object, "the result of verifying the commit's signature", and for an unsigned commit
  its reason is `unsigned`, "The object does not include a signature".
  <https://docs.github.com/en/rest/commits/commits?apiVersion=2022-11-28>

What the GitOps tools do: Flux proves where content in Git came from by its signature, not by its author field.
`.spec.verify` is "an optional field to enable the verification of Git commit signatures", against a Secret "containing the
public keys of trusted Git authors" (<https://fluxcd.io/flux/components/source/gitrepositories/>). Argo CD's page for the
same feature now says "GPG Signature verification is deprecated" and points to "Source Integrity Verification"
(<https://argo-cd.readthedocs.io/en/stable/user-guide/gpg-verification/>). Without a signature, Git can show that a commit
has the bot's shape. It cannot show that the bot made it.

## D1. A rebuilt request is approved again by people. Its approval is never taken from Git

docs/01, "Approval of record": "cmapi records every approval; Git reviews carry no authority". The approvals rows and the
ledger were lost with the database. Git holds only the bot's own claim (`Cmapi-Approval: approved in cmapi`), and per the
threat above anyone with push access can write that. The approval evidence is not in Git, so the rebuild fails closed. It
mints no approvals row. The rebuilt row lands in **pending\_approval**, and the approval rules decide it again from today's
rules (`ApprovalRules._requirement`, the fact `rebuilt`):

- at least one approver of `defaults.group` when no rule gives it one, as an adoption gets one;
- no auto-approval policy covers it, even where one would cover the same change from a person (dev's create);
- no self-approval, even where the environment allows it. The person who started the reconcile run is the request's
  requester and is refused, and so is the person the commit names as requester (`ApprovalLedger.named_requester`).

Approved, it goes on as any request does. `push_branch` adopts the same branch, because its adoption test (one commit on
main, this request's and plan's trailers, the folder at head equal to the plan's files) is what the rebuild proved.
`open_pr` takes up the same PR. Nothing new is opened, and the change is the one the PR shows.

docs/01 lists the states a rebuild covers as "pr\_open and later". The pr\_open part is covered by this decision: the row
goes back to pending\_approval and the same PR carries it to pr\_open after the fresh approval. The design is not wrong:
its sentence does not say which state the rebuilt row lands in, and this decision chooses the one that "Approval of record"
allows. The rest of "and later" is D4.

Rejected: rebuild into **pr\_open**, keeping the approval. That trusts a forgeable trailer as the approval of record. It
would let anyone who can push a branch get a change merged without a cmapi approval.

Rejected for now: seal or sign the bot's commits, either with an HMAC trailer under a key that a restore keeps, or with SSH or
OpenPGP signing that `git verify-commit` and GitHub's `verification` can check. A sealed commit could keep its approval. Both
need new key material, rotation and a deployment change. And a commit made before the seal existed could still not be
proven. The fresh approval is safe without either. If the owner wants rebuilt requests to skip it, signing is the follow-up.

Rejected for now: read who pushed the branch from GitHub's repository activity API (`GET /repos/{owner}/{repo}/activity`). It
"associates these changes with commits and users", with an `actor` for each `push`
(<https://docs.github.com/en/rest/repos/repos?apiVersion=2022-11-28#list-repository-activities>). It only works on GitHub,
and the page states no retention. Under D1 it would still not let a rebuilt request keep its approval.

## D2. What proves the branch is the bot's, as far as Git can

`core/rebuild.py`, `verify`, in this order. The first check that fails is the reason in the report:

1. The branch is `cmapi/<cluster>/<requestId>`, and `<requestId>` has next\_id's form.
2. The head has one parent.
3. Author and committer are both the bot's name and email (`GitWorkspace.author`: `cmapi-git-bot` and
   `instance.git.commitEmail`), with one date. The bot sets both to the approval's.
4. The trailers name this request (`Cmapi-Request-Id`), one plan hash (`Cmapi-Plan-Hash`), this instance
   (`Cmapi-Instance`) and one requester (`Cmapi-Requester`, D7).
5. The subject is the bot's: `<action> <namespace> (<requestId>)`. An `adopt` is reported (D5).
6. Every changed path is inside that namespace's folder.
7. If the PR is open, its head is the branch's head, and its body states the same plan hash (`Plan hash: ...`).
8. The plan hash is computed again from the branch: the `.yaml` files of the folder at the head, plus `None` for each path the
   commit removes. It equals the trailer's. This is the same set `ManifestRenderer.render` and `delete` produce, and the same
   one `_adoptable` compares.
9. The action that the files give (create, update or delete) is the one the subject says.
10. The head is not in main yet (D4), its parent is on main, and the folder on main is the parent's folder (D4).

A branch that fails 1 to 9 is reported and not rebuilt. Its step item is **Failed**, so the run fails and auto-approval stays
paused until a person reads the report. Nothing is closed or deleted. These checks catch a person's own commit, an edit made
after the plan, and another instance's branch. They cannot catch a perfect forgery (see the threat above). D1 and D7 are why
that is safe: its approval is asked for again, and its files are held to what a request can write.

## D3. What the row holds for what Git does not carry

| Field | Rebuilt as | Why |
|---|---|---|
| `request_id`, `plan_hash`, `base_sha` | the branch's ID, the trailer's hash (checked equal to the files'), the commit's parent | what Git carries |
| `plan.files`, `plan.prev` | the folder at the head with `None` for each removed path; the folder at the parent | the plan the commit wrote; `spec` is null, so delivery uses the files as they are (`jobs/delivery.py`, `rendered`) |
| `status` | `pending_approval` | D1 |
| `requirement` | decided now by `approval-rules.yaml` over facts computed as a revert's (`Pipeline.plan_rebuild`, `restore_facts`) | the rules are the gate; the old requirement was lost |
| `requester`, `requester_sub` | the person who started the reconcile run, sent by `svc-cmapi-workflows` | Git holds no sub. Every request an operation opens records its starter and the client (docs/02, rule 4; the operations design D3) |
| the commit's `Cmapi-Requester`, `Cmapi-Approval` | kept in `plan.rebuilt` as unverified claims; the named requester is refused as approver | the record keeps what Git said; the claim can only refuse |
| approvals rows | none | D1: no approval is minted |
| `plan.rebuilt` | branch, head, base, PR number and URL, the two claims, the operation ID | the evidence of the rebuild; also a `rebuilt` event and a `request.rebuild` audit event |

## D4. Merged, moved on, held

- The head is in main already: **Skipped**, outcome `merged`. The change is in Git's history and Argo CD syncs it. Nothing is
  delivered, so no request is rebuilt.
- The folder on main is not the commit's parent's folder: **Skipped**, outcome `superseded`. A rebuilt request would end
  superseded at `push_branch` anyway. The report says to ask for the change again.
- Another open request holds the namespace now: **Failed**, outcome `namespace-held`. A person decides which change stands.

## D5. Not rebuilt: adoptions, and hosts that cannot read a commit

- An adoption's plan holds the snapshot of the live objects it read (the adoption design's D6a and D16), and Git does not.
  It is reported (`adoption`), and the namespace is adopted again.
- The Gitea stand-in and the test suite's FakeGit do not read a commit's author and trailers (`HostGitProvider.commit_record`).
  They report the branch as `unreadable`. Only the Git layer (GitHub) rebuilds.

## D6. git\_reconcile keeps what the rebuild reads (#796)

`git_reconcile` closed the PR and deleted the branch of every request whose row the database lacks. Its grace period is the
head's commit time, which is the approval time, so after a restore the evidence went at the first pass. A branch or PR with
no row whose head is not in main is now kept and counted (`cmapi_git_orphans_total{kind="unrecorded",action="kept"}`), and the
reconcile operation rebuilds or reports it. One whose head main already holds is still cleaned up as an orphan.

## D7. The files take the checks that a request's body takes (the review)

The review of this change (reviewer 1: Codex; reviewer 2: Fable) found that D1 and D2 left one thing open. The plan hash is
sha256 over the files, so it says that the trailer names these files and nothing about what they are. A request's body is
checked and then rendered, so an ordinary plan never holds anything but the renderer's objects for its namespace. A branch's
files had no such limit: a forgery that agrees with itself (the bot's identity, its own hash in the trailer and in the PR
body) could add a ClusterRoleBinding to the folder, name another namespace in `namespace.yaml`, or carry a label value that
cmapi refuses. The approval facts are computed from the Namespace and the namespace's own quota, so the approver was asked
to pass a plan whose facts described a part of it. The approval is the gate, and it must be asked about what is true.

`Pipeline.check_rebuilt` (`core/pipeline.py`), called by `plan_rebuild` before anything else is computed, reuses the
planner's own checks:

| Action | Check | The planner's |
|---|---|---|
| create | the name is valid and not reserved; the cluster does not hold it unmanaged | `check_name`, `check_not_unmanaged` in `_plan_namespace` |
| delete | Git holds a Namespace for it; the plan removes every path of the folder and nothing else | `_plan_delete`: 404 `object-not-found`, `removable_folder`, `ManifestRenderer.delete` (#616) |
| create, update | each label and annotation the branch sets, changes or removes passes cmapi's metadata check, with the operator rights of the person who started the run | `_metadata_refusal` |
| create | the expiry is one a create may ask for, and the creator label is a label value | `ExpirationRules.plan_create`, `label_value_of` |
| create, update | the files are exactly what `ManifestRenderer.render` gives for the tier, the custom sizes, the expiry and the metadata that the files state, over the folder on main. The rendering refuses a custom size outside the environment's bounds (`TierCatalog.render` calls `quota_for` and `limits_for`); a value that Git holds is not asked again | the plan's `files` are that rendering |
| create, update | a validator finding of severity error refuses the plan; a warning stays a finding | `refuse_errors`, the lines `_plan_namespace` had |

A branch that fails one is **Failed** with the outcome `refused` and the problem's code and detail; no row is written. A
problem of status 500 or more (the cluster, the validator, Git) is tried again, as before.

What follows from the rendering row: a branch rendered from a tier catalog or a `metadata-keys.yaml` that changed since is
refused too, and so is a create whose expiry has passed since. The change is asked for again. That is the safe side of a
restore. What the values allow is still the approval rules' to say, from the facts of `restore_facts`.

Not asked again: the expiry rules of a change (`:set`, `:extend`, `:makePermanent`). The files do not say which of the
three it was, and each has its own limit. The rules read the new date's lifetime (`plan_restore`), as for a revert. The
labels `cmapi.net/requested-by-user` and `cmapi.net/requested-by` of a create are what the branch says, as the trailer's
requester is: nothing in cmapi reads them to authorize anything.

The bot names one requester in every commit (`jobs/delivery.py`, `commit_message`). A commit with none, or with two, kept no
name, so nobody was refused as the request's own requester. `verify` now reports it as `not-the-bot`.

Three smaller changes from the review:

- `git_reconcile` asks whether main holds **each** head that its two lists gave for a branch with no row (the branch's and
  each open PR's), not one of them.
- `find-unrecorded` names a branch longer than 253 characters by its hash in the step row's key. Such a ref made the
  fan-out's INSERT fail ("value too long for type character varying(253)"), and `advance` makes that INSERT again at each
  pass of the operations engine.
- `REQUEST_ID` takes at most 27 digits after the day, so an ID is one that `change_requests.request_id` (40 characters)
  can hold. A longer one in a branch's name is a `layout` error.

Rejected, with the reason, in the review's report: refusing service identities as approvers of a rebuilt request (true of
every request, so it is to be filed and not fixed here), case-folding the requester's name, file modes, pinning the
adoption to the recorded head, the base branch of an existing PR (general, to be filed), and the ordering of `next_id`
past 9999 (general, with #797).

## Found and filed

- #796 (sev:high, fixed here): D6.
- #797 (sev:medium, not in this change): after a restore, `next_id` can reissue the ID of a lost request whose branch is still
  in Git. A rebuilt request takes its own ID back, which moves `next_id` past it (`RequestRepo.claim_id`). A reported branch
  keeps its ID free to be issued again.

## Proof

`cmapi/tests/service/test_reconcile_rebuild_762.py`, on real Git (a bare repository through the Git layer) and GitHub's PR
paths (`StubGitHub`), PostgreSQL 16 locally. No cluster was used. Output before and after the change is in
`before.txt` and `after.txt` beside this file.

- A request in pr\_open, its row removed as a restore removes it, then reconcile. It is back in pending\_approval with its ID,
  its plan hash and its files. It has no approvals, `auto` is null and `selfApproval` is false. The commit's named requester
  and the run's starter are refused with 409 `self-approval`, even holding the approver role and group. An eligible approver
  approves it. It reaches pr\_open on the same PR, with the same head, and no second PR is opened.
- The same branch re-committed by a person, with the bot's message and trailers kept: Failed, outcome `not-the-bot`, naming
  the person. No row is written, and the PR stays open.
- The same branch re-committed with the bot's identity and one file changed: Failed, outcome `hash-mismatch`. No row is
  written.
- `git_reconcile` after the restore leaves the PR open and the branch at its head (#796).
- `cmapi/tests/core/test_approvals.py`: a rebuilt request gets no auto-approval, at least one approver where the rules waive
  all, and no self-approval; the requester its commit names can neither approve nor reject it.

Before the change all six fail: `rebuild-requests` refuses with "not built yet (#762)", `git_reconcile` closes the PR, the
policy auto-approves the rebuilt create, and the ledger has no named requester.

The review added, in the same file:

- A forgery that agrees with itself, pushed with the bot's identity, its own hash in the trailer and in the PR body: an added
  ClusterRoleBinding, another namespace's name, a team DL that is no address, and `cmapi.net/managed: 'false'`. Each is
  Failed, outcome `refused`, and no row is written. The same forgery with no file changed is rebuilt (the control).
- A create of a reserved name, and of a namespace the cluster holds unmanaged: 422 `reserved-namespace` and 409
  `namespace-exists-unmanaged` from `plan_rebuild`.
- A validator error: Failed, outcome `refused`, no row. A validator warning: rebuilt, with the warning in the plan's facts.
- A commit with no `Cmapi-Requester`, and one with two: Failed, outcome `not-the-bot`.
- A symlink in the folder, a file one level down, and a path in another namespace's folder: Failed, outcome `not-the-bot`.
  `verify` refused these before the review, and no test showed it.
- A create on the custom tier, and a create with an expiry: rebuilt, with the same plan hash.
- A custom quota below the environment's minimum, in the file the renderer would write for it (the plan hash agrees, and
  the tier hash is the tier's): Failed, outcome `refused`, "outside dev's bounds".
- A create whose Namespace states an expiry in the past, with the plan hash that goes with it: Failed, outcome `refused`,
  `expiration-in-past`.
- A change (a tier move) and a delete, each lost in pr\_open: rebuilt, approved again, back on its own PR with the same
  head, and on to synced and awaiting\_prune when the host's CI passes.
- `git_reconcile` with a branch head that main holds beside a PR head that it does not: the PR stays open and is counted.
- `tests/service/test_operations_26.py`: a branch name of 327 characters is one Failed item, outcome `layout`.

Not tested: a rebuild on CRC, a change of a custom tier or of an expiry, a namespace with ServiceAccounts or grants, an
adopted folder that keeps its own quotas, a delete whose folder holds files that are not manifests, and a request lost
after its apply and before its merge (see the review's report).

## The coordinator's ruling (2026-12-01)

Reviewer 1: Codex, gpt-6.2-astra xhigh (`codex-report.md`, no test run: its sandbox refused `sysctl`). Reviewer 2: Fable 5.2
(`r2-report.md`). The coordinator read every production hunk of `final.diff` (`check_rebuilt`, `refuse_errors`, the `refused`
outcome, the `REQUEST_ID` bound, each listed head asked in `git_reconcile`, the hashed long item), applied it with
`patch -p1 -F0` and found the twelve files byte-identical to reviewer 2's tree (`cmp`). Reviewer 2's rulings are accepted as D7
records them. Filed from the review, not fixed here: #811 (a service identity as approver, Medium, security), #812 (`open_pr`
takes up a PR whatever its base, Medium), #813 (a request lost in `applied` or `merge_failed` is rebuilt into
`pending_approval`, Medium), #814 (the Low items of reviewer 2's section 6).
