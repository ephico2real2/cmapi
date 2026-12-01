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
4. The trailers name this request (`Cmapi-Request-Id`), one plan hash (`Cmapi-Plan-Hash`) and this instance
   (`Cmapi-Instance`).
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
after the plan, and another instance's branch. They cannot catch a perfect forgery (see the threat above), and D1 is why that
is safe.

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

Not tested: a delete or an update rebuilt end to end (the create path is tested; the delete path computes the facts `_plan_delete` computes
facts), a rebuild on CRC, and a perfectly forged bot commit, which D1 makes safe by design.
