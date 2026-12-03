// What tests/parity.test.mjs reads from the mockup and from the page, and how it compares one state of the two.
// tests/parity-proposed.test.mjs runs the same comparison on small pages of its own. The functions passed to
// page.evaluate run in the page, so they use nothing from this module's scope.
//
// An element of the mockup marked data-proposed="<issue>" is proposed for the owner's approval and not built (#879,
// MOCKUP-CONTRACT.md): the mockup's side is read without it and everything inside it. The page's side is read whole, so
// a proposed region the page builds reads as added until its marker is removed.

// Words PatternFly itself adds for screen readers, and the names blank table headings carry for them.
const LIBRARY_TEXT = /^((Info|Success|Warning|Danger|Custom) alert:|Action|Used of hard)$/;

const squeeze = (text) => text.replace(/\s+/g, "");

// Every string the mockup shows. aria-hidden marks decoration (the brand mark and the avatar's letter), not content.
function mockStrings() {
  const walker = document.createTreeWalker(document.querySelector("#dc-root"), NodeFilter.SHOW_TEXT);
  const found = new Set();
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (node.nodeValue.trim() && !node.parentElement.closest("[aria-hidden=true], [data-proposed]")) found.add(node.nodeValue.trim());
  }
  document.querySelectorAll("#dc-root input, #dc-root textarea").forEach((el) => { if (el.value && !el.closest("[data-proposed]")) found.add(el.value); });
  return [...found];
}

// All the mockup's text, the reverse check's reference.
function mockText() {
  const root = document.querySelector("#dc-root");
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let text = "";
  while (walker.nextNode()) if (!walker.currentNode.parentElement.closest("[data-proposed]")) text += walker.currentNode.nodeValue;
  return text + [...root.querySelectorAll("input, textarea")].filter((el) => !el.closest("[data-proposed]")).map((el) => el.value).join(" ");
}

// The page is #root and each open list that one of its comboboxes controls, and each open menu that one of its menu buttons
// controls: PatternFly's Popper puts the list and the menu in document.body, outside #root, so that no card or scroll box
// clips it (#535, and the Service accounts card's kebab menus of #23). The same lookup runs in each function below.
function pageText() {
  const root = document.getElementById("root");
  const lists = [...root.querySelectorAll("[role=combobox][aria-controls], [aria-haspopup][aria-expanded=true][aria-controls]")].map((box) => document.getElementById(box.getAttribute("aria-controls"))).filter((list) => list && !root.contains(list)).map((list) => list.closest(".pf-v6-c-menu") ?? list);
  const values = [...root.querySelectorAll("input, textarea")].map((el) => el.value);
  return [root, ...lists].map((el) => el.textContent).join("") + values.join(" ");
}

function pageStrings() {
  const root = document.getElementById("root");
  const lists = [...root.querySelectorAll("[role=combobox][aria-controls], [aria-haspopup][aria-expanded=true][aria-controls]")].map((box) => document.getElementById(box.getAttribute("aria-controls"))).filter((list) => list && !root.contains(list)).map((list) => list.closest(".pf-v6-c-menu") ?? list);
  const found = new Set();
  for (const el of [root, ...lists]) {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) if (walker.currentNode.nodeValue.trim()) found.add(walker.currentNode.nodeValue.trim());
  }
  return [...found];
}

