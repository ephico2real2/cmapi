# Reviewer 1 (Fable 5.2) report: cmapi PR #904, Low batch 1 (service)

Reviewed 2026-12-02 on the export in `/Users/olasumbo/gitRepos/workbench/cmapi/review-904/` (`head/` pristine, `export/`
the working copy). I read `pr.diff`, the build report and each changed source file in full. Every source quoted below was
fetched on 2026-12-02 and is kept in `r1-scratch/sources/`. Each number below names the command or file it came from.

## Findings

| # | Severity | Where | What | In `r1-fix.diff` |
|---|---|---|---|---|
| F1 | **Medium** (introduced by this PR) | `cmapi/src/cmapi/core/git/gitea.py:238-260`, `_pr_history` | One PR created between two page reads refuses the submit with 502, where main accepted it | Yes, with tests |
| F2 | Low (predates the PR; in lines the PR edits) | `cmapi/src/cmapi/worker.py:142-158` | An error text PostgreSQL cannot store (NUL, a lone surrogate) defeats both the recording and the new fallback: #875 E does not hold for it | No: full code and test below |
| F3 | Low | `cmapi/src/cmapi/routers/webhooks.py:40,110`, `docs/GLOSSARY.md:130`, `docs/16-data-model.md:24`, `cmapi/src/cmapi/core/observability.py:57` | After #875 G the API's own description, the glossary and the table list still say a delivery moves only the PR check | No: text below |
| F4 | Low (style) | `cmapi/src/cmapi/core/webhooks.py:171` | The line is 142 characters; the file's widest was 132 | No |
| F5 | Low (test gap) | `cmapi/tests/service/test_lost_id_history_855.py`, `test_gitea_rejects_a_malformed_branch_entry` | Three of the four conditions at `gitea.py:279` are never sent (a name that is not text, an empty name, an empty commit ID) | No: the cases are under claim 8 |

No High finding and no security finding.

## Claim 1, #868 `GiteaProvider._pr_history`: the PR's code refuted, the coordinator's read confirmed with two corrections

### What the PR's code does (measured)

`r1-scratch/sim.py` drives `GiteaProvider.pr_branches` through `httpx.MockTransport` over 130 PRs, one second apart (three
pages; an undisturbed read asks for pages 1, 2, 1, 3, 2), and applies each change just before one of the requests. Output:
`r1-scratch/runs/sim.txt` (PR's code) and `r1-scratch/runs/sim-final.txt` (the fix).

| Interleaving | PR's code (`head/`) | The fix (`export/`) |
|---|---|---|
| One creation, before each of requests 2 to 5 (4 cases) | **4 of 4 refused**: `pr_list: the list is not newest first` | 4 of 4 complete |
| One deletion, each of 130 positions before each of requests 2 to 7 (780 cases) | 780 complete | 780 complete |
| Two changes: 13 kinds (a creation, or a deletion at one of 12 positions around the page boundaries) at each pair of requests 2 to 7 (3,549 cases) | 2,929 complete, 616 refused, **4 lost a PR with no error** | 3,549 complete, 0 refused, 0 lost |

The refusal on one creation is not the "two shifts" the build report accepts. The code restarts from page 1 after the first
shift, and the restart gives the new PR after PRs older than it. `heads_created_since` then raises
(`cmapi/src/cmapi/core/git/base.py:215-216`), and `Pipeline.ids_in_git` turns that into 502 `git-unavailable`. Main read the
same interleaving as a duplicate entry and numbered. The PR's two tests could not see it: every PR in them has one
`created_at` (`SINCE`), and the order check only fires on a strictly newer entry.

It needs the day's window to span more than one page (over 50 PRs since midnight less the clock margin) and a PR opened
between two reads; cmapi's own `open_pr` job does that while another submit numbers. Severity Medium: a submit that main
accepted is refused, by code this PR adds.

### The coordinator's read: confirmed for one change, with two corrections

"After each next page, re-read the previous page and yield its unseen entries first, no restart" is right for a deletion:
the entry that moved up is the last of the second read, older than everything given and newer than the next page. Two cases
needed more than that:

1. **A created PR is unseen too, and it is not "newer than the next page's": it is newer than everything already given.**
   On page 1's second read it stands first. Given there, it trips the same order check. It is left out instead: it was
   created after the read began, and a request's row is recorded before its PR is opened (`Pipeline.ids_in_git`'s own
   docstring), so the list as it was when the read began is what a submit numbers past. Main never saw such a PR either.
2. **Alone, the re-read loses a PR silently more often than the PR's code.** A deletion before page N moves a PR up into
   page N-1, and a creation before page N-1's second read moves it back down: both pages look untouched and the PR is on
   neither. First version of the fix, measured: 16 of 3,549 two-change cases lost a PR with no error, against the PR's 4
   (`r1-scratch/runs/sim.txt`, "export (no X-Total-Count)"). Gitea's answer carries what tells the two apart: the size of
   the whole list. So a pair whose two counts differ is read again, three times at most (`PAIR_READS`), then refused; a
   pair with no count is refused (one page needs none). With that: 0 of 3,549 lost, 0 refused.

Sources (go-gitea/gitea, `release/v1.25`, fetched 2026-12-02):

