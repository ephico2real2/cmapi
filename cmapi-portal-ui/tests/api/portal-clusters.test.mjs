#!/usr/bin/env node
// The portal's Clusters and Access tabs (#15, #21, #26) against the built portal (dist/), the stand-in issuer and the stand-in API
// (tests/api/standin-clusters.mjs). Stage: built-mocked. It proves what the browser does and what it sends; it does not prove a
// call to the real service or a cluster. PW_CHANNEL=chrome runs it in the installed Chrome, and PW_HEADED=1 shows the window.
// SHOTS=<dir> also saves the screenshots of each tab at 390, 820 and 1440 px, light and dark.
import assert from "node:assert/strict";
import { mkdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { AxeBuilder } from "@axe-core/playwright";
import { chromium } from "playwright";
import { axeAtRest } from "../axe-at-rest.mjs";
import { clusterFleet, clusterOf, clustersState } from "./standin-clusters.mjs";
import { Readable } from "node:stream";
import { apiHandler, namespaceRecord, servePortal, startApi, startIssuer, USERS } from "./standin.mjs";

const app = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
/** The recorded answers the stand-in serves (cmapi/src/cmapi/contract/samples.json), so a check names their values, not a copy. */
const SAMPLES = JSON.parse(readFileSync(join(app, "..", "cmapi", "src", "cmapi", "contract", "samples.json"), "utf8")).operations;
const shots = process.env.SHOTS;
if (shots) mkdirSync(shots, { recursive: true });

let portal;
const issuer = await startIssuer({ redirectUris: () => [portal.page] });
const api = await startApi({ issuer, portalOrigin: () => portal.origin });
const CONFIG = { apiUrl: api.url, issuer: issuer.url, clientId: "cmapi-portal", audience: "cmapi-nonprod", instance: "nonprod", displayName: "Non-production", environments: ["rnd", "dev"], otherInstances: {} };
portal = await servePortal(join(app, "dist"), () => CONFIG);
const browser = await chromium.launch({ channel: process.env.PW_CHANNEL, headless: !process.env.PW_HEADED });
let expectedStatus = [];

/** A new browser profile signed in as `user`, on the three-cluster fleet. */
// Chrome reports each answer that is not 2xx as a console error: OCP_DOWN's sync is a 503 on every visit, and a check that asks for
// another status names it here before it asks.
async function fresh({ user = "operator", width = 1440, clusters = clusterFleet(), namespaces = [], state = {}, expect = [503] } = {}) {
  issuer.state.user = USERS[user];
  issuer.state.sessions = true;
  Object.assign(api.state, { mode: "ok", seen: [], answers: [], lose: new Set(), cut: new Set(), hold: null, delayMs: 0, clusters, namespaces, ...clustersState(), ...state });
  expectedStatus = expect;
  const context = await browser.newContext({ viewport: { width, height: 1000 } });
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on("console", (m) => {
    if (m.type() !== "error") return;
    const status = /status of (\d{3})/.exec(m.text())?.[1];
    // A check that loses an answer on purpose names "lost": Chrome reports the empty answer too.
    if (expectedStatus.includes("lost") && m.text().includes("ERR_EMPTY_RESPONSE")) return;
    if (!status || !expectedStatus.includes(Number(status))) errors.push(`${m.text()} (${m.location().url})`);
  });
  page.on("pageerror", (e) => errors.push(e.message));
  return { context, page, errors };
}
const open = async (page, hash) => {
  await page.goto(portal.page + hash);
  await page.locator("[role=tablist]").waitFor();
};
const panel = (page) => page.getByRole("tabpanel");
const seen = (path, method = "GET") => api.state.seen.filter((c) => c.path === path && c.method === method);
const rowsOf = (page, label) => page.locator(`table[aria-label="${label}"] tbody tr`).evaluateAll((trs) => trs.map((tr) => [...tr.children].map((td) => td.innerText.replace(/\s+/g, " ").trim())));
const focused = (page) => page.evaluate(() => document.activeElement?.id || document.activeElement?.textContent?.trim().slice(0, 60) || document.activeElement?.tagName);
const checks = [];
// CHECK=<start of a name> runs only the checks whose names start with it (tests/api/mutants.mjs runs the ones a mutant breaks).
async function check(name, run) {
  if (process.env.CHECK && !name.startsWith(process.env.CHECK)) return;
  try {
    await run();
    checks.push(name);
    console.log(`ok - ${name}`);
  } catch (error) {
    console.error(`not ok - ${name}\n  ${error.stack.split("\n").slice(0, 6).join("\n  ")}`);
    process.exitCode = 1;
  }
}
const done = async (s) => {
  await s.context.close();
  assert.deepEqual(s.errors, [], "no console errors");
};

await check("CL-L the clusters list: each cluster's row, its delivery mode from the list with no sync call for it, the head, and the calls", async () => {
  const s = await fresh();
  await open(s.page, "#clusters");
  const p = panel(s.page);
  await p.getByText("3 clusters · 1 need attention").waitFor();
  // The open cluster's Delivery card has read its sync: every read of the tab has been sent by now.
  await p.getByText("delivery mode apply: the worker applies CRC's folders, and no Argo CD Application does").waitFor();
  const rows = (await rowsOf(s.page, "Clusters"));
  assert.deepEqual(rows[0].slice(0, 5), ["CRC", "dev", "connected", "yes", "apply"]);
  assert.deepEqual(rows[1].slice(0, 5), ["OCP_RND", "rnd", "connected", "yes", "argocd"]);
  assert.deepEqual(rows[2].slice(0, 5), ["OCP_DOWN", "dev", "unreachable since 15:30", "no", "argocd"], "an unreachable cluster shows its mode: it is configuration (#968)");
  assert.equal(rows[2][6], "Dec 10 17:05");
  assert.equal(rows[0].at(-1), "Selected");
  assert.equal(await p.getByRole("button", { name: "Open OCP_RND" }).count(), 1, "each other row has Open, named by its cluster");
  assert.equal(seen("/api/v1/clusters").length >= 1, true);
  assert.equal(seen("/api/v1/clusters/CRC/sync").length, 1, "the open cluster's sync is read once, for its Delivery card");
  for (const id of ["OCP_RND", "OCP_DOWN"]) assert.equal(seen(`/api/v1/clusters/${id}/sync`).length, 0, `no sync call is made to learn ${id}'s mode`);
  await done(s);
});

await check("CL-H import and health: the cluster's rows, its nodes and watches, and the healthy pill", async () => {
  const s = await fresh();
  await open(s.page, "#clusters");
  const p = panel(s.page);
  await p.getByText("Import and health · CRC · dev").waitFor();
  await p.getByText("Secret cmapi-imports/cmapi-cluster-crc · TLS trusted").waitFor();
  await p.getByText("Nodes: 1 nodes · 0 not ready · 0 cordoned · 0 tainted").waitFor();
  await p.getByText("yes · clusters/CRC").waitFor();
  const watches = (await rowsOf(s.page, "Watches"));
  assert.deepEqual(watches.map((r) => r.slice(0, 2)), [["Namespace", "ok"], ["ResourceQuota", "ok"], ["LimitRange", "ok"]]);
  assert.equal(watches[0][2], `${SAMPLES.core_cluster_health.response.body.watches[0].cacheAgeSeconds} s`, "the watch's age as the API gives it");
  assert.equal(await s.page.locator("#cl-health .pf-v6-c-label.pf-m-success", { hasText: "healthy" }).count(), 1);
  assert.equal(seen("/api/v1/clusters/CRC").length, 1);
  assert.equal(seen("/api/v1/clusters/CRC/health").length, 1);
  // The unreachable cluster: its findings, its nodes unknown, no watch, and its delivery a 503 shown as such.
  await p.getByRole("button", { name: "Open OCP_DOWN" }).click();
  await p.getByText("Import and health · OCP_DOWN · dev").waitFor();
  await p.getByText("GET /version: no answer within 10 s").first().waitFor();
  await p.getByText("Nodes: unknown: this process keeps no node watch for the cluster").waitFor();
  await p.getByText("no: reads only, until clusters.yaml names it").waitFor();
  await p.getByText("503 cluster-unreachable", { exact: true }).waitFor();
  await p.getByText(/^The API answers 503 cluster-unreachable: OCP_DOWN is unreachable/).waitFor();
  await p.getByText("Delivery · argocd").waitFor();
  assert.match(s.page.url(), /#clusters\?cluster=OCP_DOWN$/, "the open cluster is in the address");
  await done(s);
});

await check("CL-D delivery: argocd with its Applications, a failed sync's callout, and apply's not-applicable", async () => {
  const app = { name: "cluster-configs-OCP_RND", namespace: "openshift-gitops", state: "found", sync: "OutOfSync", health: "Degraded", revision: "9d41b07", operationPhase: "Failed",
    operationMessage: "admission webhook \"validate.kyverno.svc\" denied the request", outOfSync: [{ kind: "ResourceQuota", name: "orders-etl-rnd-quota", namespace: "orders-etl-rnd", status: "OutOfSync", requiresPruning: false }],
    conditions: [], detail: null, reconciledAt: null, resources: 3 };
  const s = await fresh({ state: { syncApps: { OCP_RND: [app] } } });
  await open(s.page, "#clusters?cluster=OCP_RND");
  const p = panel(s.page);
  await p.getByText("Delivery · argocd").waitFor();
  const apps = (await rowsOf(s.page, "Argo CD Applications"));
  assert.deepEqual(apps, [["cluster-configs-OCP_RND", "openshift-gitops", "found", "OutOfSync", "Degraded", "9d41b07", "Failed"]]);
  await p.getByText("Argo CD reports a failed sync").waitFor();
  await p.getByText("admission webhook \"validate.kyverno.svc\" denied the request · out of sync: ResourceQuota orders-etl-rnd/orders-etl-rnd-quota").waitFor();
  await p.getByRole("button", { name: "Open CRC" }).click();
  await p.getByText("Delivery · apply").waitFor();
  await p.getByText("delivery mode apply: the worker applies CRC's folders, and no Argo CD Application does").waitFor();
  assert.equal(await s.page.locator('table[aria-label="Argo CD Applications"]').count(), 0);
  await done(s);
});

await check("CL-C capacity snapshot: by scope, today's commitment by hour from the call that asks from today, and a stale one", async () => {
  // The page's clock and the stand-in's are fixed at the same time, so the check does not depend on when it runs (#1020). The
  // current hour is partial (1 of 2 snapshots, as the recorded bucket); 40 minutes after midnight UTC it is the day's only row.
  const hour = (h, samples) => [`${String(h).padStart(2, "0")}:00`, "36%", "30%", `${samples} of 2`];
  for (const [now, snapshot, hours] of [
    ["2026-12-08T13:40:00Z", "13:30", [...Array.from({ length: 13 }, (_, h) => hour(h, 2)), hour(13, 1)]],
    ["2026-12-08T00:40:00Z", "00:30", [hour(0, 1)]]]) {
    const s = await fresh({ state: { now: Date.parse(now) } });
    await s.page.clock.setFixedTime(now);
    await open(s.page, "#clusters");
    const p = panel(s.page);
    await p.getByText(`snapshot ${snapshot} · complete`, { exact: true }).waitFor();
    assert.deepEqual((await rowsOf(s.page, "Snapshot by scope")), [["cluster", "8 cores", "46 cores", "—", "19 Gi", "96 Gi", "—"]]);
    assert.deepEqual((await rowsOf(s.page, "Commitment by hour")), hours, `at ${now}: one row for each hour of today, and none of yesterday`);
    const call = seen("/api/v1/clusters/CRC/capacity/history")[0];
    assert.deepEqual(call.query, { scope: "cluster", resolution: "1h", from: `${now.slice(0, 10)}T00:00:00Z` });
    await s.context.close();
  }

  // A stale snapshot's card waits for the history too, so its clocks are fixed as well: five hours after the snapshot (#1029).
  const stale = "2026-12-04T14:00:00Z";
  const t = await fresh({ state: { now: Date.parse(stale), snapshotState: { CRC: { state: "stale", takenAt: "2026-12-04T09:00:00Z", source: "api", detail: "newest complete snapshot 300 min old, limit 60 min" } } } });
  await t.page.clock.setFixedTime(stale);
  await open(t.page, "#clusters");
  await panel(t.page).getByText("No fresh snapshot").waitFor();
  await panel(t.page).getByText("CRC's newest complete snapshot is from 09:00, older than two intervals: placement leaves it out until a fresh one is complete.").waitFor();
  await panel(t.page).getByText("stale since 09:00").waitFor();
  assert.equal(await t.page.locator('table[aria-label="Snapshot by scope"]').count(), 0);
  await done(t);
});

await check("CL-P Probe now: confirm, one POST with no key and no dry run, the 200 and its focus, Close back to the button", async () => {
  const s = await fresh();
  await open(s.page, "#clusters");
  const p = panel(s.page);
  await p.getByRole("button", { name: "Probe now" }).click();
  await p.getByRole("group", { name: "Probe CRC now?" }).waitFor();
  assert.equal(await focused(s.page), "cl-probe", "the confirmation takes the focus");
  await p.getByText("POST /api/v1/clusters/CRC:probe", { exact: true }).waitFor();
  assert.equal(seen("/api/v1/clusters/CRC:probe", "POST").length, 0, "nothing is sent before the confirmation");
  await p.getByRole("button", { name: "Probe", exact: true }).click();
  await p.getByText("200 OK · CRC · connected").waitFor();
  await p.getByText("The checks passed; the diagnostics above are current.").waitFor();
  const calls = seen("/api/v1/clusters/CRC:probe", "POST");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].key, null, "no Idempotency-Key: a probe changes nothing");
  assert.deepEqual(calls[0].query, {}, "no dryRun: the API has none for it (400 dry-run-not-supported)");
  assert.equal(await s.page.evaluate(() => document.activeElement?.getAttribute("role")), "status", "the answer takes the focus");
  await p.getByRole("button", { name: "Close" }).click();
  assert.equal(await focused(s.page), "Probe now", "Close gives the focus back to Probe now");
  // A refusal: the API's 429 with its problem body.
  api.state.answers.push({ route: "POST /api/v1/clusters/CRC:probe", status: 429, body: { type: "https://cmapi.ephico2real.com/problems/rate-limited", title: "rate limited", status: 429, code: "rate-limited", detail: "Too many calls: try again in 12 s", retryAfter: 12 } });
  expectedStatus = [429, 503];
  await p.getByRole("button", { name: "Probe now" }).click();
  await p.getByRole("button", { name: "Probe", exact: true }).click();
  await p.getByText("429 rate-limited · not sent").waitFor();
  await p.getByText(/"retryAfter": 12/).waitFor();
  await p.getByRole("button", { name: "Not now" }).count().then((n) => assert.equal(n, 0, "the question is answered"));
  await done(s);
});

