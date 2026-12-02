## §0. Design before source inspection

Mark each proposed subtree at its smallest stable root with the owning issue number.  
Extract mockup source ranges with an HTML-aware reader that preserves the surrounding template bytes.  
Remove marked roots from the mockup DOM before collecting strings, attributes and table cells.  
Read the built page whole in both comparison directions so a newly implemented action becomes visible.  
Test exact boundaries, shared text, nested markers and a built action whose marker still exists.

### Research

“Void elements only have a start tag” and therefore have no content range to skip. [WHATWG HTML syntax](https://html.spec.whatwg.org/multipage/syntax.html#void-elements)

For `non-void-html-element-start-tag-with-trailing-solidus`, “The parser behaves as if the U+002F (/) is not present.” [WHATWG parse errors](https://html.spec.whatwg.org/multipage/parsing.html#parse-error-non-void-html-element-start-tag-with-trailing-solidus)

Chromatic documents inline exclusion with “add the `.chromatic-ignore` class or `data-chromatic="ignore"` attributes to the elements you want Chromatic to skip.” Its comparison uses pixels within a bounding box. [Chromatic, ignoring elements inline](https://www.chromatic.com/docs/ignoring-elements/#ignoring-elements-inline)

## Review of PR #880 at 8e0d5b9b

Request changes. Three Medium findings affect the parity guard or the proposed Cancel interaction. The marker placement and the Workflow title pass source review. Paths below refer to the supplied pristine head unless a commit is named. TokenSave returned a default-branch index for a different checkout with 30 stale files, so the findings use direct file inspection.

### 1. Medium — the source reader can silently remove built markup

At `cmapi-portal-ui/tests/proposed.mjs:28` a start tag increments an anonymous depth, and at line 38 **any** end tag decrements it. With `<main><p data-proposed=150><x-y/></p>built</main>`, HTML leaves the custom element open until the paragraph ends. The reader consumes the outer main end tag to balance its counter. It returns just `<main>` and loses the built word. The API portal checks consume this output at `tests/api/portal.test.mjs:474`, 1835 and 3642. Today’s template has no self-closing custom element. Rejecting that parse error explicitly, even before a marker, gives the author a repair location.

There are independent ways to lose or invent a region in the same reader:

- At lines 9 and 30, `<p title=" data-proposed=150">kept</p>` erases the paragraph. The regex sees a space and marker name inside the title value. Uppercase HTML attribute names go undetected.
- `data-proposed-x="150"` does **not** satisfy `MARKED`. At line 55 it **does** produce an empty issue in `proposedMarkers`, which then fails issue validation. Neither expression matches an attribute named `xdata-proposed`.
- Lines 18–20 and 50–51 search for a logic-script opener before stripping comments. A commented-out opener leaves later real proposals untouched. Comments outside a marked element also disappear from the returned source. An ordinary earlier script or stylesheet containing a quoted marked tag can be rewritten as though the string were HTML.
- A plain `{{value}}` is harmless. Tag-shaped text in a hole can change depth or manufacture an issue. A balanced template and properly nested markers work at head. A marked HTML void element removes just its tag. In an **unquoted** attribute, `>` terminates the tag and `/` immediately following the value belongs to that value. For example, `<br data-proposed=150/>` names the invalid issue `150/`.

The patch uses one source-offset reader for both operations, reads complete attributes and raw-text bodies, preserves comments and template bytes, reports nested issues, and checks explicit closing names in marked subtrees. It targets the mockup’s explicitly balanced template dialect. It does not implement the browser’s general tree-repair algorithm. The standalone regression file includes the exact silent-loss example, near-miss names, quoted marker text, nested markers, template content, comments, raw text, holes and void elements.

### 2. Medium — a proposed control can still contribute data to the mockup comparison

At `cmapi-portal-ui/tests/parity-read.mjs:59`, the controlled-list lookup runs before the combobox is filtered. A marked input with `aria-controls="outside"` therefore adds the unmarked external menu’s characters to the mockup. At line 70, an unmarked select contributes its current value even when the selected option is marked. A mockup with a selected proposed “Future” option and a built “Built” fallback fails parity with a page that renders only “Built”.

The patch filters the owning controls during lookup. When the current selection includes a proposed option, it computes the select value on a copy after removing marked descendants. A fixture exercises both cases, a marked row, a marked cell, a shared word and an actual page cell carrying a marker. Head produces character differences for the menu and select value. The patched fixture expects empty missing, added and structural differences.

### 3. Medium — Cancel remains available after the current merge starts

At `mockups/portal/Main.dc.html:2173`, `offerOf` accepts an authorized requester in `pr_open` without reading delivery marks. Neither the Workflow projection at 2885 nor the Requests projection at 3301 passes those marks. With `pr_opened → merge_started → merge_unconfirmed`, the API still reports `pr_open`. The mockup offers a successful Cancel throughout. At 2780–2789 the Argo CD race example instead assumes the merge has already finished and shows a different 409. The contract at `cmapi-portal-ui/MOCKUP-CONTRACT.md:444` describes all three valid refusal cases. The defect concerns the mockup action and its example response. The API itself enforces the transition.

I compared the API files in the PR with the locally available origin/main at c295a31c, the main revision merged for this review. They are identical. At `cmapi/src/cmapi/routers/requests.py:244`, apply takes precedence, and a merge mark counts only for the current PR. `core/db/repo.py:95` checks the most recent of pr_opened and merge_started. The write occurs at `jobs/delivery.py:156` before the host call at `jobs/merge.py:151` onward. The label “Merge sent” conveys the API’s conservative refusal even if the worker stopped between the mark and the call. “Merge not confirmed yet” matches `worker.py:179`, which writes that event and enqueues merge_recheck. The follow-up PR read is in `jobs/merge.py:67`. Both labels at mockup lines 2073–2074 agree with those events.

The patch shares the cancel refusal detail, passes the mark at the viewed scenario step through both views, and shows the merge-sent 409 with state pr_open. The regression appends marks to a real fixture step, checks both views, then opens a fresh PR and checks that the stale merge mark releases Cancel. A second assertion checks the response body shown if a merge races confirmation. The generated model and standalone mockup are included in the patch.

### Remaining claims

**Browser comparison.** The page-side marker handling is correct. `cmapi-portal-ui/tests/parity-read.mjs:37` and 44 read the page directly, 61 short-circuits for mock=false, and 63 keeps PatternFly’s existing screen-reader handling. Pills, buttons, meters, tables and fields on the page acquire no proposed-region exclusion. At lines 27–32, mockText concatenates every surviving text node and input value. A word present both inside and outside a marker survives in the reference and passes the reverse substring check at line 104. An extra duplicate can still fail the character counts at line 110. The guarantee that implementing a region reports “added” is literal only for new strings. At line 71, filtering rows before mapping and filtering children within each surviving row removes the complete marked row or cell. A marked child button leaves the built cell in place.

**Move at 724fa020.** Equivalent comparison, not a line-for-line move. I inspected that commit and its parent as well as the aggregate pr.diff. Parent `tests/parity.test.mjs:35` wraps page.evaluate around an anonymous callback. At the move, `tests/parity-read.mjs:11` defines a named callback and line 92 passes it to evaluate. The inline reverse reference at parent line 103 becomes mockText at line 23. Results formerly pushed inside compare are returned from compareState at line 113 and spread with the state name by the caller (head `tests/parity.test.mjs:40`). Lookup roots, filters, comparisons, evaluation order and result fields are preserved.

**Marker inventory.** There are **14 attributes on 12 markup lines**, seven per issue. The CSS comment on line 256 brings a plain text search to 13 lines. Line 414 contains three attributes. The table compares the round’s added regions against the built portal and the inventory at `cmapi-portal-ui/MOCKUP-CONTRACT.md:433`–434.

| Main.dc.html lines | Issue | Region and built boundary |
|---|---|---|
| 299, 303 | 150 | Only the identity-switch sentence and control are marked. The Instance control and first sentence remain. The demo renders those at src/App.tsx:44. The real portal uses its configured deployment and authenticated identity in src/portal/PortalApp.tsx:146 and 167. |
| 385 | 150 | The Workflow actions, eligibility explanations and confirmation share a root. The built request details and event feed remain (src/portal/WorkflowTab.tsx:144 and 212). |
| 414, 478 | 840 | The event label, prefix and suffix are marked separately, as is the reference card. The API name, actor and message remain. WorkflowTab.tsx:212 displays the raw name and actor. Main.dc.html:2130 constructs the same raw line from the three text fragments. |
| 759 | 150 | Only the proposed Delete namespace card in Quotas is skipped. The quota change and protection flows remain (src/portal/QuotasTab.tsx:617 and 696). |
| 893, 900, 915 | 150 | The extra request buttons, confirmation and footnote are marked. The built Open at current step button remains in the same action cell (src/portal/RequestsTab.tsx:104). |
| 939, 973, 975 | 840 | Only rebuilt-request detail and explanatory list/empty-state text are marked. Existing approval reasons, decision controls and empty-state advice remain (src/portal/ApprovalsTab.tsx:63 and 125). The real portal **already sends approver=me** at line 21. The markers cover new explanations of that query. |

I found no misplaced marker among these additions. Shared scenario data rendered by the existing demo fields remains covered. Removing only the inner span tags at line 299 recovers the approved round’s instance-bar string byte for byte, including the space before the opening quote. The author’s measurement records 184 changed pixels per view at the split, with the same dimensions (`docs/reviews/2026-12-02-issue-879/README.md:91`).

**Workflow title and generated file.** `cmapi-portal-ui/src/tabs/Workflow.tsx:157` reads the projected title. Individual raw states can omit head. The common projection at `src/model/logic.generated.js:1729` derives the cluster and sets head to the explicit title or “Argo CD · ” plus that cluster, and returns that object at 1736. The apply scenario seeds “Delivery · … · apply” at 723. Every rendered Workflow state therefore has a title. The author’s head run includes the exact regeneration check at `docs/reviews/2026-12-02-issue-879/evidence/after-npm-test.txt:3`.

**Evidence for the existing fixture.** `tests/parity-proposed.test.mjs:46` expects no missing strings. The recorded unfiltered run lists eight and exits 1 (before-parity-proposed.txt:9 and 39). The filtered run passes and finds 14 markers (after-parity-proposed.txt:1–7). These are the author’s runs. Lines 74–78 exercise nested ordinary elements, unmarked voids, a quoted greater-than, a logic script, and an unclosed element. They miss the silent over-removal, nested markers, marked voids, exact attribute boundaries and raw-text cases above. The original DOM fixture includes a proposed table and a proposed button in a built cell, but no marked row, marked cell or meter.

### Fix and regression code

The adjoining [complete patch](codex-fix.diff) applies to a checkout laid out like head/. It includes both generated outputs. The source changes and regression assertions follow.

#### `cmapi-portal-ui/tests/proposed.mjs`

```diff
--- a/cmapi-portal-ui/tests/proposed.mjs
+++ b/cmapi-portal-ui/tests/proposed.mjs
@@ -1,59 +1,88 @@
-// #879: an element of mockups/portal/Main.dc.html that carries data-proposed="<issue>" is proposed for the owner's approval
-// and not built (MOCKUP-CONTRACT.md, "Proposed in the mockup, not built"). The checks that hold the page to the mockup leave
-// it out, with everything inside it; they hold the page to the rest as before.
+// Read the explicitly closed tags used by Main.dc.html. Keep offsets in the
+// original source: reserializing HTML changes template expressions and whitespace.
+const VOID = new Set("area base br col embed hr img input link meta source track wbr".split(" "));
+const RAW = new Set("script style title textarea iframe noembed noframes xmp".split(" "));
 
-// Elements with no closing tag (the HTML standard's void elements).
-const VOID = new Set(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"]);
-// A tag, read as HTML reads it: a ">" inside a quoted attribute does not end it.
-const TAG = /<(\/?)([a-zA-Z][\w-]*)((?:[^>"']|"[^"]*"|'[^']*')*)>/g;
-const MARKED = /\sdata-proposed(?:\s*=|[\s/>]|$)/;
+function* tags(source) {
+  const next = /<!--[\s\S]*?-->|\{\{[\s\S]*?\}\}|<(\/?)([a-z][^\t\n\f\r />]*)/gi;
+  const end = /[\t\n\f\r ]*(\/?)>/y;
+  const attr = /[\t\n\f\r ]*([^\t\n\f\r /=>]+)(?:[\t\n\f\r ]*=[\t\n\f\r ]*(?:"([^"]*)"|'([^']*)'|([^\t\n\f\r >]+)))?/y;
+  let token;
+  while ((token = next.exec(source))) {
+    if (!token[2]) continue; // Comment or interpolation.
+    const name = token[2].toLowerCase();
+    const closing = Boolean(token[1]);
+    const attrs = new Map();
+    let pos = next.lastIndex;
+    let finish;
+    for (;;) {
+      end.lastIndex = pos;
+      finish = end.exec(source);
+      if (finish) break;
+      attr.lastIndex = pos;
+      const field = attr.exec(source);
+      if (!field) throw new Error(`invalid <${name}> tag at offset ${pos}`);
+      const key = field[1].toLowerCase();
+      if (!attrs.has(key)) attrs.set(key, field[2] ?? field[3] ?? field[4] ?? "");
+      pos = attr.lastIndex;
+    }
+    next.lastIndex = end.lastIndex;
+    yield { name, closing, slash: Boolean(finish[1]), attrs, start: token.index, end: next.lastIndex };
+    if (!closing && RAW.has(name)) {
+      const close = new RegExp(`</${name}(?=[\\t\\n\\f\\r />])`, "ig");
+      close.lastIndex = next.lastIndex;
+      const match = close.exec(source);
+      if (!match) throw new Error(`<${name}> is never closed`);
+      next.lastIndex = match.index;
+    }
+  }
+}
 
-/**
- * The template source with each element that carries data-proposed removed, from its opening tag to its closing tag.
- * For the checks that read Main.dc.html as text (tests/api/portal.test.mjs, mockupBlock). Throws on a marked element
- * that is never closed, so a slip in the mockup cannot hide the rest of a tab.
- */
-export function withoutProposed(source) {
-  // Only the markup is read: the logic script that follows it holds "<" in code, which is no tag.
-  const script = source.search(/<script\b[^>]*\sdata-dc-script/i);
-  const tail = script < 0 ? "" : source.slice(script);
-  const html = (script < 0 ? source : source.slice(0, script)).replace(/<!--[\s\S]*?-->/g, "");
-  let out = "";
-  let from = 0;
-  let start = -1;
-  let depth = 0;
-  for (const m of html.matchAll(TAG)) {
-    const [whole, closing, name, attrs] = m;
-    // As in HTML, a "/" before ">" does not close an element that is not void.
-    const opens = !closing && !VOID.has(name.toLowerCase());
-    if (start < 0) {
-      if (!closing && MARKED.test(attrs)) {
-        out += html.slice(from, m.index);
-        if (!opens) from = m.index + whole.length;
-        else { start = m.index; depth = 1; }
+function readProposed(source) {
+  const markers = [];
+  const ranges = [];
+  const open = [];
+  let foreign = 0;
+  let start;
+  for (const tag of tags(source)) {
+    if (tag.closing) {
+      if (open.length && open.pop() !== tag.name) throw new Error(`mismatched </${tag.name}> inside data-proposed at ${tag.start}`);
+      if (start !== undefined && !open.length) {
+        ranges.push([start, tag.end]);
+        start = undefined;
       }
+      if (foreign && (tag.name === "svg" || tag.name === "math")) foreign--;
       continue;
     }
-    if (opens) depth++;
-    else if (closing) depth--;
-    if (depth === 0) {
-      from = m.index + whole.length;
-      start = -1;
+    const foreignRoot = tag.name === "svg" || tag.name === "math";
+    const empty = foreign || foreignRoot ? tag.slash : VOID.has(tag.name);
+    if (tag.slash && !empty) throw new Error(`non-void HTML <${tag.name}/> needs an explicit closing tag at ${tag.start}`);
+    if (foreignRoot && !empty) foreign++;
+    if (tag.attrs.has("data-proposed")) {
+      markers.push(tag.attrs.get("data-proposed"));
+      if (start === undefined) {
+        if (empty) ranges.push([tag.start, tag.end]);
+        else start = tag.start;
+      }
     }
+    if (start !== undefined && !empty) open.push(tag.name);
   }
-  if (start >= 0) throw new Error(`a data-proposed element is never closed: ${html.slice(start, start + 120)}`);
-  return out + html.slice(from) + tail;
+  if (open.length) throw new Error(`a data-proposed element is never closed at ${start}`);
+  return { markers, ranges };
 }
 
-/** The value of each data-proposed attribute in the markup, in order. A marker with no value reads as "". */
+/** Return the template bytes outside the outermost marked ranges. */
+export function withoutProposed(source) {
+  let from = 0;
+  let result = "";
+  for (const [start, end] of readProposed(source).ranges) {
+    result += source.slice(from, start);
+    from = end;
+  }
+  return result + source.slice(from);
+}
+
+/** Include nested markers in document order so the contract checks all issue IDs. */
 export function proposedMarkers(source) {
-  const script = source.search(/<script\b[^>]*\sdata-dc-script/i);
-  const html = (script < 0 ? source : source.slice(0, script)).replace(/<!--[\s\S]*?-->/g, "");
-  const values = [];
-  for (const [, closing, , attrs] of html.matchAll(TAG)) {
-    if (closing) continue;
-    const m = /\sdata-proposed(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/.exec(attrs);
-    if (m) values.push(m[1] ?? m[2] ?? m[3] ?? "");
-  }
-  return values;
+  return readProposed(source).markers;
 }
```

#### `cmapi-portal-ui/tests/proposed.test.mjs`

```diff
--- /dev/null
+++ b/cmapi-portal-ui/tests/proposed.test.mjs
@@ -0,0 +1,34 @@
+import assert from "node:assert/strict";
+import { proposedMarkers, withoutProposed } from "./proposed.mjs";
+
+const built = `<!-- <script data-dc-script> -->
+<style>.tag::after { content: "<i data-proposed=7>" }</style>
+<script>const html = "<p data-proposed=8>built</p>"</script>
+<div data-proposed-x="3" xdata-proposed="4" title=" data-proposed=5">visible</div>
+{{ "<x-tag data-proposed=6>" }}`;
+const future = `<template DATA-PROPOSED=150><p title="x>y">future<input data-proposed="840"></p></template>`;
+const tail = `<script data-dc-script>if (a<b) log("<i data-proposed=9>");</script>`;
+const source = built + future + "<br data-proposed=840>kept" + tail;
+assert.equal(withoutProposed(source), built + "kept" + tail);
+assert.deepEqual(proposedMarkers(source), ["150", "840", "840"]);
+assert.deepEqual(proposedMarkers('<p data-proposed-x="150" xdata-proposed="840">ok</p>'), []);
+assert.equal(withoutProposed('<p title=" data-proposed=150">kept</p>'), '<p title=" data-proposed=150">kept</p>');
+assert.equal(withoutProposed("<p data-proposed=1>x>y</p>z"), "z");
+assert.deepEqual(proposedMarkers("<br data-proposed=150/>"), ["150/"]);
+for (const malformed of [
+  "<main><p data-proposed=150><x-y/></p>built</main>",
+  "<x-y/><p data-proposed=150>x</p>",
+  "<main><p data-proposed=150><b></p>built</main>",
+  "<p data-proposed=150><b>open"
+]) assert.throws(() => withoutProposed(malformed), /non-void|mismatched|never closed/);
+
+const comment = "<!-- <em data-proposed=1>comment</em> -->";
+assert.equal(withoutProposed(comment), comment);
+for (const raw of ["style", "script", "textarea", "title"]) {
+  const text = `<${raw}>"<em data-proposed=1>literal</em>"</${raw}>`;
+  assert.equal(withoutProposed(text + "<i data-proposed=2>x</i>"), text);
+  assert.deepEqual(proposedMarkers(text), []);
+}
+assert.equal(withoutProposed('<div data-proposed=1>{{ "<fake>" }}</div>built'), "built");
+assert.equal(withoutProposed("<div title=a>b data-proposed=1</div>"), "<div title=a>b data-proposed=1</div>");
+assert.equal(withoutProposed("<template><input data-proposed><span>kept</span></template>"), "<template><span>kept</span></template>");
```

#### `cmapi-portal-ui/tests/parity-read.mjs`

```diff
--- a/cmapi-portal-ui/tests/parity-read.mjs
+++ b/cmapi-portal-ui/tests/parity-read.mjs
@@ -56,9 +56,11 @@
 function readPage({ rootSelector, mock }) {
   const squeezeText = (text) => text.replace(/\s+/g, "");
   const root = document.querySelector(rootSelector);
-  const lists = [...root.querySelectorAll("[role=combobox][aria-controls]")].map((box) => document.getElementById(box.getAttribute("aria-controls"))).filter((list) => list && !root.contains(list)).map((list) => list.closest(".pf-v6-c-menu") ?? list);
-  // On the mockup's side, nothing in a data-proposed region counts.
   const built = (el) => !mock || !el.closest("[data-proposed]");
+  const lists = [...root.querySelectorAll("[role=combobox][aria-controls]")].filter(built)
+    .map((box) => document.getElementById(box.getAttribute("aria-controls")))
+    .filter((list) => list && !root.contains(list) && built(list))
+    .map((list) => list.closest(".pf-v6-c-menu") ?? list);
   const all = (selector) => [root, ...lists].flatMap((el) => [...el.querySelectorAll(selector)]).filter(built);
   const hidden = mock ? "[aria-hidden=true], [data-proposed]" : ".pf-v6-screen-reader, .pf-v6-u-screen-reader";
   const textOf = (el) => {
@@ -67,7 +69,15 @@
     while (walker.nextNode()) if (!walker.currentNode.parentElement.closest(hidden) && walker.currentNode.parentElement.localName !== "option") text += walker.currentNode.nodeValue;
     return squeezeText(text);
   };
-  const values = all("input, textarea, select").map((el) => el.value);
+  const values = all("input, textarea, select").map((el) => {
+    if (!mock || el.localName !== "select" || ![...el.selectedOptions].some((option) => !built(option))) return el.value;
+    // Removing the selected option from a single-select can select a built fallback.
+    // Copy the live selection first, since the user might have changed it.
+    const copy = el.cloneNode(true);
+    [...el.options].forEach((option, i) => { copy.options[i].selected = option.selected; });
+    copy.querySelectorAll("[data-proposed]").forEach((node) => node.remove());
+    return copy.value;
+  });
   const tables = all("table").map((table) => [...table.querySelectorAll("tbody tr")].filter(built).map((row) => [...row.children].filter(built).map(textOf)));
   const TONES = mock
     ? [["ok", "success"], ["warn", "warning"], ["bad", "danger"], ["info", "info"]]
```

#### `cmapi-portal-ui/tests/parity-proposed.test.mjs`

```diff
--- a/cmapi-portal-ui/tests/parity-proposed.test.mjs
+++ b/cmapi-portal-ui/tests/parity-proposed.test.mjs
@@ -9,6 +9,8 @@
 import { chromium } from "playwright";
 import { compareState } from "./parity-read.mjs";
 import { proposedMarkers, withoutProposed } from "./proposed.mjs";
+
+import "./proposed.test.mjs";
 
 const app = join(dirname(fileURLToPath(import.meta.url)), "..");
 
@@ -49,6 +51,20 @@
   assert.equal(same.strings, 4, "the four built strings are still compared");
   console.log("ok - a data-proposed region is left out of the comparison");
 
+  // Built text survives a duplicate inside a proposal. Marked cells and rows
+  // disappear structurally, including when the page itself carries a marker.
+  const kept = '<td data-proposed="150">Shared</td>';
+  const select = '<select><option value="built">Built</option></select>';
+  const markup = (id, rows, control) => `<div id="${id}"><table><tbody>${rows}</tbody></table>${control}</div>`;
+  const mixed = await pageOf(markup("dc-root", '<tr><td>Shared</td>' + kept + '</tr><tr data-proposed="150"><td>Later</td></tr>',
+    '<select><option value="built">Built</option><option data-proposed="150" selected>Future</option></select>' +
+    '<input data-proposed="150" role="combobox" aria-controls="outside">') + '<div id="outside">Future menu</div>');
+  const present = await pageOf(markup("root", "<tr>" + kept + "</tr>", select));
+  const projected = await compareState(mixed, present);
+  assert.deepEqual(projected.missing, []);
+  assert.deepEqual(projected.added, []);
+  assert.deepEqual(projected.diffs, []);
+
   // The guard stays on for everything built: a built string the page drops fails, as before.
   const dropped = await pageOf(PAGE.replace("<p>Synced</p>", ""));
   const lost = await compareState(mock, dropped);
```

#### `mockups/portal/Main.dc.html`

```diff
--- a/mockups/portal/Main.dc.html
+++ b/mockups/portal/Main.dc.html
@@ -2167,13 +2167,22 @@
   prune: { label: "Confirm prune", perm: "operations:run", states: ["awaiting_prune"] }
 };
 var ACT_KEYS = ["cancel", "retry", "revert", "prune"];
-// Whether a person is offered an action on a request, and why not, in the API's words. The checks run in the API's order: the
-// route's permission, then (cancel) the requester or an operator, then the state.
-// r: { id, status, env, requester, cluster, ns, kind, merged, pr }
+function cancelConflict(id, mark) {
+  return id + (mark === "apply_started" ? ": an apply has started, so the cluster may be ahead of main" :
+    ": its merge was sent to the Git host, so main may hold the change") + "; it can no longer be cancelled";
+}
+// The API counts any apply start, and only a merge start since the last pr_opened.
+function cancelMark(events) {
+  var types = events.map(function (event) { return event.type; });
+  if (types.indexOf("apply_started") >= 0) return "apply_started";
+  return types.lastIndexOf("merge_started") > types.lastIndexOf("pr_opened") ? "merge_started" : null;
+}
+// Check permission, delivery marks, ownership and lifecycle state in API order.
 function offerOf(key, r, p) {
   var d = ACT_DEFS[key];
   if (key === "prune" && r.kind !== "delete") return { ok: false, why: "only for a delete." };
   if (!can(p, d.perm)) return { ok: false, why: "needs " + d.perm + " in " + r.env + ". The API answers " + forbidden(p, d.perm) + "." };
+  if (key === "cancel" && r.status === "pr_open" && r.cancelMark) return { ok: false, why: "409 invalid-transition: " + cancelConflict(r.id, r.cancelMark) };
   if (key === "cancel" && r.requester !== p.name && !can(p, "namespaces:protect")) return { ok: false, why: "only the requester (" + r.requester + ") or an operator. The API answers 403 forbidden: \"Only the requester or an operator can cancel\"." };
   if (d.states.indexOf(r.status) < 0) return { ok: false, why: {
     cancel: "only before an apply or a merge starts: pending_approval, approved or pr_open. This request is " + r.status + ".",
@@ -2778,7 +2787,7 @@
     var key = a.key, mine = r.requester === p.name, ok, no, x;
     var excerpt = function (o) { return "HTTP 200 · application/json (excerpt)\n" + J(o); };
     if (key === "cancel") {
-      var moved = r.status === "pr_open" ? (deliveryOf(r.cluster) === "apply" ? null : "merged") : (r.status === "approved" ? "failed" : "rejected");
+      var moved = r.status === "pr_open" ? null : (r.status === "approved" ? "failed" : "rejected");
       x = { title: "Cancel " + r.id + "?", tone: "", confirmLabel: "Cancel request", confirmCls: "primary", keepLabel: "Keep request",
         lede: "This withdraws the request. " + (r.status === "pr_open" ? "Its pull request " + r.pr + " is closed and its branch deleted. " : "Nothing is in Git yet, so nothing there changes. ") + "The namespace's lock and any capacity hold are released at once. A cancelled request cannot be resumed: to make the change later, ask for it again.",
         rows: [{ k: "Call", v: "POST /api/v1/requests/" + r.id + ":cancel" }, { k: "Permission", v: "requests:cancel in " + r.env + (mine ? ", as the requester" : ", as an operator (namespaces:protect)") }] };
@@ -2786,7 +2795,7 @@
         body: excerpt({ requestId: r.id, status: "cancelled", events: [{ event: "cancel", status: "cancelled", by: p.name }] }) };
       no = { tone: "bad", title: "409 invalid-transition · not cancelled", text: "The request moved on before the call, and its new state does not allow a cancel. Read the request again.",
         body: moved ? problemText(409, "invalid-transition", "cancel is not allowed in state " + moved, { state: moved })
-          : problemText(409, "invalid-transition", r.id + ": an apply has started, so the cluster may be ahead of main; it can no longer be cancelled", { state: "pr_open" }) };
+          : problemText(409, "invalid-transition", cancelConflict(r.id, deliveryOf(r.cluster) === "apply" ? "apply_started" : "merge_started"), { state: "pr_open" }) };
     } else if (key === "retry") {
       var what = r.status === "failed" ? "Pushes the branch and opens the pull request again. It takes the namespace's lock and its capacity hold again: 409 change-pending if another request holds the namespace now, 422 capacity-exceeded if the cluster can no longer take it."
         : r.status === "merge_failed" ? "Merges again, pinned to the head that was applied. It never rolls back."
@@ -2882,7 +2891,7 @@
     // #150: the actions on the request as it stands at the step in view. A request that was never stored has none.
     var acts = { has: false, caption: "", offers: [], panel: this.actPanel({ id: "" }, "none", PEOPLE.ola) };
     if (r && r.requester && /^req-/.test(r.id)) {
-      var A = this.actionsFor({ id: r.id, status: r.status, env: r.env, requester: r.requester, cluster: r.cluster, ns: r.ns, kind: r.kind, merged: !!r.merged, pr: r.pr }, "workflow:" + st.scn + ":" + i);
+      var A = this.actionsFor({ id: r.id, status: r.status, env: r.env, requester: r.requester, cluster: r.cluster, ns: r.ns, kind: r.kind, merged: !!r.merged, pr: r.pr, cancelMark: cancelMark(s.events) }, "workflow:" + st.scn + ":" + i);
       var who = (PEOPLE[st.who] || PEOPLE.ola).name;
       acts = { has: true, caption: "At this step the request is " + (st.cancelled[r.id] ? "cancelled" : r.status) + ". What " + who + " is offered, and why the rest is not:", offers: A.offers, panel: A.panel };
     }
@@ -3298,7 +3307,15 @@
     var rAll = REQUESTS[st.inst].map(function (x, n) { x._n = n; return x; });
     var rPage = listQuery(rAll, { filter: function (x) { return (st.filter === "all" || (st.filter === "open" ? x.open : !x.open)) && (!rText || (x.id + " " + x.ns + " " + x.cluster).toLowerCase().indexOf(rText) >= 0); },
       key: function (x) { return [-(Number(x.when.slice(0, 2)) * 60 + Number(x.when.slice(3))), x.id]; }, hash: rHash, limit: 25, cursor: st.rcursor, name: function (x) { return x.id; } });
-    var reqOf = function (x) { return { id: x.id, status: x.status, env: x.env, requester: x.requester, cluster: x.cluster, ns: x.ns, kind: x.kind, merged: !!x.merged, pr: x.pr }; };
+    var reqOf = function (x) {
+      var mark = null;
+      if (x.status === "pr_open") {
+        var scenario = self.data(x.scn), snapshot = clone(scenario.init), at = stepIndex(x.scn, x.at);
+        for (var i = 0; i <= at; i++) scenario.steps[i].apply(snapshot);
+        mark = cancelMark(snapshot.events);
+      }
+      return { cancelMark: mark, id: x.id, status: x.status, env: x.env, requester: x.requester, cluster: x.cluster, ns: x.ns, kind: x.kind, merged: !!x.merged, pr: x.pr };
+    };
     var requests = rPage.items.map(function (x) {
       var at = stepIndex(x.scn, x.at), total = self.data(x.scn).steps.length, gone = !!st.cancelled[x.id];
       // #150: only the actions this person may take now; an operation's row has none (it is cancelled as an operation).
```

#### `tests/portal/logic.test.mjs`

```diff
--- a/tests/portal/logic.test.mjs
+++ b/tests/portal/logic.test.mjs
@@ -309,6 +309,34 @@
   assert.equal(c.renderVals().wf.acts.has, false, "no request stored yet");
 });
 
+test("#858 Cancel follows the open PR's delivery marks in Workflow and Requests", () => {
+  const c = make("nonprod", "requests");
+  const scn = "rnd-create", id = "req-20261103-81bd";
+  const steps = c.data(scn).steps;
+  const i = steps.findIndex((step) => step.title === "CI and the cmapi check pass");
+  const apply = steps[i].apply;
+  const marks = [];
+  steps[i].apply = (s) => {
+    apply(s);
+    for (const type of marks) s.events.push({ type, actor: "worker", t: 1000, msg: type });
+  };
+  c.openScn(scn, i, id);
+  const check = (allowed, why) => {
+    const view = c.renderVals();
+    const cancel = view.wf.acts.offers.find((offer) => offer.key === "cancel");
+    assert.equal(cancel.offered, allowed);
+    assert.match(cancel.why, why);
+    assert.equal(view.requests.find((r) => r.id === id).acts.some((a) => a.label === "Cancel"), allowed);
+  };
+  check(true, /your request/);
+  marks.push("merge_started", "merge_unconfirmed");
+  check(false, /its merge was sent to the Git host, so main may hold the change/);
+  marks.push("pr_opened");
+  check(true, /your request/);
+  marks.push("apply_started");
+  check(false, /an apply has started/);
+});
+
 test("#150 cancel: a built-in confirmation, then 200 cancelled; the mockup switch shows the API's 409 instead", () => {
   const c = make("nonprod", "requests");
   const row = () => c.renderVals().requests.find((r) => r.id === "req-20261103-81bd");
@@ -323,6 +351,8 @@
   p.flip();
   p = c.renderVals().reqAct;
   assert.match(p.resultBody, /"code": "invalid-transition"/);
+  assert.match(p.resultBody, /its merge was sent to the Git host, so main may hold the change/);
+  assert.match(p.resultBody, /"state": "pr_open"/);
   assert.equal(row().status, "pr_open", "a refused cancel changes nothing");
   p.keep();
   assert.equal(c.renderVals().reqAct.show, false);
```

### Local verification

The complete patch passed `git apply --check` against the pristine head.

The required `sysctl -n vm.loadavg` check exited 1 with `sysctl: sysctl fmt -1 1024 1: Operation not permitted`. Testing stopped at that gate. The Node unit checks, model regeneration check and focused parity fixture were not run locally. The proposed regression outcomes above are source-based expectations.
