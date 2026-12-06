#!/usr/bin/env node
// Proves the page against the mockup (mockups/portal/dist/portal.html): every string the mockup shows is on the page,
// at every view and after every step of the same walk. Then axe and layout checks on each tab. What each state compares is
// in tests/parity-read.mjs; a region of the mockup marked data-proposed is mockup only, not built, and is left out (#879).
// PatternFly replaces the look, so screenshots go to test-output/ for people to read and are never diffed.
import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { AxeBuilder } from "@axe-core/playwright";
import { chromium } from "playwright";
import { distPage, serve, TABS } from "../../tests/portal/views.mjs";
import { walkAdmin } from "./parity-admin.mjs";
import { compareState } from "./parity-read.mjs";

const app = join(dirname(fileURLToPath(import.meta.url)), "..");
const out = join(app, "test-output");
mkdirSync(out, { recursive: true });

const server = await serve(join(app, "dist-demo"));
// PW_CHANNEL=chrome runs in the installed Chrome, and PW_HEADED=1 shows the window.
const browser = await chromium.launch({ channel: process.env.PW_CHANNEL, headless: !process.env.PW_HEADED });
const open = async (url, ready) => {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const page = await context.newPage();
  const errors = [];
  page.on("console", (m) => { if (m.type() === "error" && !/ERR_FAILED|ERR_INTERNET|net::/.test(m.text())) errors.push(`${m.text()} (${m.location().url})`); });
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(url);
  await page.waitForSelector(ready);
  return { page, errors };
};
const mock = await open(pathToFileURL(distPage).href, "nav.tabs");
const real = await open(`http://127.0.0.1:${server.port}/index.html`, "[role=tablist]");

const settle = (page) => page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 20)));
const results = [];
async function compare(name) {
  await settle(mock.page);
  await settle(real.page);
  results.push({ name, ...await compareState(mock.page, real.page) });
}

const both = async (action) => {
  await action(mock.page, "mock");
  await action(real.page, "real");
};
const press = (name) => both((page) => page.getByRole("button", { name }).first().click());

const tab = (label) => both((page, which) => (which === "mock"
  ? page.locator("nav.tabs").getByRole("button", { name: new RegExp(`^${label}`) }).click()
  : page.getByRole("tab", { name: new RegExp(`^${label}`) }).click()));
const instance = (name) => both((page, which) => (which === "mock"
  ? page.locator(".instbar").getByRole("button", { name: new RegExp(`^${name}`) }).click()
  : page.getByRole("group", { name: "Instance" }).getByRole("button", { name: new RegExp(`^${name}`) }).click()));
const typeInto = (selector, text) => both(async (page) => {
  await page.locator(selector).first().click();
  await page.keyboard.type(text);
});

// The tabs of the mockup that the page builds: TABS, and Clusters, Access and Admin of the round of 2026-12-03 (#15, #26).
const BUILT_TABS = [...Object.values(TABS), "Clusters", "Access", "Admin"];
for (const name of ["nonprod", "staging", "prod"]) {
  await instance(name);
  for (const label of BUILT_TABS) {
    await tab(label);
    await compare(`${name} ${label}`);
  }
}

await instance("nonprod");
await tab("Workflow");
const scenarios = await mock.page.locator(".scenarios .scn b").allInnerTexts();
for (const scenario of scenarios) {
  await press(new RegExp(`^${scenario.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`));
  await compare(`workflow ${scenario} start`);
  let step = 1;
  while (await mock.page.locator(".controls .btn.primary").isEnabled()) {
    await press("Next step");
    await compare(`workflow ${scenario} step ${++step}`);
    assert.equal(await real.page.getByRole("button", { name: "Next step" }).isEnabled() || !(await mock.page.locator(".controls .btn.primary").isEnabled()), true, "Next step enabled state");
  }
}