await check("CL-O each action is offered by its own permission in the cluster's environment, and off with the API's words", async () => {
  const s = await fresh({ user: "viewer" });
  await open(s.page, "#clusters");
  const p = panel(s.page);
  const probe = p.getByRole("button", { name: "Probe now" });
  await probe.waitFor();
  assert.equal(await probe.getAttribute("aria-disabled"), "true");
  assert.equal(await probe.getAttribute("aria-describedby"), "cl-probe-why");
  assert.equal(await s.page.locator("#cl-probe-why").innerText(),
    "Probe needs operations:run in dev. The API answers 403 forbidden: \"Missing permission operations:run: no role in your token grants it (roles: ['cmapi-viewer'])\".");
  await probe.click({ force: true });
  assert.equal(await p.getByRole("group", { name: /^Probe CRC/ }).count(), 0, "an action that is off opens nothing");
  assert.equal(await s.page.locator("#cl-snap-why").innerText(),
    "Run snapshot now needs operations:run in dev. The API answers 403 forbidden: \"Missing permission operations:run: no role in your token grants it (roles: ['cmapi-viewer'])\".");
  await p.getByText("Not shown: namespaces:write is not granted").waitFor();
  await p.getByText("The candidates and the skipped namespaces need namespaces:write in dev. The API answers 403 forbidden: \"Missing permission namespaces:write: no role in your token grants it (roles: ['cmapi-viewer'])\".").waitFor();
  assert.equal(seen("/api/v1/clusters/CRC/adoption/candidates").length, 0, "the candidates are not asked of a person who may not read them");
  await done(s);
  // An operator limited to rnd, on a dev cluster: the API hides the cluster from :probe (404), and refuses the scan (403).
  const r = await fresh({ user: "rndOperator" });
  await open(r.page, "#clusters");
  await panel(r.page).locator("#cl-probe-why").waitFor();
  assert.equal(await r.page.locator("#cl-probe-why").innerText(), "Probe needs operations:run in dev. The API answers 404 cluster-not-found: \"Unknown cluster CRC\".");
  await panel(r.page).getByRole("button", { name: "Open OCP_RND" }).click();
  await panel(r.page).getByRole("button", { name: "Probe now" }).and(r.page.locator(":not([aria-disabled=true])")).waitFor();
  await done(r);
});

