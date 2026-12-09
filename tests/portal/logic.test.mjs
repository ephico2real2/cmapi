#!/usr/bin/env node
// Runs Main.dc.html's logic class with no browser: scenarios, role behaviour and list paging on each instance.
// Also checks the two promises the standalone build makes: ES2019 syntax, and a dist file that is up to date.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { parse } from "acorn";
import { repoRoot } from "./views.mjs";

const portal = join(repoRoot, "mockups", "portal");
const source = readFileSync(join(portal, "Main.dc.html"), "utf8");
const script = source.slice(source.indexOf(">", source.indexOf("data-dc-script")) + 1, source.lastIndexOf("</script>"));

class DCLogic {
  constructor(props) { this.props = props || {}; this.state = {}; }
  setState(patch) { this.state = { ...this.state, ...patch }; }
}
const Component = new Function("DCLogic", `${script}\n;return Component;`)(DCLogic);
const INSTANCES = ["nonprod", "staging", "prod"];
const make = (instance, startTab = "workflow") => new Component({ instance, startTab });

let passed = 0;
function test(name, fn) {
  fn();
  passed++;
  console.log(`ok - ${name}`);
}

function walkScenario(c) {
  const seen = [];
  for (;;) {
    const { wf, wfNext } = c.renderVals();
    seen.push(wf);
    if (wf.atEnd) return seen;
    wfNext();
  }
}

function pageRows(c) {
  const v = c.renderVals();
  return { rows: v.quotas.map((q) => `${q.cluster}/${q.ns}`), page: v.qPage };
}

test("every instance opens with scenarios that run start to end", () => {
  for (const instance of INSTANCES) {
    const c = make(instance);
    const scenarios = c.renderVals().wf.scenarios;
    assert.ok(scenarios.length > 0, instance);
    for (const scenario of scenarios) {
      const pick = c.renderVals().wf.scenarios.find((s) => s.label === scenario.label);
      pick.pick();
      const steps = walkScenario(c);
      assert.ok(steps.length > 1, scenario.label);
      assert.equal(steps[0].atStart, true, scenario.label);
    }
  }
});

test("the AI agent scenario has 13 steps, acts as bot-user, and ends refused with 403", () => {
  const c = make("nonprod");
  c.renderVals().wf.scenarios.find((s) => s.label === "AI agent onboards · rnd").pick();
  const steps = walkScenario(c);
  assert.equal(steps.length, 13);
  const text = JSON.stringify(steps);
  assert.match(text, /bot-user/);
  assert.match(text, /cmapi-onboarding/);
  const last = JSON.stringify(steps[12].detail);
  assert.match(last, /403/);
  assert.match(last, /forbidden/);
});

test("only the nonprod instance offers the AI agent scenario", () => {
  const offered = (instance) => make(instance).renderVals().wf.scenarios.some((s) => /AI agent/.test(s.label));
  assert.deepEqual(INSTANCES.map(offered), [true, false, false]);
});

test("each instance's wrong-environment scenario returns 422 environment-not-served", () => {
  for (const instance of INSTANCES) {
    const c = make(instance);
    c.openScn(`wrong-${instance}`);
    assert.match(JSON.stringify(walkScenario(c)), /environment-not-served/, instance);
  }
});

test("quota paging visits every row once, in order, and comes back to the same pages", () => {
  for (const instance of INSTANCES) {
    const c = make(instance, "quotas");
    const pages = [];
    for (;;) {
      const { rows, page } = pageRows(c);
      assert.ok(rows.length > 0 && rows.length <= 50, `${instance}: page size ${rows.length}`);
      pages.push(rows);
      if (page.nextDis === "true") break;
      page.next();
    }
    assert.ok(pages.length > 1, `${instance} should need more than one page`);
    const all = pages.flat();
    assert.equal(new Set(all).size, all.length, `${instance}: a row appeared twice`);
    const total = Number(/of ([\d,]+)/.exec(pageRows(c).page.range)[1].replace(/,/g, ""));
    assert.equal(all.length, total, `${instance}: the range's total`);

    for (let i = pages.length - 2; i >= 0; i--) {
      pageRows(c).page.prev();
      assert.deepEqual(pageRows(c).rows, pages[i], `${instance}: page ${i} going back`);
    }
    assert.equal(pageRows(c).page.prevDis, "true");
  }
});