await tab("Quotas");
await press(/^Next/);
await compare("quotas next");
await press(/^Next/);
await press(/Previous/);
await compare("quotas previous");
await typeInto("#q-search", "pay");
await compare("quotas type-ahead");
await press("Show all matches");
await compare("quotas all matches");
await press(/^matching/);
await both((page) => page.locator("table tbody tr button").nth(1).click());
await compare("quotas row");
await both((page) => page.getByRole("group", { name: "New size" }).getByRole("button").last().click());
await compare("quotas custom size");
await press("Plan change");
await compare("quotas planned");
await press("Submit change");
await compare("quotas submitted");
await press("Export CSV");
await compare("quotas export");

await tab("New namespace");
await both(async (page) => { await page.locator("#ns-team").fill("risk"); });
await compare("new team");
assert.equal(await real.page.locator("#ns-name").inputValue(), "risk-rnd", "the name follows the team");
await both((page) => page.getByRole("group", { name: "Tier" }).getByRole("button").last().click());
await compare("new tier");
await press("Dry run");
await compare("new dry run");
await press("Submit request");
await compare("new submitted");

await tab("Approvals");
await press(/^Approve$/);
await compare("approvals approved");
await press(/^Reject$/);
await compare("approvals rejecting");
await both((page) => page.locator("textarea").first().fill("no room"));
await press("Confirm reject");
await compare("approvals rejected");

await tab("Expiration");
await both((page) => page.getByRole("group", { name: "Action" }).getByRole("button").nth(1).click());
await press(/^Extend/);
await compare("expiration submitted");

// States a person reaches that the walk above never shows.
const permanent = (page, which) => (which === "mock"
  ? page.locator(".attn").getByRole("button", { name: /^Permanent/ }).click()
  : page.getByRole("group", { name: "State", exact: true }).getByRole("button", { name: /^Permanent/ }).click());
await both(permanent);
await both((page) => page.locator("table tbody tr button").nth(1).click());
await compare("expiration set a date");
await both((page) => page.locator("#exp-until").fill("2026-12-25"));
await compare("expiration date chosen");

await tab("Requests");
await both((page) => page.getByRole("button", { name: "Open at current step" }).first().click());
await compare("workflow banner");
await press("Next step");
await compare("workflow past the position");
await press("Back to current step");
await compare("workflow back to the position");

await tab("Quotas");
await both((page, which) => (which === "mock"
  ? page.locator(".attn").getByRole("button", { name: /^Recommendation/ }).click()
  : page.getByRole("group", { name: "Needs attention", exact: true }).getByRole("button", { name: /^Recommendation/ }).click()));
await both((page) => page.locator("table tbody tr button").nth(1).click());
await compare("quotas recommendation");
// The recommendation's Apply replaces "Use this size" (the owner's decision 24, answer 2).
await press(/^Apply$/);
await compare("quotas recommendation apply asked");
await press(/^Cancel$/);
await press("Export CSV");
await compare("quotas export open");
await press(/^Close$/);
await compare("quotas export closed");

await instance("prod");
await tab("Quotas");
await both((page, which) => (which === "mock"
  ? page.locator(".attn").getByRole("button", { name: /^Open request/ }).click()
  : page.getByRole("group", { name: "Needs attention", exact: true }).getByRole("button", { name: /^Open request/ }).click()));
await both((page) => page.locator("table tbody tr button").first().click());
await compare("quotas locked");
await press("Open at current step");
await compare("quotas locked opened");
await instance("nonprod");

