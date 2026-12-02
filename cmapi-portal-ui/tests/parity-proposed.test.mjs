#!/usr/bin/env node
// #879: a region of the mockup marked data-proposed="<issue>" is proposed for the owner's approval and not built. The parity
// comparison leaves it out, and holds the page to everything else as before. Run on small pages, with the same comparison
// tests/parity.test.mjs runs, then on Main.dc.html: each marker names an issue that MOCKUP-CONTRACT.md lists.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { compareState } from "./parity-read.mjs";
import { proposedMarkers, withoutProposed } from "./proposed.mjs";

const app = join(dirname(fileURLToPath(import.meta.url)), "..");

// The mockup: built text, then a proposed region holding a button, a pill, a table, a disabled button, a field and a
// pressed switch: each kind of thing the comparison reads.
const MOCK = `<div id="dc-root">
  <h3>Requests</h3>
  <table><tbody><tr><td>req-1</td><td><button>Open at current step</button><button data-proposed="150">Cancel</button></td></tr></tbody></table>
  <div class="proposal" data-proposed="150">
    <h3>Actions on this request<span class="pill warn">proposed</span></h3>
    <button disabled>Confirm prune</button>
    <input value="search-ml-dev">
    <button class="segbtn" aria-pressed="true">platform-operator</button>
    <table><tbody><tr><td>Waiting for approval</td><td>plan_needs_approval</td></tr></tbody></table>
  </div>
  <p>Synced</p>
</div>`;
// The page builds only what is not proposed.
const PAGE = `<div id="root">
  <h3>Requests</h3>
  <table><tbody><tr><td>req-1</td><td><button>Open at current step</button></td></tr></tbody></table>
  <p>Synced</p>
</div>`;

const browser = await chromium.launch({ channel: process.env.PW_CHANNEL, headless: !process.env.PW_HEADED });
const pageOf = async (html) => {
  const page = await browser.newPage();
  await page.setContent(`<!doctype html><body>${html}`);
  return page;
};
try {
  const mock = await pageOf(MOCK);
  const real = await pageOf(PAGE);
  const same = await compareState(mock, real);
  assert.deepEqual(same.missing, [], "a proposed region's strings are not asked of the page");
  assert.deepEqual(same.diffs, [], "nor its tables, characters, pills, selection, disabled buttons or meters");
  assert.deepEqual(same.added, [], "and the page invents nothing");
  assert.equal(same.strings, 4, "the four built strings are still compared");
  console.log("ok - a data-proposed region is left out of the comparison");

  // A marked row and a marked cell leave the rest of their table compared cell by cell, and a word that also stands outside
  // the marked cell is still asked of the page. The page's side is read whole: a marker on it hides nothing.
  const rows = await pageOf(`<div id="dc-root"><table><tbody><tr><td>Shared</td><td data-proposed="150">Shared</td></tr><tr data-proposed="150"><td>Later</td></tr></tbody></table></div>`);
  const kept = await compareState(rows, await pageOf(`<div id="root"><table><tbody><tr><td data-proposed="150">Shared</td></tr></tbody></table></div>`));
  assert.deepEqual([kept.missing, kept.added, kept.diffs], [[], [], []], "one built cell on each side");
  const other = await compareState(rows, await pageOf(`<div id="root"><table><tbody><tr><td>Other</td></tr></tbody></table></div>`));
  assert.deepEqual(other.missing, ["Shared"], "the built cell's word is asked of the page");
  assert.match(other.diffs.join(" "), /table 0 differs/, "and its cell is compared");
  console.log("ok - a marked row and a marked cell are left out, and the built cell beside them is compared");

  // The guard stays on for everything built: a built string the page drops fails, as before.
  const dropped = await pageOf(PAGE.replace("<p>Synced</p>", ""));
  const lost = await compareState(mock, dropped);
  assert.deepEqual(lost.missing, ["Synced"], "a built string the page lacks is missing");
  assert.match(lost.diffs.join(" "), /characters differ/, "and its characters are counted");
  console.log("ok - a built string the page drops still fails");

  // A built cell next to a proposed button is still compared cell by cell.
  const cell = await pageOf(PAGE.replace("<td>req-1</td>", "<td>req-2</td>"));
  assert.match((await compareState(mock, cell)).diffs.join(" "), /table 0 differs/, "a built cell that differs fails");
  console.log("ok - a built table cell beside a proposed button is still compared");

  // Once the page builds a proposed region, its text reads as invented until the marker is removed.
  const built = await pageOf(PAGE.replace("<p>Synced</p>", "<p>Synced</p><button>Cancel</button>"));
  assert.deepEqual((await compareState(mock, built)).added, ["Cancel"], "text found only in a proposed region is added");
  console.log("ok - a built region still marked proposed fails, so the marker is removed when it is built");
} finally {
  await browser.close();
}

// The checks that read Main.dc.html as text (tests/api/portal.test.mjs) leave out a marked element and all inside it, and only
// that: nested elements, void ones and a quoted ">" do not end it early, and one never closed fails rather than hide the rest.
const SOURCE = `<div>a<div class="proposal" data-proposed="150"><p title="x>y">b<input value="c"><br></p><div>d</div></div>e`
  + `<span data-proposed="840">f</span>g<script data-dc-script>if (a<b) x = "<i data-proposed=1>";</script>`;
assert.equal(withoutProposed(SOURCE), `<div>aeg<script data-dc-script>if (a<b) x = "<i data-proposed=1>";</script>`);
assert.deepEqual(proposedMarkers(SOURCE), ["150", "840"], "markers are read from the markup, not from the logic");
assert.throws(() => withoutProposed(`<div data-proposed="150"><p>open`), /never closed/);
console.log("ok - the text readers of the mockup leave out exactly the marked elements");

// Each marker in the mockup names an issue, and MOCKUP-CONTRACT.md lists that issue as mockup only, not built.
const mockup = readFileSync(join(app, "..", "mockups", "portal", "Main.dc.html"), "utf8");
const contract = readFileSync(join(app, "MOCKUP-CONTRACT.md"), "utf8");
const markers = proposedMarkers(mockup);
assert.deepEqual(markers.filter((v) => !/^[1-9]\d*$/.test(v)), [], "every data-proposed names one issue by its number");
const listed = new Set([...contract.matchAll(/^\| #(\d+) \|/gm)].map((m) => m[1]));
assert.deepEqual([...new Set(markers)].filter((n) => !listed.has(n)), [], "MOCKUP-CONTRACT.md lists each proposed issue");
console.log(`ok - ${markers.length} data-proposed markers in Main.dc.html, each naming an issue that MOCKUP-CONTRACT.md lists`);
