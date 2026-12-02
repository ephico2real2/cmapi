# Reviewer 2 (Fable) report: cmapi PR #880 at `8e0d5b9b`, on reviewer 1's findings and fix

Reviewer 1 is Codex gpt-6.2-astra (`export/codex-report.md`, `export/codex-fix.diff`). The author is Opus 5.5. All paths are
under `review-880/`. `head/` was not edited. `r2/` is `head/` plus `r2-fix.diff` (checked: the patch applied to a copy of
`head/` with `patch -p1 -F0` gives `r2/` exactly, `node_modules` aside). Scripts and outputs of every run are in `r2-work/`.

## Result

| Reviewer 1's finding | Verdict | In `r2-fix.diff` |
|---|---|---|
| 1. The text reader can silently remove built markup | Confirmed, by running it on head | Reviewer 1's tokenizer, made smaller: 4 changes below |
| 2a. A marked combobox adds its list's text | The behaviour is confirmed; as a defect it is refuted | Dropped |
| 2b. A built select reads a marked selected option's value | The behaviour is confirmed; as a defect it is refuted | Dropped |
| 3. Cancel is offered after `merge_started` | Confirmed for `offerOf`, with an injected event. No scenario of the mockup holds such an event, so no state it shows is wrong | Kept, with the confirmation's example 409 put back as the round has it |
| Missed by reviewer 1 (Low) | A marker on `<sc-if>` or `<sc-for>` is honoured by the text reader and never reaches the page | Fixed, with its test |

`r2-fix.diff` is 408 lines against reviewer 1's 442. The page's side of `tests/parity-read.mjs` is untouched because the
file is head's again.

## Sources

WHATWG HTML Living Standard, fetched 2026-12-02 16:17 UTC with `curl` (both pages answered `Last-Modified: Wed, 02 Dec 2026
14:11:59 GMT`; the saved pages are in `r2-work/whatwg/`, and `r2-work/spec-text.mjs` printed each sentence below from them).

- https://html.spec.whatwg.org/multipage/syntax.html#elements-2: "Void elements area, base, br, col, embed, hr, img, input,
  link, meta, source, track, wbr", "Raw text elements script, style", "Escapable raw text elements textarea, title". And:
  "Void elements only have a start tag; end tags must not be specified for void elements."
- The same page, on raw text: "The text in raw text and escapable raw text elements must not contain any occurrences of the
  string "</" (U+003C LESS-THAN SIGN, U+002F SOLIDUS) followed by characters that case-insensitively match the tag name of
  the element followed by one of U+0009 CHARACTER TABULATION (tab), U+000A LINE FEED (LF), U+000C FORM FEED (FF), U+000D
  CARRIAGE RETURN (CR), U+0020 SPACE, U+003E GREATER-THAN SIGN (>), or U+002F SOLIDUS (/)." The reader's `close` expression
  is this sentence.
- The same page, on case: "In the HTML syntax, attribute names, even those for foreign elements, may be written with any
  mix of ASCII lower and ASCII upper alphas." So `DATA-PROPOSED` is a marker, which head's reader missed.
- The same page, on unquoted values: "If an attribute using the unquoted attribute syntax is to be followed by another
  attribute or by the optional U+002F SOLIDUS character (/) allowed in step 6 of the start tag syntax above, then there must
  be ASCII whitespace separating the two." So `<br data-proposed=150/>` names the issue `150/`, which the marker test
  refuses.
- https://html.spec.whatwg.org/multipage/parsing.html#parse-error-non-void-html-element-start-tag-with-trailing-solidus:
  "This error occurs if the parser encounters a start tag for an element that is not in the list of void elements or is not
  a part of foreign content" and "The parser behaves as if the U+002F (/) is not present."
- The same page, "Parsing elements that contain only text": "A start tag whose tag name is one of: "noframes", "style"
  Follow the generic raw text element parsing algorithm." The entries for "xmp", "iframe" and "noembed" end with the same
  sentence, which is where reviewer 1's four extra names in `RAW` come from. I kept them.

The mockup's own runtime, `head/mockups/portal/runtime/dc-lite.js`: line 261 gives the template to the browser's parser
(`holder.innerHTML = def.template.replace(RAW_TAGS, …)`), a hole is a dotted path (`lookup`, from line 29), and
`compileFor` and `compileIf` (lines 82-108) render their children with no element of their own.

## Finding 1: confirmed

`node r2-work/f1.mjs` (head's reader against reviewer 1's, then mine):

```
INPUT <main><p data-proposed=150><x-y/></p>built</main>
  head without: "<main>"
  head markers: ["150"]
  r1   without: THROWS: non-void HTML <x-y/> needs an explicit closing tag at 27
INPUT <p title=" data-proposed=150">kept</p>
  head without: ""
INPUT <p DATA-PROPOSED=150>gone</p>kept
  head without: "<p DATA-PROPOSED=150>gone</p>kept"
  head markers: []
INPUT <!-- <script data-dc-script> --><p data-proposed=150>gone</p>kept
  head without: "<!-- <script data-dc-script> --><p data-proposed=150>gone</p>kept"
  head markers: []
INPUT <p data-proposed-x="150">x</p>
  head markers: [""]
real: head bytes 330763 r1 bytes 330763 source 340538 equal true
comments before logic script: 0 bytes 0
markers head ["150","150","150","840","840","840","840","150","150","150","150","840","840","840"]
R2 reader on the real mockup: bytes 330763 equal to head's true equal to r1's true markers equal true
```