// #23 and #24: the Service accounts card of payments-dev on OCP_GF15, the mockup's namespace with each kind of ServiceAccount
// (the platform's, one made by hand, two of cmapi's): every action of the card, its check, its answer and its refusal.
await tab("Quotas");
await typeInto("#q-search", "payments-dev");
await both(async (page) => { await page.keyboard.press("ArrowDown"); await page.keyboard.press("Enter"); });
await compare("service accounts list");
await press("Actions for payments-deployer");
await compare("service accounts menu");
const menuItem = (name) => both((page) => page.getByRole("menuitem", { name }).click());
await menuItem(/^Add role grant/);
await compare("service accounts grant form");
await press("Check (dry run)");
await compare("service accounts grant empty");
await both((page) => page.locator("#sa-role").fill("cluster-admin"));
await press("Check (dry run)");
await compare("service accounts grant not on the allowlist");
await both((page) => page.locator("#sa-role").fill("admin"));
await compare("service accounts grant changed");
await press("Check (dry run)");
await compare("service accounts grant admin checked");
await press("Submit request");
await compare("service accounts grant sent");
await press(/^Mockup only: show the 409/);
await compare("service accounts grant refused");
await press(/^Close$/);
await press("Actions for payments-deployer");
await menuItem(/^Add role grant/);
await both((page) => page.getByRole("group", { name: "Kind of role" }).getByRole("button", { name: /^Role/ }).click());
await both((page) => page.locator("#sa-role").fill("rbac-manager"));
await press("Check (dry run)");
await compare("service accounts role unsafe");
await press("Cancel");
await press("Actions for payments-batch");
await menuItem(/^Add SCC grant/);
await both((page) => page.locator("#sa-scc").fill("anyuid"));
await press("Check (dry run)");
await compare("service accounts scc checked");
await press("Submit request");
await compare("service accounts scc sent");
await press(/^Close$/);
await press("Remove ClusterRole edit from payments-deployer");
await compare("service accounts remove grant");
await press("Remove grant");
await compare("service accounts grant removed");
await press(/^Mockup only: show the 412/);
await compare("service accounts removal refused");
await press(/^Close$/);
await press("Remove SCC nonroot-v2 from payments-batch");
await compare("service accounts remove scc");
await press("Keep grant");
await press("Actions for payments-batch");
await menuItem(/^Delete service account/);
await compare("service accounts delete");
await press("Delete service account");
await compare("service accounts deleted");
await press(/^Close$/);
await press("Actions for payments-deployer");
await menuItem(/^Issue token/);
await compare("service accounts token");
await both((page) => page.getByRole("group", { name: "Lifetime" }).getByRole("button", { name: /^8 hours/ }).click());
await both((page) => page.locator("#sa-aud").fill("vault, vault"));
await press("Issue token");
await compare("service accounts token refused");
await press(/^Close$/);
await press("Actions for payments-deployer");
await menuItem(/^Issue token/);
await press("Issue token");
await compare("service accounts token issued");
await press("Done · discard the token");
await press("Create service account");
await compare("service accounts create");
await press("Check (dry run)");
await compare("service accounts create not run");
await both((page) => page.locator("#sa-name").fill("payments-ci"));
await press("Check (dry run)");
await compare("service accounts create checked");
await press("Submit request");
await compare("service accounts create sent");
await press(/^Close$/);

// #537: the Policies sections open and close, and Results by policy, closed at first, pages its rows.
await tab("Policies");
await press(/^Results by policy/);
await compare("policies results open");
await press("Page 2");
await compare("policies page 2");
await both((page) => page.getByRole("group", { name: "Per page" }).getByRole("button", { name: "50", exact: true }).click());
await compare("policies 50 a page");
await both((page) => page.getByRole("group", { name: "Cluster" }).getByRole("button").nth(1).click());
await compare("policies a cluster");
// The Policies section's toggle, in the page's main region: the mockup's proposed Clusters tab button (#15) also starts "Clusters".
await both((page) => page.locator("main").getByRole("button", { name: /^Clusters/ }).first().click());
await compare("policies clusters closed");

// #150, #840: the event names table, the actions with their confirmation steps and answers, and the person switch.
const who = (name) => both((page, which) => (which === "mock" ? page.locator(".instbar") : page).getByRole("group", { name: "Signed in as" })
  .getByRole("button", { name: new RegExp(`^${name}`) }).click());
