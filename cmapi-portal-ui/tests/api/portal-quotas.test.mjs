#!/usr/bin/env node
// The Quotas and Capacity rounds of PR #936 on the API (#15, #22, #26, #27, #29, #481), against the built portal (dist/), the
// stand-in issuer and the stand-in API (standin.mjs with standin-quotas.mjs). Stage: built-mocked. It proves what the browser
// does with the API's answers; it does not prove the real service, Keycloak or CRC. Each expectation is written from the
// mockup's words (mockups/portal/Main.dc.html, nsExtras(), tiersView(), capExtras()) and the API's contract, not from the
// page's code. PW_CHANNEL=chrome runs it in the installed Chrome; CHECK=Q-A,C- runs the checks whose names start with either.
import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { axeAtRest } from "../axe-at-rest.mjs";
import { withoutProposed } from "../proposed.mjs";
import { capacityFleet, policyFleet, REFERENCE_KEYS, rejectionsFrom, SA_ALLOW, SA_ROLES, SAMPLES, servePortal, startApi, startIssuer, USERS } from "./standin.mjs";
import { KIND_OF, quotasRoundState, ridOf } from "./standin-quotas.mjs";
import { adminState } from "./standin-admin.mjs";

const app = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const out = join(app, "test-output", "api-quotas");
mkdirSync(out, { recursive: true });
const shots = process.env.SHOTS ? join(app, "..", process.env.SHOTS) : null;
if (shots) mkdirSync(shots, { recursive: true });

let portal;
const issuer = await startIssuer({ redirectUris: () => [portal.page] });
const api = await startApi({ issuer, portalOrigin: () => portal.origin });
const CONFIG = { apiUrl: api.url, issuer: issuer.url, clientId: "cmapi-portal", audience: "cmapi-nonprod", instance: "nonprod", displayName: "Non-production", environments: ["rnd", "dev"],
  otherInstances: {} };
portal = await servePortal(join(app, "dist"), () => CONFIG);
const browser = await chromium.launch({ channel: process.env.PW_CHANNEL, headless: !process.env.PW_HEADED });
let expectedStatus = [];

// ---- the fixture: four namespaces with what each card needs, written from the contract's types (QuotaRow).
const BASE = SAMPLES.operations.quotas_quotas.response.body.items[0];
const TIERS = SAMPLES.operations.tiers_tiers.response.body;
const hashOf = (env, tier) => TIERS.environments.dev.tiers.find((t) => t.name === tier)?.hash ?? null;
const REASON = SAMPLES.operations.capacity_namespace_analysis.response.body.headline.reason;
const row = (name, { env = "dev", tier = "small", verdict = "right-sized", resources = ["cpu"], openRequest = null, outdated = false, team = "payments", cpu = ["4", "8"], memory = ["6Gi", "16Gi"] } = {}) => ({
  ...BASE, name, clusterId: "CRC", env, tier, team, cpu, memory, pods: ["10", "50"], openRequest, verdict, verdictKind: KIND_OF[verdict], verdictResources: resources,
  verdictReason: verdict === "requests-oversized" ? REASON : `${name}: ${verdict}`, verdictDay: "2026-12-04", tierHash: outdated ? "0ld0ld0ld0ld" : hashOf(env, tier), tierOutdated: outdated, used: 0.5
});
const PAY = row("payments-dev", { verdict: "requests-oversized", resources: ["cpu", "memory"], outdated: true });
const LEDGER = row("ledger-dev", { tier: "custom", verdict: "quota-tight", resources: ["memory"], cpu: ["15", "16"], memory: ["30Gi", "32Gi"] });
const AUDIT = row("audit-dev", { verdict: "idle", outdated: true });
const HELD = row("held-dev", { verdict: "quota-oversized", openRequest: "req-20261204-0021" });
const QUOTAS = [AUDIT, HELD, LEDGER, PAY];
// rnd offers the same tiers as dev here, with its own hashes, so the catalog has two environments to show.
const TWO_ENVS = { ...TIERS, environments: { ...TIERS.environments, rnd: { ...TIERS.environments.dev, tiers: TIERS.environments.dev.tiers.map((t) => ({ ...t, hash: `r${t.hash.slice(1)}` })) } } };

/** A new browser profile and a stand-in reset to the fixture. */
async function fresh({ user = "requester", width = 1440, quotas = QUOTAS, tiers = TWO_ENVS, capacity = capacityFleet() } = {}) {
  issuer.state.user = user && USERS[user];
  issuer.state.sessions = true;
  issuer.state.lifetime = 300;
  Object.assign(api.state, { mode: "ok", items: SAMPLES.operations.requests_list_requests.response.body.items, delayMs: 0, hold: null, seen: [], answers: [], lose: new Set(), keys: new Map(), created: 0,
    clusters: SAMPLES.operations.core_clusters.response.body.items, namespaces: [], tiers, plan: SAMPLES.operations["namespaces_create_namespace:dryRun"].response.body, quotas, etags: new Map(),
    kpi: SAMPLES.operations.admin_kpi.response.body, expirations: [], never: false, metadataKeys: REFERENCE_KEYS, protection: new Map(), policies: policyFleet(), rejections: rejectionsFrom(3), capacity,
    notModified: 0, usage: undefined, placement: null, placements: new Map(), placed: 0, reverts: new Set(), cut: new Set(), decided: [],
    serviceAccounts: new Map(), saAllow: SA_ALLOW, saRoles: SA_ROLES, plugins: SAMPLES.operations.admin_plugins.response.body, tokens: [], saMode: "ok", tokenMode: "ok", tokenCapSeconds: null,
    round: quotasRoundState(), admin: adminState() });
  issuer.state.seen.length = 0;
  expectedStatus = [];
  const context = await browser.newContext({ viewport: { width, height: 1000 } });
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on("console", (m) => {
    if (m.type() !== "error") return;
    const status = /status of (\d{3})/.exec(m.text())?.[1];
    if (!status || !expectedStatus.includes(Number(status))) errors.push(`${m.text()} (${m.location().url})`);
  });
  page.on("pageerror", (e) => errors.push(e.message));
  return { context, page, errors };
}

const CHECK_TIMEOUT_MS = 90_000;
const done = [];
async function check(name, run) {
  if (process.env.CHECK && !process.env.CHECK.split(",").some((prefix) => name.startsWith(prefix))) return;
  let timer;
  const started = performance.now();
  const late = new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(`"${name}" did not end in ${CHECK_TIMEOUT_MS / 1000} s`)), CHECK_TIMEOUT_MS); });
  try {
    await Promise.race([run(), late]);
  } catch (error) {
    console.error(`not ok - ${name}`);
    throw error;
  } finally {
    clearTimeout(timer);
  }
  done.push(name);
  console.log(`ok - ${name} (${((performance.now() - started) / 1000).toFixed(1)} s of ${CHECK_TIMEOUT_MS / 1000} s)`);
}

const panel = (page) => page.getByRole("tabpanel");
const card = (page, id) => page.locator(`#${id}`);
const seen = (pred) => api.state.seen.filter(pred);
const nsPath = (r, sub) => `/api/v1/clusters/${r.clusterId}/namespaces/${r.name}/${sub}`;
/** A table's rows, cell by cell, as the page shows them. */
const cellsOf = (page, label) => page.locator(`table[aria-label="${label}"] tbody tr`).evaluateAll((trs) => trs.map((tr) => [...tr.children].map((td) => td.innerText.replace(/\s+/g, " ").trim())));
const toneOf = (locator) => locator.evaluate((el) => ["success", "warning", "danger", "info"].find((t) => el.classList.contains(`pf-m-${t}`)) ?? "grey");
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const today = () => new Date().toISOString().slice(0, 10);
const plusDays = (n) => new Date(Date.parse(today()) + n * 864e5).toISOString().slice(0, 10);
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const dayName = (iso) => `${MONTHS[Number(iso.slice(5, 7)) - 1]} ${Number(iso.slice(8, 10))}`;

/** The Quotas tab with one namespace's detail shown, and its round's cards loaded. */
async function quotas(page, r = PAY) {
  // A new document each time: a change of the hash alone would keep the page's reads of the namespace shown before.
  const at = `${portal.page}#quotas?ns=${r.clusterId}/${r.name}`;
  if (page.url().startsWith(portal.page)) await page.goto("about:blank");
  await page.goto(at);
  await page.locator("[role=tablist]").waitFor();
  await card(page, "nx-drift").waitFor();
  await page.locator(`#nx-drift:has-text("· ${r.name}")`).waitFor();
}
async function capacity(page) {
  if (page.url().startsWith(portal.page)) await page.goto("about:blank");
  await page.goto(`${portal.page}#capacity`);
  await page.locator("[role=tablist]").waitFor();
  await card(page, "cx-history").waitFor();
}