So on head "built" is lost with no error, a quoted value that holds the marker's name removes a built paragraph, and a
marker in capitals or after a commented-out opener is not seen.

**The real `Main.dc.html`.** All three readers return the same 330,763 bytes and the same 14 markers. The file has no
comment before the logic script (0 found), so keeping comments changes nothing that the three call sites of
`tests/api/portal.test.mjs` (474, 1835, 3642) read today. If a comment is added later, head would strip it and the new
reader keeps it, which is what the call sites read on main before this pull request. Each call site then runs
`block.replace(/<[^>]+>/g, "\n")`, so a comment with no `>` inside disappears there, and one that holds markup or a `>`
leaves its words as strings the page must show. That fails loudly; it cannot hide anything.

**Is the tokenizer right for the dialect?** `node r2-work/survey.mjs` on head's mockup: 934 holes, none with `<` or `>`;
no unquoted and no single-quoted attribute value in the markup; no `/>`; no `svg` or `math`; raw-text elements `title`,
`script` (two), `style` and three `textarea`. Reviewer 1's reader reads all of that correctly.

**What I changed in reviewer 1's reader, and why.**

1. *The `{{…}}` skip is removed.* Reviewer 1's reader ignores a tag written inside a hole in text. dc-lite gives the
   template to the browser's parser (line 261), which knows nothing of holes, so a tag there is a tag in the page. A hole
   is a dotted path and none of the 934 holds a `<`, so the skip handled an input the dialect does not have, and where it
   would have applied it disagreed with the page.
2. *The SVG and MathML branch is removed, and the self-closed check is narrowed to a marked element and what is inside
   it.* Reviewer 1 threw on a self-closed non-void tag anywhere in the file, then needed a `foreign` counter so that
   `<path/>` in an SVG would not throw. The reader only counts closing tags inside a marked element, so a self-closed tag
   outside one cannot move a boundary. With the check where it matters, `<x-y/>` and an SVG outside a marked element
   are left alone and no foreign-content code is needed. Inside one, `<path/>` throws and the author writes `</path>`.
   The mockup has no SVG, so nothing is lost (owner rule: the simpler version when it loses no guarantee).
3. *Errors name the line, not the character offset.* "at 27" is no repair location in a 340 kB file.
4. *Head's comments are restored.* Reviewer 1's patch deleted the file's header (what `data-proposed` is, #879) and the
   two JSDoc blocks.

Kept from reviewer 1: one pass over the source with cuts by offset; attributes read one by one (names in any case, three
value forms, first duplicate wins); a comment holds no tag; raw-text elements skipped to their closing tag; the stack of
names inside a marked element with a throw on a closing tag that does not match; nested markers all reported. Each of those
answers a case that head reads wrongly and silently, so none is over-built. Head's file is 59 lines, the final one 110.

**Final code, `cmapi-portal-ui/tests/proposed.mjs`:**

```js
// #879: an element of mockups/portal/Main.dc.html that carries data-proposed="<issue>" is proposed for the owner's approval
// and not built (MOCKUP-CONTRACT.md, "Proposed in the mockup, not built"). The checks that hold the page to the mockup leave
// it out, with everything inside it; they hold the page to the rest as before.
//
// The source is read where it stands and cut by offset, so what is left is the source's own bytes: parsing it and writing
// it again would change its whitespace and its {{holes}}. This is not the browser's parser. Inside a marked element it
// needs what Main.dc.html writes anyway (a closing tag for each element that is not void, and no self-closed tag) and it
// throws with the line where that does not hold, rather than guess what a browser would repair and drop built text.

// Elements with no closing tag (the HTML standard's void elements).
const VOID = new Set(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"]);
// Elements whose content is text, never a tag: a "<" in the style sheet or in the logic script opens nothing.
const RAW_TEXT = new Set(["script", "style", "title", "textarea", "iframe", "noembed", "noframes", "xmp"]);
// What dc-lite renders as its children alone, or not at all (mockups/portal/runtime/dc-lite.js, compileNode): no attribute
// of these reaches the page that tests/parity-read.mjs reads.
const NOT_RENDERED = new Set(["sc-if", "sc-for", "helmet"]);
const SPACE = "[\\t\\n\\f\\r ]";

const lineOf = (source, offset) => source.slice(0, offset).split("\n").length;

// Each tag of the source in order, with its attributes read as HTML reads them: names in any case, a value in double
// quotes, single quotes or none, and a ">" that ends the tag only outside a quoted value. A comment holds no tag.
function* tags(source) {
  const next = /<!--[\s\S]*?-->|<(\/?)([a-z][^\t\n\f\r />]*)/gi;
  const end = new RegExp(`${SPACE}*(/?)>`, "y");
  const attr = new RegExp(`${SPACE}*([^\\t\\n\\f\\r /=>]+)(?:${SPACE}*=${SPACE}*(?:"([^"]*)"|'([^']*)'|([^\\t\\n\\f\\r >]+)))?`, "y");
  let found;
  while ((found = next.exec(source))) {
    if (!found[2]) continue; // a comment
    const name = found[2].toLowerCase();
    const closing = found[1] === "/";
    const attrs = new Map();
    let at = next.lastIndex;
    let ended;
    for (;;) {
      end.lastIndex = at;
      ended = end.exec(source);
      if (ended) break;
      attr.lastIndex = at;
      const field = attr.exec(source);
      if (!field) throw new Error(`line ${lineOf(source, found.index)}: <${name}> is not a tag this reader can read`);
      const key = field[1].toLowerCase();
      // As in HTML, the first of two attributes with one name stands.
      if (!attrs.has(key)) attrs.set(key, field[2] ?? field[3] ?? field[4] ?? "");
      at = attr.lastIndex;
    }
    next.lastIndex = end.lastIndex;
    yield { name, closing, selfClosed: ended[1] === "/", attrs, start: found.index, end: end.lastIndex };
    if (!closing && RAW_TEXT.has(name)) {
      const close = new RegExp(`</${name}(?=[\\t\\n\\f\\r />])`, "gi");
      close.lastIndex = next.lastIndex;
      const closed = close.exec(source);
      if (!closed) throw new Error(`line ${lineOf(source, found.index)}: <${name}> is never closed`);
      next.lastIndex = closed.index;
    }
  }
}