const has = async (name) => (await mock.page.getByRole("button", { name }).count()) > 0;
await instance("nonprod");
await tab("Workflow");
await press(/^Event names/);
await compare("workflow event names open");
await tab("Requests");
await press(/^Cancel req-/);
await compare("requests cancel asked");
await press("Cancel request");
await compare("requests cancelled");
await press(/^Mockup only: show the/);
await compare("requests cancel refused");
await press(/^Close$/);
await compare("requests cancel closed");
await who("platform-operator");
await compare("requests as the operator");
for (const action of ["Retry", "Revert"]) {
  if (!await has(new RegExp(`^${action} req-`))) continue;
  await press(new RegExp(`^${action} req-`));
  await compare(`requests ${action} asked`);
  await press(action === "Retry" ? /^Retry$/ : "Revert request");
  await compare(`requests ${action} answered`);
  await press(/^Close$/);
}
await tab("Workflow");
await press(/^Delete → prune confirm/);
while (!await has(/^Confirm prune req-/) && await mock.page.locator(".controls .btn.primary").isEnabled()) await press("Next step");
assert.ok(await has(/^Confirm prune req-/), "the delete-prune scenario reaches a step where the operator confirms the prune");
await press(/^Confirm prune req-/);
await compare("workflow prune asked");
assert.equal(await real.page.getByRole("button", { name: "Confirm prune", exact: true }).isDisabled(), true, "Confirm prune is off until the name is typed");
await both((page) => page.getByLabel(/^Type .+ to confirm$/).fill("x"));
await compare("workflow prune mistyped");
const pruned = (await mock.page.getByLabel(/^Type .+ to confirm$/).getAttribute("id")) && /^Type (.+) to confirm$/.exec(await mock.page.locator("label", { hasText: /^Type .+ to confirm$/ }).innerText())[1];
await both((page) => page.getByLabel(/^Type .+ to confirm$/).fill(pruned));
await compare("workflow prune typed");
await press(/^Confirm prune$/);
await compare("workflow prune confirmed");
await tab("Quotas");
await both((page) => page.locator("table tbody tr button").first().click());
await press(/^Delete namespace$/);
await compare("quotas delete asked");
await press(/^Delete namespace$/);
await compare("quotas delete requested");
await press(/^Close$/);
await compare("quotas delete closed");
await who("vic");
await compare("quotas as the viewer");
await tab("Approvals");
await compare("approvals as the viewer");
await who("ola");
await compare("approvals as ola");