test("a letter jump opens at the first namespace with that letter", () => {
  const c = make("nonprod", "quotas");
  const letter = c.renderVals().qAz.filter((l) => l.dis !== "true" && l.dis !== true)[3];
  letter.pick();
  const first = c.renderVals().quotas[0].ns;
  assert.equal(first[0].toLowerCase(), letter.t.toLowerCase());
});

test("a namespace's lock shows the same approval count as its request (#148)", () => {
  // The Approvals tab holds how many approvals a request needs. The Requests tab repeats it as text for the requests that it lists.
  const need = new Map([...source.matchAll(/\{ id: "(req-[^"]+)", title:[^\n]*? need: (\d+),/g)].map((m) => [m[1], m[2]]));
  const listed = new Map([...source.matchAll(/\{ id: "(req-[^"]+)", cluster:[^\n]*? approval: "([^"]+)"/g)].map((m) => [m[1], m[2]]));
  const locks = [...source.matchAll(/lock: \{ id: "(req-[^"]+)",[^}]*? approval: "([^"]+)" \}/g)];
  assert.ok(locks.length > 0 && need.size > 0 && listed.size > 0, "no lock or no request found: the patterns no longer match the data");
  for (const [, id, approval] of locks) {
    assert.ok(need.has(id) || listed.has(id), `the lock names ${id}, which is on neither the Approvals tab nor the Requests tab`);
    if (need.has(id)) assert.match(approval, new RegExp(` of ${need.get(id)}$`), `the lock of ${id} against the ${need.get(id)} approvals that it needs`);
    // A lock can add where the request stands after its approval text, as in "auto: expired-namespace · awaiting prune confirmation".
    if (listed.has(id)) assert.ok(approval.startsWith(listed.get(id)), `the lock of ${id} says "${approval}", and the Requests tab says "${listed.get(id)}"`);
  }
});

test("each KPI card has the name of a KPI of docs/17-kpis.md (#175)", () => {
  const defined = new Set([...readFileSync(join(repoRoot, "docs", "17-kpis.md"), "utf8").matchAll(/^\| `[a-z0-9-]+` \| ([^|]+) \|/gm)].map((m) => m[1].trim()));
  assert.ok(defined.size >= 15, "the KPI table of docs/17 was not found");
  // docs/17 has the two percentiles of the approval turnaround as two KPIs, and a card shows them together.
  const known = (name) => defined.has(name) || (name === "Approval turnaround (p50 / p90)" && defined.has("Approval turnaround (p50)") && defined.has("Approval turnaround (p90)"));
  const cards = [...source.matchAll(/^    kpi\("([^"]+)",/gm)].map((m) => m[1]);
  assert.ok(cards.length >= 25, "the KPI cards of the mockup were not found");
  assert.deepEqual(cards.filter((name) => !known(name)), []);
});

// #537: the Policies tab's sections open and close, and Results by policy, the long list, is last, closed and paged.
const pageSlots = new Function("DCLogic", `${script}\n;return pageSlots;`)(DCLogic);
const pol = (c) => c.renderVals().pol;

test("#537 the numbered pages: every page up to 7, then the first, the last, the current page's neighbours and a gap", () => {
  assert.deepEqual(pageSlots(1, 1), [1]);
  assert.deepEqual(pageSlots(2, 4), [1, 2, 3, 4]);
  assert.deepEqual(pageSlots(7, 7), [1, 2, 3, 4, 5, 6, 7]);
  assert.deepEqual(pageSlots(1, 10), [1, 2, 3, 4, 5, 0, 10]);
  assert.deepEqual(pageSlots(4, 10), [1, 2, 3, 4, 5, 0, 10]);
  assert.deepEqual(pageSlots(5, 10), [1, 0, 4, 5, 6, 0, 10]);
  assert.deepEqual(pageSlots(7, 10), [1, 0, 6, 7, 8, 9, 10]);
  assert.deepEqual(pageSlots(10, 10), [1, 0, 6, 7, 8, 9, 10]);
  for (let last = 1; last <= 30; last++) {
    for (let page = 1; page <= last; page++) {
      const slots = pageSlots(page, last);
      assert.ok(slots.length <= 7 && slots.includes(page) && slots[0] === 1 && slots.at(-1) === last, `${page} of ${last}: ${slots}`);
    }
  }
});

test("#537 each section opens and closes and shows its count; Results by policy starts closed", () => {
  const c = make("nonprod", "policies");
  const sec = pol(c).sec;
  assert.deepEqual(Object.fromEntries(Object.entries(sec).map(([k, s]) => [k, [s.show, s.open]])),
    { clusters: [true, "true"], fails: [true, "true"], refused: [true, "true"], policies: [false, "false"] });
  assert.deepEqual([sec.clusters.count, sec.fails.count, sec.refused.count, sec.policies.count], [String(pol(c).clusters.length), String(pol(c).fails.length), String(pol(c).rejections.length), String(pol(c).policies.length)]);
  sec.policies.toggle();
  assert.equal(pol(c).sec.policies.open, "true");
  pol(c).sec.clusters.toggle();
  assert.equal(pol(c).sec.clusters.show, false);
  assert.equal(pol(c).sec.clusters.count, sec.clusters.count, "a closed section keeps its count");
});

test("#537 Results by policy: 25 a page, the numbered pages, 25, 50 or 100 a page, and page 1 again after a new cluster or page size", () => {
  const c = make("nonprod", "policies");
  const all = pol(c).policies.map((p) => p.name);
  assert.ok(all.length > 25, `the sample has more than one page of policies (${all.length})`);
  assert.deepEqual(pol(c).pageRows.map((p) => p.name), all.slice(0, 25));
  assert.equal(pol(c).pg.range, `1–25 of ${all.length}`);
  assert.deepEqual(pol(c).pg.slots.map((s) => [s.text, s.current]), [["1", "page"], ["2", null]]);
  assert.equal(pol(c).pg.prevDis, "true");
  pol(c).pg.slots[1].pick();
  assert.deepEqual(pol(c).pageRows.map((p) => p.name), all.slice(25, 50));
  assert.equal(pol(c).pg.range, `26–${Math.min(50, all.length)} of ${all.length}`);
  assert.equal(pol(c).pg.nextDis, "true");
  pol(c).pg.prev();
  assert.equal(pol(c).pg.page, 1);
  pol(c).pg.next();
  // A new cluster starts at page 1.
  pol(c).clusterOpts[1].pick();
  assert.equal(pol(c).pg.page, 1);
  pol(c).pg.next();
  assert.equal(pol(c).pg.page, 2);
  // So does a new page size. The sample has under 51 policies, so page 2 of 25 has no page 2 at 50: the state says it went back.
  pol(c).pg.sizes.find((o) => o.label === "50").pick();
  assert.equal(c.state.ppage, 1, "a new page size starts at page 1");
  assert.deepEqual([pol(c).pg.page, pol(c).pg.perPage, pol(c).pageRows.length], [1, 50, Math.min(50, all.length)]);
  assert.deepEqual(pol(c).pg.sizes.map((o) => [o.label, o.on]), [["25", "false"], ["50", "true"], ["100", "false"]]);
  pol(c).pg.sizes.find((o) => o.label === "100").pick();
  assert.equal(pol(c).pageRows.length, Math.min(100, all.length));
  assert.deepEqual(pol(c).pg.slots.map((s) => s.text), ["1"]);
});

// #840: every event name the API writes has a label, read from the API's source rather than from a copy of the list.
const pyFiles = (dir) => readdirSync(dir, { withFileTypes: true }).flatMap((e) => e.isDirectory() ? pyFiles(join(dir, e.name)) : e.name.endsWith(".py") ? [join(dir, e.name)] : []);
function eventsTheApiWrites() {
  const src = join(repoRoot, "cmapi", "src", "cmapi");
  const files = pyFiles(src).map((f) => [f, readFileSync(f, "utf8")]);
  const constants = new Map(files.flatMap(([, t]) => [...t.matchAll(/^([A-Z_]+) = "([a-z_-]+)"$/gm)].map((m) => [m[1], m[2]])));
  const lifecycle = readFileSync(join(src, "core", "lifecycle.py"), "utf8");
  const members = new Map([...lifecycle.slice(lifecycle.indexOf("class Event")).matchAll(/^    ([A-Z_]+) = "([a-z_]+)"/gm)].map((m) => [m[1], m[2]]));
  const names = new Set();
  for (const [file, text] of files) {
    for (const m of text.matchAll(/\.event\(\s*[^,()]+(?:\([^()]*\))?,\s*"([a-z_-]+)"/g)) names.add(m[1]);
    for (const m of text.matchAll(/\.event\(\s*[^,()]+(?:\([^()]*\))?,\s*([A-Z_]+)\s*,/g)) if (constants.has(m[1])) names.add(constants.get(m[1]));
    // An event row added in a session of its own (the smoke test's birth record, #1047), with a literal or a constant.
    for (const m of text.matchAll(/RequestEventRow\([^()]*?\bevent=(?:"([a-z_-]+)"|([A-Z_]+)\b)/g)) {
      if (m[1]) names.add(m[1]); else if (constants.has(m[2])) names.add(constants.get(m[2]));
    }
    // A lifecycle event is written by RequestRepo.insert or .move wherever code outside the table names it.
    if (!file.endsWith("lifecycle.py")) for (const m of text.matchAll(/\b(?:E|Event)\.([A-Z_]+)\b/g)) if (members.has(m[1])) names.add(members.get(m[1]));
  }
  return { names, members };
}
const { EVENT_LABELS: LABELS, eventView: viewOf } = new Function("DCLogic", `${script}\n;return { EVENT_LABELS, eventView };`)(DCLogic);

test("#840 every event name the API writes has a label, and the table names no event the API does not write", () => {
  const { names, members } = eventsTheApiWrites();
  assert.ok(names.size >= 45, `the patterns no longer find the API's events (${names.size})`);
  assert.ok(!names.has("plan_failed") && members.has("PLAN_FAILED"), "plan_failed is in the table and written by no code");
  const labelled = new Set(LABELS.map((e) => e[0]));
  assert.deepEqual([...names].filter((n) => !labelled.has(n)).sort(), [], "written by the API, with no label");
  assert.deepEqual([...labelled].filter((n) => !names.has(n)).sort(), [], "labelled, and written by no code");
  assert.equal(new Set(LABELS.map((e) => e[1])).size, LABELS.length, "two events share a label");
});

test("#840 every event a scenario shows has a label, and its raw name stays beside it", () => {
  for (const instance of INSTANCES) {
    const c = make(instance);
    for (const scenario of c.renderVals().wf.scenarios) {
      c.renderVals().wf.scenarios.find((s) => s.label === scenario.label).pick();
      for (const wf of walkScenario(c)) {
        for (const e of wf.events) {
          assert.ok(!/no label yet/.test(e.raw), `${scenario.label}: ${e.type}`);
          assert.ok(e.raw.includes(e.type) && e.label !== e.type, `${scenario.label}: ${e.type} shows its label and its name`);
        }
      }
    }
  }
  assert.equal(viewOf("rebuilt").label, "Rebuilt after a restore");
});

// #846, #857 (#829 item 3): the Approvals tab lists only what :approve would accept from the person signed in.
const approvalsFor = (instance, who) => { const c = make(instance, "approvals"); c.setState({ who }); return c.renderVals().apv; };
const titles = (apv) => apv.items.map((a) => a.title.split(" · ")[0]);

test("#846 approver=me: the requester, the operation starter and a viewer are not listed; each listed card's checks all pass", () => {
  assert.deepEqual(titles(approvalsFor("nonprod", "ola")), ["op-20261103-0c4f", "req-20261102-7b1e", "req-20261103-b8f2"]);
  // platform-operator requested the onboarding and started the reconcile run that rebuilt 7b1e.
  assert.deepEqual(titles(approvalsFor("nonprod", "ops")), ["req-20261103-b8f2"]);
  // ola requested 3d51 and is not in qa-leads: the API no longer lists it to her (it was listed before #846).
  assert.deepEqual(titles(approvalsFor("staging", "ola")), []);
  assert.match(approvalsFor("staging", "ola").noneHidden, /req-20261103-3d51 \(409 self-approval: you opened this request\)/);
  for (const instance of INSTANCES) {
    assert.deepEqual(titles(approvalsFor(instance, "vic")), [], `${instance}: a viewer in the group decides nothing`);
    for (const who of ["ola", "ops"]) for (const a of approvalsFor(instance, who).items) assert.ok(a.elig.every((c) => c.s === "pass"), `${instance} ${who} ${a.title}`);
  }
  assert.equal(make("staging").renderVals().tabs.find((t) => t.label === "Approvals").hasCount, false);
});

test("#840 the rebuilt request says why it needs approval again and that its first approval was lost", () => {
  const card = approvalsFor("nonprod", "ola").items.find((a) => a.isRebuilt);
  assert.ok(card, "a rebuilt card");
  assert.match(card.rb.title, /first approval was lost/);
  assert.match(card.rb.text, /lost with the database/);
  assert.match(JSON.stringify(card.reasons), /approved again by people, with no self-approval/);
  assert.match(JSON.stringify(card.rb.rows), /orders-lead, named by the commit: may not approve it/);
});

// #150: Cancel, Retry, Revert and Confirm prune on the Requests tab, by person and state.
const rowActs = (instance, who) => { const c = make(instance, "requests"); c.setState({ who }); return Object.fromEntries(c.renderVals().requests.map((r) => [r.id, r.acts.map((a) => a.label)])); };

test("#150 each request offers only what the person may do in its state", () => {
  const ola = rowActs("nonprod", "ola"), ops = rowActs("nonprod", "ops"), vic = rowActs("nonprod", "vic");
  assert.deepEqual(ola["req-20261103-81bd"], ["Cancel"], "her own pr_open request");
  assert.deepEqual(ola["req-20261102-7b1e"], [], "pending, and not hers");
  assert.deepEqual(ola["req-20261103-5a19"], [], "sync_failed: a requester holds no requests:retry");
  assert.deepEqual(ola["req-20261103-d4c8"], [], "awaiting_prune: a requester holds no operations:run");
  assert.deepEqual(ops["req-20261103-5a19"], ["Retry", "Revert"]);
  assert.deepEqual(ops["req-20261103-d4c8"], ["Confirm prune"], "apply delivery");
  assert.deepEqual(ops["req-20261103-e7d0"], [], "Argo CD delivery: the prune is confirmed in Argo CD");
  assert.deepEqual(ops["req-20261102-7b1e"], ["Cancel"], "an operator cancels another person's request");
  assert.deepEqual(ops["op-20261103-0c4f"], [], "an operation's row");
  assert.ok(Object.values(vic).every((a) => a.length === 0), "a viewer is offered nothing");
  assert.deepEqual(rowActs("prod", "ola")["req-20261103-7f3a"], [], "synced");
});

test("#150 the Workflow card says why each action is not offered", () => {
  const c = make("nonprod");
  c.setState({ who: "ola" });
  c.openScn("sync-failed", 1, "req-20261103-5a19");
  const acts = c.renderVals().wf.acts;
  assert.equal(acts.has, true);
  assert.deepEqual(acts.offers.map((o) => [o.label, o.offered]), [["Cancel", false], ["Retry", false], ["Revert", false], ["Confirm prune", false]]);
  assert.match(acts.offers[1].why, /requests:retry/);
  assert.match(acts.offers[1].why, /403 forbidden/);
  c.setState({ who: "ops" });
  assert.deepEqual(c.renderVals().wf.acts.offers.map((o) => o.offered), [false, true, true, false]);
  c.openScn("rnd-create", 0);
  assert.equal(c.renderVals().wf.acts.has, false, "no request stored yet");
});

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

test("#150 cancel: a built-in confirmation, then 200 cancelled; the mockup switch shows the API's 409 instead", () => {
  const c = make("nonprod", "requests");
  const row = () => c.renderVals().requests.find((r) => r.id === "req-20261103-81bd");
  row().acts[0].pick();
  let p = c.renderVals().reqAct;
  assert.deepEqual([p.show, p.asking, p.done, p.confirmLabel, p.keepLabel], [true, true, false, "Cancel request", "Keep request"]);
  assert.match(p.lede, /pull request #413 is closed/);
  p.confirm();
  p = c.renderVals().reqAct;
  assert.deepEqual([p.asking, p.done, p.resultTitle], [false, true, "200 OK · req-20261103-81bd · cancelled"]);
  assert.deepEqual([row().status, row().acts.length], ["cancelled", 0]);
  p.flip();
  p = c.renderVals().reqAct;
  assert.match(p.resultBody, /"code": "invalid-transition"/);
  assert.equal(row().status, "pr_open", "a refused cancel changes nothing");
  p.keep();
  assert.equal(c.renderVals().reqAct.show, false);
});

test("#150 confirm prune: the button stays off until the namespace's name is typed", () => {
  const c = make("nonprod", "requests");
  c.setState({ who: "ops" });
  c.renderVals().requests.find((r) => r.id === "req-20261103-d4c8").acts[0].pick();
  let p = c.renderVals().reqAct;
  assert.deepEqual([p.needsType, p.locked, p.confirmCls, p.tone], [true, true, "danger", "danger"]);
  p.confirm();
  assert.equal(c.renderVals().reqAct.done, false, "a locked confirm does nothing");
  p.onType({ target: { value: "search-ml-de" } });
  assert.equal(c.renderVals().reqAct.locked, true);
  c.renderVals().reqAct.onType({ target: { value: "search-ml-dev" } });
  p = c.renderVals().reqAct;
  assert.equal(p.locked, false);
  p.confirm();
  assert.match(c.renderVals().reqAct.resultBody, /prune_confirm/);
  c.renderVals().reqAct.flip();
  assert.match(c.renderVals().reqAct.resultBody, /No delete of search-ml-dev is awaiting a prune/);
});

test("#150 delete namespace: offered to a requester, not to a viewer, not on a protected or held namespace", () => {
  const view = (instance, who, qns) => { const c = make(instance, "quotas"); c.setState({ who, qns }); return [c, c.renderVals().qdel]; };
  const [c, d] = view("nonprod", "ola", "OCP_GF15/ledger-dev");
  assert.deepEqual([d.offered, d.off], [true, false]);
  d.start();
  let p = c.renderVals().qdel.panel;
  assert.deepEqual([p.show, p.confirmLabel, p.keepLabel, p.tone], [true, "Delete namespace", "Keep namespace", "danger"]);
  assert.match(JSON.stringify(p.list), /If-Match matches the ETag/);
  p.confirm();
  assert.match(c.renderVals().qdel.panel.resultTitle, /^202 Accepted · req-20261103-\w{4} · pending_approval$/);
  c.renderVals().qdel.panel.keep();
  assert.match(c.renderVals().qdel.offTitle, /^Delete requested/);
  assert.match(view("nonprod", "vic", "OCP_GF15/ledger-dev")[1].offText, /Missing permission namespaces:write/);
  assert.match(view("prod", "ola", "OCP_GF2/ledger-prod")[1].offText, /namespace-protected/);
  assert.match(view("prod", "ola", "OCP_GF1/payments-prod")[1].offText, /409 change-pending: "req-20261103-9c02 holds payments-prod"/);
});

// PR #936 review: the screens of 2026-12-03 (Admin, built for #26; Clusters and Access, proposed for #15) against the service's own files.
const service = join(repoRoot, "cmapi", "src", "cmapi");
const contract = JSON.parse(readFileSync(join(repoRoot, "cmapi", "contract", "openapi.json"), "utf8"));
const deref = (schema) => { let s = schema; while (s && s.$ref) s = contract.components.schemas[s.$ref.split("/").pop()]; return s; };
const as = (instance, who, startTab) => new Component({ instance, startTab, who });
const HOLDS = { ola: ["namespaces:write"], ops: ["namespaces:write", "operations:run"], vic: [], ada: ["namespaces:write", "operations:run", "approvals:pause"] };

test("#936 an operation is offered to a person who holds what its template needs, with the template's required parameters", () => {
  const dir = join(service, "ops", "templates");
  const templates = {};
  for (const file of readdirSync(dir).filter((f) => f.endsWith(".yaml"))) {
    const text = readFileSync(join(dir, file), "utf8");
    const name = /^name: (\S+)$/m.exec(text)[1];
    const perms = (/^permissions: \[(.*)\]$/m.exec(text) || [null, ""])[1].split(",").map((s) => s.trim()).filter(Boolean);
    const params = [...text.slice(text.indexOf("\nparameters:"), text.indexOf("\nretry:")).matchAll(/\{name: ([\w-]+),[^\n]*required: true/g)].map((m) => m[1]);
    const steps = [...text.slice(text.indexOf("\nsteps:")).matchAll(/^\s+- \{name: ([\w-]+)/gm)].map((m) => m[1]);
    templates[name] = { perms, params, steps };
  }
  for (const who of ["ola", "ops", "vic", "ada"]) {
    const c = as("nonprod", who, "admin");
    const ops = c.renderVals().ad.ops;
    assert.equal(ops.can, HOLDS[who].includes("operations:run"), who);
    if (!ops.can) continue;
    for (const chip of ops.templates) {
      const t = templates[chip.label];
      assert.ok(t, `${chip.label} is a template of the service`);
      const may = t.perms.every((p) => HOLDS[who].includes(p));
      assert.equal(chip.on, may, `${who}: ${chip.label} needs ${t.perms.join(", ") || "nothing more"}`);
      chip.pick();
      const panel = c.renderVals().ad.panel;
      assert.equal(panel.show, may, `${who}: ${chip.label} opens only when offered`);
      if (!may) { assert.match(chip.why, new RegExp(`Missing permission ${t.perms[0]}`)); continue; }
      assert.deepEqual(panel.fields.map((f) => f.label.replace(" (required)", "")), t.params, `${chip.label}: the form asks for the template's required parameters`);
      for (const p of t.perms) assert.match(panel.rows.find((r) => r.k === "Permission").v, new RegExp(p), `${chip.label} names ${p}`);
      if (t.steps.includes("pause-auto-approval")) assert.match(panel.lede, /[Pp]auses auto-approval/, `${chip.label} says it pauses auto-approval`);
      panel.keep();
    }
  }
  // The sample runs show steps their templates have, started by a person who may start them.
  for (const instance of INSTANCES) {
    const c = as(instance, "ada", "admin");
    for (const row of c.renderVals().ad.ops.rows) {
      row.cells[6].pick();
      const v = c.renderVals().ad.ops, [, template, , by] = row.cells.map((x) => x.t);
      for (const s of v.steps) assert.ok(templates[template].steps.includes(s.cells[0].t), `${template} has no step ${s.cells[0].t}`);
      if (templates[template].perms.length) assert.equal(by, "ada", `${template} was started by a person who holds ${templates[template].perms}`);
    }
  }
});

test("#936 the adoption lists show only to a holder of namespaces:write", () => {
  for (const who of ["ola", "ops", "vic", "ada"]) {
    const adopt = as("nonprod", who, "clusters").renderVals().cl.adopt, may = HOLDS[who].includes("namespaces:write");
    assert.equal(adopt.forbidden, !may, who);
    assert.equal(adopt.candidates.length > 0, may, `${who}: the candidates`);
    assert.equal(adopt.hasSkipped, may, `${who}: the skipped`);
    if (!may) assert.match(adopt.forbiddenText, /Missing permission namespaces:write/);
  }
});

test("#936 a cluster's watches, its plugins and a subject's grants have the values the API gives", () => {
  const health = deref(contract.paths["/api/v1/clusters/{cluster_id}/health"].get.responses["200"].content["application/json"].schema);
  const states = deref(deref(health.properties.watches).items).properties.state.enum;
  for (const instance of INSTANCES) {
    const c = as(instance, "ops", "clusters");
    for (const row of c.renderVals().cl.rows) {
      row.cells[8].pick();
      for (const w of c.renderVals().cl.watches) assert.ok(states.includes(w.cells[1].t), `${row.cells[0].t}: a watch is ${w.cells[1].t}, and the API's states are ${states}`);
    }
  }
  const samples = JSON.parse(readFileSync(join(service, "contract", "samples.json"), "utf8")).operations;
  const plugins = samples.admin_plugins.response.body.items;
  const shown = as("nonprod", "ola", "admin").renderVals().ad.plugins.map((p) => [p.cells[0].t, p.cells[2].t === "core"]);
  assert.deepEqual(shown, plugins.map((p) => [p.name, p.core]), "the plugins are the API's");
  const candidate = Object.keys(samples.adoption_candidates.response.body.items[0]);
  for (const invented of ["team", "findings"]) assert.ok(!candidate.includes(invented));
  assert.doesNotMatch(source.slice(source.indexOf('aria-label="Adoption candidates"'), source.indexOf('aria-label="Adoption candidates"') + 200), /<th>Team<\/th>|Findings when last planned/, "a candidate has no team and no findings");
  const via = samples.identity_read_user_bindings.response.body.items.find((i) => i.path === "scc-rbac" && i.namespace === null).via;
  assert.match(via, /^ClusterRoleBinding\/\//);
  const c = as("nonprod", "ola", "access");
  c.setState({ asel: { kind: "User", name: "pdoe" } });
  const reached = c.renderVals().ac.grants.map((g) => g.cells[5].t).filter((v) => v.startsWith("ClusterRoleBinding/"));
  assert.ok(reached.length > 0 && reached.every((v) => v.startsWith("ClusterRoleBinding//")), `via reads ${reached}`);
});

// #986, the owner's decision 29: the live reads say who has what and pass no judgement on an object cmapi did not create.
test("#986 a binding reads with who made it and no finding, in the API's samples, the Access tab and the namespace detail", () => {
  const samples = JSON.parse(readFileSync(join(service, "contract", "samples.json"), "utf8")).operations;
  for (const op of ["rbac_read_list_rolebindings", "rbac_read_list_clusterrolebindings"]) {
    for (const item of samples[op].response.body.items) assert.deepEqual(["findings", "exception"].filter((k) => k in item), [], op);
  }
  const unmarked = (rows, cols, where) => {
    assert.ok(rows.length > 0, where);
    for (const r of rows) assert.ok(r.cells.length === cols && r.cells.every((x) => !x.pill), `${where}: ${r.cells.map((x) => x.t)}`);
  };
  const access = as("nonprod", "ola", "access");
  access.setState({ aview: "clusterrolebindings" });
  const ac = access.renderVals().ac;
  assert.deepEqual(ac.cols, ["ClusterRoleBinding", "ClusterRole", "Subjects", "Managed by"]);
  unmarked(ac.rows, 4, "ClusterRoleBindings");
  const direct = ac.rows.find((r) => r.cells[2].t === "User pdoe");
  assert.deepEqual(direct.cells.map((x) => x.t), ["pdoe-admin", "admin", "User pdoe", "not cmapi"], "a User bound directly is listed, not judged");
  access.setState({ aview: "sccs" });
  unmarked(access.renderVals().ac.rows, 7, "SCCs");
  const detail = as("nonprod", "ola", "quotas");
  detail.setState({ qns: "OCP_GF15/payments-dev" });
  const rbs = detail.renderVals().nx.rbs;
  unmarked(rbs, 4, "the namespace's role bindings");
  assert.ok(rbs.some((r) => r.cells[3].t === "not cmapi"), "a binding made by hand says who made it, and nothing more");
  const table = source.slice(source.indexOf('aria-label="Role bindings"'), source.indexOf("</thead>", source.indexOf('aria-label="Role bindings"')));
  assert.equal((table.match(/<th>/g) || []).length, 4, "the role bindings table has no Findings column");
  assert.doesNotMatch(table, /Findings/);
});

// #968: GET /api/v1/clusters carries each cluster's delivery mode, from configuration; a cluster that does not answer shows it too.
test("#968 a cluster's Delivery is its ClusterView's delivery.mode, one of the API's modes, in the list and on its card", () => {
  assert.ok(contract.components.schemas.ClusterView.required.includes("delivery"));
  const modes = contract.components.schemas.ClusterDelivery.properties.mode.enum;
  let down = 0;
  for (const instance of INSTANCES) {
    const c = as(instance, "ops", "clusters");
    for (const row of c.renderVals().cl.rows) {
      const [id, , status, , mode] = row.cells.map((x) => x.t);
      assert.ok(modes.includes(mode), `${id}: ${mode} is not one of ${modes}`);
      row.cells[8].pick();
      assert.equal(c.renderVals().cl.sync.mode, mode, `${id}: the Delivery card names the list's mode`);
      if (!status.startsWith("connected")) down++;
    }
  }
  assert.ok(down > 0, "an unreachable cluster is among them");
});

// WCAG 2.2, 2.5.3 Label in Name, and the W3C's best practice that the name starts with the visible words: "Open in Quotas:
// payments-dev", never "Open payments-dev in Quotas" (axe label-content-name-mismatch).
test("2.5.3 each row button of the Clusters and Access tabs is named by its visible words first", () => {
  for (const instance of INSTANCES) {
    const c = as(instance, "ops", "clusters"), buttons = [];
    for (const row of c.renderVals().cl.rows) {
      row.cells[8].pick();
      const cl = c.renderVals().cl;
      buttons.push(...[...cl.rows, ...cl.ns.rows].flatMap((r) => r.cells.filter((x) => x.btn)));
    }
    const a = as(instance, "ops", "access");
    for (const view of ["users", "groups"]) {
      a.setState({ aview: view });
      buttons.push(...a.renderVals().ac.rows.flatMap((r) => r.cells.filter((x) => x.btn)));
    }
    assert.ok(buttons.some((b) => b.t === "Open in Quotas") && buttons.some((b) => b.t === "Show grants"), instance);
    assert.deepEqual(buttons.filter((b) => !b.aria.startsWith(b.t)).map((b) => `${b.t} → ${b.aria}`), [], instance);
  }
});

test("the standalone runtime parses as ES2019", () => {
  parse(readFileSync(join(portal, "runtime", "dc-lite.js"), "utf8"), { ecmaVersion: 2019 });
});

test("dist/portal.html is built from the current sources", () => {
  execFileSync("node", [join(repoRoot, "scripts", "build-portal.mjs"), "--check"], { stdio: "pipe" });
});

console.log(`${passed} passed`);