// The value of each marker in order, and the [start, end) of each outermost marked element.
function readProposed(source) {
  const markers = [];
  const ranges = [];
  const open = []; // the elements open inside the marked element being read, itself first
  let start = -1;
  for (const tag of tags(source)) {
    if (tag.closing) {
      if (start < 0) continue;
      const opened = open.pop();
      if (opened !== tag.name) throw new Error(`line ${lineOf(source, tag.start)}: </${tag.name}> closes <${opened}> inside a data-proposed element`);
      if (!open.length) {
        ranges.push([start, tag.end]);
        start = -1;
      }
      continue;
    }
    const marked = tag.attrs.has("data-proposed");
    if (marked && NOT_RENDERED.has(tag.name)) throw new Error(`line ${lineOf(source, tag.start)}: <${tag.name}> is not an element of the page, so it cannot carry data-proposed; mark an element inside it`);
    if (marked) markers.push(tag.attrs.get("data-proposed"));
    if (start < 0 && !marked) continue;
    const isVoid = VOID.has(tag.name);
    // HTML ignores the "/" of <x-y/>, so the element stays open and takes the closing tag meant for its parent.
    if (tag.selfClosed && !isVoid) throw new Error(`line ${lineOf(source, tag.start)}: <${tag.name}/> is self-closed in a data-proposed element; write its closing tag`);
    if (!isVoid) {
      if (start < 0) start = tag.start;
      open.push(tag.name);
    } else if (start < 0) ranges.push([tag.start, tag.end]);
  }
  if (start >= 0) throw new Error(`line ${lineOf(source, start)}: a data-proposed element is never closed: ${source.slice(start, start + 120)}`);
  return { markers, ranges };
}

/**
 * The template source with each element that carries data-proposed removed, from its opening tag to its closing tag.
 * For the checks that read Main.dc.html as text (tests/api/portal.test.mjs, mockupBlock). The rest is returned byte for
 * byte. Throws on a marked element that is never closed, so a slip in the mockup cannot hide the rest of a tab.
 */
export function withoutProposed(source) {
  let out = "";
  let from = 0;
  for (const [start, end] of readProposed(source).ranges) {
    out += source.slice(from, start);
    from = end;
  }
  return out + source.slice(from);
}

/** The value of each data-proposed attribute in the markup, in order, nested ones too. A marker with no value reads as "". */
export function proposedMarkers(source) {
  return readProposed(source).markers;
}
```

**Its test, `cmapi-portal-ui/tests/proposed.test.mjs`** (reviewer 1's cases, with the hole and self-closed cases changed
to match, the line numbers asserted, and an "ok" line). It runs from `npm test` as its own step
(`cmapi-portal-ui/package.json`), not as an import inside `parity-proposed.test.mjs`:

```js
#!/usr/bin/env node
// #879, from the review of #880: what tests/proposed.mjs leaves out of the mockup's source is exactly each marked element.
// Each case below was read wrongly, and silently, by a reader that counted tags with one regular expression.
import assert from "node:assert/strict";
import { proposedMarkers, withoutProposed } from "./proposed.mjs";