// The round of #936 (#15, #22, #26, #27, #29, #481): the Quotas detail's cards and the tier catalog, then the Capacity tab's,
// each action with its confirmation, its check, its answer and its refusal.
const label = (text, value) => both((page) => page.getByLabel(text, { exact: true }).fill(value));
await tab("Quotas");
await typeInto("#q-search", "payments-dev");
await both(async (page) => { await page.keyboard.press("ArrowDown"); await page.keyboard.press("Enter"); });
await compare("round detail");
await press(/^Apply$/);
await compare("round apply asked");
await press("Check (dry run)");
await compare("round apply checked");
await press("Apply recommendation");
await compare("round apply sent");
await press(/^Mockup only: show the 409/);
await compare("round apply refused");
await press(/^Close$/);
await compare("round apply closed");
await typeInto("#q-search", "ledger-rnd");
await both(async (page) => { await page.keyboard.press("ArrowDown"); await page.keyboard.press("Enter"); });
await compare("round drift");
if (await has(/^Dismiss$/)) {
  await press(/^Dismiss$/);
  await compare("round dismiss asked");
  await label("Reason (required)", "Month-end batch");
  await label("Dismissed until (required)", "2026-12-01");
  await compare("round dismiss filled");
  await press("Dismiss recommendation");
  await compare("round dismiss sent");
  await press(/^Close$/);
}
await press("Change some limits");
await compare("round limits asked");
await press("Check (dry run)");
await compare("round limits empty");
await label("limitRange.container.max.cpu", "6");
await press("Check (dry run)");
await compare("round limits refused");
await press(/^Mockup only: show a custom namespace's plan/);
await compare("round limits custom plan");
await press("Change limits");
await compare("round limits sent");
await press(/^Close$/);
await press("Set every limit");
await compare("round limits put asked");
await press(/^Cancel$/);
await both((page, which) => (which === "mock" ? page.locator(".seg[aria-label=Tier]") : page.getByRole("group", { name: "Catalog tier" })).getByRole("button", { name: /^small/ }).click());
await compare("round tier small");
await both((page, which) => (which === "mock" ? page.locator(".attn").filter({ hasText: "Its namespaces" }) : page.getByRole("group", { name: "Its namespaces" })).getByRole("button", { name: /^Outdated/ }).click());
await compare("round tier outdated");
await who("platform-operator");
await compare("round tier as the operator");
if (await has(/^Re-render \d+ outdated$/)) {
  await press(/^Re-render \d+ outdated$/);
  await compare("round tier rerender asked");
  await press("Start the operation");
  await compare("round tier rerender started");
  await press(/^Close$/);
}
await tab("Capacity");
await compare("round capacity");
await press(/^Check$/);
await compare("round capacity checked");
await press(/^Rebalance reports$/);
await compare("round capacity rebalance");
await both((page, which) => (which === "mock" ? page.locator(".attn").filter({ hasText: "Verdict" }) : page.getByRole("group", { name: "Verdict" })).getByRole("button", { name: /^waste/ }).click());
await compare("round capacity waste");
await press("Run sweep now");
await compare("round capacity sweep asked");
await both((page) => page.getByRole("group", { name: /usage sweep now\?$/ }).getByRole("button", { name: "Run sweep now" }).click());
await compare("round capacity sweep queued");
await press(/^Close$/);
await who("ola");
await compare("round capacity as ola");

// #15, #21, #26: the Clusters and Access tabs on each instance; each cluster opened; each confirmation asked, answered and refused;
// the namespace search; each kind of the Access tab, a subject's grants, the directory, an unreachable cluster; and the off reasons.
for (const name of ["nonprod", "staging", "prod"]) {
  await instance(name);
  for (const label of ["Clusters", "Access"]) {
    await tab(label);
    await compare(`${name} ${label}`);
  }
}
await instance("nonprod");
await tab("Clusters");
for (const id of (await mock.page.locator('table[aria-label="Clusters"] tbody tr td:first-child').allInnerTexts()).slice(1)) {
  await press(`Open ${id}`);
  await compare(`clusters ${id}`);
}
await press("Open OCP_GF6");
// Probe, the snapshot run and the scan are an operator's (operations:run, adoption:write).
await who("platform-operator");
const inGroup = (group, name) => both((page) => page.getByRole("group", { name: group }).getByRole("button", { name, exact: true }).click());
await press("Probe now");
await compare("clusters probe asked");
await inGroup(/^Probe OCP_GF6/, "Probe");
await compare("clusters probed");
await press(/^Mockup only: show the 429/);
await compare("clusters probe refused");
await press(/^Close$/);
await press("Run snapshot now");
await compare("clusters snapshot asked");
await inGroup(/^Take a capacity snapshot/, "Run snapshot now");
await compare("clusters snapshot queued");
await press(/^Close$/);
await press("Scan for adoption");
await compare("clusters scan asked");
await press("Check (dry run)");
await compare("clusters scan checked");
await both((page) => page.getByLabel("Justification (required to open the requests)").fill("Bring the platform's namespaces under cmapi"));
await compare("clusters scan justified");
await inGroup(/^Scan OCP_GF6/, "Open adoption requests");
await compare("clusters scan opened");
await press(/^Mockup only: show the 503/);
await compare("clusters scan refused");
await press(/^Close$/);
await both((page) => page.getByLabel("Find a namespace or team on this cluster").fill("pay"));
await compare("clusters namespaces search");
await both((page) => page.getByLabel("Find a namespace or team on this cluster").fill("zzz"));
await compare("clusters namespaces none");
await who("vic");
await compare("clusters as the viewer");
await who("ola");
await compare("clusters as ola");
await tab("Access");
for (const kind of ["ClusterRoles", "ClusterRoleBindings", "SCCs", "Groups", "Users"]) {
  await inGroup("What to list", kind);
  await compare(`access ${kind}`);
}
await press("Show grants: user pdoe");
await compare("access grants of pdoe");
await press(/^Close$/);
await both((page) => page.getByLabel("Filter by name").fill("zz"));
await compare("access no match");
await both((page) => page.getByLabel("Filter by name").fill(""));
await both((page) => page.locator("#ac-dir").fill("pd"));
await compare("access directory found");
await both((page) => page.getByRole("list", { name: "People found" }).getByRole("button", { name: "pdoe" }).click());
await compare("access directory picked");
await press("Show pdoe's grants on OCP_GF6");
await compare("access directory grants");
await both((page) => page.locator("#ac-dir").fill("orders-lead"));
await both((page) => page.getByRole("list", { name: "People found" }).getByRole("button", { name: "orders-lead" }).click());
await compare("access directory no user");
await both((page) => page.locator("#ac-dir").fill("qq"));
await compare("access directory none");
await both((page) => page.getByRole("group", { name: "Cluster", exact: true }).getByRole("button", { name: "OCP_GF7" }).click());
await compare("access unreachable");
await who("platform-operator");
await compare("access as the operator");
await who("ola");
// #26, #27: the Admin tab, the KPIs tab's Reports card and the Policies tab's bundle card.
await walkAdmin({ both, press, tab, instance, who, compare, mock, real });

// Each failure here is one string the mockup shows that the page does not.
const failing = results.filter((r) => r.missing.length);
const unique = [...new Set(failing.flatMap((r) => r.missing))];
writeFileSync(join(out, "parity.json"), JSON.stringify(results, null, 1));
console.log(`content parity: ${results.length} states, ${results.reduce((n, r) => n + r.strings, 0)} strings compared, ${failing.length} states with a missing string`);
for (const s of unique.slice(0, 40)) console.log(`  missing: ${s.slice(0, 140)}`);
const differing = results.filter((r) => r.diffs.length);
console.log(`structure: ${differing.length} states differ`);
for (const r of differing.slice(0, 20)) console.log(`  ${r.name}: ${r.diffs.join(" | ").slice(0, 400)}`);
const invented = [...new Set(results.flatMap((r) => r.added))];
console.log(`added by the page: ${invented.length}`);
for (const s of invented.slice(0, 40)) console.log(`  added: ${s.slice(0, 140)}`);

const page = real.page;
const findings = [];
const tabs = BUILT_TABS;
for (const width of [1440, 820, 390]) {
  await page.setViewportSize({ width, height: 1000 });
  for (const label of tabs) {
    const target = page.getByRole("tab", { name: new RegExp(`^${label}`) });
    await target.click();
    await settle(page);
    const layout = await page.evaluate(() => {
      const main = document.querySelector("main")?.parentElement ?? document.documentElement;
      const doc = document.documentElement;
      return { doc: doc.scrollWidth - doc.clientWidth, main: main.scrollWidth - main.clientWidth, leftover: /\{\{|undefined|NaN/.test(document.getElementById("root").textContent) };
    });
    if (layout.doc > 0 || layout.main > 0) findings.push(`${label} at ${width}: scrolls sideways by ${Math.max(layout.doc, layout.main)}px`);
    if (layout.leftover) findings.push(`${label} at ${width}: a leftover placeholder`);
    await page.screenshot({ path: join(out, `${label.replace(/\s+/g, "-").toLowerCase()}-${width}.png`) });
    if (width !== 820) {
      const scan = await new AxeBuilder({ page }).analyze();
      for (const v of scan.violations) {
        if (v.impact === "serious" || v.impact === "critical") findings.push(`${label} at ${width}: axe ${v.impact} ${v.id} (${v.nodes.length}): ${v.nodes[0].target}`);
      }
    }
  }
}
console.log(findings.length ? `findings:\n  ${[...new Set(findings)].join("\n  ")}` : "ok - layout at 1440, 820, 390 and axe on every tab");

await browser.close();
server.close();
const errors = [...new Set(real.errors)];
if (errors.length) console.log(`console errors:\n  ${errors.slice(0, 15).map((e) => e.slice(0, 220)).join("\n  ")}`);
assert.deepEqual(unique, [], "every string the mockup shows is on the page");
assert.deepEqual(differing.map((r) => r.name), [], "tables, characters, pills, selection, disabled buttons and meters match");
assert.deepEqual(invented, [], "the page says nothing the mockup does not");
assert.deepEqual(findings, [], "layout and accessibility");
assert.deepEqual(errors, [], "console errors");
console.log("ok - parity, layout, accessibility, console");