- Order: `default: sess.Desc("issue.created_unix").Desc("issue.id")`
  (https://github.com/go-gitea/gitea/blob/release/v1.25/models/issues/issue_search.go, `applySorts`).
- Offset pages, and the count taken by a separate query before the page: `maxResults, err := countSession.Count(new(PullRequest))`
  then `findSession = db.SetSessionPagination(findSession, opts)` and `found := findSession.Find(&prs)`
  (https://github.com/go-gitea/gitea/blob/release/v1.25/models/issues/pull_list.go, `PullRequests`).
- The count in the answer: `ctx.SetLinkHeader(int(maxResults), listOptions.PageSize)` and `ctx.SetTotalCountHeader(maxResults)`
  (https://github.com/go-gitea/gitea/blob/release/v1.25/routers/api/v1/repo/pull.go, `ListPullRequests`);
  `b.RespHeader().Set("X-Total-Count", strconv.FormatInt(total, 10))`
  (https://github.com/go-gitea/gitea/blob/release/v1.25/services/context/base.go).
- A PR can be deleted: `issue_service.DeleteIssue(ctx, ctx.Doer, issue)` behind `DELETE /repos/{owner}/{repo}/issues/{index}`
  (https://github.com/go-gitea/gitea/blob/release/v1.25/routers/api/v1/repo/issue.go). I did not run a deletion of a PR
  against a real Gitea.

### What the fix does not give

It is not a snapshot; the host offers none. Still open, and stated in the code's docstring and tests:

- The count is read before the page, so a deletion that lands between Gitea's two queries of one answer leaves a count that
  missed it. If a creation then follows before the next read, the pair looks unchanged. When the lost PR comes back into a
  page that is read a second time, `_moved_up` refuses the read (tested with a stale count); when it comes back onto the
  last page, nothing sees it.
- An equal number of creations and deletions between the same two reads leaves the count unchanged. With a deletion before
  them, that is three changes inside one read. Not simulated: the simulation stops at two changes.
- More than 50 changes between two reads. `_moved_up` refuses a page that kept none of its entries (tested); other shapes
  are not tested.

Cost: the same requests as the PR's code (2N-1 for N pages), plus two for each pair read again. A window that ends on
page 1 is still one request (tested).

### The fix and its tests

`r1-fix.diff` holds both in full (against `head/`, apply with `patch -p1`). The code:

```diff
--- a/cmapi/src/cmapi/core/git/gitea.py	2026-12-02 11:17:15
+++ b/cmapi/src/cmapi/core/git/gitea.py	2026-12-02 12:51:59
@@ -32,6 +32,7 @@
 class GiteaProvider(HostGitProvider):
     name = "gitea"
     object_id_lengths = (40, 64)        # a Gitea repository is SHA-1 or SHA-256, as the Git layer's _OID reads both
+    PAIR_READS = 3                      # _pr_history: how often a page and the one before it are read while the list changes
 
     def _repo(self) -> str:
         return f"/repos/{self.repository}"
@@ -213,7 +214,10 @@
         r = self._call("delete_branch", "DELETE", f"{self._repo()}/branches/{quote(branch)}", ok=(204, 404))
         return r.status_code in (204, 404)
 
-    def _list_page(self, operation: str, resource: str, page: int, filters: Mapping[str, str]) -> tuple[list[dict[str, Any]], bool]:
+    def _list_page(self, operation: str, resource: str, page: int,
+                   filters: Mapping[str, str]) -> tuple[list[dict[str, Any]], bool, str | None]:
+        """One page of a list: its entries, whether a page follows, and the size of the whole list as the host counted it for
+        this answer (X-Total-Count; None from a host that sends none)."""
         path = f"{self._repo()}/{resource}"
         response = self._call(operation, "GET", path, params={**filters, "limit": 50, "page": page})
         if response.status_code != 200:
@@ -226,38 +230,81 @@
             raise GitUnavailable(f"{operation}: GET {path} page {page}: the body is not JSON") from exc
         if not isinstance(entries, list):
             raise GitUnavailable(f"{operation}: GET {path} page {page}: the body is not a list")
-        return entries, "next" in response.links
+        return entries, "next" in response.links, response.headers.get("X-Total-Count")
 
     def _list_pages(self, operation: str, resource: str, **filters: str) -> Iterator[dict[str, Any]]:
         for page in count(1):
-            entries, more = self._list_page(operation, resource, page, filters)
+            entries, more, _ = self._list_page(operation, resource, page, filters)
             yield from entries
             if not more:
                 return
 
     def _pr_history(self) -> Iterator[dict[str, Any]]:
-        # After fetching the next offset, verify the preceding boundary before trusting the join.
-        # Restart once on drift. Retain PRs already observed, including one deleted during this read.
+        """Every PR, newest first, from a list that moves while its pages are read (#868). The list is read by offset
+        ("findSession = db.SetSessionPagination(findSession, opts)", models/issues/pull_list.go, PullRequests) in the order
+        "sess.Desc("issue.created_unix").Desc("issue.id")" (models/issues/issue_search.go, applySorts; both release/v1.25,
+        fetched 2026-12-02), with no cursor and no snapshot. A PR created between two reads moves every entry one place down,
+        so the next page repeats one: dropped here by its number. A PR deleted between two reads moves every entry after it
+        one place up, so the next page starts one entry late, and that entry is by then the last of the page before.
+
+        So each page after the first is followed by a second read of the page before it, and what that read holds after
+        the entries already given is given before the new page: older than all of them and newer than the new page's, so
+        the order heads_created_since checks is kept. A PR above all of page 1 that its first read did not hold was created
+        after that read, and is left out: the list as it was when the read began is what a submit numbers past, and a
+        request's row is recorded before its PR is opened (Pipeline.ids_in_git). Nothing starts again from page 1, so the
+        PRs cmapi opens while a submit numbers refuse no submit.
+
+        The two reads of a pair join only if nothing moved between them, and a deletion before the first of them undone by a
+        creation before the second leaves no trace in either page. The host's count does: each answer carries the size of
+        the whole list ("ctx.SetTotalCountHeader(maxResults)", routers/api/v1/repo/pull.go, ListPullRequests; "X-Total-Count",
+        services/context/base.go; release/v1.25, fetched 2026-12-02), so a pair whose two counts differ is read again,
+        PAIR_READS times at most, and then refused. So is a pair with no count, and what no read can order (_moved_up)."""
         filters = {"state": "all"}
         seen: set[int] = set()
-        for _ in range(2):
-            previous_numbers: list[int] = []
-            for page in count(1):
-                entries, more = self._list_page("pr_list", "pulls", page, filters)
-                if page > 1:
-                    previous, _ = self._list_page("pr_list", "pulls", page - 1, filters)
-                    if [self._pr_number(entry) for entry in previous] != previous_numbers:
-                        break
-                previous_numbers = []
-                for entry in entries:
-                    number = self._pr_number(entry)
-                    previous_numbers.append(number)
-                    if number not in seen:
-                        seen.add(number)
-                        yield entry
-                if not more:
-                    return
-        raise GitUnavailable("pr_list: the PR list changed repeatedly during pagination")
+        entries, more, _ = self._list_page("pr_list", "pulls", 1, filters)
+        for page in count(2):
+            for entry in entries:
+                number = self._pr_number(entry)
+                if number not in seen:
+                    seen.add(number)
+                    yield entry
+            if not more:
+                return
+            for _read in range(self.PAIR_READS):
+                entries, more, size = self._list_page("pr_list", "pulls", page, filters)
+                again, _, size_again = self._list_page("pr_list", "pulls", page - 1, filters)
+                for entry in self._moved_up(again, {self._pr_number(e) for e in entries}, seen, page - 1):
+                    seen.add(self._pr_number(entry))
+                    yield entry
+                if size is None or size_again is None:
+                    raise GitUnavailable(f"pr_list: pages {page - 1} and {page} came with no X-Total-Count, so a list that "
+                                         "changed between the two reads cannot be told from one that did not")
+                if size == size_again:
+                    break
+            else:
+                raise GitUnavailable(f"pr_list: the PR list changed between each of {self.PAIR_READS} reads of pages "
+                                     f"{page - 1} and {page}")
+
+    def _moved_up(self, again: list[dict[str, Any]], following: set[int], seen: set[int], page: int) -> list[dict[str, Any]]:
+        """The entries of a page's second read that a deletion moved up into it: after every entry already given (`seen`,
+        which is pages 1 to `page`), and not in the page after it (`following`, read just before `again`), which gives its
+        own. An entry not yet given that stands before one that was is new only above all of page 1. Anywhere else it is
+        newer than a PR already given, yet was on no page when that page was read, which takes a deletion and a creation
+        between the same reads: given now it would be out of order, and left out it would be lost, so the read is refused."""
+        numbers = [self._pr_number(entry) for entry in again]
+        known = [i for i, number in enumerate(numbers) if number in seen]
+        if not known:
+            raise GitUnavailable(f"pr_list: page {page} holds none of the PRs it held one read earlier")
+        moved = []
+        for i, number in enumerate(numbers):
+            if number in seen:
+                continue
+            if i > known[-1]:
+                if number not in following:
+                    moved.append(again[i])
+            elif page > 1 or i > known[0]:
+                raise GitUnavailable(f"pr_list: PR {number} came into page {page} among PRs already read")
+        return moved
 
     @staticmethod
     def _pr_number(entry: Any) -> int:
```

The tests (`cmapi/tests/service/test_lost_id_history_855.py`; the PR's `test_gitea_refuses_request_numbering_if_the_second_scan_also_shifts` goes, since two shifts are now read, and the stub `Pulls` sends Gitea's count):

```diff
--- a/cmapi/tests/service/test_lost_id_history_855.py	2026-12-02 11:17:15
+++ b/cmapi/tests/service/test_lost_id_history_855.py	2026-12-02 12:30:07
@@ -126,8 +126,9 @@
     """GET /repos/o/r/pulls as GitHub serves it: every PR (state=all), newest first by created_at, `per_page` to a page and a
     Link header while a page follows. Records the query of each request."""
 
-    def __init__(self, prs: list[dict], *, prefix: str = "/repos/o/r", size: str = "per_page"):
+    def __init__(self, prs: list[dict], *, prefix: str = "/repos/o/r", size: str = "per_page", counted: bool | None = None):
         self.prs, self.prefix, self.size = prs, prefix, size
+        self.counted = size == "limit" if counted is None else counted       # Gitea counts the whole list; GitHub does not
         self.queries: list[dict[str, str]] = []
 
     def __call__(self, request: httpx.Request) -> httpx.Response:
@@ -136,6 +137,8 @@
         self.queries.append(query)
         page, size = int(query["page"]), int(query[self.size])
         headers = {"Link": f'<{request.url.copy_set_param("page", str(page + 1))}>; rel="next"'} if page * size < len(self.prs) else {}
+        if self.counted:        # "ctx.SetTotalCountHeader(maxResults)" (routers/api/v1/repo/pull.go, release/v1.25)
+            headers["X-Total-Count"] = str(len(self.prs))
         return httpx.Response(200, json=self.prs[(page - 1) * size:page * size], headers=headers)
 
 
@@ -303,14 +306,116 @@
     assert response.status_code == 502 and response.json()["code"] == "git-unavailable"
 
 
-def test_gitea_refuses_request_numbering_if_the_second_scan_also_shifts():
-    prs = [gitea_pr(f"cmapi/{n}", SINCE, index=n) for n in range(1, 105)]
+# --------------------------------------------------------------------------- #868: the list moves while its pages are read
+
+
+def history(total: int = 130) -> list[dict]:
+    """`total` PRs as Gitea lists them, newest first and a second apart: PR n is from cmapi/n, and a higher n is newer. With
+    one time for all of them, heads_created_since could not see an entry given out of order."""
+    return [gitea_pr(f"cmapi/{n}", SINCE + timedelta(seconds=n), index=n) for n in range(total, 0, -1)]
+
+
+def moving(prs: list[dict], changes: dict[int, str]) -> tuple[Pulls, callable]:
+    """Gitea's list, changed between its answers: just before answer k (1 is the first), changes[k] creates a PR, newer than
+    all ("create"), or deletes the newest ("delete"), which moves every other entry up one place. An undisturbed read of
+    three pages asks for 1, 2, 1, 3, 2: each page after the first, then the page before it again."""
     host = Pulls(prs, prefix="/api/v1/repos/o/r", size="limit")
 
-    def moving_list(request):
-        if request.url.params["page"] == "2":
-            del prs[49]
+    def transport(request):
+        change = changes.get(len(host.queries) + 1)
+        if change == "create":
+            n = max(p["number"] for p in prs) + 1
+            prs.insert(0, gitea_pr(f"cmapi/{n}", SINCE + timedelta(seconds=n), index=n))
+        elif change == "delete":
+            del prs[0]
         return host(request)
 
-    with pytest.raises(GitUnavailable, match="changed repeatedly"):
-        gitea(moving_list).pr_branches("cmapi/", SINCE)
+    return host, transport
+
+
+BETWEEN = {2: "before page 2", 3: "before the second read of page 1", 4: "before page 3", 5: "before the second read of page 2"}
+
+
+@pytest.mark.parametrize("change", ["delete", "create"])
+@pytest.mark.parametrize("answer", BETWEEN, ids=BETWEEN.values())
+def test_gitea_counts_every_pr_when_one_is_deleted_or_created_between_two_page_reads(answer, change):
+    """Each interleaving of one change with the five reads of three pages. A deletion moves the first entry of the next page
+    into the page already read; a creation moves the last entry of a page into the next. Neither loses a PR that was there
+    throughout, and neither refuses the numbering: cmapi opens PRs itself while a submit numbers."""
+    transport = moving(history(), {answer: change})[1]
+    found = gitea(transport).pr_branches("cmapi/", SINCE)
+    assert {f"cmapi/{n}" for n in range(1, 130)} <= found <= {f"cmapi/{n}" for n in range(1, 132)}, sorted(found)
+
+
+def test_gitea_counts_every_pr_when_one_is_deleted_before_each_later_page():
+    """Two shifts in one read, which the PR's first version refused at the second ("changed repeatedly"). Each entry that
+    moved up is read from the second read of the page it moved into, and nothing is read a third time."""
+    prs = history()
+    host, transport = moving(prs, {2: "delete", 4: "delete"})
+    found = gitea(transport).pr_branches("cmapi/", SINCE)
+    assert found == {f"cmapi/{n}" for n in range(1, 131)}, "every PR still there, and the two read before they were deleted"
+    assert [q["page"] for q in host.queries] == ["1", "2", "1", "3", "2"]
+
+
+def test_gitea_reads_a_pair_of_pages_again_when_a_deletion_is_undone_by_a_creation():
+    """A deletion before page 3 moves PR 30 up into page 2; a creation before page 2's second read moves it back down. Both
+    pages look untouched and PR 30 is on neither. Only the host's count shows it (129, then 130), so the pair is read again."""
+    prs = history()
+    host, transport = moving(prs, {4: "delete", 5: "create"})
+    found = gitea(transport).pr_branches("cmapi/", SINCE)
+    assert {f"cmapi/{n}" for n in range(1, 130)} <= found, sorted({f"cmapi/{n}" for n in range(1, 130)} - found)
+    assert [q["page"] for q in host.queries] == ["1", "2", "1", "3", "2", "3", "2"]
+
+
+def test_gitea_refuses_the_numbering_when_the_list_changes_at_every_read_of_a_pair():
+    prs = history()
+    host = Pulls(prs, prefix="/api/v1/repos/o/r", size="limit")
+
+    def churning(request):
+        if len(host.queries) >= 2 and request.url.params["page"] == "1":       # between page 2 and page 1's second read
+            del prs[0]
+        return host(request)
+
+    with pytest.raises(GitUnavailable, match="changed between each of 3 reads of pages 1 and 2"):
+        gitea(churning).pr_branches("cmapi/", SINCE)
+    assert [q["page"] for q in host.queries] == ["1", "2", "1", "2", "1", "2", "1"]
+
+
+def test_gitea_refuses_a_pr_that_comes_back_among_those_already_read():
+    """The count is taken before the page is read ("countSession ... Count", then "findSession ... Find", PullRequests,
+    models/issues/pull_list.go), so it can miss a change that the page shows: here it stays 130 throughout. A deletion before
+    page 2 and a creation before page 1's second read hide PR 80 from both; by page 2's second read it is that page's first
+    entry, above PRs already counted. Counted there it would be out of order, and passed over it would be lost."""
+    prs = history()
+    host, transport = moving(prs, {2: "delete", 3: "create"})
+
+    def stale_count(request):
+        response = transport(request)
+        response.headers["X-Total-Count"] = "130"
+        return response
+
+    with pytest.raises(GitUnavailable, match="PR 80 came into page 2 among PRs already read"):
+        gitea(stale_count).pr_branches("cmapi/", SINCE)
+
+
+def test_gitea_refuses_a_second_page_from_a_host_that_sends_no_count():
+    """Without the count, a deletion undone by a creation between two reads loses a PR with no sign (16 of the 3,549 pairs of
+    changes simulated in the review of PR #904). One page needs none: nothing is joined."""
+    host = Pulls(history(), prefix="/api/v1/repos/o/r", size="limit", counted=False)
+    with pytest.raises(GitUnavailable, match="no X-Total-Count"):
+        gitea(host).pr_branches("cmapi/", SINCE)
+    one_page = Pulls(history(50), prefix="/api/v1/repos/o/r", size="limit", counted=False)
+    assert len(gitea(one_page).pr_branches("cmapi/", SINCE)) == 50 and len(one_page.queries) == 1
+
+
+def test_gitea_refuses_a_page_that_kept_none_of_its_prs():
+    prs = history()
+    host = Pulls(prs, prefix="/api/v1/repos/o/r", size="limit")
+
+    def replaced(request):
+        if len(host.queries) == 2:                                              # page 1's second read: 60 newer PRs
+            prs[:0] = [gitea_pr(f"cmapi/{n}", SINCE + timedelta(seconds=n), index=n) for n in range(190, 130, -1)]
+        return host(request)
+
+    with pytest.raises(GitUnavailable, match="page 1 holds none of the PRs it held one read earlier"):
+        gitea(replaced).pr_branches("cmapi/", SINCE)
```

## Claim 2, #875 E (`worker.py:149-158`): not bounded in count, bounded in rate; better than main; no terminal state, one cause to remove (F2)

What the code does, read at `head/cmapi/src/cmapi/worker.py:149-158` and `core/db/repo.py:354-365`:

- `JobRepo.claim` adds 1 to `attempts` at each claim, and the fallback's delay is `BACKOFF[min(attempts, len(BACKOFF)) - 1]`:
  5, 15, 45, 135 s, then 405 s for every later attempt. A job whose failure can never be recorded is claimed again every
  405 s without end, and its handler runs again each time. **Not bounded in count. Bounded in rate: one run per 405 s.**
- Main, same case: the exception leaves `run_one`, `loop` logs `worker_loop_error`, and the lease runs out after
  `LEASE_SECONDS` (300 s), every time, also without end. So the PR is the better of the two: the claim is released at once,
  `last_error` and a named log line (`job_failure_recording_failed`) say why, and the first attempts come 5 to 135 s apart
  instead of 300 s. It is not worse anywhere I could find.
- A terminal state is not what this needs. Closing the job without moving its request leaves the request open, holding its
  namespace's lock, with no job to move it: worse than a retry that logs every 405 s. What can make recording fail every
  time, after this PR: (a) a transition refused by the lifecycle, which #875 F removes for a concurrent cancel, since each
  branch now tests the status it read under the row's lock; (b) a transient database error or a deadlock, where a retry is
  right; (c) an error text that PostgreSQL cannot store, which is F2 below and is not released by the fallback at all;
  (d) `job_gave_up` raising for an `operation_step`, which I did not examine.

### F2 (Low): an error text that PostgreSQL cannot store defeats the recording and the fallback

`err = f"{type(exc).__name__}: {exc}"` (`worker.py:142`) carries what a Git host, a cluster or Git answered. With NUL or a lone
surrogate in it, `_record_failure` raises when the job's `last_error` is written (`worker.py:206-208`; psycopg's
`UnicodeEncodeError` in the run below), and the fallback writes the same text into `last_error` (`worker.py:158`), so it
raises too (`worker.py:155` in the same trace): the exception leaves `run_one`, the lease is kept until it expires, and the
job runs again every 300 s with its request never failed. That is main's behaviour, unchanged by #875 E.

Sources: "chr(0) is disallowed because text data types cannot store that character"
(https://www.postgresql.org/docs/16/functions-string.html); "Note that PostgreSQL text cannot contain the 0x00 byte"
(https://www.psycopg.org/psycopg3/docs/basic/adapt.html); both fetched 2026-12-02.

Low: it needs a host or cluster answer with one of those characters, and it predates the PR. It sits in lines the PR edits,
so by the owner's rule it can go in this batch. The fix (measured in `r1-scratch/low/`, see the runs):

```diff
--- a/cmapi/src/cmapi/worker.py	2026-12-02 11:17:15
+++ b/cmapi/src/cmapi/worker.py	2026-12-02 11:38:10
@@ -36,6 +36,7 @@
 from cmapi.core.git.oplog import git_context
 from cmapi.core.kpi import register_collectors
 from cmapi.core.lifecycle import Event as E, State as S
+from cmapi.core.models import SURROGATE
 from cmapi.core.operations import STEP_JOB, job_gave_up
 from cmapi.core.observability import (JOB_FAILURES, JOBS_PENDING, OPEN_REQUEST_AGE, REQUESTS_IN_STATE, configure_logging, log,
                                       start_metrics)
@@ -55,6 +56,15 @@
 MAX_JOB_SECONDS = 1800   # past every timeout a job can add up: a handler still running is wedged, so stop renewing its lease
 GIT_SWEEP_SECONDS = 300  # Fable's git.sweepInterval
 WATCHED_STATES = ("applied", "merge_failed", "sync_failed")
+
+
+def storable(text: str) -> str:
+    """An error's text as PostgreSQL can store it. A handler's error carries what a host, a cluster or Git answered, and two
+    characters cannot be written: NUL ("chr(0) is disallowed because text data types cannot store that character",
+    postgresql.org/docs/16/functions-string.html; "PostgreSQL text cannot contain the 0x00 byte",
+    psycopg.org/psycopg3/docs/basic/adapt.html; both read 2026-12-02) and a lone surrogate, which is not UTF-8. Each becomes
+    U+FFFD: with either left in, the failure could never be recorded, nor the claim released (#875 E)."""
+    return SURROGATE.sub("\ufffd", text.replace("\x00", "\ufffd"))
 
 
 class Worker:
@@ -139,7 +149,7 @@
             log.warning("lease_lost", job=job_id, kind=kind, request_id=request_id, worker=self.worker_id, detail=str(exc)[:200])
         except Exception as exc:                                      # noqa: BLE001 - every failure is recorded
             JOB_FAILURES.labels(kind).inc()
-            err = f"{type(exc).__name__}: {exc}"
+            err = storable(f"{type(exc).__name__}: {exc}")
             log.error("job_failed", job=job_id, kind=kind, request_id=request_id, attempt=attempts, error=err[:300],
                       trace=traceback.format_exc()[-1500:])
             try:
@@ -147,7 +157,7 @@
             except LeaseLost as lost:                                 # a stale worker records no failure either
                 log.warning("lease_lost", job=job_id, kind=kind, request_id=request_id, worker=self.worker_id, detail=str(lost)[:200])
             except Exception as record_error:
-                detail = f"{type(record_error).__name__}: {record_error}"
+                detail = storable(f"{type(record_error).__name__}: {record_error}")
                 log.error("job_failure_recording_failed", job=job_id, kind=kind, error=detail[:300])
                 delay = BACKOFF[min(attempts, len(BACKOFF)) - 1]
                 # Recording rolled back. Release only this claim, even if another worker has since reclaimed it.
```

The test, appended to `cmapi/tests/service/test_review_e_recovery.py`:

```python
def test_a_failure_whose_text_postgresql_cannot_store_is_still_recorded(world, monkeypatch):
    """#875 E, the cause that does not pass: a handler's error that holds NUL, which "text data types cannot store" (PostgreSQL
    16, functions-string, chr), or a lone surrogate, which is not UTF-8. Written as it is, neither the failure nor the claim's
    release can be stored, so the job keeps its lease and runs again at every expiry, its request never failed."""
    import cmapi.worker as worker
    from cmapi.core.db.models import JobRow
    from cmapi.core.db.repo import RequestRepo

    client, ctx, git, kube, validator, keys = world
    rid = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA)).json()["requestId"]
    with ctx.db.session() as s:
        jid = JobRepo(s).pending("push_branch", rid).job_id

    def unstorable(ctx, session, job):
        raise RuntimeError("the host answered \x00 and \udcff")

    monkeypatch.setitem(worker.HANDLERS, "push_branch", unstorable)
    assert Worker(ctx, "w1").run_one()
    with ctx.db.session() as s:
        job = s.get(JobRow, jid)
        assert job.locked_until is None and job.done_at is None and job.run_after > utcnow(), "released for its retry"
        assert job.last_error == "RuntimeError: the host answered � and �"
        assert [e.note for e in RequestRepo(s).events(rid) if e.event == "error"] == \
            ["push_branch: RuntimeError: the host answered � and �; retrying"]
```

## Claim 3, #875 F (`get_for_update` in both branches): no new lock order (read from the code, not run)

- `_record_failure` takes the job's row first (`assert_lease`, `SELECT ... FOR UPDATE`, `core/db/repo.py:371`), then the
  request's. That order was already there on main: the exhausted branch's `repo.move` locks the request
  (`core/db/repo.py:250`), and in both branches `repo.event` inserts a `request_events` row whose foreign key takes a key-share
  lock on the request and updates `updated_at`, each of which waits for a holder of `FOR UPDATE`. The PR takes the same lock
  earlier and stronger; it adds no new wait.
- The paths that lock the request first: the webhook (`core/webhooks.py:188-195`, then `hasten`), `:approve`, `:reject`,
  `:cancel` (`routers/requests.py:174,215,242`), `mark_apply_started` and `mark_merge_started` (`jobs/delivery.py:129,152`).
  `hasten` matches only a job with `attempts == 0` that no worker holds; a job in `_record_failure` was claimed, so its
  committed row has `attempts >= 1` and is never matched. The two marks run in their own transaction and touch no job row.
- Two cycles are possible and both exist on main: (1) the same job under two workers after a lease expired mid-handler, one
  in its handler (request, then `assert_lease`), the other in `_record_failure` (job, then request); (2) `:retry` holding
  the request and inserting a job of the kind whose last attempt is being closed (the insert waits on the uncommitted
  `done`, `uq_jobs_pending`). PostgreSQL ends either by aborting one transaction. When the worker's is the one aborted,
  #875 E's fallback now releases the claim, which main did not.

## Claim 4, #875 G (`core/webhooks.py:193-208`): no double run

- `uq_jobs_pending` allows one pending job per kind and request, and `hasten` only moves `run_after` of a job that waits,
  has spent no attempt and is held by no worker (`core/db/repo.py:408-419`). The webhook creates no job. `merge_recheck`'s
  own scheduling is unchanged: a failed read retries with the backoff (`attempts >= 1`, so no delivery moves it), and out of
  attempts the worker queues the next one, 405 s out, which a later delivery may move once.
- Both moves, the receipt and the one event are in the caller's transaction; a second delivery with the same ID finds the
  row and does nothing (`test_pull_request_delivery_hastens_a_waiting_merge_recheck` asserts `duplicate`).
- `RECHECK_SECONDS` is a backoff, not a safety wait: "the outage has outlasted the whole ladder"
  (`docs/reviews/2026-12-02-issue-858/README.md:99`). `merge_recheck` decides by a read made after its close, whenever it
  runs, so running it sooner changes when, not what.
- One thing to know, not a defect: every event the receiver reads (`synchronize`, `reopened`, a completed workflow run), not
  only `closed`, now moves a waiting `merge_recheck`, and an open PR is then closed up to 405 s sooner. A signed body sent
  again under a new delivery ID does the same. Before the PR a delivery could only cause a read.

### F3 (Low): the API's description and three other texts still say "PR check" only

`routers/webhooks.py:40` (`outcome`'s description, which is in `/openapi.json`, `cmapi/contract/openapi.json:10231` and the
portal's `schema.generated.ts`), `routers/webhooks.py:110`, `docs/GLOSSARY.md:130`, `docs/16-data-model.md:24` and the
comment at `core/observability.py:57`. The texts:

- `routers/webhooks.py:40`: "`queued`: the request's waiting PR check or merge recheck runs now. `duplicate`: ..."
- `routers/webhooks.py:110`: "A delivery never changes a request. It moves the request's waiting PR check, or the read that
  follows a merge whose outcome is unknown (`merge_recheck`), to now, and the worker reads the pull request ..."
- `docs/GLOSSARY.md:130`: "It moves the request's waiting `pr_checks` or `merge_recheck` to now; ..."
- `docs/16-data-model.md:24`: "... in the transaction that moves the request's waiting PR check or merge recheck to now; ..."
- `core/observability.py:57`: "outcome is queued (a waiting PR check or merge recheck runs now), ..."

The first two change `/openapi.json`, so `cmapi/contract/openapi.json` and the portal's generated schema are regenerated
with them. I did not make or test this change.

## Claim 5, #866 (`head.label` with no fallback): confirmed safe on Gitea 1.25

- `label` is always in the JSON: `Name string \`json:"label"\`` has no `omitempty`
  (https://github.com/go-gitea/gitea/blob/release/v1.25/modules/structs/pull.go, `PRBranchInfo`).
- Both converters set it from the PR's own record, whatever became of the branch: `Head: &api.PRBranchInfo{ Name: pr.HeadBranch,
  Ref: pr.GetGitHeadRefName(), RepoID: -1 }`, then `if exist { apiPullRequest.Head.Ref = pr.HeadBranch }`
  (https://github.com/go-gitea/gitea/blob/release/v1.25/services/convert/pull.go, `ToAPIPullRequest` and `ToAPIPullRequests`).
  The list also keeps `head.repo` for a PR from the repository's own branch after the branch is gone
  (`if pr.HeadRepoID == pr.BaseRepoID { apiPullRequest.Head.Repository = apiPullRequest.Base.Repository }`), so
  `_is_branch_pr`'s check of the source repository still passes in `find_pr`.
- An AGit PR has an empty label, not a missing one: `if pr.Flow == issues_model.PullRequestFlowAGit { apiPullRequest.Head.Name = "" }`.
  `"".startswith("cmapi/...")` is false in `list_open` and `"" == branch` is false in `find_pr`, so it is never taken for a
  bot branch and `_pr_ref` never reads it. Before the PR its `ref`, `refs/pull/<n>/head`, was passed over the same way.
- A host that left `label` out would raise `KeyError`, as one that left `ref` out did before. That is not Gitea.

## Claim 6, #381 (Swagger UI 5.34.1): confirmed, by the source and in a browser

- The nested option is merged, not replaced. `src/core/config/merge.js` at v5.34.1: `const merged = deepExtend(target,
  ...sourcesWithoutExceptions)`, called as `SwaggerUI.config.merge({}, SwaggerUI.config.defaults, runtimeOptions, userOptions,
  queryOptions)` (`src/core/index.js`); `deep-extend` 0.6.0 (`"deep-extend": "0.6.0"`, `package.json`): "source value and new
  value is objects both, extending..." `target[key] = deepExtend(src, val)`
  (https://github.com/swagger-api/swagger-ui/blob/v5.34.1/src/core/config/merge.js,
  https://github.com/unclechu/node-deep-extend/blob/v0.6.0/lib/deep-extend.js).
- The command is rendered only when expanded: `isExpanded && <div className="curl-command">`, with
  `useState(requestSnippetsSelectors?.getDefaultExpanded())`
  (https://github.com/swagger-api/swagger-ui/blob/v5.34.1/src/core/plugins/request-snippets/request-snippets.jsx).
- Measured (`r1-scratch/swagger/`, `r1-scratch/runs/swagger-pr.txt` and `swagger-main.txt`): the `swagger-ui-dist` 5.34.1
  bundle, sha256 `8e7286de...5fb6` as the Containerfile pins it, in Chrome for Testing 156 headless, with cmapi's
  `SWAGGER_UI_PARAMETERS`, an OAuth2 scheme authorized with a marker token, Try it out and Execute on `GET /api/v1/me`
  (answered 200, the bearer sent).

  | Settings | After Execute | After a click on "Snippets" | Authorize dialog open |
  |---|---|---|---|
  | The PR's | all three generators in the state, `defaultExpanded` false; token **not** in the page's text nor its DOM | token visible | token not shown |
  | Main's (the control) | token visible in the legacy Curl box | | token visible (the Curl box behind it) |

  The page is a stand-in with the same bundle and settings, not cmapi's `/docs` (no cmapi stylesheet, no Keycloak). The CRC
  screenshot remains the owner's proof.
- What stays: one click on "Snippets" shows the token, so the guide's "Leave Snippets collapsed" is a manual step, and
  `persistAuthorization` keeps the token in the browser's storage (not on screen; unchanged by this PR).

## Claim 7, #878 (`test_data_model_doc.py`): confirmed

The only writer of a `request_events` row is `RequestRepo.event` (`core/db/repo.py:241`, the one `RequestEventRow(` in
`src/`). The test walks every `.event(` call under `src/cmapi`: 53 calls, of which 41 pass a string, 10 a module constant
(`APPLY_STARTED`, `MERGE_STARTED`, `ADOPTION_STALE`, `ADOPTION_LABEL_REMOVED`, `PR_RETARGETED`, which it resolves by import)
and 2 are the repository's own forwarding of a lifecycle value (`first_event.value`, `event.value`), which it covers by
adding every `Event` value except `PLAN_FAILED`. Any other form raises. I counted these with an `ast` walk of
`head/cmapi/src/cmapi` that repeats the test's own selection. `move()` names are covered by the enum, not by reading each
call. On the pre-PR
docs it fails for the stated reason: `request_events.event is missing ['adoption-label-removed', 'adoption-plan-stale', 'rebuilt']`.

## Claim 8, the tests: each new test fails without its guard

Two kinds of run, each on database `cmapi_r1_904`, one file at a time, each started with the first load value under 16
(the runner `r1-scratch/run.sh` waits for it). "Pre-PR source" is `head/`
with the PR's source and docs hunks reversed and its tests kept (`r1-scratch/before/`).

| Tests | Pre-PR source | `head/` |
|---|---|---|
| #381 `test_swagger_ui_is_served_with_the_settings_of_the_standard` | 1 failed, 25 deselected in 3.59s: `test_swagger_ui_is_served_with_the_settings_of_the_standard` | 1 passed, 25 deselected in 4.09s |
| #878 `test_documented_request_events_cover_the_service_writers` | 1 failed, 1 passed in 6.17s: `test_documented_request_events_cover_the_service_writers` | 2 passed in 3.52s |
| #875 G `test_pull_request_delivery_hastens_a_waiting_merge_recheck` | 1 failed, 20 deselected in 6.47s: `test_pull_request_delivery_hastens_a_waiting_merge_recheck` | 1 passed, 20 deselected in 6.25s |
| #865, #866, #868: the Gitea tests and the submit's 502 of `test_lost_id_history_855.py` | 10 failed, 3 passed, 23 deselected in 5.86s: `test_gitea_lists_the_head_branch_of_each_pr_of_the_window_newest_first_by_its_default_sort`, `test_gitea_rejects_a_malformed_branch_entry[entry0]`, `test_gitea_rejects_a_malformed_branch_entry[None]`, `test_gitea_rejects_a_malformed_branch_entry[entry2]`, `test_gitea_rejects_a_malformed_branch_entry[entry3]`, `test_gitea_rejects_a_malformed_branch_entry[entry4]`, `test_gitea_lists_and_finds_an_open_pr_whose_head_branch_was_deleted`, `test_gitea_counts_the_pr_that_moves_across_a_page_boundary`, `test_a_submit_reports_502_for_a_gitea_branch_without_a_commit`, `test_gitea_refuses_request_numbering_if_the_second_scan_also_shifts` | 13 passed, 23 deselected in 6.88s |
| #875 I `test_worker_job_table_includes_merge_recheck` | 1 failed, 7 deselected in 2.72s: `test_worker_job_table_includes_merge_recheck` | 1 passed, 7 deselected in 1.89s |
| #875 E, F: the three tests of `test_review_e_recovery.py` | 3 failed, 23 deselected in 9.59s: `test_failure_recording_after_a_concurrent_cancel_releases_the_claim`, `test_record_failure_locks_the_request_before_the_error_event[1]`, `test_record_failure_locks_the_request_before_the_error_event[5]` | 3 passed, 23 deselected in 13.47s |

Then one guard removed at a time from a copy of `head/` (`r1-scratch/mutate.py`), to see which test notices:

| Guard removed | Result | The test that failed |
|---|---|---|
| #875 E: the `except Exception` around `_record_failure` (`worker.py:149`) | 1 failed, 2 passed, 23 deselected in 11.01s | `test_failure_recording_after_a_concurrent_cancel_releases_the_claim` |
| #875 F: `get_for_update` in the retry branch (`worker.py:208`) | 1 failed, 2 passed, 23 deselected in 10.15s | `test_record_failure_locks_the_request_before_the_error_event[1]` |
| #875 F: `get_for_update` in the exhausted branch (`worker.py:173`) | 1 failed, 2 passed, 23 deselected in 10.77s | `test_record_failure_locks_the_request_before_the_error_event[5]` |
| #875 G: the `merge_recheck` hasten (`core/webhooks.py:195`) | 1 failed, 20 deselected in 5.09s | `test_pull_request_delivery_hastens_a_waiting_merge_recheck` |
| #866: `list_open` reads `head.ref` again | 1 failed, 35 deselected in 2.56s | `test_gitea_lists_and_finds_an_open_pr_whose_head_branch_was_deleted` |
| #866: `find_pr` matches on `head.ref` again | 1 failed, 35 deselected in 2.28s | `test_gitea_lists_and_finds_an_open_pr_whose_head_branch_was_deleted` |
| #866: `_pr_ref` names the branch from `head.ref` again | 1 failed, 35 deselected in 2.41s | `test_gitea_lists_and_finds_an_open_pr_whose_head_branch_was_deleted` |
| #865: the type and emptiness check (`gitea.py:279`), the `KeyError`/`TypeError` guard kept | 1 failed, 5 passed, 30 deselected in 4.84s | `test_gitea_rejects_a_malformed_branch_entry[entry4]` |

Each new test fails on the pre-PR source and passes on `head/`, which agrees with Opus's runs in
`docs/reviews/2026-12-02-low-batch-service-1/evidence/summary.txt`. Each single guard is noticed by a test, and #875 F's two
branches are told apart (`[1]` for the retry branch, `[5]` for the exhausted one). Two gaps:

- **F5 (Low): three of the four conditions at `gitea.py:279` have no test.** With the check removed, only the `{"id": None}`
  case fails; a name that is not text, an empty name and an empty commit ID are never sent. `head/` does refuse all three
  (`r1-scratch/check865.py`, run against `head/cmapi/src`: "branches: an entry has an invalid branch name or commit ID" for
  each). The three cases, for `test_gitea_rejects_a_malformed_branch_entry`'s list:
  `{"name": 7, "commit": {"id": "a" * 40}}`, `{"name": "", "commit": {"id": "a" * 40}}`,
  `{"name": "cmapi/test", "commit": {"id": ""}}`. Not run under pytest by me.
- The PR's two #868 tests give every PR one `created_at`, so no test of the PR could see an entry given out of order. That
  is how F1 passed. The fix's tests space the PRs a second apart (`history()`).

`test_failure_recording_after_a_concurrent_cancel_releases_the_claim` replaces `_record_failure` with a function that
raises, so it proves the fallback and not the real recording under a cancel. With #875 F the real one no longer raises
there, so that is the only way to reach the fallback; said so the test is not read as more.

## The fix's own runs (F1), and F2's

| What | Result |
|---|---|
| The fix's tests on the PR's source (`r1-scratch/headnew/`: `head/` with the new test file), `-k gitea` | 10 failed, 15 passed, 24 deselected in 10.39s |
| `test_lost_id_history_855.py` on the fix (`export/`) | 49 passed in 70.80s (0:01:10) |
| `test_operations_review_774.py` on the fix | 20 passed in 13.81s |
| `test_pr_base_812.py` on the fix | 12 passed in 8.85s |
| F2's test on `head/`'s `worker.py` (`r1-scratch/low/`), `-k cannot_store` | 1 failed, 26 deselected in 6.63s |
| F2's test with its fix | 1 passed, 26 deselected in 4.23s |
| `test_review_e_recovery.py`, whole file, with F1's and F2's fixes | 27 passed in 106.59s (0:01:46) |

On the PR's source the four creation cases fail with the 502's cause (`pr_list: the list is not newest first`), the four
deletion cases pass (the PR reads a deletion correctly), and the six others fail because they describe the new behaviour.
After these runs I corrected one word of `_moved_up`'s docstring ("older" to "newer") and ran the file once more on the
final `export/`: 49 passed in 54.61s (`F-fix-855-final.txt`). I did not run the full service suite: CI is that gate.

## Every pytest run

| Run (file in `r1-scratch/runs/`) | Started (UTC) | Load at start | Result |
|---|---|---|---|
| `A-before-api_docs.txt` | 2026-12-02T17:33:18Z | 15.91 | 25 deselected, 1 error in 1.54s |
| `A-before-data_model_doc.txt` | 2026-12-02T17:38:33Z | 15.24 | 1 failed, 1 passed in 6.17s |
| `A-before-lost_id.txt` | 2026-12-02T17:44:03Z | 15.54 | 10 failed, 3 passed, 23 deselected in 5.86s |
| `A-before-recheck_doc.txt` | 2026-12-02T17:44:17Z | 15.90 | 1 failed, 7 deselected in 2.72s |
| `A-before-recovery.txt` | 2026-12-02T17:48:30Z | 15.88 | 3 failed, 23 deselected in 9.59s |
| `A-before-webhook.txt` | 2026-12-02T17:43:29Z | 15.94 | 1 failed, 20 deselected in 6.47s |
| `A-head-api_docs.txt` | 2026-12-02T17:51:45Z | 15.50 | 1 passed, 25 deselected in 4.09s |
| `A-head-data_model_doc.txt` | 2026-12-02T17:51:55Z | 15.67 | 2 passed in 3.52s |
| `A-head-lost_id.txt` | 2026-12-02T18:06:42Z | 15.79 | 13 passed, 23 deselected in 6.88s |
| `A-head-recheck_doc.txt` | 2026-12-02T18:11:38Z | 15.08 | 1 passed, 7 deselected in 1.89s |
| `A-head-recovery.txt` | 2026-12-02T18:11:47Z | 14.94 | 3 passed, 23 deselected in 13.47s |
| `A-head-webhook.txt` | 2026-12-02T17:55:47Z | 15.55 | 1 passed, 20 deselected in 6.25s |
| `B-before-api_docs.txt` | 2026-12-02T18:15:51Z | 15.62 | 1 failed, 25 deselected in 3.59s |
| `C-fix-774.txt` | 2026-12-02T18:35:36Z | 15.84 | 20 passed in 13.81s |
| `C-fix-812.txt` | 2026-12-02T18:35:56Z | 15.55 | 12 passed in 8.85s |
| `D-fix-855.txt` | 2026-12-02T18:46:44Z | 14.10 | 49 passed in 70.80s (0:01:10) |
| `D-headsrc-newtests.txt` | 2026-12-02T18:41:01Z | 13.77 | 10 failed, 15 passed, 24 deselected in 10.39s |
| `F-fix-855-final.txt` | 2026-12-02T18:54:00Z | 15.52 | 49 passed in 54.61s |
| `L-after-one.txt` | 2026-12-02T18:51:01Z | 15.94 | 1 passed, 26 deselected in 4.23s |
| `L-after.txt` | 2026-12-02T18:36:38Z | 15.27 | 27 passed in 106.59s (0:01:46) |
| `L-before.txt` | 2026-12-02T18:50:47Z | 14.93 | 1 failed, 26 deselected in 6.63s |
| `M-865-no-validation.txt` | 2026-12-02T18:26:34Z | 15.85 | 1 failed, 5 passed, 30 deselected in 4.84s |
| `M-866-find-pr-by-ref.txt` | 2026-12-02T18:21:50Z | 15.44 | 1 failed, 35 deselected in 2.28s |
| `M-866-list-open-by-ref.txt` | 2026-12-02T18:20:42Z | 15.43 | 1 failed, 35 deselected in 2.56s |
| `M-866-pr-ref-by-ref.txt` | 2026-12-02T18:25:43Z | 15.38 | 1 failed, 35 deselected in 2.41s |
| `M-E-no-fallback.txt` | 2026-12-02T18:16:00Z | 15.21 | 1 failed, 2 passed, 23 deselected in 11.01s |
| `M-F-exhausted-branch-unlocked.txt` | 2026-12-02T18:17:54Z | 20.39 | 1 failed, 2 passed, 23 deselected in 10.77s |
| `M-F-retry-branch-unlocked.txt` | 2026-12-02T18:17:37Z | 15.22 | 1 failed, 2 passed, 23 deselected in 10.15s |
| `M-G-no-recheck-hasten.txt` | 2026-12-02T18:20:32Z | 15.93 | 1 failed, 20 deselected in 5.09s |

The load printed is a second reading, taken just after the gate's own (under 16) let the run start; for
`M-F-exhausted-branch-unlocked.txt` that second reading was 20.39. `A-before-api_docs.txt` is an error of my own tree, not a
result: `r1-scratch/before/` lacked `examples/`, which the fixture reads. I added it and ran the test again
(`B-before-api_docs.txt`).

Two earlier runs are left out of the table because I changed one test after them: `C-headsrc-newtests.txt` (14 failed) and
`C-fix-855.txt` (49 passed). That test then also asserted a request count, which failed the four deletion cases on the PR's
source for a reason that is not a defect. I removed the assertion and ran both again (`D-*`). One run selected nothing: the
first `L-before` used `-k unstorable`, which matches no test name; it was run again with `-k cannot_store`.

## Not tested, or inferred

- Nothing here ran against a real Gitea, GitHub, Keycloak or cluster. The Gitea behaviour is read from `release/v1.25`
  source; the list changes are a mock transport's.
- Claim 3 (lock order) and claim 4 (no double run) are read from the code. I ran no concurrent test for either.
- The Swagger check ran on a stand-in page, not on cmapi's `/docs`.
- The webhook reads the branch from the payload's `head.ref` (`core/webhooks.py:155`). Gitea's single-PR converter also
  puts `refs/pull/<n>/head` there once the branch is gone (`Ref: pr.GetGitHeadRefName()`, then `apiPullRequest.Head.Ref =
  pr.HeadBranch` only when the branch exists), so a delivery about a PR whose branch is already deleted would match no
  request and be `ignored`, leaving the poll. I did not check which converter Gitea's webhook uses, nor test it. It predates
  this PR and is next to #866; worth an issue if confirmed.
- `job_gave_up` (claim 2, cause d) was not read.

## Files

- `/Users/olasumbo/gitRepos/workbench/cmapi/review-904/r1-report.md`: this report.
- `/Users/olasumbo/gitRepos/workbench/cmapi/review-904/r1-fix.diff`: F1's fix and tests against `head/` (`patch -p1`); two
  files, `cmapi/src/cmapi/core/git/gitea.py` and `cmapi/tests/service/test_lost_id_history_855.py`.
- `/Users/olasumbo/gitRepos/workbench/cmapi/review-904/r1-scratch/`: `sim.py` and `runs/sim*.txt` (the interleavings),
  `swagger/` and `runs/swagger-*.txt` (the browser check), `mutate.py`, `run.sh`, `runs/*.txt` (every pytest run),
  `lowfix/worker.py` (F2's fix as a file), `sources/` (each fetched source).

`head/` was not edited. No git command, push or cluster access was used. No command was refused.