// Nothing here is a marker: a comment, the style sheet's and a script's text, names that only hold "data-proposed", an
// attribute's value that holds it, and a {{hole}}.
const built = `<!-- <script data-dc-script> <p data-proposed=1>old</p> -->
<style>.tag::after { content: "<i data-proposed=7>" }</style>
<script>const html = "<p data-proposed=8>built</p>"</script>
<div data-proposed-x="3" xdata-proposed="4" title=" data-proposed=5">visible {{e.label}}</div>
<x-y/><svg><path d="M0 0"/></svg>`;
// A marker in capitals, a ">" in a quoted value, a marked void element inside, another void one alone.
const future = `<template DATA-PROPOSED=150><p title="x>y">future<input data-proposed="840"></p></template>`;
const tail = `<script data-dc-script>if (a<b) log("<i data-proposed=9>");</script>`;
const source = built + future + "<br data-proposed=840>kept" + tail;
assert.equal(withoutProposed(source), built + "kept" + tail, "the rest comes back byte for byte, comments too");
assert.deepEqual(proposedMarkers(source), ["150", "840", "840"], "each marker once, the nested one too");
assert.deepEqual(proposedMarkers('<p data-proposed-x="150" xdata-proposed="840">ok</p>'), []);
assert.equal(withoutProposed('<p title=" data-proposed=150">kept</p>'), '<p title=" data-proposed=150">kept</p>');
assert.equal(withoutProposed("<div title=a>b data-proposed=1</div>"), "<div title=a>b data-proposed=1</div>");
assert.equal(withoutProposed("<p data-proposed=1>x>y</p>z"), "z");
assert.equal(withoutProposed("<div data-proposed=1>{{e.label}}<div>{{e.msg}}</div></div>{{built}}"), "{{built}}");
assert.equal(withoutProposed("<template><input data-proposed><span>kept</span></template>"), "<template><span>kept</span></template>");
// An unquoted value runs to the next space or ">", so it takes the "/".
assert.deepEqual(proposedMarkers("<br data-proposed=150/>"), ["150/"]);
for (const raw of ["style", "script", "textarea", "title"]) {
  const text = `<${raw}>"<em data-proposed=1>literal</em>"</${raw}>`;
  assert.equal(withoutProposed(text + "<i data-proposed=2>x</i>"), text, `<${raw}> holds text`);
  assert.deepEqual(proposedMarkers(text), []);
}

// A marked element the reader cannot bound fails, with the line, rather than take built text with it.
for (const [malformed, why] of [
  ["<main>\n<p data-proposed=150><x-y/></p>built</main>", /^line 2: <x-y\/> is self-closed/],
  ['<div data-proposed="150"/>built</div>', /^line 1: <div\/> is self-closed/],
  ["<main><p data-proposed=150><b></p>built</main>", /^line 1: <\/p> closes <b>/],
  ["<ul data-proposed=150><li>a<li>b</ul>built", /^line 1: <\/ul> closes <li>/],
  ["a\nb\n<p data-proposed=150><b>open", /^line 3: a data-proposed element is never closed/],
  // dc-lite renders <sc-if> as its children alone, so the page would not carry this marker and would be read with the region.
  ['<p>built</p>\n<sc-if value="{{a}}" data-proposed="150"><p>future</p></sc-if>', /^line 2: <sc-if> is not an element of the page/]
]) {
  assert.throws(() => withoutProposed(malformed), (e) => why.test(e.message), malformed);
  assert.throws(() => proposedMarkers(malformed), (e) => why.test(e.message), malformed);
}
console.log("ok - the text reader leaves out exactly each marked element, and fails on one it cannot bound");
```

Fails before, passes after (`r2/cmapi-portal-ui`, the reader swapped in and put back):

```
--- R2 test on head reader
AssertionError [ERR_ASSERTION]: the rest comes back byte for byte, comments too          exit 1
--- R2 test on r1 reader
Error: non-void HTML <x-y/> needs an explicit closing tag at 278                         exit 1
--- R2 reader
ok - the text reader leaves out exactly each marked element, and fails on one it cannot bound      exit 0
```

## Finding 2: the behaviour is confirmed, the defect is refuted, the change is dropped

`node r2-work/f2.mjs` (Chromium, head's `parity-read.mjs` against reviewer 1's; whole output in `r2-work/runs/f2.txt`):

```
A marked combobox, its unmarked list outside #dc-root
  head: missing [] added [] diffs ["characters differ: u (4 against 1), t (2 against 1), F (1 against 0), …"]
  r1: missing [] added [] diffs []
A2 marked combobox, its unmarked list inside #dc-root (where dc-lite renders it)
  head: missing ["Future menu"] added [] diffs ["characters differ: …"]
  r1: missing ["Future menu"] added [] diffs ["characters differ: …"]
B built select, a marked option selected
  head: missing [] added [] diffs ["characters differ: F (1 against 0), u (2 against 1), …"]
  r1: missing [] added [] diffs []
B2 built select, a marked option present and not selected
  head: missing [] added [] diffs []
  r1: missing [] added [] diffs []
B3 marked option selected, the page shows its second built option
  head: missing [] added [] diffs ["characters differ: F (1 against 0), u (2 against 0), …"]
  r1: missing [] added [] diffs ["characters differ: a (1 against 0), b (1 against 0)"]
P the page carries a marker: it is read whole
  head: missing [] added ["Extra"] diffs ["characters differ: …"]
  r1: missing [] added ["Extra"] diffs ["characters differ: …"]
```

Both cases happen on head as reviewer 1 says (A and B). Neither hides anything: each is a comparison that fails. Why I
dropped the code:

- **2a.** The list is not inside the marked element. The rule (`MOCKUP-CONTRACT.md:420-425`) leaves out "such an element
  and all inside it" and says the marker goes on "the smallest element that holds the unbuilt part", so an unmarked list
  is built text. Reviewer 1's change leaves out an unmarked element, and only when it sits outside `#dc-root`, which
  dc-lite never produces: it mounts everything in one host inside the root (lines 289-291), and the mockup's one combobox
  (`q-search`) has its list inside. In that real layout (A2) both versions ask the list of the page. A list that is itself
  marked is already left out on head, by `all()` and `textOf`.