await check("CL-S Run snapshot now: 202 queued, then already queued, and 422 plugin-disabled", async () => {
  const s = await fresh();
  await open(s.page, "#clusters");
  const p = panel(s.page);
  await p.getByRole("button", { name: "Run snapshot now" }).click();
  await p.getByRole("group", { name: "Take a capacity snapshot of CRC now?" }).waitFor();
  await p.getByRole("group").getByRole("button", { name: "Run snapshot now" }).click();
  await p.getByText("202 Accepted · queued").waitFor();
  await p.getByRole("button", { name: "Close" }).click();
  assert.equal(await focused(s.page), "Run snapshot now");
  await p.getByRole("button", { name: "Run snapshot now" }).click();
  await p.getByRole("group").getByRole("button", { name: "Run snapshot now" }).click();
  await p.getByText("202 Accepted · already queued").waitFor();
  assert.equal(seen("/api/v1/clusters/CRC/capacity/snapshots:run", "POST").length, 2);
  await p.getByRole("button", { name: "Close" }).click();
  api.state.pluginsOff.add("capacity:dev");
  expectedStatus = [422, 503];
  await p.getByRole("button", { name: "Run snapshot now" }).click();
  await p.getByRole("group").getByRole("button", { name: "Run snapshot now" }).click();
  await p.getByText("422 plugin-disabled · not sent").waitFor();
  await p.getByText("plugins.yaml disables capacity in dev on this instance.").waitFor();
  await done(s);
});