try {
  // ------------------------------------------------------------------ Drift from Git (#15; decision 28: only what cmapi owns)
  await check("Q-D drift: GET .../drift once, its differences and drifted keys cell by cell, the state's pill, words and foot; pending while a request holds the namespace; 503 is an error with Try again", async () => {
    const { context, page, errors } = await fresh();
    const drift = SAMPLES.operations.sync_namespace_drift.response.body;
    api.state.round.drift.set("CRC/payments-dev", (base) => ({ ...base, driftedKeys: [{ key: "cmapi.net/cost-center", kind: "label", git: "cc-2201", live: "cc-2290" }] }));
    await quotas(page);
    const c = card(page, "nx-drift");
    await c.locator("table").waitFor();
    assert.deepEqual(await cellsOf(page, "Differences from Git"), [
      ["ResourceQuota/payments-dev-quota", "spec.hard.requests.cpu", "8", "10"], ["label cmapi.net/cost-center", "metadata", "cc-2201", "cc-2290"]], "each difference of what cmapi owns, then the drifted key");
    assert.equal(await c.locator(".pf-v6-c-card__header .pf-v6-c-label").innerText(), "drift");
    assert.equal(await toneOf(c.locator(".pf-v6-c-card__header .pf-v6-c-label")), "warning");
    const text = await c.innerText();
    assert.match(text, /Drift from Git · payments-dev/);
    assert.match(text, /The cluster differs from Git\. Argo CD's self-heal, or the next request on the namespace, puts Git's values back\./);
    assert.match(text, new RegExp(`GET /api/v1/clusters/CRC/namespaces/payments-dev/drift \\(objects:read\\): cmapi's own read of the cluster beside Git, compared on ${drift.compared.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}, at Git's default branch @ ${drift.gitCommit.slice(0, 7)}\\.`));
    assert.equal(seen((x) => x.path === nsPath(PAY, "drift")).length, 1, "one read");
    // In sync: no table.
    api.state.round.drift.set("CRC/audit-dev", (base) => ({ ...base, state: "in-sync", differences: [], driftedKeys: [] }));
    await quotas(page, AUDIT);
    await c.getByText("Every field cmapi manages matches Git.").waitFor();
    assert.equal(await c.locator("table").count(), 0);
    assert.equal(await toneOf(c.locator(".pf-v6-c-card__header .pf-v6-c-label")), "success");
    // A request holds the namespace: pending, with its words.
    await quotas(page, HELD);
    await c.getByText("req-20261204-0021 holds held-dev: the cluster may differ from Git until it is synced.").waitFor();
    assert.equal(await toneOf(c.locator(".pf-v6-c-card__header .pf-v6-c-label")), "info");
    // The cluster does not answer: an error, never an empty in-sync card; Try again reads it again.
    expectedStatus = [503];
    api.state.answers.push({ route: `GET ${nsPath(PAY, "drift")}`, status: 503, body: { type: "https://cmapi.ephico2real.com/problems/cluster-unreachable", title: "cluster-unreachable", status: 503, code: "cluster-unreachable", detail: "Cannot read payments-dev on CRC: connection refused" } });
    await quotas(page);
    await c.getByText("The drift did not load.").waitFor();
    assert.match(await c.innerText(), /Cannot read payments-dev on CRC: connection refused/);
    await c.getByRole("button", { name: "Try again" }).click();
    await c.locator("table").waitFor();
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("Q-P each card shows to a person with its read's permission in the namespace's environment: a requester limited to rnd has none of them on a dev namespace, and makes none of their calls", async () => {
    const { context, page, errors } = await fresh({ user: "rndRequester" });
    await page.goto(`${portal.page}#quotas?ns=CRC/payments-dev`);
    await page.locator("[role=tablist]").waitFor();
    await card(page, "tier-card").waitFor();
    await page.waitForTimeout(400);
    for (const id of ["nx-drift", "nx-analysis", "nx-limits", "nx-meta", "nx-roles"]) assert.equal(await card(page, id).count(), 0, `${id}: no card without its read in dev`);
    assert.deepEqual(seen((x) => /\/namespaces\/payments-dev\/(drift|roles|rolebindings|usage|analysis|limitrange|metadata)$/.test(x.path)), [], "and no call");
    assert.deepEqual(errors, []);
    await context.close();
  });

  // ------------------------------------------------------------------ Usage and analysis, the recommendation (#27, #29)
  const rec = (r = PAY) => api.state.round.recs.get(`${r.clusterId}/${r.name}`);
  await check("Q-A usage and analysis: the headline's pill, its reason, the 14-day figures cell by cell in cores and Gi, the sweep's day; the recommendation's rows in the mockup's words, with Apply and Dismiss", async () => {
    const { context, page, errors } = await fresh();
    await quotas(page);
    const c = card(page, "nx-analysis");
    await c.locator("table").waitFor();
    const u = SAMPLES.operations.capacity_namespace_usage.response.body;
    const f = (n) => String(Math.round(n * 10) / 10);
    assert.deepEqual(await cellsOf(page, "Usage over 14 days"), [
      ["cpu (cores)", f(u.cpu.now / 1000), f(u.cpu.mean / 1000), f(u.cpu.p95 / 1000), f(u.cpu.peak / 1000), "4", "8"],
      ["memory (Gi)", f(u.memory.now / 2 ** 30), f(u.memory.mean / 2 ** 30), f(u.memory.p95 / 2 ** 30), f(u.memory.peak / 2 ** 30), "6", "16"]], "now, mean, p95 and peak from Thanos; requested and quota from the watch");
    const head = c.locator(".pf-v6-c-card__header .pf-v6-c-label");
    assert.equal(await head.innerText(), "waste · requests-oversized");
    assert.equal(await toneOf(head), "warning");
    const text = await c.innerText();
    assert.ok(text.includes(REASON), "the headline's reason");
    const sweep = SAMPLES.operations.capacity_namespace_analysis.response.body;
    assert.ok(text.includes(`Sweep of ${dayName(sweep.day)} · ${sweep.sweepStatus} · coverage 1 of 14 days · not measured: ${sweep.notMeasured.join(", ")}. GET …/namespaces/payments-dev/usage?window=14d and …/analysis (capacity:read).`), "the sweep's day, its status, its coverage and what it does not measure");
    // The recommendation of GET .../analysis, in the mockup's rows.
    const r = rec();
    assert.match(r.id, UUID);
    assert.match(text, new RegExp(`Recommendation ${r.id}`));
    const kv = await c.locator(".pf-v6-c-description-list__group").evaluateAll((gs) => gs.map((g) => g.innerText.replace(/\s+/g, " ").trim()));
    assert.deepEqual(kv, ["Direction decrease", "Proposed custom: 15 cores · 32 Gi · 220 pods", "Current 30 cores · 64 Gi · 220 pods (tier small)", "Frees 15 cores and 32 Gi of quota on CRC",
      `Why ${r.evidence.verdicts.map((v) => v.reason).join(" ")}`, `Method ${r.evidence.method}`, `Expires ${dayName(r.expiresOn)}, if not acted on`]);
    assert.ok(await c.getByRole("button", { name: "Apply", exact: true }).isEnabled());
    assert.ok(await c.getByRole("button", { name: "Dismiss", exact: true }).isEnabled());
    assert.match(text, /POST …\/recommendations\/\{rid\}:apply \(quotas:write\): \?dryRun=true for its plan, then the request with If-Match and an Idempotency-Key\. POST …\/recommendations\/\{rid\}:dismiss \(quotas:write\) with a reason and an end date; it has no dry run\./);
    assert.equal(await page.getByText("Use this size").count(), 0, "decision 24, answer 2: the card replaces Use this size");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("Q-A1 a CPU quota that cmapi cannot read (#1189): the usage figures stay, its two quota cells show —, and the card names the quantity", async () => {
    const why = "cmapi cannot read the quantity of requests.cpu in ResourceQuota payments-dev-quota.";
    const { context, page, errors } = await fresh();
    api.state.round.cpuUnread.set(`${PAY.clusterId}/${PAY.name}`, why);          // after fresh(), which resets the stand-in
    await quotas(page);
    const c = card(page, "nx-analysis");
    await c.getByText(why).waitFor();
    const [cpu, memory] = await cellsOf(page, "Usage over 14 days");
    assert.deepEqual(cpu.slice(5), ["—", "—"]);
    assert.ok(cpu.slice(1, 5).every((x) => x !== "—"), "what Thanos measured stays");
    assert.deepEqual(memory.slice(5), ["6", "16"]);
    assert.ok((await c.innerText()).includes(`${REASON} ${why}`), "after the headline's reason");
    if (shots) await c.screenshot({ path: join(shots, "quota-unread-card-1440-light.png") });       // the card: the page scrolls inside
    assert.deepEqual(errors, []);
    api.state.round.cpuUnread.clear();
    await context.close();
  });

  await check("Q-A2 Apply and Dismiss follow /me: a viewer keeps each button aria-disabled with the API's answer in words; a held namespace keeps Apply off and Dismiss on; a closed recommendation says why", async () => {
    {
      const { context, page, errors } = await fresh({ user: "viewer" });
      await quotas(page);
      const c = card(page, "nx-analysis");
      await c.getByRole("button", { name: "Apply", exact: true }).waitFor();
      for (const [name, id, why] of [["Apply", "nx-apply-why", "Apply needs quotas:write in dev. The API answers 403 forbidden."], ["Dismiss", "nx-dismiss-why", "Dismiss needs quotas:write in dev. The API answers 403 forbidden."]]) {
        const b = c.getByRole("button", { name, exact: true });
        assert.equal(await b.getAttribute("aria-disabled"), "true", name);
        assert.equal(await b.getAttribute("aria-describedby"), id);
        assert.equal(await page.locator(`#${id}`).innerText(), why);
        await b.click({ force: true });
      }
      assert.equal(await page.locator("#nx-rec-panel").count(), 0, "an off button opens nothing");
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh();
      await quotas(page, HELD);
      const c = card(page, "nx-analysis");
      await c.getByRole("button", { name: "Apply", exact: true }).waitFor();
      assert.equal(await c.getByRole("button", { name: "Apply", exact: true }).getAttribute("aria-disabled"), "true");
      assert.equal(await page.locator("#nx-apply-why").innerText(), 'A request holds held-dev: the API answers 409 change-pending: "req-20261204-0021 holds held-dev". Wait for it to end, or cancel it.');
      assert.ok(await c.getByRole("button", { name: "Dismiss", exact: true }).isEnabled(), "a dismissal opens no request, so it stays");
      // Dismissed elsewhere: no Apply, no Dismiss, and the callout says until when and why.
      Object.assign(rec(HELD), { state: "dismissed", dismissedUntil: "2027-01-03", dismissedReason: "Month-end batch needs the headroom" });
      await page.reload();
      await c.getByText("Not open any more").waitFor();
      assert.match(await c.innerText(), /Dismissed until Jan 3: Month-end batch needs the headroom\./);
      assert.equal(await c.getByRole("button", { name: /^(Apply|Dismiss)$/ }).count(), 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  // #1223: the API plans a decrease on a cluster over its limit and keeps `exceeded` for the approval rules. The check passed,
  // so its capacity line is a warning, not a failure.
  await check("1223 Q-AP: a passed check on a cluster over its limit shows its capacity as a warning", async () => {
    const capacity = SAMPLES.operations["capacity_apply_recommendation:dryRun"].response.body.capacity;
    const recorded = capacity.status;
    capacity.status = "exceeded";
    const { context, page, errors } = await fresh();
    try {
      await quotas(page);
      await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
      const p = page.locator("#nx-rec-panel");
      await p.getByRole("button", { name: "Check (dry run)" }).click();
      await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
      const line = p.locator(".pf-v6-c-list li").filter({ hasText: "Capacity on" });
      assert.equal((await line.innerText()).replace(/\s+/g, " ").trim(), "! Capacity on CRC exceeded: a decrease frees quota");
      assert.deepEqual(errors, []);
    } finally {
      capacity.status = recorded;
      await context.close();
    }
  });

  await check("Q-AP Apply: its confirmation in the card, the dry run with If-Match and no key, Apply recommendation off until a check passes, one POST with the key and the checked etag, the 202 in a live region that takes the focus, and Open at current step", async () => {
    const { context, page, errors } = await fresh();
    await quotas(page);
    const c = card(page, "nx-analysis");
    await c.getByRole("button", { name: "Apply", exact: true }).click();
    const p = page.locator("#nx-rec-panel");
    assert.equal(await page.evaluate(() => document.activeElement?.id), "nx-rec-why", "the focus moves into the confirmation");
    const r = rec(), etag = api.state.etags.get("CRC/payments-dev");
    assert.match(await p.innerText(), new RegExp(`Apply recommendation ${r.id} to payments-dev\\?`));
    assert.match(await p.innerText(), new RegExp(`POST …/namespaces/payments-dev/recommendations/${r.id}:apply · If-Match "${etag}" · Idempotency-Key`));
    assert.match(await p.innerText(), /requests\.cpu 30 → 15 · requests\.memory 64Gi → 32Gi · tier custom/);
    const confirm = p.getByRole("button", { name: "Apply recommendation" });
    assert.equal(await confirm.getAttribute("aria-disabled"), "true");
    assert.equal(await page.locator("#nx-rec-status").innerText(), "Press Check (dry run) first: Apply recommendation stays off until a check passes.");
    // The live region is in the panel before any message (ARIA22).
    assert.equal(await p.locator("[role=status].cp-live").count(), 2);
    const posts = () => seen((x) => x.method === "POST" && x.path === `${nsPath(PAY, "recommendations")}/${r.id}:apply`);
    await confirm.click({ force: true });
    assert.equal(posts().length, 0, "no send before a check");
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    assert.deepEqual(posts().map((x) => [x.query, x.key, x.ifMatch]), [[{ dryRun: "true" }, null, `"${etag}"`]], "the dry run: If-Match quoted, no Idempotency-Key");
    const checks = await p.locator(".pf-v6-c-list li").allInnerTexts();
    assert.deepEqual(checks.map((t) => t.replace(/\s+/g, " ").trim()), [`✓ If-Match matches the ETag ${etag}`, "✓ Capacity on CRC fits: a decrease frees quota", "✓ New quota vs 14-day peak cpu 30× · memory 21.3×", "✓ Approval dev-change: none needed"]);
    assert.match(await p.innerText(), /No approval needed: dev-change needs none, and the request is approved at once\./);
    assert.equal(await confirm.getAttribute("aria-disabled"), null);
    // The justification is not read by the dry run: a change keeps the check, and goes with the send.
    await page.locator("#nx-rec-why").fill("Agreed with the team");
    assert.equal(await confirm.getAttribute("aria-disabled"), null, "a justification keeps the check");
    await confirm.dblclick();
    await p.getByText(/202 Accepted · req-/).waitFor();
    const sent = posts().filter((x) => x.query.dryRun !== "true");
    assert.equal(sent.length, 1, "one write for a double click");
    assert.match(sent[0].key, UUID);
    assert.equal(sent[0].ifMatch, `"${etag}"`);
    assert.deepEqual(sent[0].body, { justification: "Agreed with the team" });
    assert.equal(await page.evaluate(() => document.activeElement?.getAttribute("role")), "status", "the answer takes the focus");
    assert.match(await p.innerText(), /Approved at once: the bot's pull request opens now\. The recommendation is applied, with this request's ID\./);
    assert.equal(rec().state, "applied");
    const requestId = rec().requestId;
    await p.getByRole("button", { name: "Open at current step" }).click();
    await page.waitForURL((u) => u.hash === `#workflow?request=${requestId}`);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("1013-O a Check made offline is no pass: the plan that passed before gives way to a note that the check waits for a connection, the confirm is off and nothing is sent; online again, the check is sent once and passes", async () => {
    const { context, page, errors } = await fresh();
    await quotas(page);
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
    const p = page.locator("#nx-rec-panel");
    const r = rec();
    const posts = () => seen((x) => x.method === "POST" && x.path === `${nsPath(PAY, "recommendations")}/${r.id}:apply`);
    const dryRuns = () => posts().filter((x) => x.query.dryRun === "true").length;
    const confirm = p.getByRole("button", { name: "Apply recommendation" });
    const passed = p.getByText("The check passed (dry run, 200). Nothing is written yet.");
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await passed.waitFor();
    assert.equal(await confirm.getAttribute("aria-disabled"), null);
    assert.equal(dryRuns(), 1);
    // The portal's queries follow the window's offline and online events (TanStack Query's onlineManager): offline, a
    // check is held, not sent, until the browser is online again.
    await page.evaluate(() => window.dispatchEvent(new Event("offline")));
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.locator('button[aria-disabled="true"]', { hasText: "Apply recommendation" }).waitFor();
    const waiting = "The browser is offline: this check waits for a connection, and is sent when the browser is online again.";
    assert.equal(await p.locator("span[role=status].cp-live").innerText(), waiting, "said in the live region of the check");
    assert.equal(await passed.count(), 0, "the plan of the check before is not this check's");
    // The confirm's status agrees with the live region: the held check is sent by itself, so it says to wait, not to press Check.
    const heldStatus = "This check is waiting for a connection. Apply recommendation stays off until it passes.";
    const statusText = async () => page.locator(`#${await confirm.getAttribute("aria-describedby")}`).innerText();
    assert.equal(await statusText(), heldStatus);
    await confirm.click({ force: true });
    assert.equal(dryRuns(), 1, "no dry run is sent offline");
    assert.equal(posts().length, 1, "and no write");
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await passed.waitFor();
    assert.equal(dryRuns(), 2, "online again, the check that waited is sent once");
    assert.equal(await confirm.getAttribute("aria-disabled"), null);
    assert.equal(await p.getByText(waiting).count(), 0);
    // The first check of a confirmation opened again, made offline, waits the same way: it is not said to have failed.
    await p.getByRole("button", { name: "Cancel" }).click();
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
    await page.evaluate(() => window.dispatchEvent(new Event("offline")));
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText(waiting).waitFor();
    assert.equal(await statusText(), heldStatus);
    assert.equal(await confirm.getAttribute("aria-disabled"), "true");
    assert.equal(dryRuns(), 2);
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await passed.waitFor();
    assert.equal(dryRuns(), 3);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("1013-F a check held offline, then a field it reads changed: the held check is not this form's, so the status says to press Check, the live line is quiet, and online again the held check does not turn the confirm on", async () => {
    const { context, page, errors } = await fresh();
    await quotas(page, LEDGER);
    const c = card(page, "nx-limits");
    await c.locator("table").waitFor();
    await c.getByRole("button", { name: "Change some limits" }).click();
    const p = page.locator("#nx-lim-panel");
    const confirm = p.getByRole("button", { name: "Change limits", exact: true });
    const status = async () => page.locator(`#${await confirm.getAttribute("aria-describedby")}`).innerText();
    const dryRuns = () => seen((x) => x.method === "PATCH" && x.path === nsPath(LEDGER, "limitrange") && x.query.dryRun === "true").length;
    const waiting = "The browser is offline: this check waits for a connection, and is sent when the browser is online again.";
    await page.locator("#nx-lim-cpu").fill("4");
    await page.evaluate(() => window.dispatchEvent(new Event("offline")));
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText(waiting).waitFor();
    assert.equal(await status(), "This check is waiting for a connection. Change limits stays off until it passes.");
    // A field the dry run reads changes: the held check is of the form before, so the status asks for a check of this one.
    await page.locator("#nx-lim-cpu").fill("3");
    assert.equal(await p.locator("span[role=status].cp-live").innerText(), "", "the live line says nothing of a check that is not this form's");
    assert.equal(await status(), "Press Check (dry run) first: Change limits stays off until a check passes.");
    assert.equal(await confirm.getAttribute("aria-disabled"), "true");
    assert.equal(dryRuns(), 0, "no dry run is sent offline");
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    for (let i = 0; i < 100 && dryRuns() < 1; i++) await page.waitForTimeout(50);
    assert.equal(dryRuns(), 1, "online again, the held check is sent once");
    await page.waitForTimeout(200);
    assert.equal(await confirm.getAttribute("aria-disabled"), "true", "a pass of the form before does not turn the confirm on");
    assert.equal(await status(), "Press Check (dry run) first: Change limits stays off until a check passes.");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("1016-L a Check of a form whose write is the one checked before (a quantity typed with a space) asks cmapi again: offline it is held, the confirm stays off and the pass before is not shown; online again it is sent once (review of PR #1032)", async () => {
    const { context, page, errors } = await fresh();
    try {
      await quotas(page, LEDGER);
      const c = card(page, "nx-limits");
      await c.locator("table").waitFor();
      await c.getByRole("button", { name: "Change some limits" }).click();
      const p = page.locator("#nx-lim-panel");
      const cpu = page.locator("#nx-lim-cpu");
      const checkIt = p.getByRole("button", { name: "Check (dry run)" });
      const confirm = p.getByRole("button", { name: "Change limits", exact: true });
      const passed = p.getByText("The check passed (dry run, 200). Nothing is written yet.");
      const status = async () => page.locator(`#${await confirm.getAttribute("aria-describedby")}`).innerText();
      const dryRuns = () => seen((x) => x.method === "PATCH" && x.path === nsPath(LEDGER, "limitrange") && x.query.dryRun === "true");
      await cpu.fill("4");
      await checkIt.click();
      await passed.waitFor();
      // "4 " is another form and the same write: the writer trims each quantity.
      await cpu.fill("4 ");
      await page.evaluate(() => window.dispatchEvent(new Event("offline")));
      await checkIt.click();
      await p.getByText("The browser is offline: this check waits for a connection, and is sent when the browser is online again.").waitFor();
      assert.equal(await status(), "This check is waiting for a connection. Change limits stays off until it passes.");
      assert.equal(await confirm.getAttribute("aria-disabled"), "true");
      assert.equal(await passed.count(), 0, "the pass before is not this check's");
      assert.equal(dryRuns().length, 1, "no dry run is sent offline");
      await page.evaluate(() => window.dispatchEvent(new Event("online")));
      await passed.waitFor();
      assert.equal(dryRuns().length, 2, "online again, the check that waited is sent once");
      assert.deepEqual(dryRuns()[1].body, dryRuns()[0].body, "the same write");
      assert.equal(await confirm.getAttribute("aria-disabled"), null);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("1016-RG a Check pressed again before the first answer is its own: offline it waits for a connection with the confirm off, and the first answer is no pass for it (review 2 of PR #1032, H1)", async () => {
    const { context, page, errors } = await fresh();
    let release = () => {};
    try {
      await quotas(page, LEDGER);
      const c = card(page, "nx-limits");
      await c.locator("table").waitFor();
      await c.getByRole("button", { name: "Change some limits" }).click();
      const p = page.locator("#nx-lim-panel");
      const checkIt = p.getByRole("button", { name: "Check (dry run)" });
      const confirm = p.getByRole("button", { name: "Change limits", exact: true });
      const passed = p.getByText("The check passed (dry run, 200). Nothing is written yet.");
      const isDryRun = (x) => x.method === "PATCH" && x.path === nsPath(LEDGER, "limitrange") && x.query.dryRun === "true";
      let go;
      api.state.hold = { match: isDryRun, until: new Promise((resolve) => { go = resolve; }) };
      release = () => { api.state.hold = null; go(); };
      await page.locator("#nx-lim-cpu").fill("4");
      await checkIt.click();
      for (let i = 0; i < 100 && seen(isDryRun).length < 1; i++) await page.waitForTimeout(50);
      assert.equal(seen(isDryRun).length, 1, "the first dry run reaches cmapi");
      await page.locator("#nx-lim-cpu").fill("4 ");
      await page.evaluate(() => window.dispatchEvent(new Event("offline")));
      await checkIt.click();
      await p.getByText("The browser is offline: this check waits for a connection, and is sent when the browser is online again.").waitFor();
      release();
      await page.waitForTimeout(500);
      assert.equal(await passed.count(), 0, "the first answer is not this Check's");
      assert.equal(await confirm.getAttribute("aria-disabled"), "true");
      await page.evaluate(() => window.dispatchEvent(new Event("online")));
      await passed.waitFor();
      assert.equal(seen(isDryRun).length, 2, "online again, the Check that waited is sent");
      assert.deepEqual(errors, []);
    } finally { release(); await context.close(); }
  });

  await check("1016-RA Apply: a pass is of the recommendation checked: when the read again brings another one, Apply recommendation is off until it is checked (review 2 of PR #1032, H2)", async () => {
    const { context, page, errors } = await fresh();
    try {
      await page.clock.install();
      await quotas(page);
      await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
      const p = page.locator("#nx-rec-panel");
      const checkIt = p.getByRole("button", { name: "Check (dry run)" });
      const confirm = p.getByRole("button", { name: "Apply recommendation" });
      const passed = p.getByText("The check passed (dry run, 200). Nothing is written yet.");
      await checkIt.click();
      await passed.waitFor();
      const old = rec();
      const next = { ...old, id: `${old.id}-next` };
      api.state.round.recs.set(`${PAY.clusterId}/${PAY.name}`, next);
      // The analysis, older than its 15 s, is read again when the browser is online again, and names the next one.
      await page.clock.fastForward("00:16");
      await page.evaluate(() => window.dispatchEvent(new Event("offline")));
      await page.evaluate(() => window.dispatchEvent(new Event("online")));
      await p.getByText(`Apply recommendation ${next.id} to ${PAY.name}?`).waitFor();
      assert.equal(await confirm.getAttribute("aria-disabled"), "true", "the pass of the one before does not send this one");
      assert.equal(await passed.count(), 0);
      await checkIt.click();
      await passed.waitFor();
      const nextPath = `${nsPath(PAY, "recommendations")}/${next.id}:apply`;
      assert.equal(seen((x) => x.path === nextPath && x.query.dryRun === "true").length, 1);
      assert.equal(await confirm.getAttribute("aria-disabled"), null);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("Q-AR Apply's refusals: a 412 of the dry run reads the namespace again and plans on its new etag, the stale etag sent once; a 409 recommendation-not-open at the send says so with nothing opened", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [409, 412];
    await quotas(page);
    const c = card(page, "nx-analysis");
    await c.getByRole("button", { name: "Apply", exact: true }).click();
    const p = page.locator("#nx-rec-panel");
    const r = rec(), stale = api.state.etags.get("CRC/payments-dev");
    api.state.etags.set("CRC/payments-dev", "f00dfeedf00dfeed");
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    const dry = seen((x) => x.path.endsWith(`${r.id}:apply`) && x.query.dryRun === "true").map((x) => x.ifMatch);
    assert.deepEqual(dry, [`"${stale}"`, '"f00dfeedf00dfeed"'], "the stale etag once, then the new one");
    assert.match(await page.locator("#nx-rec-status").innerText(), /^The namespace changed in Git: it was read again, and checked again on its new ETag\./);
    // Someone dismissed it meanwhile: the send is refused by its state.
    rec().state = "dismissed";
    await p.getByRole("button", { name: "Apply recommendation" }).click();
    await p.getByText("409 recommendation-not-open · not sent").waitFor();
    assert.match(await p.innerText(), new RegExp(`Recommendation ${r.id} is dismissed, not open\\. Nothing was opened; read the namespace again\\. No request was stored and nothing was written to Git\\.`));
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("Q-X Dismiss: no dry run; the page's own checks send nothing; one POST with the reason and the date and no key; the 200 in the mockup's words; the focus back to Dismiss on Keep it open", async () => {
    const { context, page, errors } = await fresh();
    await quotas(page);
    const c = card(page, "nx-analysis");
    await c.getByRole("button", { name: "Dismiss", exact: true }).click();
    const p = page.locator("#nx-rec-panel");
    assert.equal(await page.evaluate(() => document.activeElement?.id), "nx-rec-reason");
    assert.equal(await p.getByRole("button", { name: "Check (dry run)" }).count(), 0, "a dismissal has no dry run");
    const until = page.locator("#nx-rec-until");
    assert.deepEqual([await until.getAttribute("min"), await until.getAttribute("max")], [plusDays(1), plusDays(180)]);
    assert.equal(await page.locator("#nx-rec-until-hint").innerText(), `After today, at most 180 days away (${dayName(plusDays(180))}).`);
    const confirm = p.getByRole("button", { name: "Dismiss recommendation" });
    assert.equal(await confirm.getAttribute("aria-disabled"), "true");
    assert.equal(await page.locator("#nx-rec-status").innerText(), "Before Dismiss recommendation: Reason: say why the team keeps this size. Dismissed until: a date after today, at most 180 days away.");
    await confirm.click({ force: true });
    const posts = () => seen((x) => x.method === "POST" && x.path.endsWith(":dismiss"));
    await page.waitForTimeout(200);
    assert.equal(posts().length, 0, "an aria-disabled confirm sends nothing");
    await page.locator("#nx-rec-reason").fill("Month-end batch needs the headroom");
    assert.equal(await page.locator("#nx-rec-status").innerText(), "Before Dismiss recommendation: Dismissed until: a date after today, at most 180 days away.", "the status follows the fields");
    await until.fill(plusDays(181));
    assert.equal(await confirm.getAttribute("aria-disabled"), "true", "past 180 days");
    await until.fill(plusDays(30));
    assert.equal(await confirm.getAttribute("aria-disabled"), null);
    await confirm.click();
    await p.getByText(new RegExp(`200 OK · ${rec().id} · dismissed until ${dayName(plusDays(30))}$`)).waitFor();
    assert.deepEqual(posts().map((x) => [x.key, x.ifMatch, x.body]), [[null, null, { reason: "Month-end batch needs the headroom", until: plusDays(30) }]]);
    assert.match(await p.innerText(), /The daily sweep makes no recommendation for payments-dev until then\./);
    await p.getByRole("button", { name: "Close" }).click();
    assert.equal(await page.evaluate(() => document.activeElement?.closest("#nx-analysis") !== null), true, "the focus stays in the card when Dismiss is gone");
    // Keep it open gives the focus back to Dismiss.
    await quotas(page, AUDIT);
    await card(page, "nx-analysis").getByRole("button", { name: "Dismiss", exact: true }).click();
    await page.locator("#nx-rec-panel").getByRole("button", { name: "Keep it open" }).click();
    assert.equal(await page.evaluate(() => document.activeElement?.textContent), "Dismiss");
    assert.deepEqual(errors, []);
    await context.close();
  });

  // ------------------------------------------------------------------ Container limits (#22)
  await check("Q-L container limits: the tier's, Git's and the cluster's values cell by cell, the note; a named tier's dry run is refused with limits-with-named-tier and nothing is sent", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [422];
    const lr = TIERS.environments.dev.tiers.find((t) => t.name === "small").limitRange.container;
    // The cluster holds another max.cpu than Git: the Live column is the cluster's.
    api.state.round.limits.set("CRC/payments-dev", { live: { fresh: true, limitRange: { container: { ...lr, max: { ...lr.max, cpu: "3" } } } } });
    await quotas(page);
    const c = card(page, "nx-limits");
    await c.locator("table").waitFor();
    assert.deepEqual(await cellsOf(page, "Container limits"), ["default", "defaultRequest", "max"].flatMap((part) => ["cpu", "memory"].map((res) =>
      [`limitRange.container.${part}.${res}`, lr[part][res], lr[part][res], part === "max" && res === "cpu" ? "3" : lr[part][res]])));
    assert.match(await c.innerText(), /Tier small: the namespace keeps its tier's LimitRange\. custom: false · no overrides · storage limits off/);
    assert.equal(await c.locator(".pf-v6-c-card__header .pf-v6-c-label").innerText(), "tier small");
    await c.getByRole("button", { name: "Change some limits" }).click();
    const p = page.locator("#nx-lim-panel");
    assert.equal(await page.evaluate(() => document.activeElement?.id), "nx-lim-cpu");
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check did not run. Fix these:").waitFor();
    assert.match(await p.innerText(), /Enter at least one value\./);
    await page.locator("#nx-lim-cpu").fill("4 cores");
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("max.cpu: '4 cores' is not a CPU quantity.").waitFor();
    const calls = () => seen((x) => x.path === nsPath(PAY, "limitrange") && x.method !== "GET");
    assert.equal(calls().length, 0, "the page's own checks send nothing");
    await page.locator("#nx-lim-cpu").fill("4");
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check failed: 422 policy-violation · nothing written").waitFor();
    assert.match(await p.innerText(), /No request was stored and nothing was written to Git\. Tier small fixes its container limits: limits-with-named-tier\./);
    assert.deepEqual(calls().map((x) => [x.method, x.query, x.body]), [["PATCH", { dryRun: "true" }, { limitRange: { container: { max: { cpu: "4" } } } }]]);
    assert.equal(await p.getByRole("button", { name: "Change limits" }).getAttribute("aria-disabled"), "true");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("Q-LW limits on the custom tier: PATCH's plan beyond the tier with its approval, one write with the key and If-Match; PUT of an empty form sends the empty set; 409 change-pending at the send; a viewer's button is off", async () => {
    {
      const { context, page, errors } = await fresh();
      expectedStatus = [409];
      await quotas(page, LEDGER);
      const c = card(page, "nx-limits");
      await c.locator("table").waitFor();
      assert.match(await c.innerText(), /Tier custom: the namespace takes values of its own, each beyond the tier with its approval\. custom: true/);
      await c.getByRole("button", { name: "Change some limits" }).click();
      const p = page.locator("#nx-lim-panel");
      await page.locator("#nx-lim-cpu").fill("4");
      await p.getByRole("button", { name: "Check (dry run)" }).click();
      await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
      assert.match(await p.innerText(), /A value beyond the tier: \+1 approver-platform \(Value beyond the tier\)\./);
      assert.match(await p.innerText(), /Beyond the tier\s+limitRange\.container\.max\.cpu 4 above tier custom's 2/);
      const etag = api.state.etags.get("CRC/ledger-dev");
      await p.getByRole("button", { name: "Change limits" }).click();
      await p.getByText(/202 Accepted · req-\d{8}-5\d+ · pending_approval$/).waitFor();
      const writes = seen((x) => x.path === nsPath(LEDGER, "limitrange") && x.method === "PATCH" && x.query.dryRun !== "true");
      assert.equal(writes.length, 1);
      assert.match(writes[0].key, UUID);
      assert.equal(writes[0].ifMatch, `"${etag}"`);
      assert.match(await p.innerText(), /The request is open; its pull request changes the namespace's LimitRanges once it is approved\./);
      await p.getByRole("button", { name: "Close" }).click();
      assert.equal(await page.evaluate(() => document.activeElement?.textContent), "Change some limits", "the focus back to the button that opened it");
      // PUT with every field empty: the empty set, which removes every override; the namespace is held now (409 at the send).
      await page.reload();
      await c.locator("table").waitFor();
      await page.waitForTimeout(200);
      api.state.quotas = api.state.quotas.map((q) => (q.name === "ledger-dev" ? { ...q, openRequest: null } : q));
      await page.reload();
      await c.getByRole("button", { name: "Set every limit" }).click();
      await page.locator("#nx-lim-panel").getByRole("button", { name: "Check (dry run)" }).click();
      await page.locator("#nx-lim-panel").getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
      const put = seen((x) => x.path === nsPath(LEDGER, "limitrange") && x.method === "PUT");
      assert.deepEqual(put.map((x) => x.body), [{ limitRange: {} }]);
      api.state.quotas = api.state.quotas.map((q) => (q.name === "ledger-dev" ? { ...q, openRequest: "req-20261204-0099" } : q));
      await page.locator("#nx-lim-panel").getByRole("button", { name: "Set limits" }).click();
      await page.locator("#nx-lim-panel").getByText("409 change-pending · not sent").waitFor();
      assert.match(await page.locator("#nx-lim-panel").innerText(), /req-20261204-0099 holds ledger-dev No request was stored/);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ user: "viewer" });
      await quotas(page, LEDGER);
      const off = card(page, "nx-limits").getByRole("button", { name: "Change some limits" });
      await off.waitFor();
      assert.equal(await off.getAttribute("aria-disabled"), "true");
      assert.equal(await page.locator("#nx-lim-why").innerText(), "Changing limits needs quotas:write in dev. The API answers 403 forbidden.");
      assert.equal(await card(page, "nx-limits").getByRole("button", { name: "Set every limit" }).count(), 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  // ------------------------------------------------------------------ Labels and annotations (#481), Roles (#15)
  await check("Q-M labels and annotations: every key of GET .../metadata with its kind, owner, Git and live value; a key the cluster changed is marked drift; read only: no field and no button", async () => {
    const { context, page, errors } = await fresh();
    api.state.round.metadata.set("CRC/payments-dev", (view) => ({ ...view, labels: { ...view.labels, "cmapi.net/cost-center": { ...view.labels["cmapi.net/cost-center"], value: "cc-9999" } } }));
    await quotas(page);
    const c = card(page, "nx-meta");
    await c.locator("table").waitFor();
    const rows = await cellsOf(page, "Labels and annotations");
    const view = SAMPLES.operations.metadata_get_metadata.response.body;
    const want = { "cmapi.net/team": ["label", "governed", "payments", "payments"], "cmapi.net/tier": ["label", "system", "small", "small"], "kubernetes.io/metadata.name": ["label", "unmanaged", "—", "payments-dev"],
      "cmapi.net/team-dl": ["annotation", "governed", view.annotations["cmapi.net/team-dl"].git, view.annotations["cmapi.net/team-dl"].value] };
    for (const [key, cells] of Object.entries(want)) assert.deepEqual(rows.find((r) => r[0] === key), [key, ...cells], key);
    assert.deepEqual(rows.find((r) => r[0] === "cmapi.net/cost-center"), ["cmapi.net/cost-center", "label", "governed", view.labels["cmapi.net/cost-center"].git, "cc-9999 (drift)"], "the cluster's value, marked");
    assert.equal(await toneOf(c.locator(".pf-v6-c-label", { hasText: "cc-9999 (drift)" })), "warning");
    assert.equal(await c.locator(".pf-v6-c-label").count(), 2, "one drift mark, and the card's pill: a key only the cluster sets is not marked");
    assert.equal(rows.length, Object.keys(view.annotations).length + Object.keys(view.labels).length + 1, "each key of the answer once");
    assert.equal(await c.locator("input, textarea, button").count(), 0, "read only: the Namespaces tab changes them (decision 24, answer 3)");
    assert.match(await c.innerText(), /GET …\/namespaces\/payments-dev\/metadata \(objects:read\): each key with who owns it\. The portal's Namespaces tab changes them\./);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("Q-R Roles and RoleBindings: each Role with what its rules allow, each binding with its role, subjects and who made it, cell by cell, and no finding on any (decision 29)", async () => {
    const { context, page, errors } = await fresh();
    await quotas(page);
    await card(page, "nx-roles").locator("table").first().waitFor();
    assert.deepEqual(await cellsOf(page, "Roles"), [["reader-crc", "get, list pods"]]);
    assert.deepEqual(await cellsOf(page, "Role bindings"), [
      ["cmapi-issuer", "ClusterRole cmapi-issuer", "ServiceAccount cmapi-system/cmapi-issuer", "cmapi"],
      ["pay-admins-crc", "ClusterRole admin", "Group payments-admins, ServiceAccount payments-dev/deployer, User pdoe", "cmapi"]]);
    assert.deepEqual(await page.locator("table[aria-label='Role bindings'] thead th").allInnerTexts(), ["RoleBinding", "Role", "Subject", "Managed by"], "no Findings column");
    assert.equal(await card(page, "nx-roles").locator("table .pf-v6-c-label").count(), 0, "no mark on any binding");
    assert.match(await card(page, "nx-roles").innerText(), /GET …\/namespaces\/payments-dev\/roles and …\/rolebindings \(objects:read\): each binding as it is, with who made it\./);
    assert.deepEqual(errors, []);
    await context.close();
  });

  // ------------------------------------------------------------------ The tier catalog (#26)
  await check("Q-T the tier catalog: the named tiers, the tier in each environment cell by cell, its namespaces and their states, the state chips' counts and filter; Re-render offered to an operator only", async () => {
    const { context, page, errors } = await fresh();
    await quotas(page);
    const c = card(page, "tier-card");
    await c.getByText("No namespace on this tier is in this state.").waitFor();
    assert.deepEqual((await c.getByRole("group", { name: "Catalog tier" }).getByRole("button").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim()),
      ["small 8 cores · 16Gi", "medium 16 cores · 32Gi", "large 32 cores · 64Gi"], "the named tiers of the catalog: not custom");
    await c.getByRole("group", { name: "Catalog tier" }).getByRole("button", { name: /^small/ }).click();
    await c.locator("table[aria-label='Namespaces on the tier'] tbody tr").nth(2).waitFor();
    const small = TIERS.environments.dev.tiers.find((t) => t.name === "small"), lr = small.limitRange.container;
    const line = (env) => [env, "8 cores", "16Gi", "50", "200Gi", `${lr.default.cpu} / ${lr.default.memory}`, `${lr.defaultRequest.cpu} / ${lr.defaultRequest.memory}`, `${lr.max.cpu} / ${lr.max.memory}`];
    assert.deepEqual(await cellsOf(page, "The tier in each environment"), [line("rnd"), line("dev")], "the instance's environments, in its order");
    assert.deepEqual(await cellsOf(page, "Namespaces on the tier"), [["audit-dev", "CRC", "dev", "payments", "outdated"], ["held-dev", "CRC", "dev", "payments", "current"], ["payments-dev", "CRC", "dev", "payments", "outdated"]]);
    const chips = async () => (await c.getByRole("group", { name: "Its namespaces" }).getByRole("button").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim());
    assert.deepEqual(await chips(), ["All 3", "Outdated 2", "Current 1"]);
    assert.match(await c.innerText(), /GET \/api\/v1\/tiers\/small · GET \/api\/v1\/tiers\/small\/namespaces\?limit=10 \(objects:read\)\./);
    await c.getByRole("group", { name: "Its namespaces" }).getByRole("button", { name: /^Outdated/ }).click();
    await c.getByText(/tiers\/small\/namespaces\?state=outdated&limit=10/).waitFor();
    // The footer names the new query before its rows arrive, and the table is empty while they load: wait for the rows,
    // not the footer (CI read the table in that gap and found it empty).
    const rows = c.locator("table[aria-label='Namespaces on the tier'] tbody tr");
    await rows.filter({ hasText: "payments-dev" }).waitFor();
    await rows.filter({ hasText: "held-dev" }).waitFor({ state: "detached" });
    assert.deepEqual((await cellsOf(page, "Namespaces on the tier")).map((r) => r[0]), ["audit-dev", "payments-dev"]);
    assert.deepEqual(await chips(), ["All 3", "Outdated 2", "Current 1"], "the chips keep their counts");
    assert.deepEqual(seen((x) => x.path === "/api/v1/tiers/small/namespaces").map((x) => x.query).at(-1), { limit: "10", state: "outdated" }, "the API filters");
    // A requester may not start an operation: the button stays, off, with the API's answer.
    const off = c.getByRole("button", { name: "Re-render outdated" });
    assert.equal(await off.getAttribute("aria-disabled"), "true");
    assert.equal(await page.locator("#tr-run-why").innerText(), "Re-rendering needs operations:run in rnd, dev. The API answers 403 forbidden.");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("Q-TR Re-render outdated: the operator's button names the count; its confirmation's call and body; one POST /api/v1/operations with the key; the 202; a 503 of the engine is Not sent, and the same start sent again keeps its key", async () => {
    const { context, page, errors } = await fresh({ user: "operator" });
    expectedStatus = [503];
    await quotas(page);
    const c = card(page, "tier-card");
    await c.getByRole("group", { name: "Catalog tier" }).getByRole("button", { name: /^small/ }).click();
    await c.getByRole("button", { name: "Re-render 2 outdated" }).click();
    const p = page.locator("#tr-run-panel");
    assert.equal(await page.evaluate(() => document.activeElement?.id), "tr-run-panel");
    assert.match(await p.innerText(), /Re-render the 2 outdated namespaces of tier small\?/);
    assert.match(await p.innerText(), /\{"template":"tiers-rerender","parameters":\{"tier":"small","environments":\["rnd","dev"\]\}\}/);
    api.state.admin.engine = "down";
    await p.getByRole("button", { name: "Start the operation" }).click();
    await p.locator(".pf-v6-c-alert__title", { hasText: /Not sent$/ }).waitFor();
    assert.match(await p.innerText(), /operations\.engine names has no adapter in this build; the built-in engine runs the operations Nothing was started\. Requests are not affected\./);
    api.state.admin.engine = "ok";
    await p.getByRole("button", { name: "Start the operation" }).click();
    await p.getByText(/202 Accepted · op-\d{8}-[0-9a-f]{8} · Running$/).waitFor();
    const posts = seen((x) => x.method === "POST" && x.path === "/api/v1/operations");
    assert.equal(posts.length, 2);
    assert.match(posts[0].key, UUID);
    assert.equal(posts[1].key, posts[0].key, "the same start keeps its key");
    assert.deepEqual(posts[1].body, { template: "tiers-rerender", parameters: { tier: "small", environments: ["rnd", "dev"] } });
    assert.match(await p.innerText(), /Its progress is on the Admin tab, under Operations\./);
    assert.deepEqual(errors, []);
    await context.close();
  });

  // ------------------------------------------------------------------ The Capacity tab (#27, #29)
  await check("C-H the commitment of the last 7 days by environment, a day with no snapshot as —; the forecast: insufficient history with no guess, and a trend with past warn", async () => {
    const { context, page, errors } = await fresh();
    await capacity(page);
    const c = card(page, "cx-history");
    await c.locator("table[aria-label='Forecast'] tbody tr").first().waitFor();
    const days = [6, 5, 4, 3, 2, 1, 0].map((d) => plusDays(-d));
    assert.deepEqual(await page.locator("table[aria-label='CPU commitment by day'] thead th").allInnerTexts(), ["Environment", ...days.slice(0, 6).map(dayName), "Today"]);
    assert.deepEqual(await cellsOf(page, "CPU commitment by day"), [["dev", "30%", "31%", "32%", "33%", "34%", "35%", "36%"], ["rnd", "55%", "56%", "—", "57%", "58%", "59%", "60%"]]);
    assert.deepEqual(await cellsOf(page, "Forecast"), [["dev", "insufficient-history", "1 days", "—", "—", "—", "—"], ["rnd", "ok", "44 days", "88% · +0.21 pt a day", "past warn", "33 days", "90% · past warn"]]);
    assert.equal(await toneOf(page.locator("table[aria-label='Forecast'] .pf-v6-c-label", { hasText: "past warn" })), "warning", "past warn is a warning");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("C-S Check a size: the cluster and tier chips, one POST /api/v1/capacity:check with them, the answer in the mockup's words in a live region that takes the focus; a new choice clears it", async () => {
    const { context, page, errors } = await fresh();
    await capacity(page);
    const c = card(page, "cx-check");
    await c.getByRole("group", { name: "Cluster to check" }).getByRole("button", { name: "CRC", exact: true }).click();
    await c.getByRole("group", { name: "Size" }).getByRole("button", { name: /^medium/ }).click();
    assert.match(await c.innerText(), /POST \/api\/v1\/capacity:check · \{"clusterId":"CRC","tier":"medium"\} \(capacity:read\)\. It changes nothing, so it needs no confirmation\./);
    await c.getByRole("button", { name: "Check", exact: true }).click();
    await c.getByText("200 OK · fits").waitFor();
    assert.deepEqual(seen((x) => x.path === "/api/v1/capacity:check").map((x) => x.body), [{ clusterId: "CRC", tier: "medium" }]);
    const crc = api.state.capacity.clusters.find((x) => x.clusterId === "CRC");
    const pct = (x) => `${Math.round(x * 100)}%`;
    const a = SAMPLES.operations.capacity_capacity_check.response.body;
    assert.match(await c.innerText(), new RegExp(`Tier medium on CRC: CPU ${pct(crc.cpu.commitment)} → ${pct(a.commitment.cpu)}, memory ${pct(crc.memory.commitment)} → ${pct(a.commitment.memory)} committed; bound by cpu\\. Advisory: nothing is held\\.`));
    assert.equal(await page.evaluate(() => document.activeElement?.getAttribute("role")), "status");
    await c.getByRole("group", { name: "Size" }).getByRole("button", { name: /^small/ }).click();
    assert.equal(await c.getByText("200 OK · fits").count(), 0, "a new choice is a new question");
    await c.getByRole("group", { name: "Size" }).getByRole("button", { name: /^medium/ }).click();
    assert.equal(await c.getByText("200 OK · fits").count(), 0, "and the choice asked before is a new question too, as the mockup's setChk()");
    api.state.round.check = () => ({ status: "unknown", commitment: null, bindingResource: null, fresh: false, reason: "no fresh complete snapshot of CRC" });
    await c.getByRole("button", { name: "Check", exact: true }).click();
    await c.getByText("200 OK · unknown").waitFor();
    assert.match(await c.innerText(), /CRC has no fresh complete snapshot \(no fresh complete snapshot of CRC\): the check cannot say it fits\./);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("C-R stored reports: a requester sees which permission is missing and makes no call; an operator the placement backtests cell by cell, and the rebalance reports' empty state", async () => {
    {
      const { context, page, errors } = await fresh();
      await capacity(page);
      const c = card(page, "cx-reports");
      await c.getByText("Not shown: reports:read is not granted").waitFor();
      assert.match(await c.innerText(), /The stored reports need reports:read, which ola's roles do not grant \(cmapi-requester\)\. cmapi-operator and cmapi-admin hold it: ask the platform team\./);
      assert.equal(seen((x) => x.path === "/api/v1/capacity/reports").length, 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ user: "operator" });
      await capacity(page);
      const c = card(page, "cx-reports");
      await c.locator("table").waitFor();
      const r = SAMPLES.operations.capacity_capacity_reports.response.body.items[0];
      assert.deepEqual(await cellsOf(page, "Placement backtests"), [[`${r.periodStart} → ${r.periodEnd}`, "1", "0", "0", "1", "not known yet"]]);
      await c.getByRole("group", { name: "Report kind" }).getByRole("button", { name: "Rebalance reports" }).click();
      await c.getByText("No rebalance report is stored for the nonprod instance yet. The weekly rebalance run writes one.").waitFor();
      assert.deepEqual(seen((x) => x.path === "/api/v1/capacity/reports").map((x) => x.query.kind), ["placement-backtest", "rebalance"]);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("C-A usage analysis by cluster: the verdict chips count each kind from the kind's own answer (#994), the rows of one kind cell by cell, Open in Quotas; Run sweep now off for a requester, queued then already queued for an operator", async () => {
    {
      const { context, page, errors } = await fresh();
      await capacity(page);
      const c = card(page, "cx-analysis");
      await c.getByRole("group", { name: "Cluster to analyse" }).getByRole("button", { name: "CRC", exact: true }).click();
      const chips = async () => (await c.getByRole("group", { name: "Verdict" }).getByRole("button").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim());
      await c.getByRole("group", { name: "Verdict" }).getByRole("button", { name: /^waste 3/ }).waitFor();
      assert.deepEqual(await chips(), ["risk 1", "waste 3", "info 0", "ok 0"], "each kind's count, beside the rows of one");
      assert.deepEqual(await cellsOf(page, "Namespaces by verdict"), [["ledger-dev", "payments", "quota-tight · memory", "risk", "—", "Open in Quotas"]]);
      await c.getByRole("group", { name: "Verdict" }).getByRole("button", { name: /^waste/ }).click();
      await c.getByText(/analysis\/namespaces\?kind=waste&limit=10/).waitFor();
      // The chips read "…" until the kind's own answer arrives (#994), after the footer names its query: wait for the counts and
      // the rows, not the footer (#1002; CI read them in that gap).
      await c.getByRole("group", { name: "Verdict" }).getByRole("button", { name: /^waste 3/ }).waitFor();
      await c.locator("table[aria-label='Namespaces by verdict'] tbody tr").filter({ hasText: "audit-dev" }).waitFor();
      // #994: the kind's answer counts every kind over the other filters, so the chips need no second read.
      assert.deepEqual(seen((x) => x.path === "/api/v1/clusters/CRC/analysis/namespaces").map((x) => x.query.kind ?? "(none)"), ["risk", "waste"], "one read for each kind chosen, and none without a kind");
      assert.deepEqual(await chips(), ["risk 1", "waste 3", "info 0", "ok 0"], "the counts of the kind's answer");
      assert.deepEqual(await cellsOf(page, "Namespaces by verdict"), [["audit-dev", "payments", "idle · cpu", "waste", ridOf("CRC", "audit-dev"), "Open in Quotas"],
        ["held-dev", "payments", "quota-oversized · cpu", "waste", ridOf("CRC", "held-dev"), "Open in Quotas"], ["payments-dev", "payments", "requests-oversized", "waste", ridOf("CRC", "payments-dev"), "Open in Quotas"]]);
      // The header counts open recommendations from its own request, which may still read "…" (review of #1004): wait for it.
      await c.locator(".pf-v6-c-card__header .pf-v6-c-label").filter({ hasText: /^3 open recommendations on CRC$/ }).waitFor();
      assert.match(await c.innerText(), /GET \/api\/v1\/clusters\/CRC\/analysis\/namespaces\?kind=waste&limit=10 · GET …\/analysis\/recommendations\?state=open \(capacity:read\)\. POST …\/analysis\/sweeps:run \(operations:run\) runs the day's sweep now\. 1–3 of 3\./);
      const off = c.getByRole("button", { name: "Run sweep now" });
      assert.equal(await off.getAttribute("aria-disabled"), "true");
      assert.equal(await page.locator("#cx-sweep-why").innerText(), "Run sweep now needs operations:run in dev. The API answers 403 forbidden.");
      await c.getByRole("button", { name: "Open in Quotas: payments-dev" }).click();
      await page.waitForURL((u) => u.hash === "#quotas?ns=CRC%2Fpayments-dev" || u.hash === "#quotas?ns=CRC/payments-dev");
      await card(page, "nx-drift").waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ user: "operator" });
      await capacity(page);
      const c = card(page, "cx-analysis");
      await c.getByRole("group", { name: "Cluster to analyse" }).getByRole("button", { name: "CRC", exact: true }).click();
      await c.getByRole("button", { name: "Run sweep now" }).click();
      const p = page.locator("#cx-sweep-panel");
      assert.match(await p.innerText(), /Run CRC's usage sweep now\?/);
      await p.getByRole("button", { name: "Run sweep now" }).click();
      await p.getByText("202 Accepted · queued").waitFor();
      await p.getByRole("button", { name: "Close" }).click();
      await c.getByRole("button", { name: "Run sweep now" }).click();
      await page.locator("#cx-sweep-panel").getByRole("button", { name: "Run sweep now" }).click();
      await page.locator("#cx-sweep-panel").getByText("202 Accepted · already queued").waitFor();
      assert.deepEqual(seen((x) => x.method === "POST" && x.path.endsWith("/analysis/sweeps:run")).map((x) => [x.path, x.key]), [["/api/v1/clusters/CRC/analysis/sweeps:run", null], ["/api/v1/clusters/CRC/analysis/sweeps:run", null]]);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  // ------------------------------------------------------------------ The mockup's words, both ways (#879's rule for built regions)
  await check("Q-6 the round's cards say what the mockup's regions say, and add only what MOCKUP-CONTRACT.md lists", async () => {
    const mockup = withoutProposed(readFileSync(join(app, "..", "mockups", "portal", "Main.dc.html"), "utf8"));
    const region = (from, to) => mockup.slice(mockup.indexOf(from), mockup.indexOf(to) + to.length);
    const textsOf = (block) => [...new Set(block.replace(/<[^>]+>/g, "\n").replaceAll("&amp;", "&").replaceAll("&lt;", "<").replaceAll("&gt;", ">").split(/\n|\{\{[^}]+\}\}/).map((t) => t.replace(/\s+/g, " ").trim()).filter(Boolean))];
    const QUOTAS_ROUND = region('<div class="card" data-component="row-list" data-dataset="drift">', "renders it again through ordinary requests.</p>");
    const CAPACITY_ROUND = region('<div class="card" data-component="row-list" data-dataset="fleetHistory">', "runs the day's sweep now. {{cx.an.range}}.</p>");
    // The mockup's strings that the page does not show, with why (MOCKUP-CONTRACT.md, "Where the round's cards differ").
    const MOCKUP_ONLY = ["at main @", "Mockup only: show a custom namespace's plan"];
    const shown = [];
    const take = async (page, ids) => shown.push(...await page.evaluate((sel) => [...document.querySelectorAll(sel)].flatMap((el) => {
      const out = [];
      const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) if (walker.currentNode.nodeValue.trim()) out.push(walker.currentNode.nodeValue.replace(/\s+/g, " ").trim());
      return out;
    }), ids));
    // The analysis card renders its rows or its empty sentence only after its own read: wait for one before reading (#1002).
    const analysed = (page) => card(page, "cx-analysis").locator("table").or(card(page, "cx-analysis").getByText("No namespace on this cluster has this verdict today.")).first().waitFor();
    const QUOTA_IDS = "#nx-drift, #nx-analysis, #nx-limits, #nx-meta, #nx-roles, #tier-card";
    const CAPACITY_IDS = "#cx-history, #cx-check, #cx-reports, #cx-analysis";
    const ready = async (page) => {
      await card(page, "nx-roles").locator("table").first().waitFor();
      await card(page, "nx-limits").locator("table").waitFor();
      await card(page, "nx-analysis").locator("table").waitFor();
      await card(page, "tier-card").getByText(/^No namespace on this tier is in this state\.$|^\d+–\d+ of \d+$/).first().waitFor();
    };
    {
      // An operator: every action offered, each confirmation asked, checked and answered.
      const { context, page, errors } = await fresh({ user: "operator" });
      await quotas(page);
      await ready(page);
      await take(page, QUOTA_IDS);
      await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
      await page.locator("#nx-rec-panel").getByRole("button", { name: "Check (dry run)" }).click();
      await page.locator("#nx-rec-panel").getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
      await take(page, QUOTA_IDS);
      await page.locator("#nx-rec-panel").getByRole("button", { name: "Apply recommendation" }).click();
      await card(page, "nx-analysis").getByText("Not open any more").waitFor();
      await take(page, QUOTA_IDS);
      await page.locator("#nx-rec-panel").getByRole("button", { name: "Close" }).click();
      await card(page, "nx-limits").getByRole("button", { name: "Change some limits" }).click();
      await take(page, QUOTA_IDS);
      await page.locator("#tier-card").getByRole("group", { name: "Catalog tier" }).getByRole("button", { name: /^small/ }).click();
      await page.locator("#tier-card").getByRole("button", { name: /^Re-render \d+ outdated$/ }).click();
      await take(page, QUOTA_IDS);
      await capacity(page);
      await card(page, "cx-reports").locator("table").waitFor();
      await analysed(page);
      await card(page, "cx-check").getByRole("button", { name: "Check", exact: true }).click();
      await card(page, "cx-check").getByText(/200 OK/).waitFor();
      await card(page, "cx-analysis").getByRole("button", { name: "Run sweep now" }).click();
      await take(page, CAPACITY_IDS);
      await card(page, "cx-analysis").getByRole("group", { name: "Cluster to analyse" }).getByRole("button", { name: "OCP_GF9", exact: true }).click();
      await card(page, "cx-analysis").getByText("The cluster did not answer").waitFor();
      // The callout comes from the capacity page already read; OCP_GF9's list comes from its own read: wait for it (#1006).
      await card(page, "cx-analysis").getByText("No namespace on this cluster has this verdict today.").waitFor();
      await take(page, CAPACITY_IDS);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // A requester: the offers that are off, with why, and the reports it may not read.
      const { context, page, errors } = await fresh();
      await quotas(page);
      await ready(page);
      await take(page, QUOTA_IDS);
      await capacity(page);
      await card(page, "cx-reports").getByText("Not shown: reports:read is not granted").waitFor();
      await analysed(page);
      await take(page, CAPACITY_IDS);
      assert.deepEqual(errors, []);
      await context.close();
    }
    const fromMockup = [...textsOf(QUOTAS_ROUND), ...textsOf(CAPACITY_ROUND)].filter((t) => !MOCKUP_ONLY.includes(t));
    const squeeze = (t) => t.replace(/\s+/g, "");
    const all = squeeze(shown.join(" "));
    assert.deepEqual(fromMockup.filter((t) => !all.includes(squeeze(t))), [], "each string of the mockup's regions is on the page");
    // What the page says that the mockup's template does not: the mockup's logic builds it (nsExtras(), tiersView(),
    // capExtras()) with the API's values, or the contract lists it as the portal's own.
    // What the page says beyond the template's own text, each as the mockup's logic builds it (nsExtras(), tiersView(),
    // capExtras(), roundPanel()) from the API's values, or as MOCKUP-CONTRACT.md lists it ("Where the round's cards differ").
    // Matched whole: a looser pattern would let an invented sentence through.
    const NS = "[a-z][a-z0-9-]+", CL = "[A-Z][A-Z0-9_]*", RID = "[0-9a-f-]{36}", REQ = "req-\\d{8}-\\d{4}", ETAG = "[0-9a-f]{16}", Q = "\\d+(\\.\\d+)?(m|Mi|Gi|Ki)?";
    const KNOWN = [
      // The cards' titles with the namespace, a key, a field path or a role of the answer, the marks and the actions' words.
      new RegExp(`^(Drift from Git|Usage and analysis|Container limits|Labels and annotations|Roles and role bindings) · ${NS}$`), /^tier [a-z]+$/, /^[a-z0-9.-]+\/[a-z0-9.-]+$|^spec\.[a-z.]+$/,
      /^(Cluster)?Role [a-z0-9:-]+$/, /^[✓!✕—]$/, /^(Apply recommendation|Change limits|Set limits|Dismiss recommendation|Keep it open|Placement backtests|Rebalance reports)$/,
      // The library's words for screen readers, and the blank column's name.
      /^(Success|Warning|Danger|Info) alert:$/, /^Action$/,
      // The API's values in cells: names, quantities, keys, owners, days, counts and the JSON of an answer.
      new RegExp(`^(${CL}|${NS}|${REQ}|${ETAG}|${Q}|${Q} \\/ ${Q}|\\d+ (cores|days)|\\d+%|cc-\\d+|[a-z.-]+@[a-z0-9.]+|Prune=confirm,ServerSideApply=true)$`),
      new RegExp(`^(${CL}|${NS})\\/${NS}(-quota)?$`), /^ResourceQuota\/[a-z-]+-quota$/, /^limitRange\.container\.(default|defaultRequest|max)\.(cpu|memory)$/,
      /^(cpu \(cores\)|memory \(Gi\))$/, /^(Direction|Proposed|Current|Frees|Adds|Changes|Why|Method|Expires|Call|Permission|Change|Body)$/,
      /^(past warn|get, list pods|none|not cmapi|not compared|not known yet|All|Outdated|Current|Today|Open in Quotas|Open at current step|Cancel|Not now|Close|Approval|Capacity on [A-Z][A-Z0-9_]*|If-Match matches the ETag|New quota vs 14-day peak)$/,
      /^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d+$/, /^\d{4}-\d{2}-\d{2} → \d{4}-\d{2}-\d{2}$/, /^\d+–\d+ of \d+$|^0 namespaces$/, /^\d+ cores · \d+Gi$/,
      /^(ServiceAccount|Group|User) .+$/, /^(waste|risk|info|ok) · [a-z-]+( · (cpu|memory))?$/, /^[a-z-]+ · (cpu|memory)$/,
      /^\d+ open recommendations? on [A-Z][A-Z0-9_]*$/, /^\{|^"|^\}|^\]|^\[|^HTTP \d{3} · application\//,
      // The cards' sentences, each built from the API's answer as MOCKUP-CONTRACT.md lists it.
      /^The cluster differs from Git\. Argo CD's self-heal, or the next request on the namespace, puts Git's values back\.$/,
      new RegExp(`^GET /api/v1/clusters/${CL}/namespaces/${NS}/drift \\(objects:read\\): cmapi's own read of the cluster beside Git, compared on .+, at Git's default branch @ [0-9a-f]{7}\\.$`),
      /^Pods request .+ over 14 days: \d+%, below [a-z]+'s floor of \d+%\.( Pods request .+)?$/,
      new RegExp(`^Sweep of [A-Z][a-z]{2} \\d+ · (complete|partial|failed) · coverage [\\d.]+ of 14 days · not measured: [a-z, -]+\\. GET …/namespaces/${NS}/usage\\?window=14d and …/analysis \\(capacity:read\\)\\.$`),
      new RegExp(`^Recommendation ${RID}$`), /^(custom|tier [a-z]+): \d+ cores · \d+ Gi · \d+ pods$/, /^\d+ cores · \d+ Gi · \d+ pods \(tier [a-z]+\)$/, /^\d+ cores and \d+ Gi of quota on [A-Z][A-Z0-9_]*$/,
      /^CPU requests: p95 × headroom, .+$/, /^[A-Z][a-z]{2} \d+, if not acted on$/, new RegExp(`^Applied: request ${REQ} carries it\\.$`),
      /^Tier [a-z]+: the namespace keeps its tier's LimitRange\. custom: false · no overrides · storage limits (on|off)$/,
      new RegExp(`^GET …/namespaces/${NS}/(limitrange \\(objects:read\\)\\. PATCH changes some values|metadata \\(objects:read\\): each key|roles and …/rolebindings \\(objects:read\\): each binding as it is, with who made it\\.$)`),
      /^GET \/api\/v1\/tiers\/[a-z]+ · GET \/api\/v1\/tiers\/[a-z]+\/namespaces\?(state=[a-z]+&)?limit=10 \(objects:read\)\. A namespace is outdated/,
      new RegExp(`^Apply recommendation ${RID} to ${NS}\\?$`), /^This opens an ordinary quota change through the pipeline, with the evidence in its pull request\. The approval rules decide it like any change\.$/,
      new RegExp(`^POST …/namespaces/${NS}/recommendations/${RID}:apply · If-Match "${ETAG}" · Idempotency-Key$`), /^quotas:write( and namespaces:write)? in [a-z]+$/, /^operations:run in [a-z]+$/,
      /^requests\.cpu \d+ → \d+ · requests\.memory \d+Gi → \d+Gi · tier [a-z]+$/, /^Justification \(optional\)$/, /^Added before the evidence in the request's justification\.$/,
      /^The check passed \(dry run, 200\)\. Nothing is written yet\.$/, /^No approval needed: [a-z]+-change needs none, and the request is approved at once\.$/, /^fits: a decrease frees quota$/,
      /^cpu [\d.]+× · memory [\d.]+×$/, /^[a-z]+-change: none needed$/, /^The check passed\. [A-Z][a-z ]+ sends this plan\.$/, /^Press Check \(dry run\) first: [A-Z][a-z ]+ stays off until a check passes\.$/,
      new RegExp(`^202 Accepted · ${REQ} · (approved|pending_approval)$`), /^Approved at once: the bot's pull request opens now\. The recommendation is applied, with this request's ID\.$/,
      new RegExp(`^Change container limits of ${NS}$`), /^PATCH changes the values you give and keeps the others\. A value beyond the tier adds the beyond-tier approval\.$/,
      new RegExp(`^PATCH …/namespaces/${NS}/limitrange · If-Match "${ETAG}" · Idempotency-Key$`), /^A (CPU|memory) quantity, for example (4 or 500m|8Gi)\. Tier [a-z]+: [\dA-Za-z]+\.$/,
      /^Re-render \d+ outdated$/, /^Re-render the \d+ outdated namespaces of tier [a-z]+\?$/, /^This starts the tiers-rerender operation\. /, /^POST \/api\/v1\/operations · Idempotency-Key$/, /^Start the operation$/,
      /^\d+ days$/, /^\d+% · \+[\d.]+ pt a day$/, /^\d+% · (past warn|\d+ days to warn)$/,
      /^GET \/api\/v1\/capacity\/history\?groupBy=environment&resolution=1d and GET \/api\/v1\/capacity\/forecast/,
      /^200 OK · (fits|warn|exceeded|unknown)$/, /^Tier [a-z]+ on [A-Z][A-Z0-9_]*: CPU \d+% → \d+%, memory \d+% → \d+% committed; bound by (cpu|memory)\. Advisory: nothing is held\.$/,
      /^POST \/api\/v1\/capacity:check · \{"clusterId":"[A-Z][A-Z0-9_]*","tier":"[a-z]+"\} \(capacity:read\)\. It changes nothing, so it needs no confirmation\.$/,
      /^GET \/api\/v1\/capacity\/reports\?kind=[a-z-]+ \(reports:read\)\. A backtest replays/,
      /^Run [A-Z][A-Z0-9_]*'s usage sweep now\?$/, /^The worker reads [A-Z][A-Z0-9_]*'s namespaces from its Thanos at one instant, /, /^POST \/api\/v1\/clusters\/[A-Z][A-Z0-9_]*\/analysis\/sweeps:run$/,
      /^GET \/api\/v1\/clusters\/[A-Z][A-Z0-9_]*\/analysis\/namespaces\?kind=[a-z]+&limit=10 · GET …\/analysis\/recommendations\?state=open \(capacity:read\)\. POST …\/analysis\/sweeps:run \(operations:run\) runs the day's sweep now\. (\d+–\d+ of \d+|0 namespaces)\.$/,
      /^[A-Z][A-Z0-9_]* is (unreachable|not imported): the last sweep's verdicts stay, dated, and the next sweep skips it\.$/,
      /^Run sweep now needs operations:run in [a-z]+\. The API answers (403 forbidden|404 cluster-not-found)\.$/,
      /^Re-rendering needs operations:run in [a-z, ]+\. The API answers 403 (forbidden|environment-forbidden)\.$/,
      /^The stored reports need reports:read, which [a-z.]+'s roles do not grant \([a-z, -]+\)\. cmapi-operator and cmapi-admin hold it: ask the platform team\.$/
    ];
    const reference = squeeze([QUOTAS_ROUND, CAPACITY_ROUND].join(" ").replace(/<[^>]+>/g, " "));
    const added = [...new Set(shown)].filter((t) => !reference.includes(squeeze(t)) && !KNOWN.some((re) => re.test(t)));
    writeFileSync(join(out, "q6-added.json"), JSON.stringify(added, null, 1));
    assert.deepEqual(added, [], "no string that neither the mockup's regions nor the listed patterns have");
    console.log(`  ${fromMockup.length} strings of the mockup's regions found on the page; ${new Set(shown).size} strings shown, each the mockup's or a listed pattern's`);
  });

  // ------------------------------------------------------------------ Layout and axe, at three widths and in both themes
  const VIEWS = [
    ["detail", async (page) => { await quotas(page); await card(page, "nx-roles").locator("table").first().waitFor(); await card(page, "nx-analysis").locator("table").waitFor(); }],
    ["apply checked", async (page) => { await quotas(page); await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
      await page.locator("#nx-rec-panel").getByRole("button", { name: "Check (dry run)" }).click(); await page.locator("#nx-rec-panel").getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor(); }],
    ["dismiss asked", async (page) => { await quotas(page); await card(page, "nx-analysis").getByRole("button", { name: "Dismiss", exact: true }).click();
      await page.locator("#nx-rec-reason").fill("Month-end batch"); await page.locator("#nx-rec-panel").getByText(/^Before Dismiss recommendation/).waitFor(); }],
    ["limits refused", async (page) => { await quotas(page); await card(page, "nx-limits").getByRole("button", { name: "Change some limits" }).click(); await page.locator("#nx-lim-cpu").fill("4");
      await page.locator("#nx-lim-panel").getByRole("button", { name: "Check (dry run)" }).click(); await page.locator("#nx-lim-panel").getByText(/The check failed/).waitFor(); }],
    ["tier rerender", async (page) => { await quotas(page); await card(page, "tier-card").getByRole("group", { name: "Catalog tier" }).getByRole("button", { name: /^small/ }).click();
      await card(page, "tier-card").getByRole("button", { name: /^Re-render \d+ outdated$/ }).click(); await page.locator("#tr-run-panel").waitFor(); }],
    ["capacity", async (page) => { await capacity(page); await card(page, "cx-reports").locator("table").waitFor(); await card(page, "cx-check").getByRole("button", { name: "Check", exact: true }).click();
      await card(page, "cx-check").getByText(/200 OK/).waitFor(); await card(page, "cx-analysis").locator("table tbody tr").first().waitFor(); }],
    ["sweep", async (page) => { await capacity(page); await card(page, "cx-analysis").getByRole("button", { name: "Run sweep now" }).click(); await page.locator("#cx-sweep-panel").waitFor(); }]
  ];
  // One check for each width and theme: seven views each, under the check's 90 s in the installed Chrome too.
  for (const width of [390, 820, 1440]) for (const theme of ["light", "dark"]) {
    await check(`Q-V the round's views at ${width} px, ${theme}: no sideways scroll of the page or of a table's own box, no placeholder, no serious or critical axe finding`, async () => {
      let scans = 0;
      {
        for (const [name, reach] of VIEWS) {
          const { context, page, errors } = await fresh({ user: "operator", width });
          expectedStatus = [422];
          if (theme === "dark") await page.addInitScript(() => { try { localStorage.setItem("cmapi-theme", "dark"); } catch { /* none */ } });
          await reach(page);
          if (theme === "dark") await page.evaluate(() => document.documentElement.classList.add("pf-v6-theme-dark"));
          await page.waitForTimeout(150);
          const wide = await page.evaluate(() => ({ doc: document.documentElement.scrollWidth - document.documentElement.clientWidth,
            boxes: [...document.querySelectorAll("#root [id^=nx-] .pf-v6-c-scroll-inner-wrapper, #root #tier-card .pf-v6-c-scroll-inner-wrapper, #root [id^=cx-] .pf-v6-c-scroll-inner-wrapper")]
              .map((b) => b.scrollWidth - b.clientWidth).filter((d) => d > 1) }));
          assert.equal(wide.doc, 0, `${name} ${width} ${theme}: no sideways scroll of the page`);
          assert.deepEqual(wide.boxes, [], `${name} ${width} ${theme}: no table scrolls sideways in its own box`);
          const text = await page.locator("#root").innerText();
          assert.ok(!/\{\{|undefined|NaN/.test(text), `${name} ${width} ${theme}: no leftover placeholder`);
          const scan = await axeAtRest(page, { include: ["#root"] });
          scans++;
          assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe on ${name} at ${width} ${theme}`);
          if (shots) await page.screenshot({ path: join(shots, `${name.replace(/\s+/g, "-")}-${width}-${theme}.png`), fullPage: true });
          assert.deepEqual(errors, []);
          await context.close();
        }
      }
      console.log(`  ${VIEWS.length} views, ${scans} axe scans`);
    });
  }

  // ------------------------------------------------------------------ Review of PR #990 (reviewer 1)
  await check("R1-S a 412 at the send: the namespace is read again, the same write is planned on its new etag, the new plan is shown in place of the refusal, nothing is sent until the person confirms it, and the send keeps its key", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [412];
    await quotas(page);
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
    const p = page.locator("#nx-rec-panel");
    const r = rec(), first = api.state.etags.get("CRC/payments-dev");
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    // Another change reaches the folder between the check and the send.
    api.state.etags.set("CRC/payments-dev", "f00dfeedf00dfeed");
    const calls = (dry) => seen((x) => x.path.endsWith(`${r.id}:apply`) && (x.query.dryRun === "true") === dry);
    await p.getByRole("button", { name: "Apply recommendation" }).click();
    // Wait for the data: the plan made on the new etag, not the status line, which the page writes from the refusal (#1007).
    await p.locator(".pf-v6-c-list li").filter({ hasText: "If-Match matches the ETag f00dfeedf00dfeed" }).waitFor();
    await page.waitForFunction(() => /checked again on its new ETag/.test(document.querySelector("#nx-rec-status")?.textContent ?? ""));
    assert.deepEqual(calls(false).map((x) => x.ifMatch), [`"${first}"`], "the stale etag is sent once, and the write is not sent again by the page");
    assert.deepEqual(calls(true).map((x) => x.ifMatch), [`"${first}"`, '"f00dfeedf00dfeed"'], "the same write is planned on the new etag");
    // The person confirms a plan they can read: the new plan's checks are on the page, with the etag it was made at.
    const checks = (await p.locator(".pf-v6-c-list li").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim());
    assert.equal(checks[0], "✓ If-Match matches the ETag f00dfeedf00dfeed", "the plan made on the new etag is shown");
    assert.match(await p.innerText(), /The check passed \(dry run, 200\)\. Nothing is written yet\./);
    assert.doesNotMatch(await p.innerText(), /check again\./, "no instruction to check again beside a check that was made again");
    await page.waitForTimeout(300);
    assert.equal(calls(false).length, 1, "no send without the person");
    await p.getByRole("button", { name: "Apply recommendation" }).click();
    await p.getByText(/202 Accepted · req-/).waitFor();
    const sent = calls(false);
    assert.deepEqual(sent.map((x) => x.ifMatch), [`"${first}"`, '"f00dfeedf00dfeed"']);
    assert.match(sent[0].key, UUID);
    assert.equal(sent[1].key, sent[0].key, "the same write keeps its key");
    assert.deepEqual(errors, []);
    await context.close();
  });

  // ------------------------------------------------------------------ #1007: a refusal for the etag, with the read again held
  // The stand-in holds the namespace's read again, so the moment between the 412 and the plan on the new etag is always seen.
  /** Waits until the stand-in has recorded a call: it records each call before it holds or answers it. */
  const recorded = async (page, done, what) => {
    for (let i = 0; i < 100 && !done(); i++) await page.waitForTimeout(50);
    assert.ok(done(), what);
  };
  const nsReads = (r) => seen((x) => x.method === "GET" && x.path === `/api/v1/clusters/${r.clusterId}/namespaces/${r.name}`).length;

  await check("1007-S a 412 at the send, the read again held: until the plan on the new etag is back, the status says the namespace is being read again and the write checked, never that it was, and Apply recommendation stays off; then that plan turns it on, and the send keeps its key", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [412];
    await quotas(page);
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
    const p = page.locator("#nx-rec-panel"), status = page.locator("#nx-rec-status");
    const confirm = p.getByRole("button", { name: "Apply recommendation" });
    const r = rec(), first = api.state.etags.get("CRC/payments-dev");
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    // Another change reaches the folder between the check and the send; every read of payments-dev is held from now on.
    api.state.etags.set("CRC/payments-dev", "f00dfeedf00dfeed");
    let readBack, planBack;
    api.state.hold = { match: (x) => x.method === "GET" && /payments-dev/.test(x.path) && !x.path.includes(":"), until: new Promise((resolve) => { readBack = resolve; }) };
    const calls = (dry) => seen((x) => x.path.endsWith(`${r.id}:apply`) && (x.query.dryRun === "true") === dry);
    const before = nsReads(PAY);
    await confirm.click();
    // The data: the API's 412 on the page, and the namespace's read again, which the stand-in holds.
    await p.getByText("412 precondition-failed · not sent").waitFor();
    await recorded(page, () => nsReads(PAY) > before, "the namespace is read again");
    assert.equal(await status.innerText(), "The namespace changed in Git: it is being read again, and this write will be checked on its new ETag. Apply recommendation stays off until then.");
    assert.equal(await confirm.getAttribute("aria-disabled"), "true", "the stale write is not offered");
    assert.match(await p.innerText(), /Another change reached payments-dev's folder\. No request was stored and nothing was written to Git\./);
    assert.doesNotMatch(await p.innerText(), /was read again|checked again|check again/, "nothing says the namespace was read or checked again before it was");
    await confirm.click({ force: true });
    await page.waitForTimeout(300);
    assert.deepEqual(calls(false).map((x) => x.ifMatch), [`"${first}"`], "the stale etag is sent once");
    // A justification typed while the read is held keeps the refusal, and Check sends nothing until the read answers
    // (the review of #1009, finding 1). The field is emptied again, so the send below is the same write with the same key.
    const held = await status.innerText(), why = page.locator("#nx-rec-why");
    await why.fill("The service owner reviewed this.");
    assert.equal(await confirm.getAttribute("aria-disabled"), "true", "a justification does not turn the stale write back on");
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await confirm.click({ force: true });
    await page.waitForTimeout(300);
    assert.equal(calls(true).length, 1, "Check sends no dry run while the read is held");
    assert.equal(calls(false).length, 1, "the stale etag is still sent once");
    await why.fill("");
    assert.equal(await status.innerText(), held);
    // The read answers; the dry run on the new etag is held in its turn.
    api.state.hold = { match: (x) => x.method === "POST" && x.path.endsWith(`${r.id}:apply`) && x.query.dryRun === "true" && x.ifMatch === '"f00dfeedf00dfeed"',
      until: new Promise((resolve) => { planBack = resolve; }) };
    readBack();
    await recorded(page, () => calls(true).length === 2, "the same write is checked on the new etag");
    assert.equal(await status.innerText(), "The namespace changed in Git: it was read again, and this write is being checked on its new ETag. Apply recommendation stays off until then.");
    assert.equal(await confirm.getAttribute("aria-disabled"), "true", "Apply recommendation waits for the plan on the new etag");
    api.state.hold = null;
    planBack();
    await p.locator(".pf-v6-c-list li").filter({ hasText: "If-Match matches the ETag f00dfeedf00dfeed" }).waitFor();
    assert.deepEqual(calls(true).map((x) => x.ifMatch), [`"${first}"`, '"f00dfeedf00dfeed"']);
    assert.equal(await status.innerText(), "The namespace changed in Git: it was read again, and checked again on its new ETag. Apply recommendation sends this plan.");
    assert.equal(await confirm.getAttribute("aria-disabled"), null);
    assert.equal(calls(false).length, 1, "nothing is sent until the person confirms");
    await confirm.click();
    await p.getByText(/202 Accepted · req-/).waitFor();
    const sent = calls(false);
    assert.deepEqual(sent.map((x) => x.ifMatch), [`"${first}"`, '"f00dfeedf00dfeed"']);
    assert.match(sent[0].key, UUID);
    assert.equal(sent[1].key, sent[0].key, "the same write keeps its key");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("1007-C a 412 of the check, the read again held: Change limits says the namespace is being read again and stays off until the plan on the new etag is back, then says it was checked again and turns on", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [412];
    await quotas(page, LEDGER);
    await card(page, "nx-limits").getByRole("button", { name: "Change some limits" }).click();
    const p = page.locator("#nx-lim-panel"), status = page.locator("#nx-lim-status");
    const confirm = p.getByRole("button", { name: "Change limits", exact: true });
    await page.locator("#nx-lim-cpu").fill("2");
    const first = api.state.etags.get("CRC/ledger-dev");
    api.state.etags.set("CRC/ledger-dev", "f00dfeedf00dfeed");
    let readBack;
    api.state.hold = { match: (x) => x.method === "GET" && /ledger-dev/.test(x.path) && !x.path.includes(":"), until: new Promise((resolve) => { readBack = resolve; }) };
    const before = nsReads(LEDGER);
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check failed: 412 precondition-failed · nothing written").waitFor();
    await recorded(page, () => nsReads(LEDGER) > before, "the namespace is read again");
    assert.equal(await status.innerText(), "The namespace changed in Git: it is being read again, and this write will be checked on its new ETag. Change limits stays off until then.");
    assert.equal(await confirm.getAttribute("aria-disabled"), "true");
    api.state.hold = null;
    readBack();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    assert.deepEqual(seen((x) => x.method === "PATCH" && x.path === nsPath(LEDGER, "limitrange")).map((x) => [x.query.dryRun, x.ifMatch]), [["true", `"${first}"`], ["true", '"f00dfeedf00dfeed"']]);
    assert.equal(await status.innerText(), "The namespace changed in Git: it was read again, and checked again on its new ETag. Change limits sends this plan.");
    assert.equal(await confirm.getAttribute("aria-disabled"), null);
    assert.deepEqual(errors, []);
    await context.close();
  });

  // ------------------------------------------------------------------ #1008: the read again fails, or finds the etag refused
  /** Reads a status once the data it follows is on the page: the status may come a render after that data. */
  const settles = async (page, locator, expected) => {
    for (let i = 0; i < 100 && (await locator.innerText()) !== expected; i++) await page.waitForTimeout(50);
    assert.equal(await locator.innerText(), expected);
  };
  const PAY_PATH = `/api/v1/clusters/${PAY.clusterId}/namespaces/${PAY.name}`;
  const READING = "The namespace changed in Git: it is being read again, and this write will be checked on its new ETag. Apply recommendation stays off until then.";

  await check("1008-F a 412 at the send, then the read again fails (503): held, the status says it is being read again; after the 503 it says the namespace could not be read again, in the API's words, and Apply recommendation stays off; Check (dry run) reads it again, the plan on the new etag turns Apply on, and the send keeps its key", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [412, 503];
    await quotas(page);
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
    const p = page.locator("#nx-rec-panel"), status = page.locator("#nx-rec-status");
    const confirm = p.getByRole("button", { name: "Apply recommendation" });
    const r = rec(), first = api.state.etags.get("CRC/payments-dev");
    const calls = (dry) => seen((x) => x.path.endsWith(`${r.id}:apply`) && (x.query.dryRun === "true") === dry);
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    // Another change reaches the folder; the namespace's read again is held, then answered 503.
    api.state.etags.set("CRC/payments-dev", "f00dfeedf00dfeed");
    api.state.answers.push({ route: `GET ${PAY_PATH}`, status: 503, body: { type: "https://cmapi.ephico2real.com/problems/cluster-unreachable", title: "cluster-unreachable", status: 503, code: "cluster-unreachable", detail: "Cannot read payments-dev on CRC: connection refused" } });
    let readBack;
    api.state.hold = { match: (x) => x.method === "GET" && x.path === PAY_PATH, until: new Promise((resolve) => { readBack = resolve; }) };
    const before = nsReads(PAY);
    await confirm.click();
    await p.getByText("412 precondition-failed · not sent").waitFor();
    await recorded(page, () => nsReads(PAY) > before, "the namespace is read again");
    assert.equal(await status.innerText(), READING);
    assert.equal(await confirm.getAttribute("aria-disabled"), "true");
    api.state.hold = null;
    readBack();
    // The data: the 503 leaves the namespace with no etag, which the call row shows.
    await p.getByText('If-Match "—"').waitFor();
    await settles(page, status, "The namespace changed in Git, and it could not be read again: Cannot read payments-dev on CRC: connection refused. Press Check (dry run) to read it again; Apply recommendation stays off until a check passes.");
    assert.equal(await confirm.getAttribute("aria-disabled"), "true", "the stale write is not offered");
    assert.deepEqual(calls(true).map((x) => x.ifMatch), [`"${first}"`], "no dry run without an etag read again");
    // A justification typed after the failure keeps it (the review of #1009, finding 1), through the read again below.
    await p.locator("#nx-rec-why").fill("Reviewed");
    assert.equal(await confirm.getAttribute("aria-disabled"), "true", "a justification does not turn the stale write back on");
    assert.match(await status.innerText(), /could not be read again/);
    // The person reads it again: this read answers 200 with the new etag. It is held first: while it is out, the status says
    // the namespace is being read again, not what the read before it answered (reviewer 2 of #1009).
    const reads = nsReads(PAY);
    let again;
    api.state.hold = { match: (x) => x.method === "GET" && x.path === PAY_PATH, until: new Promise((resolve) => { again = resolve; }) };
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await recorded(page, () => nsReads(PAY) > reads, "Check reads the namespace again");
    await settles(page, status, READING);
    assert.equal(await confirm.getAttribute("aria-disabled"), "true");
    api.state.hold = null;
    again();
    await p.locator(".pf-v6-c-list li").filter({ hasText: "If-Match matches the ETag f00dfeedf00dfeed" }).waitFor();
    assert.ok(nsReads(PAY) > reads, "Check read the namespace again");
    assert.deepEqual(calls(true).map((x) => x.ifMatch), [`"${first}"`, '"f00dfeedf00dfeed"'], "the stale etag is not checked again");
    assert.equal(await status.innerText(), "The namespace changed in Git: it was read again, and checked again on its new ETag. Apply recommendation sends this plan.");
    assert.equal(await confirm.getAttribute("aria-disabled"), null);
    assert.equal(calls(false).length, 1, "nothing is sent until the person confirms");
    // Emptied again, so the send is the same write as the refused one, with the same key.
    await p.locator("#nx-rec-why").fill("");
    await confirm.click();
    await p.getByText(/202 Accepted · req-/).waitFor();
    const sent = calls(false);
    assert.deepEqual(sent.map((x) => x.ifMatch), [`"${first}"`, '"f00dfeedf00dfeed"']);
    assert.match(sent[0].key, UUID);
    assert.equal(sent[1].key, sent[0].key, "the same write keeps its key");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("1008-E a 412 at the send whose read again finds the etag that was refused: the status says the namespace was read again and its ETag has not changed, not that it is being read; Apply recommendation stays off; Check checks the same write again, and the send keeps its key", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [412];
    await quotas(page);
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
    const p = page.locator("#nx-rec-panel"), status = page.locator("#nx-rec-status");
    const confirm = p.getByRole("button", { name: "Apply recommendation" });
    const r = rec(), first = api.state.etags.get("CRC/payments-dev");
    const calls = (dry) => seen((x) => x.path.endsWith(`${r.id}:apply`) && (x.query.dryRun === "true") === dry);
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    // The API refuses the send for its etag, and the folder's etag stays the one that was sent.
    api.state.answers.push({ route: `POST ${nsPath(PAY, "recommendations")}/${r.id}:apply`, status: 412, body: { ...SAMPLES.problems["precondition-failed"].response.body, etag: first } });
    let readBack;
    api.state.hold = { match: (x) => x.method === "GET" && x.path === PAY_PATH, until: new Promise((resolve) => { readBack = resolve; }) };
    const before = nsReads(PAY);
    await confirm.click();
    await p.getByText("412 precondition-failed · not sent").waitFor();
    await recorded(page, () => nsReads(PAY) > before, "the namespace is read again");
    assert.equal(await status.innerText(), READING);
    assert.equal(await confirm.getAttribute("aria-disabled"), "true");
    // The data: the read again's answer reaches the page.
    const readAnswered = page.waitForResponse((res) => res.request().method() === "GET" && new URL(res.url()).pathname === PAY_PATH);
    api.state.hold = null;
    readBack();
    await readAnswered;
    await settles(page, status, "The namespace was read again, and its ETag has not changed. Press Check (dry run) again: Apply recommendation stays off until a check passes.");
    assert.equal(await confirm.getAttribute("aria-disabled"), "true", "the refused write is not offered");
    assert.match(await p.innerText(), new RegExp(`If-Match "${first}"`), "the namespace's etag is the one that was refused");
    // Check checks the same write again, on the same etag.
    const dryAnswered = page.waitForResponse((res) => res.request().method() === "POST" && new URL(res.url()).searchParams.get("dryRun") === "true");
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await dryAnswered;
    await settles(page, status, "The check passed. Apply recommendation sends this plan.");
    assert.deepEqual(calls(true).map((x) => x.ifMatch), [`"${first}"`, `"${first}"`]);
    assert.equal(await confirm.getAttribute("aria-disabled"), null);
    await confirm.click();
    await p.getByText(/202 Accepted · req-/).waitFor();
    const sent = calls(false);
    assert.deepEqual(sent.map((x) => x.ifMatch), [`"${first}"`, `"${first}"`]);
    assert.match(sent[0].key, UUID);
    assert.equal(sent[1].key, sent[0].key, "the same write keeps its key");
    assert.deepEqual(errors, []);
    await context.close();
  });

  // ------------------------------------------------------------------ The review of #1009: findings 1 and 3
  await check("1008-L a 412 of the old etag that arrives after the write moved to a new one and its plan passed: the plan on the new etag stands with Apply recommendation on, the late refusal is not shown over it, and the send keeps its key", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [412, 422];
    await quotas(page);
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
    const p = page.locator("#nx-rec-panel"), status = page.locator("#nx-rec-status");
    const confirm = p.getByRole("button", { name: "Apply recommendation" });
    const r = rec(), first = api.state.etags.get("CRC/payments-dev"), next = "f00dfeedf00dfeed";
    const calls = (dry) => seen((x) => x.path.endsWith(`${r.id}:apply`) && (x.query.dryRun === "true") === dry);
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    // The send on the first etag is held; meanwhile another change reaches the folder.
    let release;
    api.state.hold = { match: (x) => x.method === "POST" && x.path.endsWith(`${r.id}:apply`) && x.query.dryRun !== "true", until: new Promise((resolve) => { release = resolve; }) };
    await confirm.click();
    await recorded(page, () => calls(false).length === 1, "the send on the first etag is out");
    api.state.etags.set("CRC/payments-dev", next);
    // The limits card's check is refused for the old etag and reads the namespace again, so Apply's write moves to the new
    // etag and its plan there passes, while the first send is still out.
    await card(page, "nx-limits").getByRole("button", { name: "Change some limits" }).click();
    await page.locator("#nx-lim-cpu").fill("2");
    await page.locator("#nx-lim-panel").getByRole("button", { name: "Check (dry run)" }).click();
    await p.locator(".pf-v6-c-list li").filter({ hasText: `If-Match matches the ETag ${next}` }).waitFor();
    // Then the first send's 412 arrives.
    const late = page.waitForResponse((res) => res.status() === 412 && new URL(res.url()).pathname.endsWith(`${r.id}:apply`) && new URL(res.url()).searchParams.get("dryRun") !== "true");
    api.state.hold = null;
    release();
    await late;
    await page.waitForFunction(() => !document.querySelector("#nx-rec-why[readonly]"));
    await settles(page, status, "The namespace changed in Git: it was read again, and checked again on its new ETag. Apply recommendation sends this plan.");
    assert.equal(await confirm.getAttribute("aria-disabled"), null, "the plan on the new etag passed: Apply recommendation is on");
    assert.equal((await p.locator(".pf-v6-c-list li").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim())[0], `✓ If-Match matches the ETag ${next}`);
    assert.doesNotMatch(await p.innerText(), /412 precondition-failed|ETag has not changed/, "the old etag's refusal is not this write's");
    assert.equal(calls(false).length, 1);
    await confirm.click();
    await p.getByText(/202 Accepted · req-/).waitFor();
    const sent = calls(false);
    assert.deepEqual(sent.map((x) => x.ifMatch), [`"${first}"`, `"${next}"`]);
    assert.match(sent[0].key, UUID);
    assert.equal(sent[1].key, sent[0].key, "the same write keeps its key");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("1009-R a 412 at Change limits, the read again held: a planned field changed and restored does not bring back the plan made on the refused etag; Change limits stays off and sends nothing until a check on the new etag passes, and the send keeps its key", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [412];
    await quotas(page, LEDGER);
    await card(page, "nx-limits").getByRole("button", { name: "Change some limits" }).click();
    const p = page.locator("#nx-lim-panel"), status = page.locator("#nx-lim-status");
    const confirm = p.getByRole("button", { name: "Change limits", exact: true });
    const cpu = page.locator("#nx-lim-cpu");
    await cpu.fill("2");
    const first = api.state.etags.get("CRC/ledger-dev"), next = "f00dfeedf00dfeed";
    const calls = (dry) => seen((x) => x.method === "PATCH" && x.path === nsPath(LEDGER, "limitrange") && (x.query.dryRun === "true") === dry);
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    // Another change reaches the folder; the send is refused, and the read again is held.
    api.state.etags.set("CRC/ledger-dev", next);
    let readBack;
    api.state.hold = { match: (x) => x.method === "GET" && /ledger-dev/.test(x.path) && !x.path.includes(":"), until: new Promise((resolve) => { readBack = resolve; }) };
    const before = nsReads(LEDGER);
    await confirm.click();
    await p.getByText("412 precondition-failed · not sent").waitFor();
    await recorded(page, () => nsReads(LEDGER) > before, "the namespace is read again");
    await cpu.fill("3");
    await cpu.fill("2");
    assert.equal(await confirm.getAttribute("aria-disabled"), "true", "the plan made on the refused etag does not come back");
    assert.equal(await status.innerText(), "Press Check (dry run) first: Change limits stays off until a check passes.");
    await confirm.click({ force: true });
    await page.waitForTimeout(300);
    assert.deepEqual(calls(false).map((x) => x.ifMatch), [`"${first}"`], "the refused etag is sent once");
    // The read answers with the new etag; a check of the form plans on it, and the send keeps its key.
    api.state.hold = null;
    readBack();
    await p.getByText(`If-Match "${next}"`).waitFor();
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    assert.deepEqual(calls(true).map((x) => x.ifMatch), [`"${first}"`, `"${next}"`]);
    assert.equal(await confirm.getAttribute("aria-disabled"), null);
    await confirm.click();
    await p.getByText(/202 Accepted · req-/).waitFor();
    const sent = calls(false);
    assert.deepEqual(sent.map((x) => x.ifMatch), [`"${first}"`, `"${next}"`]);
    assert.match(sent[0].key, UUID);
    assert.equal(sent[1].key, sent[0].key, "the same write keeps its key");
    assert.deepEqual(errors, []);
    await context.close();
  });

  // ------------------------------------------------------------------ Reviewer 2 of #1009
  await check("R2-A1 a 202 of Apply, then another card reads the namespace again and finds a new etag: the 202 stays on the page with its request, and the applied recommendation is not checked again", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [412, 422];
    await quotas(page);
    // The limits card's confirmation is opened first, with a value: its check is what reads the namespace again below.
    await card(page, "nx-limits").getByRole("button", { name: "Change some limits" }).click();
    await page.locator("#nx-lim-cpu").fill("2");
    const limits = page.locator("#nx-lim-panel");
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
    const p = page.locator("#nx-rec-panel");
    const r = rec(), first = api.state.etags.get("CRC/payments-dev"), next = "f00dfeedf00dfeed";
    const calls = (dry) => seen((x) => x.path.endsWith(`${r.id}:apply`) && (x.query.dryRun === "true") === dry);
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    await p.getByRole("button", { name: "Apply recommendation" }).click();
    await p.getByText(/202 Accepted · req-/).waitFor();
    const requestId = rec().requestId;
    // The folder changes (the request's pull request merges). The limits card's check is refused for the old etag and reads
    // the namespace again: the new etag reaches Apply's confirmation, which shows the 202.
    api.state.etags.set("CRC/payments-dev", next);
    await limits.getByRole("button", { name: "Check (dry run)" }).click();
    // The data: the new etag in Apply's call row, and the limits card's answer on that etag (payments-dev has a named tier).
    await p.getByText(`If-Match "${next}"`).waitFor();
    await limits.getByText(/The check failed: 422 /).waitFor();
    await page.waitForTimeout(300);
    assert.deepEqual(calls(true).map((x) => x.ifMatch), [`"${first}"`], "a recommendation that was applied is not checked again");
    assert.match(await p.innerText(), new RegExp(`202 Accepted · ${requestId}`), "the 202 stays on the page");
    assert.doesNotMatch(await p.innerText(), /The check failed|recommendation-not-open/);
    await p.getByRole("button", { name: "Open at current step" }).click();
    await page.waitForURL((u) => u.hash === `#workflow?request=${requestId}`);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("R2-A2 a 202 of the send that arrives after the namespace was read again with a new etag, while the plan on that etag is not back: the 202 is shown with its request, whatever that plan answers", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [412, 422, 409];
    await quotas(page);
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
    const p = page.locator("#nx-rec-panel");
    const r = rec(), first = api.state.etags.get("CRC/payments-dev"), next = "f00dfeedf00dfeed";
    const calls = (dry) => seen((x) => x.path.endsWith(`${r.id}:apply`) && (x.query.dryRun === "true") === dry);
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    // The send is held, and so is every later call of :apply.
    let release;
    api.state.hold = { match: (x) => x.method === "POST" && x.path.endsWith(`${r.id}:apply`), until: new Promise((resolve) => { release = resolve; }) };
    await p.getByRole("button", { name: "Apply recommendation" }).click();
    await recorded(page, () => calls(false).length === 1, "the send on the first etag is out");
    // Another change reaches the folder; the limits card's check reads the namespace again, so Apply's write moves to the new
    // etag and its check there is out too, and held.
    api.state.etags.set("CRC/payments-dev", next);
    await card(page, "nx-limits").getByRole("button", { name: "Change some limits" }).click();
    await page.locator("#nx-lim-cpu").fill("2");
    await page.locator("#nx-lim-panel").getByRole("button", { name: "Check (dry run)" }).click();
    await recorded(page, () => calls(true).length === 2, "Apply's write is checked on the new etag");
    // The API took the send before the folder changed: the stand-in compares the etag only after the hold, so the first etag is
    // put back for it. It answers the send 202, then the check 409 recommendation-not-open: the recommendation is applied by then.
    api.state.etags.set("CRC/payments-dev", first);
    const refused = page.waitForResponse((res) => res.status() === 409 && new URL(res.url()).pathname.endsWith(`${r.id}:apply`));
    api.state.hold = null;
    release();
    await refused;
    await p.getByText(/202 Accepted · req-/).waitFor();
    assert.equal(rec().state, "applied");
    assert.deepEqual(calls(false).map((x) => x.ifMatch), [`"${first}"`]);
    assert.match(await p.innerText(), new RegExp(`202 Accepted · ${rec().requestId}`), "the request that the API stored is on the page");
    assert.doesNotMatch(await p.innerText(), /The check failed|recommendation-not-open/);
    assert.equal(await page.evaluate(() => document.activeElement?.getAttribute("role")), "status", "the answer takes the focus");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("R2-B Apply opened again after a read of the namespace that failed (503), so with no etag: the status says the namespace has not been read and that Check (dry run) reads it; Check reads it, and the next Check checks on the etag that was read", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [412, 503];
    await quotas(page);
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
    const p = page.locator("#nx-rec-panel"), status = page.locator("#nx-rec-status");
    const confirm = p.getByRole("button", { name: "Apply recommendation" });
    const r = rec(), first = api.state.etags.get("CRC/payments-dev"), next = "f00dfeedf00dfeed";
    const calls = (dry) => seen((x) => x.path.endsWith(`${r.id}:apply`) && (x.query.dryRun === "true") === dry);
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    // The send is refused for its etag, and the read again answers 503: the namespace has no etag on the page (1008-F).
    api.state.etags.set("CRC/payments-dev", next);
    api.state.answers.push({ route: `GET ${PAY_PATH}`, status: 503, body: { type: "https://cmapi.ephico2real.com/problems/cluster-unreachable", title: "cluster-unreachable", status: 503, code: "cluster-unreachable", detail: "Cannot read payments-dev on CRC: connection refused" } });
    await confirm.click();
    await p.getByText("412 precondition-failed · not sent").waitFor();
    await p.getByText('If-Match "—"').waitFor();
    // The person starts over: Cancel, then Apply again. The new confirmation has no refusal and no etag.
    await p.getByRole("button", { name: "Cancel" }).click();
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
    await p.getByText('If-Match "—"').waitFor();
    assert.equal(await status.innerText(), "The namespace has not been read, so there is no ETag to check on. Press Check (dry run) to read it: Apply recommendation stays off until a check passes.");
    assert.equal(await confirm.getAttribute("aria-disabled"), "true");
    // Check reads the namespace: this read answers 200 with the new etag. It sends no dry run by itself.
    const reads = nsReads(PAY);
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText(`If-Match "${next}"`).waitFor();
    assert.ok(nsReads(PAY) > reads, "Check read the namespace");
    await settles(page, status, "Press Check (dry run) first: Apply recommendation stays off until a check passes.");
    assert.deepEqual(calls(true).map((x) => x.ifMatch), [`"${first}"`], "no dry run without an etag");
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.locator(".pf-v6-c-list li").filter({ hasText: `If-Match matches the ETag ${next}` }).waitFor();
    assert.deepEqual(calls(true).map((x) => x.ifMatch), [`"${first}"`, `"${next}"`]);
    assert.equal(await confirm.getAttribute("aria-disabled"), null);
    await confirm.click();
    await p.getByText(/202 Accepted · req-/).waitFor();
    assert.deepEqual(calls(false).map((x) => x.ifMatch), [`"${first}"`, `"${next}"`]);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("R1-F a cluster chosen in the usage analysis keeps the focus on its chip; with the sweep's confirmation open, the choice closes it and the chip still holds the focus", async () => {
    const { context, page, errors } = await fresh({ user: "operator" });
    await capacity(page);
    const c = card(page, "cx-analysis");
    const chip = c.getByRole("group", { name: "Cluster to analyse" }).getByRole("button", { name: "CRC", exact: true });
    await chip.focus();
    await page.keyboard.press("Enter");
    await c.getByText(/clusters\/CRC\/analysis\/namespaces/).waitFor();
    assert.equal(await page.evaluate(() => document.activeElement?.textContent?.trim()), "CRC", "the chip that was pressed keeps the focus");
    await c.getByRole("button", { name: "Run sweep now" }).click();
    await page.locator("#cx-sweep-panel").waitFor();
    const other = c.getByRole("group", { name: "Cluster to analyse" }).getByRole("button").nth(1);
    const name = (await other.innerText()).trim();
    assert.notEqual(name, "CRC");
    await other.focus();
    await page.keyboard.press("Enter");
    await page.locator("#cx-sweep-panel").waitFor({ state: "detached" });
    assert.equal(await page.evaluate(() => document.activeElement?.textContent?.trim()), name, "and after it closed the confirmation of the other cluster");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("R1-T the Re-render confirmation belongs to the tier it was opened for: another tier chosen closes it, and a tier with nothing outdated offers no start", async () => {
    const { context, page, errors } = await fresh({ user: "operator" });
    await quotas(page);
    const c = card(page, "tier-card");
    await c.getByRole("group", { name: "Catalog tier" }).getByRole("button", { name: /^small/ }).click();
    await c.getByRole("button", { name: "Re-render 2 outdated" }).click();
    await page.locator("#tr-run-panel").waitFor();
    await c.getByRole("group", { name: "Catalog tier" }).getByRole("button", { name: /^large/ }).click();
    await c.getByText(/GET \/api\/v1\/tiers\/large · /).waitFor();
    await c.getByText("No namespace on this tier is in this state.").waitFor();
    assert.equal(await c.getByRole("button", { name: /^Re-render/ }).count(), 0, "nothing is outdated on large: no Re-render button");
    assert.equal(await page.locator("#tr-run-panel").count(), 0, "and no confirmation left open from small");
    assert.equal(await c.getByRole("button", { name: "Start the operation" }).count(), 0);
    assert.deepEqual(seen((x) => x.method === "POST" && x.path === "/api/v1/operations"), []);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("R1-W the API's refusal in words, and as the API gives it: a viewer's POST of :apply, :dismiss and sweeps:run is 403 forbidden (no role grants the permission), and the 404 is for a role that grants it in another environment", async () => {
    const { context, page, errors } = await fresh({ user: "viewer" });
    expectedStatus = [403, 404];
    await quotas(page);
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).waitFor();
    const token = [...issuer.state.access.keys()].at(-1);
    const post = async (path, body) => {
      const r = await fetch(`${api.url}${path}`, { method: "POST", headers: { authorization: `Bearer ${token}`, "content-type": "application/json", "if-match": '"0"' }, body: body ? JSON.stringify(body) : undefined });
      return [r.status, (await r.json()).code];
    };
    const rid = rec().id;
    assert.deepEqual(await post(`${nsPath(PAY, "recommendations")}/${rid}:apply?dryRun=true`, {}), [403, "forbidden"]);
    assert.deepEqual(await post(`${nsPath(PAY, "recommendations")}/${rid}:dismiss`, { reason: "x", until: plusDays(3) }), [403, "forbidden"]);
    assert.deepEqual(await post("/api/v1/clusters/CRC/analysis/sweeps:run"), [403, "forbidden"]);
    // /me with quotas:write and operations:run in rnd only, and the reads everywhere: the scoped routes hide the dev cluster (404).
    const me = SAMPLES.operations.core_me.response.body;
    const reads = ["capacity:read", "clusters:read", "objects:read", "requests:read"];
    api.state.answers.push({ route: "GET /api/v1/me", status: 200, body: { ...me, username: "cmapi.viewer", roles: ["cmapi-viewer", "cmapi-operator-rnd"],
      access: { permissions: [...reads, "quotas:write", "namespaces:write", "operations:run"], roles: [{ role: "cmapi-viewer", permissions: reads, environments: "all" },
        { role: "cmapi-operator-rnd", permissions: ["quotas:write", "namespaces:write", "operations:run"], environments: ["rnd"] }] }, operator: false, operatorEnvironments: [] } });
    await quotas(page);
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).waitFor();
    assert.equal(await page.locator("#nx-apply-why").innerText(), "Apply needs quotas:write in dev. The API answers 404 cluster-not-found.");
    assert.equal(await page.locator("#nx-dismiss-why").innerText(), "Dismiss needs quotas:write in dev. The API answers 404 cluster-not-found.");
    assert.equal(await page.locator("#nx-lim-why").innerText(), "Changing limits needs quotas:write in dev. The API answers 403 environment-forbidden.");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("R1-N Apply needs namespaces:write too: with quotas:write alone in the environment its button is off, with the API's 403 in words, and Dismiss stays on", async () => {
    const { context, page, errors } = await fresh();
    const me = SAMPLES.operations.core_me.response.body;
    const permissions = me.access.permissions.filter((p) => p !== "namespaces:write");
    assert.ok(permissions.includes("quotas:write") && me.access.permissions.includes("namespaces:write"), "the fixture's requester holds both");
    api.state.answers.push({ route: "GET /api/v1/me", status: 200, body: { ...me, access: { permissions, roles: [{ role: "cmapi-requester", permissions, environments: "all" }] } } });
    await quotas(page);
    const c = card(page, "nx-analysis");
    const apply = c.getByRole("button", { name: "Apply", exact: true });
    await apply.waitFor();
    assert.equal(await apply.getAttribute("aria-disabled"), "true");
    assert.equal(await page.locator("#nx-apply-why").innerText(), "Apply opens a change of the namespace, which needs namespaces:write in dev too. The API answers 403 forbidden.");
    await apply.focus();
    await page.keyboard.press("Enter");
    await page.keyboard.press("Space");
    assert.equal(await page.locator("#nx-rec-panel").count(), 0, "the keyboard opens nothing either");
    assert.ok(await c.getByRole("button", { name: "Dismiss", exact: true }).isEnabled(), "a dismissal needs quotas:write only");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("R1-E Re-render needs operations:run in each environment of the run: held in rnd only, with the tier offered in rnd and dev, the button is off with the API's answer", async () => {
    const { context, page, errors } = await fresh({ user: "operator" });
    const me = SAMPLES.operations.core_me.response.body;
    const reads = ["capacity:read", "clusters:read", "objects:read", "requests:read"];
    api.state.answers.push({ route: "GET /api/v1/me", status: 200, body: { ...me, username: "cmapi.operator", roles: ["cmapi-viewer", "cmapi-operator-rnd"],
      access: { permissions: [...reads, "operations:run"], roles: [{ role: "cmapi-viewer", permissions: reads, environments: "all" }, { role: "cmapi-operator-rnd", permissions: ["operations:run"], environments: ["rnd"] }] },
      operator: false, operatorEnvironments: [] } });
    await quotas(page);
    const c = card(page, "tier-card");
    await c.getByRole("group", { name: "Catalog tier" }).getByRole("button", { name: /^small/ }).click();
    await c.locator("table[aria-label='Namespaces on the tier'] tbody tr").nth(2).waitFor();
    assert.equal(await c.getByRole("button", { name: /^Re-render \d+ outdated$/ }).count(), 0, "not offered");
    const off = c.getByRole("button", { name: "Re-render outdated" });
    assert.equal(await off.getAttribute("aria-disabled"), "true");
    assert.equal(await page.locator("#tr-run-why").innerText(), "Re-rendering needs operations:run in rnd, dev. The API answers 403 environment-forbidden.");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("R1-K #992 a Re-render whose answer was lost: closed and opened again, the same start keeps its Idempotency-Key, and exactly one operation results", async () => {
    const { context, page, errors } = await fresh({ user: "operator" });
    await quotas(page);
    const c = card(page, "tier-card");
    await c.getByRole("group", { name: "Catalog tier" }).getByRole("button", { name: /^small/ }).click();
    await c.getByRole("button", { name: "Re-render 2 outdated" }).click();
    // The API starts the run, and its answer is cut on the way back.
    api.state.cut.add("POST /api/v1/operations");
    await page.locator("#tr-run-panel").getByRole("button", { name: "Start the operation" }).click();
    await page.locator("#tr-run-panel .pf-v6-c-alert__title", { hasText: /Not sent$/ }).waitFor();
    assert.equal(api.state.admin.started, 1, "the API started it");
    api.state.cut.clear();
    // The person closes the confirmation, opens it again and starts again.
    await page.locator("#tr-run-panel").getByRole("button", { name: "Not now" }).click();
    await c.getByRole("button", { name: "Re-render 2 outdated" }).click();
    await page.locator("#tr-run-panel").getByRole("button", { name: "Start the operation" }).click();
    await page.locator("#tr-run-panel").getByText(/202 Accepted · op-\d{8}-[0-9a-f]{8} · Running$/).waitFor();
    const posts = seen((x) => x.method === "POST" && x.path === "/api/v1/operations");
    assert.equal(posts.length, 2);
    assert.match(posts[0].key, UUID);
    assert.equal(posts[1].key, posts[0].key, "the start sent again keeps its key");
    assert.equal(api.state.admin.started, 1, "exactly one operation: the API answered the second start with the first one's run");
    // A final answer ends the key: the next start is a new run.
    await page.locator("#tr-run-panel").getByRole("button", { name: "Close" }).click();
    await c.getByRole("button", { name: "Re-render 2 outdated" }).click();
    await page.locator("#tr-run-panel").getByRole("button", { name: "Start the operation" }).click();
    await page.locator("#tr-run-panel").getByText(/202 Accepted · op-/).waitFor();
    const third = seen((x) => x.method === "POST" && x.path === "/api/v1/operations").at(-1);
    assert.notEqual(third.key, posts[0].key, "after the 202 a new start gets a new key");
    assert.deepEqual(errors.filter((e) => !/net::ERR_(CONTENT_LENGTH_MISMATCH|INCOMPLETE_CHUNKED_ENCODING|EMPTY_RESPONSE|CONNECTION_RESET)/.test(e)), []);
    await context.close();
  });

  await check("R1-L Apply and Change some limits keep their key in the panel: after a lost answer, a confirmation opened again cannot make a second request (the recommendation is no longer open; the namespace is held: 409)", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [409];
    const lost = /net::ERR_(CONTENT_LENGTH_MISMATCH|INCOMPLETE_CHUNKED_ENCODING|EMPTY_RESPONSE|CONNECTION_RESET)/;
    const made = (ns) => api.state.items.filter((r) => r.namespace === ns && /^req-\d{8}-[57]\d{3}$/.test(r.requestId));
    // Apply: the write is done by the API, and its answer is cut on the way back.
    await quotas(page);
    const r = rec(), applyRoute = `POST ${nsPath(PAY, "recommendations")}/${r.id}:apply`;
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
    let p = page.locator("#nx-rec-panel");
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    api.state.cut.add(applyRoute);
    await p.getByRole("button", { name: "Apply recommendation" }).click();
    await p.locator(".pf-v6-c-alert__title", { hasText: /Not sent$/ }).waitFor();
    api.state.cut.clear();
    assert.equal(made("payments-dev").length, 1, "the API made the request");
    await p.getByRole("button", { name: "Cancel" }).click();
    await card(page, "nx-analysis").getByRole("button", { name: "Apply", exact: true }).click();
    p = page.locator("#nx-rec-panel");
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check failed: 409 recommendation-not-open · nothing written").waitFor();
    assert.equal(await p.getByRole("button", { name: "Apply recommendation" }).getAttribute("aria-disabled"), "true", "nothing to confirm");
    assert.equal(made("payments-dev").length, 1, "no second request");
    // Change some limits on the custom tier: the same, and the second send is refused by the request the first one opened.
    await quotas(page, LEDGER);
    const limitsRoute = `PATCH ${nsPath(LEDGER, "limitrange")}`;
    const ask = async () => {
      await card(page, "nx-limits").getByRole("button", { name: "Change some limits" }).click();
      await page.locator("#nx-lim-cpu").fill("4");
      await page.locator("#nx-lim-panel").getByRole("button", { name: "Check (dry run)" }).click();
      await page.locator("#nx-lim-panel").getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    };
    await ask();
    api.state.cut.add(limitsRoute);
    await page.locator("#nx-lim-panel").getByRole("button", { name: "Change limits" }).click();
    await page.locator("#nx-lim-panel .pf-v6-c-alert__title", { hasText: /Not sent$/ }).waitFor();
    api.state.cut.clear();
    assert.equal(made("ledger-dev").length, 1, "the API made the request");
    const firstKey = seen((x) => x.method === "PATCH" && x.path === nsPath(LEDGER, "limitrange") && x.query.dryRun !== "true")[0].key;
    await page.locator("#nx-lim-panel").getByRole("button", { name: "Cancel" }).click();
    await ask();
    await page.locator("#nx-lim-panel").getByRole("button", { name: "Change limits" }).click();
    await page.locator("#nx-lim-panel").getByText("409 change-pending · not sent").waitFor();
    const writes = seen((x) => x.method === "PATCH" && x.path === nsPath(LEDGER, "limitrange") && x.query.dryRun !== "true");
    assert.equal(writes.length, 2);
    assert.notEqual(writes[1].key, firstKey, "the confirmation opened again sends a new key");
    assert.equal(writes[1].ifMatch, writes[0].ifMatch, "with the same If-Match: the request is open, Git has not moved");
    assert.equal(made("ledger-dev").length, 1, "and is refused: never a second accepted request");
    assert.deepEqual(errors.filter((e) => !lost.test(e)), []);
    await context.close();
  });

  await check("R1-R a 428 of the dry run is read as a 412 is: the namespace is read again and the same write is planned on the etag that was read", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [428];
    await quotas(page, LEDGER);
    await card(page, "nx-limits").getByRole("button", { name: "Change some limits" }).click();
    const p = page.locator("#nx-lim-panel");
    await page.locator("#nx-lim-cpu").fill("2");
    const first = api.state.etags.get("CRC/ledger-dev");
    api.state.etags.set("CRC/ledger-dev", "f00dfeedf00dfeed");
    api.state.answers.push({ route: `PATCH ${nsPath(LEDGER, "limitrange")}`, status: 428, body: SAMPLES.problems["precondition-required"].response.body });
    await p.getByRole("button", { name: "Check (dry run)" }).click();
    await p.getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    assert.deepEqual(seen((x) => x.method === "PATCH" && x.path === nsPath(LEDGER, "limitrange")).map((x) => [x.query.dryRun, x.ifMatch]), [["true", `"${first}"`], ["true", '"f00dfeedf00dfeed"']]);
    assert.match(await page.locator("#nx-lim-status").innerText(), /^The namespace changed in Git: it was read again, and checked again on its new ETag\. Change limits sends this plan\.$/);
    assert.deepEqual(errors, []);
    await context.close();
  });

  console.log(`ok - the Quotas and Capacity rounds on the API: ${done.length} checks, ${browser.browserType().name()} ${browser.version()}`);
} catch (error) {
  console.error(error);
  process.exitCode = 1;
} finally {
  await Promise.race([browser.close(), new Promise((resolve) => setTimeout(resolve, 5000))]);
  portal.close();
  api.close();
  issuer.close();
  process.exit(process.exitCode ?? 0);
}