- **2b.** A marked option that is not selected is already ignored on head (B2). With one selected, the mockup is in a
  state the page cannot be in, and what the page shows instead is unknown to the reader. Reviewer 1's code answers with
  the browser's fallback (the first option), which is a guess: B3 still fails when the page shows another built option.
  Head fails in that state and says which characters differ, which is the honest answer. The mockup has one `<select>`,
  with two built options.

Page side: `tests/parity-read.mjs` in `r2/` is byte for byte head's, so it is untouched. In reviewer 1's version it was
also untouched (`built` is always true when `mock` is false, and the select branch returns `el.value` first); case P
shows the same result from both.

Reviewer 1's code for 2a and 2b is correct for what it means to do, and it is in `export/codex-fix.diff` (the
`parity-read.mjs` hunks) if the coordinator rules the other way.

Kept from reviewer 1's fixture, as coverage that head's test lacked (it passes on head too, so it is not a fix): a marked
row, a marked cell, a word that also stands outside the marked cell, and a page cell that carries a marker. In
`tests/parity-proposed.test.mjs`:

```js
  // A marked row and a marked cell leave the rest of their table compared cell by cell, and a word that also stands outside
  // the marked cell is still asked of the page. The page's side is read whole: a marker on it hides nothing.
  const rows = await pageOf(`<div id="dc-root"><table><tbody><tr><td>Shared</td><td data-proposed="150">Shared</td></tr><tr data-proposed="150"><td>Later</td></tr></tbody></table></div>`);
  const kept = await compareState(rows, await pageOf(`<div id="root"><table><tbody><tr><td data-proposed="150">Shared</td></tr></tbody></table></div>`));
  assert.deepEqual([kept.missing, kept.added, kept.diffs], [[], [], []], "one built cell on each side");
  const other = await compareState(rows, await pageOf(`<div id="root"><table><tbody><tr><td>Other</td></tr></tbody></table></div>`));
  assert.deepEqual(other.missing, ["Shared"], "the built cell's word is asked of the page");
  assert.match(other.diffs.join(" "), /table 0 differs/, "and its cell is compared");
  console.log("ok - a marked row and a marked cell are left out, and the built cell beside them is compared");
```

## Finding 3: confirmed for the function; no state of the mockup shows it

`node r2-work/f3.mjs head` (the logic class run in Node, every scenario of the three instances walked to its end, then
reviewer 1's injected events on the `pr_open` step of `rnd-create`):

```
head pr_open steps: 8 with Cancel offered to ola: 6
head merge_started/apply_started/merge_unconfirmed in any step: merge_started=0 apply_started=0 merge_unconfirmed=0
head no marks | workflow offered: true | why: your request | requests row acts: ["Cancel"]
head after merge_started | workflow offered: true | why: your request | requests row acts: ["Cancel"]
head after a new pr_opened | workflow offered: true | why: your request | requests row acts: ["Cancel"]
head after apply_started | workflow offered: true | why: your request | requests row acts: ["Cancel"]
```

So `offerOf` on head never reads the events, as reviewer 1 says. The pull request's body says `8e0d5b9b` "makes Cancel
follow #858 (not offered once a merge was sent)", and the contract row (`MOCKUP-CONTRACT.md:444`) says Cancel is offered
in `pr_open` "before an `apply_started` or `merge_started` event". The code did not do that. But no scenario step holds
any of the three events (0, 0, 0), so the mockup never showed a wrong offer: this is the logic not matching its record,
which the portal build of #150 would have copied. I would call it Low rather than Medium; the fix is still right.

**Against the API.** `head/cmapi/src/cmapi/routers/requests.py`, `core/db/repo.py`, `core/lifecycle.py` and
`jobs/delivery.py` are the same as the local `origin/main` (`c295a31c`, not fetched again today). In `:cancel`
(requests.py:235-257) the order is: the route's permission (line 243); for `pr_open` only, any `apply_started` event, 409
(245-247); then `merge_started` when `delivery_mark` returns it, 409 (248-252); then `repo.move`, where
`transition()` answers 403 "Only the requester or an operator can cancel" before the state's 409 (lifecycle.py:124-130).
`delivery_mark` (repo.py:95-101) takes the last event among `pr_opened` and `merge_started` and returns it only if it is
`merge_started`. Reviewer 1's `cancelMark` is that rule (`lastIndexOf("merge_started") > lastIndexOf("pr_opened")`), the
two details are the API's strings word for word, and the new check sits after the permission and before the
requester check, as in the API.

**What I changed in reviewer 1's fix.**

1. *The confirmation's example 409 is head's again.* Reviewer 1 also changed what the mockup shows when "the API refuses"
   is switched on for a `pr_open` request on an Argo CD cluster: from "cancel is not allowed in state merged" with
   `state: merged` to the merge-sent detail with `state: pr_open`. Head's example is a real answer of the API
   (lifecycle.py:129) and the contract row lists it first. It also fits the panel's own sentence, "The request moved on
   before the call, and its new state does not allow a cancel", which the new one does not (the state is still
   `pr_open`). It is content of the approved round, and finding 3 is about the offer. Measured with `node
   r2-work/same.mjs`, which renders every scenario step for every person on every instance and opens, refuses and keeps
   each offered action (400 states):

   ```
   states: head 400, r2 400; differ: 0; sha256 d8ccf3a230ecd6b2 against d8ccf3a230ecd6b2
   states: head 400, ./r1tree 400; differ: 16; sha256 d8ccf3a230ecd6b2 against b0d46a3ba2713383
   nonprod/ola/New namespace · rnd/7/wf-cancel-flipped … staging/ops/New namespace · qa/9/wf-cancel-flipped
   ```

   Reviewer 1's patch changes 16 states the mockup shows; the final patch changes none. The two assertions reviewer 1
   added to the "#150 cancel" test for the new body are removed with it.