await check("CL-N namespaces on the cluster: the search is the API's q, and Open in Quotas opens the namespace", async () => {
  const namespaces = [namespaceRecord({ name: "payments-dev", team: "payments" }), namespaceRecord({ name: "ledger-dev", team: "ledger", openRequest: { requestId: "req-20261204-0007", status: "pending_approval" } })];
  const s = await fresh({ namespaces });
  await open(s.page, "#clusters");
  const p = panel(s.page);
  await p.getByText("1–2 of 2").waitFor();
  const rows = (await rowsOf(s.page, "Namespaces on the cluster"));
  assert.equal(rows.length, 2);
  assert.equal(rows[0][0], "ledger-dev");
  await p.getByLabel("Find a namespace or team on this cluster").fill("pay");
  await p.getByText("GET /api/v1/clusters/CRC/namespaces?q=pay&limit=10 (objects:read).", { exact: false }).waitFor();
  await p.getByText("1–1 of 1").waitFor();
  assert.deepEqual(seen("/api/v1/clusters/CRC/namespaces").at(-1).query, { q: "pay", limit: "10" });
  await p.getByLabel("Find a namespace or team on this cluster").fill("zzz");
  await p.getByText("No managed namespace on CRC matches this search.").waitFor();
  await p.getByLabel("Find a namespace or team on this cluster").fill("");
  await p.getByRole("button", { name: "Open in Quotas: payments-dev" }).click();
  await s.page.waitForURL(/#quotas\?ns=CRC%2Fpayments-dev$/);
  await done(s);
});

// WCAG 2.2, 2.5.3 Label in Name: "For user interface components with labels that include text or images of text, the name
// contains the text that is presented visually." The W3C's Understanding page adds the best practice that the name starts with
// it, so a row's button reads "Open in Quotas: payments-dev", never "Open payments-dev in Quotas" (axe label-content-name-mismatch).
await check("CL-LN label in name: each row button's name starts with its visible words, on both tabs, and axe finds no mismatch", async () => {
  const s = await fresh({ namespaces: [namespaceRecord({ name: "payments-dev", team: "payments" })] });
  const named = (label) => s.page.locator(`table[aria-label="${label}"] tbody button`).evaluateAll((bs) => bs.map((b) => ({ text: b.innerText.trim(), name: (b.getAttribute("aria-label") ?? b.innerText).trim() })));
  const mismatch = async () => (await new AxeBuilder({ page: s.page }).withRules(["label-content-name-mismatch"]).analyze()).violations.flatMap((v) => v.nodes.map((n) => `${v.id}: ${n.target}`));
  await open(s.page, "#clusters");
  await s.page.getByText("1–1 of 1").waitFor();
  assert.deepEqual(await mismatch(), [], "#clusters");
  const buttons = [...await named("Clusters"), ...await named("Namespaces on the cluster")];
  assert.ok(buttons.some((b) => b.name === "Open in Quotas: payments-dev"), JSON.stringify(buttons));
  assert.deepEqual(buttons.filter((b) => !b.name.startsWith(b.text)), [], "a name that does not start with the button's words");
  await open(s.page, "#access");
  await s.page.getByText("1–2 of 2 · User watch: ok, 0.2 s old").waitFor();
  assert.deepEqual(await mismatch(), [], "#access");
  const access = await named("Access objects");
  assert.deepEqual(access.map((b) => b.name), ["Show grants: user PDoe", "Show grants: user pdoe"]);
  assert.deepEqual(access.filter((b) => !b.name.startsWith(b.text)), []);
  await done(s);
});

await check("CL-A adoption: the candidates with the keys they lack, the skipped with their rule, and the scan off without adoption:write", async () => {
  const s = await fresh({ user: "requester" });
  await open(s.page, "#clusters");
  const p = panel(s.page);
  await p.getByText("1 candidate · 1 skipped by a rule").waitFor();
  assert.deepEqual((await rowsOf(s.page, "Adoption candidates")), [["abc-rnd", "cmapi.net/team, cmapi.net/team-dl", "company.net/provisioner=cluster-configs"]]);
  await p.getByText("tracked-elsewhere: The Argo CD Application legacy-tools tracks legacy-tools").waitFor();
  assert.equal(await s.page.locator("#cl-scan-why").innerText(),
    "Scanning for adoption needs adoption:write in dev. The API answers 403 forbidden: \"Missing permission adoption:write: no role in your token grants it (roles: ['cmapi-requester'])\".");
  await done(s);
});

await check("CL-SC the scan: Check first, a Justification to open, one key for the write, and the 202", async () => {
  const s = await fresh({ state: { adoptCandidates: { CRC: ["abc-rnd", "ml-sandbox-rnd"] }, scanRefused: { "ml-sandbox-rnd": { code: "namespace-not-adoptable", detail: "ml-sandbox-rnd is terminating" } } } });
  await open(s.page, "#clusters");
  const p = panel(s.page);
  await p.getByRole("button", { name: "Scan for adoption" }).click();
  await p.getByRole("group", { name: "Scan CRC for adoption" }).waitFor();
  assert.equal(await focused(s.page), "cl-scan-why-text", "the Justification takes the focus");
  const send = p.getByRole("button", { name: "Open adoption requests" });
  assert.equal(await send.getAttribute("aria-disabled"), "true");
  await p.getByText("Press Check (dry run) first: Open adoption requests stays off until a check passes.").waitFor();
  // A Justification alone does not open it: the check comes first.
  await s.page.locator("#cl-scan-why-text").fill("Bring the platform's namespaces under cmapi");
  assert.equal(await send.getAttribute("aria-disabled"), "true", "off until a check passes, even with a Justification");
  await send.click({ force: true });
  assert.equal(seen("/api/v1/clusters/CRC/adoption:scan", "POST").length, 0, "nothing is sent before the check");
  await s.page.locator("#cl-scan-why-text").fill("");
  await p.getByRole("button", { name: "Check (dry run)" }).click();
  await p.getByText("The check passed (dry run, 200). 1 of 2 candidates planned; nothing opened.").waitFor();
  await p.getByText("namespace-not-adoptable: ml-sandbox-rnd is terminating").waitFor();
  await p.getByText(/^planned under tier custom · 4 findings · dev-change: 2 from approver-platform/).waitFor();
  const dry = seen("/api/v1/clusters/CRC/adoption:scan", "POST");
  assert.equal(dry.length, 1);
  assert.deepEqual([dry[0].query, dry[0].key, dry[0].body], [{ dryRun: "true" }, null, {}], "the dry run plans every candidate and holds no key");
  // Off until the Justification is written: a press sends nothing, and the line it points to says why.
  assert.equal(await send.getAttribute("aria-disabled"), "true");
  await p.getByText("Before Open adoption requests: Justification: say why these namespaces come under cmapi.").waitFor();
  await send.click({ force: true });
  assert.equal(seen("/api/v1/clusters/CRC/adoption:scan", "POST").length, 1, "nothing is sent without a Justification");
  await s.page.locator("#cl-scan-why-text").fill("Bring the platform's namespaces under cmapi");
  await p.getByText("The check passed. Open adoption requests sends this plan.").waitFor();
  // A lost answer: the same scan is sent again with the same key, and the API answers the requests it opened.
  expectedStatus = [503, "lost"];
  api.state.lose.add("POST /api/v1/clusters/CRC/adoption:scan");
  await send.click();
  await p.getByText("No answer").waitFor();
  api.state.lose.clear();
  await send.click();
  await p.getByText("202 Accepted · adoption requests opened").waitFor();
  // Chrome may send a POST again by itself when its connection closed with no answer: each send counts, and each carries the key.
  const writes = seen("/api/v1/clusters/CRC/adoption:scan", "POST").filter((c) => c.query.dryRun === "false");
  assert.ok(writes.length >= 2);
  assert.ok(writes[0].key && writes.every((w) => w.key === writes[0].key), "one Idempotency-Key for the scan, kept when it is sent again");
  assert.deepEqual(writes.at(-1).body, { namespaces: ["abc-rnd"], justification: "Bring the platform's namespaces under cmapi" }, "the send names the candidates whose plan passed");
  await p.getByText(/"requestId": "req-20261204-a001"/).waitFor();
  assert.equal(api.state.scanRequests, 1, "the second send opened no second request");
  await p.getByRole("button", { name: "Close" }).click();
  assert.equal(await focused(s.page), "Scan for adoption");
  await done(s);
});

await check("AC-L access lists: each kind's call and columns, the filter as q, the watch's age, and an unreachable cluster", async () => {
  const s = await fresh();
  await open(s.page, "#access");
  const p = panel(s.page);
  await p.getByText("1–2 of 2 · User watch: ok, 0.2 s old").waitFor();
  assert.deepEqual((await rowsOf(s.page, "Access objects")), [["PDoe", "—", "none", "none", "Show grants"], ["pdoe", "Pat Doe", "ldap:pdoe", "payments-admins", "Show grants"]]);
  const pick = (name) => p.getByRole("group", { name: "What to list" }).getByRole("button", { name, exact: true }).click();
  await pick("ClusterRoles");
  await p.getByText("* on * (aggregated)").waitFor();
  // #986, the owner's decision 29: each object as it is, a binding with who made it, and no judgement on what cmapi did not create.
  const heads = () => s.page.locator('table[aria-label="Access objects"] thead th').allInnerTexts();
  const marks = () => s.page.locator('table[aria-label="Access objects"] tbody .pf-v6-c-label').count();
  await pick("ClusterRoleBindings");
  await p.getByText("Group payments-admins, ServiceAccount orphan").waitFor();
  assert.deepEqual(await heads(), ["ClusterRoleBinding", "ClusterRole", "Subjects", "Managed by"], "no Findings column");
  assert.ok((await rowsOf(s.page, "Access objects")).every((r) => r.length === 4), "four cells a binding");
  assert.equal(await marks(), 0, "no finding pill on a binding");
  await pick("SCCs");
  await p.getByText("RunAsAny").first().waitFor();
  assert.deepEqual((await rowsOf(s.page, "Access objects"))[1].slice(0, 4), ["privileged", "—", "yes", "RunAsAny"]);
  assert.equal(await marks(), 0, "allowPrivilegedContainer is a plain yes or no, with no tone");
  await pick("Groups");
  await p.getByText("pdoe, zed").waitFor();
  await p.getByLabel("Filter by name").fill("pay");
  await p.getByText("GET /api/v1/clusters/CRC/groups?q=pay (objects:read)", { exact: false }).waitFor();
  assert.deepEqual(seen("/api/v1/clusters/CRC/groups").at(-1).query, { q: "pay" });
  await p.getByLabel("Filter by name").fill("nobody");
  await p.getByText('No Group on CRC matches "nobody".').waitFor();
  await p.getByRole("group", { name: "Cluster" }).getByRole("button", { name: "OCP_DOWN" }).click();
  await p.getByText("The cluster did not answer").waitFor();
  await p.getByText("OCP_DOWN is unreachable since Dec 4 15:30: the API answers 503 cluster-unreachable, never an empty list, so nothing is shown as if it had no grants.").waitFor();
  assert.equal(await s.page.locator('table[aria-label="Access objects"]').count(), 0, "never an empty list");
  await done(s);
});

await check("AC-G a subject's grants: each with its path, and Close back to its Show grants", async () => {
  const s = await fresh();
  await open(s.page, "#access");
  const p = panel(s.page);
  await p.getByRole("button", { name: "Show grants: user pdoe", exact: true }).click();
  await p.getByText("User pdoe on CRC").waitFor();
  assert.equal(await focused(s.page), "ac-sel");
  const grants = (await rowsOf(s.page, "Grants"));
  assert.equal(grants.length, 8);
  assert.deepEqual(grants[3], ["RoleBinding", "pay-admins-crc", "payments-dev", "ClusterRole admin", "bound to them by name (direct)", "—", "cmapi"]);
  assert.deepEqual(grants[6], ["SecurityContextConstraints", "privileged", "cluster-wide", "—", "named in the SCC's users (scc-users)", "—", "not cmapi"]);
  assert.equal(seen("/api/v1/clusters/CRC/users/pdoe").length, 1);
  assert.equal(seen("/api/v1/clusters/CRC/users/pdoe/bindings").length, 1);
  await p.getByRole("button", { name: "Close" }).click();
  assert.equal(await focused(s.page), "Show grants", "Close gives the focus back to the row's Show grants");
  assert.equal(await s.page.evaluate(() => document.activeElement?.getAttribute("aria-label")), "Show grants: user pdoe");
  await done(s);
});

await check("AC-D find a person: two characters, the employee ID to an operator only, their grants, and no User yet", async () => {
  for (const [user, id] of [["requester", "shown to an operator only"], ["operator", "1047"]]) {
    const s = await fresh({ user });
    await open(s.page, "#access");
    const p = panel(s.page);
    await s.page.locator("#ac-dir").fill("p");
    await s.page.waitForTimeout(500);
    assert.equal(seen("/api/v1/directory/users").length, 0, "one character asks nothing");
    await s.page.locator("#ac-dir").fill("pd");
    await p.getByRole("list", { name: "People found" }).getByRole("button", { name: "pdoe" }).click();
    await p.getByText("pdoe@ephico2real.com").waitFor();
    await p.getByText(id, { exact: true }).waitFor();
    await p.getByRole("button", { name: "Show pdoe's grants on CRC" }).click();
    await p.getByText("User pdoe on CRC").waitFor();
    await done(s);
  }
  const s = await fresh();
  await open(s.page, "#access");
  const p = panel(s.page);
  expectedStatus = [404, 503];
  await s.page.locator("#ac-dir").fill("orders");
  await p.getByRole("button", { name: "orders-lead" }).click();
  await p.getByText("orders-lead has no User on CRC yet: OpenShift makes one at the first sign-in.").waitFor();
  assert.equal(await p.getByRole("button", { name: /^Show orders-lead's grants/ }).count(), 0);
  await s.page.locator("#ac-dir").fill("zz");
  await p.getByText('Nobody in the directory matches "zz".').waitFor();
  await done(s);
});

// Review of PR #981: the checks that the fix adds to tests/api/portal-clusters.test.mjs (before CL-X).

await check("R981-1 a card outside the person's environments says what its route answers, and asks nothing", async () => {
  // An operator limited to rnd, on CRC (dev): capacity hides the cluster (404, capacity/router.py _scoped_cluster).
  const s = await fresh({ user: "rndOperator" });
  await open(s.page, "#clusters");
  const p = panel(s.page);
  await p.getByText("Not shown: capacity:read is not granted").waitFor();
  // The delivery mode is in the list (clusters:read): a dev cluster shows it to a person with no objects:read in dev (#968).
  assert.deepEqual((await rowsOf(s.page, "Clusters")).map((r) => r[4]), ["apply", "argocd", "argocd"]);
  await p.getByText("Delivery · apply").waitFor();
  assert.equal(api.state.seen.filter((c) => c.path.endsWith("/sync")).length, 0, "no sync is read: the open cluster's is not theirs to read");
  await p.getByText("The snapshot needs capacity:read in dev. The API answers 404 cluster-not-found: \"Unknown cluster CRC\".").waitFor();
  assert.equal(seen("/api/v1/clusters/CRC/capacity").length, 0);
  assert.equal(seen("/api/v1/clusters/CRC/capacity/history").length, 0);
  await done(s);
  // The words are the route's: the stand-in answers the same call the same way.
  const { handle, state } = apiHandler({ issuer: { whoHas: (token) => USERS[token] ?? null }, portalOrigin: () => "" });
  state.clusters = clusterFleet();
  const call = async (path, user) => {
    const req = Readable.from([]);
    Object.assign(req, { method: "GET", url: path, headers: { authorization: `Bearer ${user}` } });
    let text = "";
    await handle(req, { writeHead: () => undefined, end: (data = "") => { text = data; }, flushHeaders: () => undefined });
    return JSON.parse(text);
  };
  const refused = await call("/api/v1/clusters/CRC/capacity", "rndOperator");
  assert.deepEqual([refused.status, refused.code, refused.detail], [404, "cluster-not-found", "Unknown cluster CRC"]);
  // A requester limited to rnd, on CRC (dev): the adoption lists are refused in the cluster's environment (adoption/router.py
  // _authorized_environment), so the card asks nothing and says so.
  const lists = await call("/api/v1/clusters/CRC/adoption/candidates", "rndRequester");
  assert.deepEqual([lists.status, lists.code], [403, "environment-forbidden"]);
  assert.equal((await call("/api/v1/clusters/NOPE/adoption/skipped", "requester")).code, "cluster-not-found");
  const r = await fresh({ user: "rndRequester" });
  await open(r.page, "#clusters");
  await panel(r.page).getByText("The candidates and the skipped namespaces need namespaces:write in dev. The API answers 403 environment-forbidden: \"Your roles grant namespaces:write only in ['rnd'], not dev\".").waitFor();
  assert.equal(seen("/api/v1/clusters/CRC/adoption/candidates").length, 0);
  assert.equal(seen("/api/v1/clusters/CRC/adoption/skipped").length, 0);
  await done(r);
});

await check("R981-2 a cluster with no clusters.yaml entry: no capacity and no adoption call, and each action off with the route's words", async () => {
  // registry.py view(): no policy, so environment "" and writes false. capacity/router.py _scoped_cluster answers 404 for it and
  // adoption/router.py _authorized_environment 403, whatever the role; :probe and the live reads take a role that no environment limits.
  const clusters = [clusterOf("OCP_NEW", { environment: "", writes: false, findings: ["no clusters.yaml entry: writes are refused until the registry names it"] }), ...clusterFleet()];
  const { handle, state } = apiHandler({ issuer: { whoHas: (token) => USERS[token] ?? null }, portalOrigin: () => "" });
  state.clusters = clusters;
  const call = async (method, path, user) => {
    const req = Readable.from(method === "POST" ? ["{}"] : []);
    Object.assign(req, { method, url: path, headers: { authorization: `Bearer ${user}` } });
    let text = "";
    await handle(req, { writeHead: () => undefined, end: (data = "") => { text = data; }, flushHeaders: () => undefined });
    return JSON.parse(text);
  };
  for (const [method, path] of [["GET", "/capacity"], ["GET", "/capacity/history"], ["POST", "/capacity/snapshots:run"]]) {
    assert.equal((await call(method, `/api/v1/clusters/OCP_NEW${path}`, "operator")).code, "cluster-not-found", `${method} ${path}`);
  }
  for (const [method, path] of [["GET", "/adoption/candidates"], ["GET", "/adoption/skipped"], ["POST", "/adoption:scan"]]) {
    const body = await call(method, `/api/v1/clusters/OCP_NEW${path}`, "operator");
    assert.deepEqual([body.code, body.detail], ["environment-forbidden", "OCP_NEW has no clusters.yaml entry, so no environment"], `${method} ${path}`);
  }
  assert.equal((await call("POST", "/api/v1/clusters/OCP_NEW:probe", "operator")).clusterId, "OCP_NEW", "an unlimited role probes it");
  assert.equal((await call("GET", "/api/v1/clusters/OCP_NEW/sync", "operator")).clusterId, "OCP_NEW", "and reads it live");

  const s = await fresh({ clusters });
  await open(s.page, "#clusters?cluster=OCP_NEW");
  const p = panel(s.page);
  await p.getByText("Import and health · OCP_NEW").waitFor();
  await p.getByText("OCP_NEW has no clusters.yaml entry, so no environment. The API answers 404 cluster-not-found: \"Unknown cluster OCP_NEW\".").first().waitFor();
  assert.equal(await p.getByRole("button", { name: "Run snapshot now" }).count(), 0, "the card that is not shown offers no run");
  assert.equal(await s.page.locator("#cl-scan-why").innerText(), "Scanning for adoption: OCP_NEW has no clusters.yaml entry, so no environment. The API answers 403 environment-forbidden: \"OCP_NEW has no clusters.yaml entry, so no environment\".");
  await p.getByText("The candidates and the skipped namespaces: OCP_NEW has no clusters.yaml entry, so no environment. The API answers 403 environment-forbidden: \"OCP_NEW has no clusters.yaml entry, so no environment\".").waitFor();
  assert.equal(await p.getByRole("button", { name: "Probe now" }).getAttribute("aria-disabled"), null, "Probe is offered to a role that no environment limits");
  for (const path of ["/capacity", "/capacity/history", "/adoption/candidates", "/adoption/skipped"]) assert.equal(seen(`/api/v1/clusters/OCP_NEW${path}`).length, 0, path);
  await done(s);
});

await check("R981-3 a write in flight: Not now and another cluster wait for its answer, so no press is lost and no answer is another's", async () => {
  const s = await fresh();
  await open(s.page, "#clusters");
  const p = panel(s.page);
  let release;
  api.state.hold = { match: (c) => c.method === "POST" && c.path === "/api/v1/clusters/CRC:probe", until: new Promise((resolve) => { release = resolve; }) };
  await p.getByRole("button", { name: "Probe now" }).click();
  await p.getByRole("button", { name: "Probe", exact: true }).click();
  await p.getByText("Sending…").waitFor();
  const keep = p.getByRole("button", { name: "Not now" });
  assert.equal(await keep.getAttribute("aria-disabled"), "true", "Not now is off while the call is in flight");
  await keep.click({ force: true });
  assert.equal(await p.getByRole("group", { name: "Probe CRC now?" }).count(), 1, "the confirmation stays until its answer");
  await p.getByRole("button", { name: "Open OCP_RND" }).click({ force: true });
  assert.equal(await p.getByRole("group", { name: "Probe CRC now?" }).count(), 1, "and so does its cluster");
  release();
  api.state.hold = null;
  await p.getByText("200 OK · CRC · connected").waitFor();
  assert.equal(seen("/api/v1/clusters/CRC:probe", "POST").length, 1);
  await p.getByRole("button", { name: "Close" }).click();
  await p.getByRole("button", { name: "Open OCP_RND" }).click();
  await p.getByText("Import and health · OCP_RND · rnd").waitFor();
  await done(s);
});

await check("R1F-1 a subject's grants carry no mark: who made each grant, and each SCC, is plain text (decision 29, #986)", async () => {
  const s = await fresh();
  await open(s.page, "#access");
  const p = panel(s.page);
  await p.getByRole("button", { name: "Show grants: user pdoe", exact: true }).click();
  await p.getByText("User pdoe on CRC").waitFor();
  await s.page.locator('table[aria-label="Grants"] tbody tr').first().waitFor();
  assert.equal((await rowsOf(s.page, "Grants")).some((r) => r.at(-1) === "not cmapi"), true, "a grant that cmapi did not make is listed");
  assert.equal(await s.page.locator("#ac-sel .pf-v6-c-label").count(), 0, "no pill on a grant, cmapi's or not");
  assert.equal(await s.page.locator("#ac-sel .pf-v6-c-alert").count(), 0, "and no finding beside them");
  await done(s);
});

await check("R1F-2 the Access tab outside the person's environments: the lists, a subject and a person's User ask nothing of that cluster", async () => {
  // An operator limited to rnd, on CRC (dev): objects:read is not theirs there (403 environment-forbidden), so nothing is asked.
  const s = await fresh({ user: "rndOperator" });
  await open(s.page, "#access?cluster=CRC&view=clusterrolebindings");
  const p = panel(s.page);
  await p.getByText("Not shown: objects:read is not granted").waitFor();
  await p.getByText("The lists of CRC need objects:read in dev.").waitFor();
  await s.page.locator("#ac-dir").fill("pd");
  await p.getByRole("list", { name: "People found" }).getByRole("button", { name: "pdoe" }).click();
  await p.getByText("pdoe@ephico2real.com").waitFor();
  await s.page.waitForTimeout(500);
  assert.deepEqual(api.state.seen.filter((c) => c.path.startsWith("/api/v1/clusters/CRC/")).map((c) => c.path), [], "no read of a cluster that is not theirs to read");
  assert.equal(await s.page.locator('table[aria-label="Access objects"]').count(), 0);
  assert.equal(await p.getByRole("button", { name: /^Show pdoe's grants/ }).count(), 0);
  // Their own environment's cluster is read as usual.
  await p.getByRole("group", { name: "Cluster" }).getByRole("button", { name: "OCP_RND" }).click();
  await p.getByText("Not shown: objects:read is not granted").waitFor({ state: "detached" });
  await s.page.locator('table[aria-label="Access objects"]').waitFor();
  assert.equal(seen("/api/v1/clusters/OCP_RND/clusterrolebindings").length >= 1, true);
  await done(s);
});

await check("R1F-3 live regions: Sending… is said in a status region, and a cluster that does not answer in an alert (WCAG 4.1.3)", async () => {
  const s = await fresh();
  await open(s.page, "#clusters");
  const p = panel(s.page);
  let release;
  api.state.hold = { match: (c) => c.method === "POST" && c.path === "/api/v1/clusters/CRC:probe", until: new Promise((resolve) => { release = resolve; }) };
  await p.getByRole("button", { name: "Probe now" }).click();
  assert.equal(await s.page.locator("#cl-probe [role=status]").count(), 2, "both regions are in the panel before they have anything to say (ARIA22)");
  await p.getByRole("button", { name: "Probe", exact: true }).click();
  await s.page.locator("#cl-probe [role=status]", { hasText: "Sending…" }).first().waitFor();
  release();
  api.state.hold = null;
  await s.page.locator("#cl-probe [role=status]", { hasText: "200 OK · CRC · connected" }).waitFor();
  await open(s.page, "#access?cluster=OCP_DOWN");
  await s.page.locator("#ac-list [role=alert]", { hasText: "The cluster did not answer" }).waitFor();
  await done(s);
});

// Review of PR #981 (reviewer 1, Low): WCAG 2.2, 2.4.3 Focus Order, and the WAI-ARIA APG Dialog pattern: "When a dialog closes,
// focus returns to the element that invoked the dialog". Grants opened from Find a person used to give it to the list's row.
await check("R1F-4 Close of the grants that Show <name>'s grants opened gives the focus back to that button, and a row's to its row", async () => {
  const s = await fresh();
  await open(s.page, "#access");
  const p = panel(s.page);
  await s.page.locator("#ac-dir").fill("pd");
  await p.getByRole("list", { name: "People found" }).getByRole("button", { name: "pdoe" }).click();
  await p.getByRole("button", { name: "Show pdoe's grants on CRC" }).click();
  await p.getByText("User pdoe on CRC").waitFor();
  assert.equal(await focused(s.page), "ac-sel", "the grants take the focus");
  await p.getByRole("button", { name: "Close" }).click();
  assert.equal(await focused(s.page), "Show pdoe's grants on CRC", "Close gives the focus back to the button that opened the grants");
  await p.getByRole("button", { name: "Show grants: user pdoe", exact: true }).click();
  await p.getByText("User pdoe on CRC").waitFor();
  await p.getByRole("button", { name: "Close" }).click();
  assert.equal(await s.page.evaluate(() => document.activeElement?.getAttribute("aria-label")), "Show grants: user pdoe", "and a row's Show grants gets it back too");
  await done(s);
});

await check("CL-X accessibility and layout: axe at 1440 and 390 px with a panel open, no sideways scroll at 390, 820 and 1440", async () => {
  /** One state of a tab: no sideways scroll and no placeholder at every width, axe at 1440 and 390, and its screenshots. */
  const inspect = async (s, width, name) => {
    const layout = await s.page.evaluate(() => {
      const doc = document.documentElement, main = document.querySelector("main")?.parentElement ?? doc;
      return { doc: doc.scrollWidth - doc.clientWidth, main: main.scrollWidth - main.clientWidth, leftover: /\{\{|undefined|NaN/.test(document.getElementById("root").textContent) };
    });
    assert.deepEqual(layout, { doc: 0, main: 0, leftover: false }, `${name} at ${width}`);
    if (width !== 820) {
      const scan = await axeAtRest(s.page);
      const bad = scan.violations.filter((v) => ["serious", "critical"].includes(v.impact)).map((v) => `${v.id}: ${v.nodes[0].target}`);
      assert.deepEqual(bad, [], `${name} at ${width}`);
    }
    if (shots) {
      for (const theme of ["light", "dark"]) {
        await s.page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
        await s.page.screenshot({ path: join(shots, `${name}-${width}-${theme}.png`), fullPage: true });
      }
      await s.page.evaluate(() => document.documentElement.classList.remove("pf-v6-theme-dark"));
    }
  };
  for (const width of [1440, 820, 390]) {
    for (const hash of ["#clusters", "#access"]) {
      const s = await fresh({ width });
      await open(s.page, hash);
      const p = panel(s.page);
      if (hash === "#clusters") {
        await p.getByText("Import and health · CRC · dev").waitFor();
        // #968: the list, each cluster's Delivery from its delivery.mode, and the open cluster's cards, as the tab opens.
        await p.getByText("delivery mode apply: the worker applies CRC's folders, and no Argo CD Application does").waitFor();
        await inspect(s, width, "clusters-list");
        await p.getByRole("button", { name: "Scan for adoption" }).click();
        await p.getByRole("button", { name: "Check (dry run)" }).click();
        await p.getByText(/The check passed \(dry run, 200\)/).waitFor();
        await inspect(s, width, "clusters");
      } else {
        await p.getByRole("button", { name: "Show grants: user pdoe", exact: true }).click();
        await p.getByText("User pdoe on CRC").waitFor();
        await inspect(s, width, "access");
        // #986: the ClusterRoleBindings as they are, each with who made it and no Findings column.
        await p.getByRole("group", { name: "What to list" }).getByRole("button", { name: "ClusterRoleBindings", exact: true }).click();
        await p.getByText("Group payments-admins, ServiceAccount orphan").waitFor();
        await inspect(s, width, "access-bindings");
      }
      await done(s);
    }
  }
});

await check("CL-T the tabs show to the holders of their first call's permission only", async () => {
  const s = await fresh({ user: "relay" });
  await open(s.page, "#workflow");
  const tabs = await s.page.getByRole("tab").allInnerTexts();
  assert.equal(tabs.includes("Clusters"), false, "the relay holds no clusters:read");
  assert.equal(tabs.includes("Access"), false, "nor objects:read");
  await done(s);
  const v = await fresh({ user: "viewer" });
  await open(v.page, "#workflow");
  const all = await v.page.getByRole("tab").allInnerTexts();
  // The round of 2026-12-03 comes last, in the mockup's order: Clusters and Access (#15), then Admin (#26).
  assert.deepEqual(all.slice(-3), ["Clusters", "Access", "Admin"], "after KPIs, in the mockup's order");
  await done(v);
});

// The stand-in itself, with no browser: each route refuses what the service refuses (apiHandler with no listener).
await check("CL-API the stand-in answers as the routes do", async () => {
  const { handle, state } = apiHandler({ issuer: { whoHas: (token) => USERS[token] ?? null }, portalOrigin: () => "" });
  state.clusters = clusterFleet();
  const call = async (method, path, user, { body, key } = {}) => {
    const req = Readable.from(body === undefined ? [] : [JSON.stringify(body)]);
    Object.assign(req, { method, url: path, headers: { authorization: `Bearer ${user}`, ...(key ? { "idempotency-key": key } : {}) } });
    let status, text = "";
    await handle(req, { writeHead: (x) => { status = x; }, end: (data = "") => { text = data; }, flushHeaders: () => undefined });
    return { status, body: text ? JSON.parse(text) : null };
  };
  assert.equal((await call("GET", "/api/v1/clusters/NOPE", "viewer")).body.code, "cluster-not-found");
  assert.equal((await call("POST", "/api/v1/clusters/CRC:probe", "requester")).body.code, "forbidden", "probe needs operations:run");
  assert.equal((await call("POST", "/api/v1/clusters/CRC:probe", "rndOperator")).body.code, "cluster-not-found", "outside the caller's environments, the cluster is hidden");
  assert.equal((await call("POST", "/api/v1/clusters/CRC/capacity/snapshots:run", "rndOperator")).body.code, "cluster-not-found");
  assert.equal((await call("POST", "/api/v1/clusters/CRC/adoption:scan?dryRun=false", "operator", { body: {} })).body.code, "idempotency-key-required");
  assert.equal((await call("POST", "/api/v1/clusters/CRC/adoption:scan", "rndOperator", { body: {} })).body.code, "environment-forbidden");
  assert.equal((await call("POST", "/api/v1/clusters/CRC/adoption:scan?dryRun=true&dryRun=true", "operator", { body: {} })).status, 422);
  const first = await call("POST", "/api/v1/clusters/CRC/adoption:scan?dryRun=false", "operator", { body: { justification: "a" }, key: "k1" });
  assert.equal(first.status, 202);
  assert.deepEqual((await call("POST", "/api/v1/clusters/CRC/adoption:scan?dryRun=false", "operator", { body: { justification: "a" }, key: "k1" })).body, first.body, "a replay answers the same requests");
  assert.equal((await call("POST", "/api/v1/clusters/CRC/adoption:scan?dryRun=false", "operator", { body: { justification: "b" }, key: "k1" })).body.code, "idempotency-replay");
  assert.equal((await call("GET", "/api/v1/directory/users?q=p", "viewer")).status, 422);
  assert.equal("employeeId" in (await call("GET", "/api/v1/directory/users/pdoe", "requester")).body, false, "no employee ID for a requester");
  assert.equal((await call("GET", "/api/v1/directory/users/pdoe", "operator")).body.employeeId, "1047");
  assert.equal((await call("GET", "/api/v1/clusters/CRC/users?cursor=x", "viewer")).body.code, "invalid-cursor");
  assert.equal((await call("GET", "/api/v1/clusters/CRC/users?limit=0", "viewer")).body.code, "invalid-limit");
  assert.equal((await call("GET", "/api/v1/clusters/CRC/users/nobody", "viewer")).body.code, "object-not-found");
  assert.equal((await call("GET", "/api/v1/clusters/OCP_DOWN/users", "viewer")).body.code, "cluster-unreachable");
  assert.equal((await call("GET", "/api/v1/clusters/OCP_RND/users", "rndRequester")).status, 200);
  assert.equal((await call("GET", "/api/v1/clusters/CRC/users", "rndRequester")).body.code, "environment-forbidden");
  assert.equal((await call("GET", "/api/v1/clusters/CRC/capacity/history?scope=zone", "viewer")).body.code, "validation-failed");
  // capacity/router.py _span: at 1h a span of exactly 93 days is answered, and 1 ms more is refused (#1029).
  const span = (to) => call("GET", `/api/v1/clusters/CRC/capacity/history?resolution=1h&from=2026-09-06T00:00:00Z&to=${to}`, "viewer");
  assert.equal((await span("2026-12-08T00:00:00Z")).status, 200);
  const over = (await span("2026-12-08T00:00:00.001Z")).body;
  assert.deepEqual([over.code, over.detail], ["validation-failed", "At resolution 1h the span is at most 93 days"]);
  assert.equal((await call("GET", "/api/v1/clusters/OCP_DOWN/sync", "viewer")).status, 503);
  assert.equal((await call("GET", "/api/v1/clusters/CRC/sync", "viewer")).body.state, "not-applicable");
});

await browser.close();
portal.close?.();
api.close?.();
issuer.close?.();
console.log(`${checks.length} checks passed${process.exitCode ? ", with failures above" : ""}`);
process.exit(process.exitCode ?? 0);