// Everything the two pages show as data, in a form that does not depend on layout. Runs in the page.
function readPage({ rootSelector, mock }) {
  const squeezeText = (text) => text.replace(/\s+/g, "");
  const root = document.querySelector(rootSelector);
  const lists = [...root.querySelectorAll("[role=combobox][aria-controls], [aria-haspopup][aria-expanded=true][aria-controls]")].map((box) => document.getElementById(box.getAttribute("aria-controls"))).filter((list) => list && !root.contains(list)).map((list) => list.closest(".pf-v6-c-menu") ?? list);
  // On the mockup's side, nothing in a data-proposed region counts.
  const built = (el) => !mock || !el.closest("[data-proposed]");
  const all = (selector) => [root, ...lists].flatMap((el) => [...el.querySelectorAll(selector)]).filter(built);
  const hidden = mock ? "[aria-hidden=true], [data-proposed]" : ".pf-v6-screen-reader, .pf-v6-u-screen-reader";
  const textOf = (el) => {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let text = "";
    while (walker.nextNode()) if (!walker.currentNode.parentElement.closest(hidden) && walker.currentNode.parentElement.localName !== "option") text += walker.currentNode.nodeValue;
    return squeezeText(text);
  };
  const values = all("input, textarea, select").map((el) => el.value);
  // The mockup opens a row's kebab menu in a row of its own under it (tr.menurow), where PatternFly appends its Dropdown to
  // the body: the menu's words are compared as text, its row is not a row of the table (MOCKUP-CONTRACT.md, #23).
  const tables = all("table").map((table) => [...table.querySelectorAll("tbody tr")].filter(built).filter((row) => !mock || !row.classList.contains("menurow"))
    .map((row) => [...row.children].filter(built).map(textOf)));
  const TONES = mock
    ? [["ok", "success"], ["warn", "warning"], ["bad", "danger"], ["info", "info"]]
    : [["pf-m-success", "success"], ["pf-m-warning", "warning"], ["pf-m-danger", "danger"], ["pf-m-info", "info"]];
  const pills = all(mock ? ".pill" : ".pf-v6-c-label").map((el) => `${(TONES.find(([cls]) => el.classList.contains(cls)) ?? [null, "none"])[1]}:${textOf(el)}`);
  const pressed = all(mock ? ".segbtn[aria-pressed=true], .chip[aria-pressed=true], .scn[aria-pressed=true]" : ".pf-v6-c-toggle-group__button.pf-m-selected").map(textOf);
  const disabled = all("button:disabled, button[aria-disabled=true]").map(textOf);
  const meters = all(mock ? "[role=meter]" : "[role=progressbar]").map((el) => el.getAttribute("aria-valuenow"));
  return { text: [root, ...lists].map(textOf).join("") + squeezeText(values.join("")), tables, pills, pressed, disabled, meters };
}

const counts = (items) => {
  const found = new Map();
  for (const item of items) found.set(item, (found.get(item) ?? 0) + 1);
  return found;
};
// What a has more of than b.
const excess = (a, b) => {
  const have = counts(b);
  return [...counts(a)].filter(([item, n]) => n > (have.get(item) ?? 0)).map(([item, n]) => `${item} (${n} against ${have.get(item) ?? 0})`);
};
const sorted = (items) => [...items].sort();

/**
 * One state of the mockup (#dc-root) against the same state of the page (#root).
 * `missing`: strings the mockup shows that the page does not. `added`: what the page says that the mockup does not,
 * unless it is PatternFly's own. `diffs`: tables, characters, pills, selection, disabled buttons and meters.
 */
export async function compareState(mockPage, realPage) {
  const text = squeeze(await realPage.evaluate(pageText));
  const strings = await mockPage.evaluate(mockStrings);
  const missing = strings.filter((s) => !text.includes(squeeze(s)));
  const reference = squeeze(await mockPage.evaluate(mockText));
  const added = (await realPage.evaluate(pageStrings)).filter((s) => !reference.includes(squeeze(s)) && !LIBRARY_TEXT.test(s));

  // includes() cannot see a short string, a count or a value in the wrong column. These can.
  const m = await mockPage.evaluate(readPage, { rootSelector: "#dc-root", mock: true });
  const r = await realPage.evaluate(readPage, { rootSelector: "#root", mock: false });
  const diffs = [];
  const characters = [...excess([...m.text], [...r.text]), ...excess([...r.text], [...m.text])];
  if (characters.length) diffs.push(`characters differ: ${characters.join(", ")}`);
  m.tables.forEach((table, t) => {
    if (JSON.stringify(table) !== JSON.stringify(r.tables[t])) diffs.push(`table ${t} differs: ${JSON.stringify(table).slice(0, 200)} against ${JSON.stringify(r.tables[t] ?? null).slice(0, 200)}`);
  });
  if (m.tables.length !== r.tables.length) diffs.push(`${m.tables.length} tables against ${r.tables.length}`);
  const pills = excess(m.pills, r.pills);
  if (pills.length) diffs.push(`pills: ${pills.join(", ")}`);
  if (JSON.stringify(sorted(m.pressed)) !== JSON.stringify(sorted(r.pressed))) diffs.push(`selected: ${sorted(m.pressed)} against ${sorted(r.pressed)}`);
  if (JSON.stringify(sorted(m.disabled)) !== JSON.stringify(sorted(r.disabled))) diffs.push(`disabled: ${sorted(m.disabled)} against ${sorted(r.disabled)}`);
  const meters = excess(m.meters, r.meters);
  if (meters.length) diffs.push(`meters: ${meters.join(", ")}`);
  return { strings: strings.length, missing, added, diffs };
}