2. *`offerOf`'s comment is restored* (reviewer 1 replaced its three lines, with the shape of `r`, by one), now naming the
   new step in the order and `cancelMark` in the shape. `cancelMark` and `cancelConflict` say where their rule comes from.
3. *The reason is quoted like its neighbours*: `409 invalid-transition: "req-…: its merge was sent …".`, as the revert
   line two below it.
4. *The Requests row's replay is one small function* (`markOf`) with the row's fields in head's order, instead of a
   block inside `reqOf`. Same behaviour.

**Final code, `mockups/portal/Main.dc.html`** (the whole change; `cmapi-portal-ui/src/model/logic.generated.js` has the
same 28 changed lines, and `mockups/portal/dist/portal.html` is rebuilt):

```diff
@@ -2167,13 +2167,25 @@
   prune: { label: "Confirm prune", perm: "operations:run", states: ["awaiting_prune"] }
 };
 var ACT_KEYS = ["cancel", "retry", "revert", "prune"];
+// The event that ends a pr_open request's cancel, or null (routers/requests.py, :cancel): any apply_started, or a merge_started
+// of the pull request that is open now, which is one written after the last pr_opened (#858).
+function cancelMark(events) {
+  var types = events.map(function (e) { return e.type; });
+  if (types.indexOf("apply_started") >= 0) return "apply_started";
+  return types.lastIndexOf("merge_started") > types.lastIndexOf("pr_opened") ? "merge_started" : null;
+}
+// The detail of the API's 409 for each.
+function cancelConflict(id, mark) {
+  return id + (mark === "apply_started" ? ": an apply has started, so the cluster may be ahead of main" : ": its merge was sent to the Git host, so main may hold the change") + "; it can no longer be cancelled";
+}
 // Whether a person is offered an action on a request, and why not, in the API's words. The checks run in the API's order: the
-// route's permission, then (cancel) the requester or an operator, then the state.
-// r: { id, status, env, requester, cluster, ns, kind, merged, pr }
+// route's permission, then (cancel) the apply or merge that has started, then the requester or an operator, then the state.
+// r: { id, status, env, requester, cluster, ns, kind, merged, pr, cancelMark }
 function offerOf(key, r, p) {
   var d = ACT_DEFS[key];
   if (key === "prune" && r.kind !== "delete") return { ok: false, why: "only for a delete." };
   if (!can(p, d.perm)) return { ok: false, why: "needs " + d.perm + " in " + r.env + ". The API answers " + forbidden(p, d.perm) + "." };
+  if (key === "cancel" && r.status === "pr_open" && r.cancelMark) return { ok: false, why: "409 invalid-transition: \"" + cancelConflict(r.id, r.cancelMark) + "\"." };
   if (key === "cancel" && r.requester !== p.name && !can(p, "namespaces:protect")) return { ok: false, why: "only the requester (" + r.requester + ") or an operator. The API answers 403 forbidden: \"Only the requester or an operator can cancel\"." };
   if (d.states.indexOf(r.status) < 0) return { ok: false, why: {
     cancel: "only before an apply or a merge starts: pending_approval, approved or pr_open. This request is " + r.status + ".",
@@ -2786,7 +2798,7 @@
         body: excerpt({ requestId: r.id, status: "cancelled", events: [{ event: "cancel", status: "cancelled", by: p.name }] }) };
       no = { tone: "bad", title: "409 invalid-transition · not cancelled", text: "The request moved on before the call, and its new state does not allow a cancel. Read the request again.",
         body: moved ? problemText(409, "invalid-transition", "cancel is not allowed in state " + moved, { state: moved })
-          : problemText(409, "invalid-transition", r.id + ": an apply has started, so the cluster may be ahead of main; it can no longer be cancelled", { state: "pr_open" }) };
+          : problemText(409, "invalid-transition", cancelConflict(r.id, "apply_started"), { state: "pr_open" }) };
     } else if (key === "retry") {
       var what = r.status === "failed" ? "Pushes the branch and opens the pull request again. It takes the namespace's lock and its capacity hold again: 409 change-pending if another request holds the namespace now, 422 capacity-exceeded if the cluster can no longer take it."
         : r.status === "merge_failed" ? "Merges again, pinned to the head that was applied. It never rolls back."
@@ -2882,7 +2894,7 @@
     // #150: the actions on the request as it stands at the step in view. A request that was never stored has none.
     var acts = { has: false, caption: "", offers: [], panel: this.actPanel({ id: "" }, "none", PEOPLE.ola) };
     if (r && r.requester && /^req-/.test(r.id)) {
-      var A = this.actionsFor({ id: r.id, status: r.status, env: r.env, requester: r.requester, cluster: r.cluster, ns: r.ns, kind: r.kind, merged: !!r.merged, pr: r.pr }, "workflow:" + st.scn + ":" + i);
+      var A = this.actionsFor({ id: r.id, status: r.status, env: r.env, requester: r.requester, cluster: r.cluster, ns: r.ns, kind: r.kind, merged: !!r.merged, pr: r.pr, cancelMark: cancelMark(s.events) }, "workflow:" + st.scn + ":" + i);
       var who = (PEOPLE[st.who] || PEOPLE.ola).name;
       acts = { has: true, caption: "At this step the request is " + (st.cancelled[r.id] ? "cancelled" : r.status) + ". What " + who + " is offered, and why the rest is not:", offers: A.offers, panel: A.panel };
     }
@@ -3298,7 +3310,13 @@
     var rAll = REQUESTS[st.inst].map(function (x, n) { x._n = n; return x; });
     var rPage = listQuery(rAll, { filter: function (x) { return (st.filter === "all" || (st.filter === "open" ? x.open : !x.open)) && (!rText || (x.id + " " + x.ns + " " + x.cluster).toLowerCase().indexOf(rText) >= 0); },
       key: function (x) { return [-(Number(x.when.slice(0, 2)) * 60 + Number(x.when.slice(3))), x.id]; }, hash: rHash, limit: 25, cursor: st.rcursor, name: function (x) { return x.id; } });
-    var reqOf = function (x) { return { id: x.id, status: x.status, env: x.env, requester: x.requester, cluster: x.cluster, ns: x.ns, kind: x.kind, merged: !!x.merged, pr: x.pr }; };
+    // A row names its scenario and step, so its events are that scenario's up to that step, as the Workflow tab shows them.
+    var markOf = function (x) {
+      var d = self.data(x.scn), s = clone(d.init), at = stepIndex(x.scn, x.at);
+      for (var j = 0; j <= at; j++) d.steps[j].apply(s);
+      return cancelMark(s.events);
+    };
+    var reqOf = function (x) { return { id: x.id, status: x.status, env: x.env, requester: x.requester, cluster: x.cluster, ns: x.ns, kind: x.kind, merged: !!x.merged, pr: x.pr, cancelMark: x.status === "pr_open" ? markOf(x) : null }; };
     var requests = rPage.items.map(function (x) {
       var at = stepIndex(x.scn, x.at), total = self.data(x.scn).steps.length, gone = !!st.cancelled[x.id];
       // #150: only the actions this person may take now; an operation's row has none (it is cancelled as an operation).
```

