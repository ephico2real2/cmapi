# #1156, #1183 and #1185: the local app deletes only the namespace it planned (PR #1194)

This is the record of the review. The pull request's text says what was wrong, what changed, and which Kubernetes sources it
rests on.

| Part | Who |
|---|---|
| The change (`ab937ada`, `fadcd282`, `fafa9e32`) | Opus 5.5 |
| Review 1 | Codex gpt-6.3-astra: 11 findings on `fafa9e32` |
| Review 2, and its fixes (`0b048a56`, `03f1066a`) | Fable 5.2 |
| Second pass on `03f1066a` | Codex gpt-6.3-astra: 4 findings |
| Rulings on the second pass | The coordinator |
| The fixes of the second pass, each checked before it was applied | Opus 5.5 |

## Review 1, and reviewer 2's rulings

| Finding | Ruling | Where |
|---|---|---|
| F1: the label is checked before the delete, which carried only the UID | Accepted | The delete also carries the resourceVersion of that read. The service's prune: #1202 |
| F2: an answer that is not a namespace can mean success | Accepted in part | `namespace()` refuses it. Not taken: a list read with a field selector, and a timeout on the process (#1205) |
| F3: a namespace made between the worker's read and its apply | Not here | The service has the same order of steps: #1204 |
| F4: no create reaches `synced` | Accepted | The worker finds the quota by kind and name |
| F5: the prune of a removed file can delete a namespace by name | Accepted | Only the kinds that cmapi writes inside a namespace. Its second half, the prune by file: #1205 |
| F6: a late confirmation writes on a finished request | Accepted | `PRUNE_LOCK` |
| F7: the confirmation names no request | Rejected | The service confirms by namespace too (`PruneConfirm`) |
| F8: the fake kubectl takes a delete without `-f -` | Accepted | The fake, and the worker's tests on the renderer's files |
| F9: the worker thread can end in its own error handler | Not here | Older: #1205 |
| F10: the advice after a refusal | Accepted in part | The two messages. The `:retry` route: #1205 |
| F11: the demo and INSTALL.md | One line here | The rest: #1203 |

## The second pass, and the coordinator's rulings

This is a small example that one person runs on a laptop, and the owner asks for no complicated logic. The rulings follow that.

| Finding | Ruling | What was applied |
|---|---|---|
| 1. An answer of another kind or name, or a blank line, could end a prune as `synced` | Accepted, short form | `namespace()` asks for the kind Namespace, the name, a UID, a resourceVersion, and labels that are a mapping when they are there. Only an empty answer means "none". Output that is not text is a failed read. Not taken: the checks of `apiVersion`, of each character and of each label value, and the `RecursionError`; the API server does not send those |
| 2. A removed object's name can be an option of kubectl | Accepted | The options, then `--`, then the kind and the name. Not taken: to skip a name that holds `/` in silence; kubectl refuses it with an error that the person sees |
| 3. "Was left alone" is not true when a delete is already going on | Accepted | The sentence is gone. The refusal for a removed label, the one case where it can happen, says that a delete already sent may still remove the namespace |
| 4. No test had the label with the value `false` | Accepted | The tests of the plan, the prune and the worker run without the label and with `false` |
| A test of an ordinary tier change | Accepted | `test_the_worker_ends_a_tier_change_that_the_renderer_wrote` |
| Four corrections of the texts | Accepted | INSTALL.md and the pull request's text |

**kubectl, run on 2026-12-19.** kubectl v1.37.1 with `--server=https://127.0.0.1:1`, where nothing answers, and `-v=6`, which
shows each request:

- `kubectl delete rolebinding --raw=/api/v1/namespaces/payments-dev -n nsx --ignore-not-found` sends
  `DELETE /api/v1/namespaces/payments-dev`, with no precondition. That is finding 2.
- With `--` before the kind, kubectl refuses the same name before it sends anything, as it does `a/b`: "there is no need to
  specify a resource type as a separate argument when passing arguments in resource/name form".
- With `--` before the kind, `--all` and `--help` are names, and an ordinary name works as before.

## What was run

Only the test files that load the local app, one at a time, and no cluster. CI runs the whole examples suite. After the
second pass, the seven other files that load the local app or its adapters passed too (`notes-1156/r3-local-files-after.log`).

| Run of `test_local_prune_uid_1156.py` | Before | After |
|---|---|---|
| `0b048a56` | 19 failed, 10 passed | 29 passed |
| `03f1066a` | 3 failed, 30 passed | 33 passed |
| The second pass | 11 failed, 38 passed | 49 passed |

Broken versions of the code: 23 at `03f1066a`, and 15 of the second pass's lines. This file failed on each. The second pass's:

- a blank line means that there is no namespace
- the kind is not checked
- the name is not checked
- labels that are no mapping are taken
- a namespace without labels is a failed read
- an empty or missing UID is taken
- a missing resourceVersion is taken
- output that is not text is a UnicodeError
- a kubectl that cannot run is an OSError
- no `--` before the kind and the name
- the refusal says that the namespace was left alone
- the refusal does not name a delete already sent
- the app's label check (`is_managed`) asks only whether the label is there
- the plan's label check (`check_not_unmanaged`) asks only whether the label is there
- the worker confirms the quota of the folder before the change

The mutants are in `notes-1156/r3-mutants.log` and the kubectl runs in `notes-1156/r3-kubectl-argv.log`, with the
coordinator. Not tested: the delete on a real API server.