**The test, `tests/portal/logic.test.mjs`** (reviewer 1's, unchanged):

```js
test("#858 Cancel follows the open PR's delivery marks in Workflow and Requests", () => {
  const c = make("nonprod", "requests");
  const scn = "rnd-create", id = "req-20261103-81bd";
  const steps = c.data(scn).steps;
  const i = steps.findIndex((step) => step.title === "CI and the cmapi check pass");
  const apply = steps[i].apply;
  const marks = [];
  steps[i].apply = (s) => {
    apply(s);
    for (const type of marks) s.events.push({ type, actor: "worker", t: 1000, msg: type });
  };
  c.openScn(scn, i, id);
  const check = (allowed, why) => {
    const view = c.renderVals();
    const cancel = view.wf.acts.offers.find((offer) => offer.key === "cancel");
    assert.equal(cancel.offered, allowed);
    assert.match(cancel.why, why);
    assert.equal(view.requests.find((r) => r.id === id).acts.some((a) => a.label === "Cancel"), allowed);
  };
  check(true, /your request/);
  marks.push("merge_started", "merge_unconfirmed");
  check(false, /its merge was sent to the Git host, so main may hold the change/);
  marks.push("pr_opened");
  check(true, /your request/);
  marks.push("apply_started");
  check(false, /an apply has started/);
});
```

Fails before, passes after: with head's `Main.dc.html` and `dist/portal.html` put in `r2/` for the run, `node
logic.test.mjs` exits 1 at this test (`true !== false`, 17 ok lines before it; `r2-work/runs/before-logic-test-head-mockup.txt`);
with the final mockup, `npm test` in `tests/portal/` exits 0 with the line "ok - #858 Cancel follows the open PR's
delivery marks in Workflow and Requests".

**The generated files.** In `r2/`: `node cmapi-portal-ui/scripts/extract-model.mjs --check` exit 0 and
`node scripts/build-portal.mjs --check` exit 0 ("mockups/portal/dist/portal.html is up to date"). Both were written by
the two scripts, not by hand. The same two checks also passed on reviewer 1's patch as given, and on head.

## What reviewer 1 missed

**Low: a marker on `<sc-if>` or `<sc-for>` splits the two readers.** dc-lite renders these as their children alone, so
the attribute never reaches the page. The text reader leaves the region out; the browser reader, which looks for
`[data-proposed]` in the page, does not. Measured with `node r2-work/low/scif.mjs` (Chromium, head's dc-lite):

```
rendered: <div class="sc-host"><p>built</p><p>on the sc-if</p><div class="proposal" data-proposed="150"><p>on a wrapper</p></div></div>
text outside [data-proposed] in the page: [ 'built', 'on the sc-if' ]
text reader keeps: [ 'built' ]
```

Portal check 6 would then skip strings that the parity test still demands. Parity fails, so nothing is hidden, but the
message would not say why. No marker of the mockup is on such a tag today: all 14 are on elements, two of them `.proposal`
wrappers written inside an `<sc-if>` for this reason (lines 385 and 939). The fix refuses it where the markers are read, with the line.
It is in `r2-fix.diff` because it is four lines in a file the change already rewrites; it is a separate hunk if the
coordinator prefers the backlog. In `tests/proposed.mjs`:

```js
// What dc-lite renders as its children alone, or not at all (mockups/portal/runtime/dc-lite.js, compileNode): no attribute
// of these reaches the page that tests/parity-read.mjs reads.
const NOT_RENDERED = new Set(["sc-if", "sc-for", "helmet"]);
…
    if (marked && NOT_RENDERED.has(tag.name)) throw new Error(`line ${lineOf(source, tag.start)}: <${tag.name}> is not an element of the page, so it cannot carry data-proposed; mark an element inside it`);
```

Its test is the last case of the `malformed` list in `tests/proposed.test.mjs` above. Before (the reader without the
two lines): `AssertionError [ERR_ASSERTION]: Missing expected exception.` After: `ok - a marker on <sc-if> is refused`
(`node r2-work/low/low.test.mjs <reader>`).

**In reviewer 1's own patch** (each is described above): it changed the approved round's example 409 in 16 states
without saying so; its hole skip disagrees with how dc-lite parses the template; it deleted head's explanatory comments
in `proposed.mjs` and on `offerOf`; its errors give a character offset; its new test file was run by importing it from
another test and printed nothing.

## Test runs

macOS, Node 26.9.0, Chromium (Playwright 1.64.1), 2026-12-02. `npm ci --ignore-scripts` ran in `r2/cmapi-portal-ui`
(53 packages) and `r2/tests/portal` (5 packages); both exit 0. `r2-work/run-tests.sh` reads `sysctl -n vm.loadavg`
before each run and skips it at 16 or more.

| Run, in `r2/` | Result | Load |
|---|---|---|
| `node tests/proposed.test.mjs` (final tree) | exit 0, 1 ok | 13.61 |
| `node tests/parity-proposed.test.mjs` (final tree) | exit 0, 7 ok, 14 markers | 13.61 |
| `node scripts/extract-model.mjs --check`, `node ../scripts/build-portal.mjs --check` (final tree) | exit 0, exit 0 | 13.36 |
| `node tests/extract-model.test.mjs`, `node tests/contract.test.mjs` | exit 0 (1 ok), exit 0 (3 ok) | 15.22, 14.80 |
| `npm test` in `tests/portal/` | exit 0 in 29 s, 33 ok | 14.80 |
| Reviewer 1's patch as given: `node tests/proposed.test.mjs`, `node tests/parity-proposed.test.mjs` | exit 0, exit 0 (6 ok) | 13.51 |
| Reviewer 1's `parity-proposed.test.mjs` with head's `parity-read.mjs` | exit 1, "characters differ" (its fails-before) | 13.29 |

Three things to know about these runs:

- The last three rows of the first block (`extract-model.test`, `contract.test`, `tests/portal` `npm test`) ran on the
  tree one step before the final one. The only change after them is the `sc-if` guard in `tests/proposed.mjs` and its
  case in `tests/proposed.test.mjs`, which none of the three reads. Their rerun on the final tree was skipped at load
  18.86, and again at 26.09.
- One run broke the load rule: the first `node tests/parity-proposed.test.mjs` on my version started after `sysctl`
  had printed 25.41, because that command did not gate on the value. It took about 3 s. Every later run was gated.
- Not run: `cmapi-portal-ui`'s full `npm test` (as briefed), `tsc --noEmit`, `vite build`, `tests/parity.test.mjs` on the
  real pages, the installed Chrome. The claim that the real parity walk is unchanged rests on `parity-read.mjs` being
  head's file and on the 400-state comparison of the logic, not on a run of the walk.

No command was refused.

## For the coordinator

- The pull request's body and `docs/reviews/2026-12-02-issue-879/README.md` ("What changed") do not name
  `tests/proposed.test.mjs`, the new step of `npm test`, or the logic test of #858. After this patch the body's
  sentence on `8e0d5b9b` is true of the offer; the example 409 the mockup shows on an Argo CD cluster is still "state
  merged", and the merge-sent 409 is shown as the reason Cancel is not offered.
- No scenario of the mockup shows a `merge_started` step. Whether one should is content for the owner, not this review.
- `r2-work/` holds scratch files only; `r2/…/node_modules` came from `npm ci`.
