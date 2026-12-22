#!/usr/bin/env node
// The portal on the API (issue #204), against the built portal (dist/), a stand-in issuer and a stand-in API.
// Stage: built-mocked. It proves what the browser does. It does not prove a sign-in on a real Keycloak or a call to
// the real service. PW_CHANNEL=chrome runs it in the installed Chrome, and PW_HEADED=1 shows the window.
import assert from "node:assert/strict";
import { mkdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { isDeepStrictEqual } from "node:util";
import { AxeBuilder } from "@axe-core/playwright";
import { chromium, errors as playwrightErrors } from "playwright";
import { animationsEnded, axeAtRest, readAtRest, running } from "../axe-at-rest.mjs";
import { checkComboBoxLifecycle } from "../combobox.mjs";
import { withoutProposed } from "../proposed.mjs";
import { capacityFleet, capacityGroups, COMPANY_KEYS, expirationsFrom, KEYS_479, heldPageRows, namespaceRecord, namespacesOfMockup, policyCluster, policyFleet, policyFleetWith, policyRowsFrom, quotaCsv, quotaQueryOf, quotasFrom, quotaSuggest,
  recordEtag, REFERENCE_KEYS, rejectionsFrom, requestsFrom, requestWith, SA_ALLOW, SA_ROLES, SAMPLES, serviceAccountsOf, servePortal, startApi, startIssuer, syncRecord, USERS } from "./standin.mjs";

const app = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const out = join(app, "test-output", "api");
mkdirSync(out, { recursive: true });

let portal;
const issuer = await startIssuer({ redirectUris: () => [portal.page] });
const api = await startApi({ issuer, portalOrigin: () => portal.origin });
const CONFIG = { apiUrl: api.url, issuer: issuer.url, clientId: "cmapi-portal", audience: "cmapi-nonprod", instance: "nonprod", displayName: "Non-production", environments: ["rnd", "dev"],
  otherInstances: { prod: { environments: ["prod"], url: "https://cmapi.example.test" }, staging: { environments: ["qa", "uat"], url: "https://cmapi-staging.example.test" } } };
portal = await servePortal(join(app, "dist"), () => CONFIG);
const browser = await chromium.launch({ channel: process.env.PW_CHANNEL, headless: !process.env.PW_HEADED });

const recorded = SAMPLES.operations.requests_list_requests.response.body.items[0];
// #840: the label of each event name, generated from the mockup's EVENT_LABELS (scripts/event-labels.mjs --check holds it to the mockup).
const { EVENT_LABELS } = await import("../../src/portal/eventLabels.generated.ts");
const LABEL = Object.fromEntries(EVENT_LABELS.map((e) => [e.name, e.label]));
const sixtyOne = requestsFrom(recorded, 61);
const AUTH = `${issuer.url}/protocol/openid-connect/auth`;
// Chrome reports each answer that is not 2xx as a console error. A check that asks for one names its status here.
let expectedStatus = [];

/** A new browser profile: no session, no storage. */
async function fresh({ user = "requester", items = sixtyOne, mode = "ok", width = 1440, quotas = SAMPLES.operations.quotas_quotas.response.body.items, kpi = SAMPLES.operations.admin_kpi.response.body,
  expirations = [], never = false, metadataKeys = REFERENCE_KEYS, policies = policyFleet(), rejections = rejectionsFrom(3), capacity = capacityFleet(), namespaces = [],
  clusters = SAMPLES.operations.core_clusters.response.body.items, usage = undefined, decided = [] } = {}) {
  issuer.state.user = user && USERS[user];
  issuer.state.sessions = true;
  issuer.state.lifetime = 300;
  Object.assign(api.state, { mode, items, delayMs: 0, hold: null, seen: [], answers: [], lose: new Set(), keys: new Map(), created: 0, clusters, namespaces,
    tiers: SAMPLES.operations.tiers_tiers.response.body, plan: SAMPLES.operations["namespaces_create_namespace:dryRun"].response.body, quotas, etags: new Map(), kpi,
    expirations, never, today: SAMPLES.operations.expiration_expirations.response.body.today, metadataKeys, protection: new Map(), policies, rejections, capacity, notModified: 0, usage,
    placement: null, placements: new Map(), placed: 0, reverts: new Set(), cut: new Set(), decided,
    serviceAccounts: new Map(), saAllow: SA_ALLOW, saRoles: SA_ROLES, plugins: SAMPLES.operations.admin_plugins.response.body, tokens: [], saMode: "ok", tokenMode: "ok", tokenCapSeconds: null });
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
const open = async (page, hash = "#requests") => {
  await page.goto(portal.page + hash);
  await page.locator("[role=tablist]").waitFor();
};
const panel = (page) => page.getByRole("tabpanel");
const rows = (page) => page.locator("table[aria-label=Requests] tbody tr").evaluateAll((trs) => trs.map((tr) => [...tr.children].map((td) => td.innerText.replace(/\s+/g, " ").trim())));
const range = (page) => panel(page).getByText(/ of \d+ · newest first$|^0 requests$/).innerText();
/** Waits for the pager to say `want`. A failure says what the pager and the API's last call were. */
async function waitRange(page, want) {
  try {
    await page.waitForFunction((text) => document.querySelector("[role=tabpanel]")?.innerText.includes(text), want);
  } catch {
    assert.fail(`the pager never said "${want}": it says "${await range(page).catch(() => "nothing")}", and the last call was ${JSON.stringify(api.state.seen.at(-1))}`);
  }
}
const calls = (path) => api.state.seen.filter((c) => c.path === path);
/**
 * The options of an open list that are not the element at their own centre (document.elementFromPoint): shown in the DOM
 * but hidden on the screen, for example by a card that clips its overflow (#535). An empty array is every option seen.
 */
const hiddenOptions = (page, list) => page.evaluate((list) => [...document.querySelectorAll(`${list} [role=option]`)].filter((option) => {
  const box = option.getBoundingClientRect();
  const at = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
  return !at || !option.contains(at);
}).map((option) => option.innerText.split("\n")[0]), list);
const tabNames = (page) => page.getByRole("tab").allInnerTexts();

// Start on a middle page so that both cursors would work with the old answer.
async function checkHeldPage(page, { label, path, change, match, after, lastPage = false }) {
  // PatternFly renders these tables with role="grid", so a role="table" query matches none of them: find it by its label.
  const table = panel(page).locator(`table[aria-label="${label}"]`);
  // The nearest ancestor with both controls owns this table's pager, including on the two-list Policies tab.
  const list = table.locator("xpath=ancestor::*[.//button[normalize-space(.)='Next ›'] and .//button[normalize-space(.)='‹ Previous']][1]");
  const next = list.getByRole("button", { name: "Next ›", exact: true });
  const prev = list.getByRole("button", { name: "‹ Previous", exact: true });
  await next.click();
  await list.getByText(/^26–50 of 61/).waitFor();
  assert.ok(await prev.isEnabled() && await next.isEnabled(), "both old cursors are available");
  const rows = table.locator("tbody tr");
  const previousRows = await rows.allTextContents();
  const before = calls(path).length;
  const held = Promise.withResolvers();
  const received = Promise.withResolvers();
  api.state.hold = {
    match(call) {
      if (call.path !== path || !match(call.query)) return false;
      received.resolve();
      return true;
    },
    until: held.promise
  };
  try {
    await change(next);
    await received.promise;
    await table.and(page.locator("[aria-busy=true]")).waitFor();
    assert.deepEqual(await rows.allTextContents(), previousRows, "the table retains the previous page");
    for (const button of [prev, next]) {
      assert.equal(await button.getAttribute("aria-disabled"), "true", await button.innerText());
      await button.click({ force: true });
    }
  } finally {
    api.state.hold = null;
    held.resolve();
  }
  await list.getByText(after).waitFor();
  assert.equal(await table.getAttribute("aria-busy"), null);
  assert.equal(await prev.isEnabled(), lastPage);
  assert.equal(await next.isEnabled(), !lastPage);
  assert.equal(calls(path).length, before + 1, "only the held request reached the API");
}

// What one request of the API reads as in the table. Written from the mockup's forms, not from the page's code.
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function expectedRow(r) {
  const at = new Date(r.updatedAt), time = r.updatedAt.slice(11, 16);
  const today = r.updatedAt.slice(0, 10) === new Date().toISOString().slice(0, 10);
  const need = r.approval.slots.reduce((n, s) => n + s.count, 0), left = r.approval.remaining.reduce((n, s) => n + s.needed, 0);
  const last = r.events.at(-1);
  return [r.requestId, r.clusterId, r.namespace, r.action, r.status, `${last.event} by ${last.by}`, `${r.approval.rule} · ${need - left} of ${need}`,
    r.pr ? `#${r.pr.number}` : "—", today ? time : `${MONTHS[at.getUTCMonth()]} ${at.getUTCDate()} ${time}`, "Open at current step"];
}

// No check may wait without end: a defect in the page must fail the suite, not hang it.
const CHECK_TIMEOUT_MS = 90_000;
const done = [];
async function check(name, run) {
  // CHECK=F2 runs only the checks whose name starts with F2; CHECK=23-,24- those that start with either.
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
  // Each check says its time against its limit, so a check that nears the limit shows in every run's log (#508).
  console.log(`ok - ${name} (${((performance.now() - started) / 1000).toFixed(1)} s of ${CHECK_TIMEOUT_MS / 1000} s)`);
}

try {
  await check("F2 persistent API 401s stop for an explicit sign-in", async () => {
    const { context, page } = await fresh({ mode: "always401" });
    expectedStatus = [401];
    try {
      await page.goto(`${portal.page}#requests`);
      await page.getByRole("heading", { name: "Sign-in did not complete." }).waitFor();
      await page.waitForTimeout(500);
      assert.equal(issuer.state.seen.filter((s) => s.what === "auth").length, 1);
      assert.equal(calls("/api/v1/me").length, 2);
      api.state.mode = "ok";
      await page.getByRole("button", { name: "Sign in again" }).click();
      await page.locator("table[aria-label=Requests] tbody tr").first().waitFor();
      assert.equal(issuer.state.seen.filter((s) => s.what === "auth").length, 2);
    } finally { await context.close(); }
  });

  await check("F4 automatic renewal failure has a visible recovery action", async () => {
    const { context, page } = await fresh();
    expectedStatus = [400];
    try {
      let first = true;
      await page.route(`${issuer.url}/protocol/openid-connect/token`, async (route) => {
        if (!first) return route.continue();
        first = false;
        const response = await route.fetch();
        const body = await response.json();
        await route.fulfill({ response, json: { ...body, expires_in: 2 } });
      });
      await open(page);
      issuer.state.sessions = false;
      await page.getByRole("heading", { name: "Sign-in did not complete." }).waitFor();
      assert.equal(await page.getByRole("table").count(), 0);
      assert.equal(issuer.state.seen.filter((s) => s.what === "auth").length, 1);
      issuer.state.sessions = true;
      await page.getByRole("button", { name: "Sign in again" }).click();
      await page.locator("table[aria-label=Requests] tbody tr").first().waitFor();
    } finally { await context.close(); }
  });

  await check("F9 an issuer error without state cannot trigger automatic sign-in", async () => {
    const { context, page } = await fresh();
    try {
      let authorizations = 0;
      await page.route(`${AUTH}*`, (route) => {
        ++authorizations;
        return route.fulfill({ status: 302, headers: { location: `${portal.page}?error=access_denied` }, body: "" });
      });
      await page.goto(`${portal.page}?error=access_denied`);
      await page.getByRole("heading", { name: "Sign-in did not complete." }).waitFor();
      await page.waitForTimeout(500);
      assert.equal(authorizations, 0);
      assert.equal(page.url(), portal.page);
      assert.equal(await page.getByRole("button", { name: "Sign in again" }).count(), 1);
    } finally { await context.close(); }
  });

  await check("F5 failed callbacks scrub the current address and history entry", async () => {
    for (const kind of ["code-exchange", "error"]) {
      const { context, page } = await fresh();
      expectedStatus = [400];
      try {
        if (kind === "code-exchange") {
          await page.route(`${issuer.url}/protocol/openid-connect/token`, (route) => route.fulfill({
            status: 400, contentType: "application/json", body: JSON.stringify({ error: "invalid_grant" })
          }));
          await page.goto(portal.page);
        } else await page.goto(`${portal.page}?error=access_denied&state=unknown`);
        await page.getByRole("heading", { name: "Sign-in did not complete." }).waitFor();
        await page.waitForFunction(() => location.search === "");
        const cdp = await context.newCDPSession(page);
        const history = await cdp.send("Page.getNavigationHistory");
        assert.equal(history.entries[history.currentIndex].url, portal.page);
        assert.equal(issuer.state.seen.filter((s) => s.what === "auth").length, kind === "error" ? 0 : 1);
      } finally { await context.close(); }
    }
  });

  await check("1 no session: the browser goes to the issuer with code, S256, the client and a state; no token in a URL or in storage", async () => {
    const { context, page, errors } = await fresh({ user: null });
    await page.goto(`${portal.page}#requests`);
    await page.waitForURL((url) => url.href.startsWith(AUTH));
    const q = Object.fromEntries(new URL(page.url()).searchParams);
    assert.equal(q.response_type, "code");
    assert.equal(q.client_id, "cmapi-portal");
    assert.equal(q.code_challenge_method, "S256");
    assert.match(q.code_challenge, /^[A-Za-z0-9_-]{43}$/, "the challenge is a SHA-256 in base64url");
    assert.ok(q.state, "a state");
    assert.equal(q.redirect_uri, portal.page, "the redirect URI is the page, with no query and no fragment");
    assert.equal(q.scope, "openid");
    assert.deepEqual(Object.keys(q).filter((k) => /token|password|secret/i.test(k)), [], "no token and no secret in the authorization request");
    assert.equal(calls("/api/v1/me").length + calls("/api/v1/requests").length, 0, "no API call before the sign-in");

    // Now the person signs in at the issuer, and the issuer sends the browser back with a code.
    issuer.state.user = USERS.requester;
    await page.goto(page.url());
    await page.locator("[role=tablist]").waitFor();
    await page.locator("table[aria-label=Requests] tbody tr").first().waitFor();
    assert.equal(page.url(), `${portal.page}#requests`, "the code and the state are gone from the address, and the view is back");
    const tokens = issuer.tokens();
    assert.ok(tokens.length >= 2, "the issuer gave an access token and a refresh token");
    const stored = await page.evaluate(() => ({ local: { ...localStorage }, session: { ...sessionStorage } }));
    assert.deepEqual(stored.local, {}, "localStorage is empty");
    const kept = JSON.stringify(stored.session);
    for (const t of tokens) assert.ok(!kept.includes(t), "no token in sessionStorage");
    assert.ok(!/code_verifier/.test(kept), "the PKCE verifier is removed after the exchange");
    const urls = [...issuer.state.seen.map((s) => s.url ?? ""), ...api.state.seen.map((c) => c.path + JSON.stringify(c.query))].join("\n");
    for (const t of tokens) assert.ok(!urls.includes(t), "no token in a URL");
    assert.deepEqual(issuer.state.seen.filter((s) => s.what === "token").map((s) => s.grant), ["authorization_code"], "one code exchange");
    assert.ok(api.state.seen.every((c) => c.cookie === null), "no cookie goes to the API");
    assert.ok(api.state.seen.every((c) => c.user === "ola"), "each API call carries the person's token");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("2 the Requests tab shows the recorded request of GET /api/v1/requests, cell by cell", async () => {
    const { context, page, errors } = await fresh({ items: [recorded] });
    await open(page);
    assert.deepEqual(await rows(page), [expectedRow(recorded)]);
    assert.equal(await range(page), "1–1 of 1 · newest first");
    assert.match(await page.locator("table[aria-label=Requests] tbody tr .pf-v6-c-label").getAttribute("class"), /pf-m-warning/, "pending_approval has the mockup's warn tone");
    // Open at current step opens the Workflow tab on this request (check 8 follows it there).
    const openButton = page.getByRole("button", { name: "Open at current step" });
    assert.equal(await openButton.getAttribute("aria-disabled"), null, "the button is on");
    assert.deepEqual(calls("/api/v1/requests")[0].query, { limit: "25" }, "the first page: 25 rows, no filter");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("2 cursor paging: forward to the last page and back, each row one time; search and status are API parameters", async () => {
    const { context, page, errors } = await fresh();
    await open(page);
    const seen = [];
    const ranges = [];
    const next = page.getByRole("button", { name: "Next ›" }).first(), prev = page.getByRole("button", { name: "‹ Previous" }).first();
    assert.equal(await prev.getAttribute("aria-disabled"), "true", "no page before the first");
    // 61 rows are three pages. One more turn than that means that Next did not go off on the last page.
    for (let turn = 0; ; turn++) {
      assert.ok(turn < 3, "Next is off on the last page");
      ranges.push(await range(page));
      seen.push(...(await rows(page)).map((r) => r[0]));
      if (await next.getAttribute("aria-disabled") === "true") break;
      await next.click();
      await waitRange(page, ranges.length === 1 ? "26–50 of 61" : "51–61 of 61");
    }
    assert.deepEqual(ranges, ["1–25 of 61 · newest first", "26–50 of 61 · newest first", "51–61 of 61 · newest first"]);
    assert.deepEqual(seen, sixtyOne.map((r) => r.requestId), "each request one time, newest first");
    await prev.click();
    await waitRange(page, "26–50 of 61");
    assert.deepEqual(await rows(page), sixtyOne.slice(25, 50).map(expectedRow), "the page before, cell by cell");
    // Two moves forward sent two cursors of the API. The move back shows a page that Query still holds (15 seconds).
    assert.equal(calls("/api/v1/requests").filter((c) => c.query.cursor).length, 2, "each new page sends the cursor of the API");

    await page.getByRole("textbox", { name: "Find a request" }).fill("LEDGER");
    await waitRange(page, "1–25 of 30 · newest first");
    const searched = calls("/api/v1/requests").at(-1).query;
    assert.deepEqual(searched, { limit: "25", q: "LEDGER" }, "the search goes to the API, and the page starts again without a cursor");
    assert.ok((await rows(page)).every((r) => r[2].startsWith("ledger-")));
    await page.getByRole("group", { name: "Status" }).getByRole("button", { name: "Open", exact: true }).click();
    const wanted = sixtyOne.filter((r) => r.namespace.startsWith("ledger-") && ["pending_approval", "approved", "pr_open", "merged", "awaiting_prune", "sync_failed"].includes(r.status));
    assert.ok(wanted.length > 0 && wanted.length < 25, "one page of open ledger requests");
    await waitRange(page, `1–${wanted.length} of ${wanted.length} · newest first`);
    assert.deepEqual(calls("/api/v1/requests").at(-1).query, { limit: "25", q: "LEDGER", state: "open" });
    assert.deepEqual(await rows(page), wanted.map(expectedRow));
    assert.equal(new URL(page.url()).hash, "#requests?q=LEDGER&state=open", "the address holds the view");

    // The same address in a new page: the tokens were in memory only, so the portal signs in again and returns to the view.
    const again = await context.newPage();
    await again.goto(page.url());
    await again.locator("table[aria-label=Requests] tbody tr").first().waitFor();
    assert.equal(new URL(again.url()).hash, "#requests?q=LEDGER&state=open");
    assert.equal(await again.getByRole("textbox", { name: "Find a request" }).inputValue(), "LEDGER");
    assert.deepEqual(await rows(again), wanted.map(expectedRow));
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("407 Requests keeps both cursors off while a search loads", async () => {
    const { context, page } = await fresh({ items: heldPageRows().items });
    await open(page);
    await checkHeldPage(page, {
      label: "Requests", path: "/api/v1/requests",
      change: () => page.getByRole("textbox", { name: "Find a request" }).fill("LEDGER"),
      match: (q) => q.q === "LEDGER" && !q.cursor, after: /^1–25 of 30/
    });
    await context.close();
  });

  await check("407 paused Requests keeps the previous page's cursors off until reconnect", async () => {
    const { context, page } = await fresh();
    try {
      await open(page);
      const next = panel(page).getByRole("button", { name: "Next ›" });
      const prev = panel(page).getByRole("button", { name: "‹ Previous" });
      await next.click();
      await waitRange(page, "26–50 of 61");
      await page.evaluate(() => window.dispatchEvent(new Event("offline")));
      await page.getByRole("textbox", { name: "Find a request" }).fill("LEDGER");
      await page.waitForURL((url) => url.hash === "#requests?q=LEDGER");
      const table = page.locator("table[aria-label=Requests]");
      await table.and(page.locator("[aria-busy=true]")).waitFor();
      assert.ok(await prev.isDisabled() && await next.isDisabled(), "paused rows still have the old cursors");
      assert.equal(calls("/api/v1/requests").filter((c) => c.query.q === "LEDGER").length, 0);
      await page.evaluate(() => window.dispatchEvent(new Event("online")));
      await waitRange(page, "1–25 of 30");
      assert.equal(await table.getAttribute("aria-busy"), null);
      assert.ok(await prev.isDisabled() && await next.isEnabled());
    } finally {
      await context.close();
    }
  });

  await check("3 loading, then empty with the mockup's words", async () => {
    const { context, page, errors } = await fresh({ mode: "empty" });
    api.state.delayMs = 700;
    await page.goto(`${portal.page}#requests`);
    await page.getByRole("status").filter({ hasText: "Loading requests…" }).waitFor();
    await panel(page).getByText("No requests on the nonprod instance match this search and filter.").waitFor();
    assert.equal(await range(page), "0 requests");
    assert.equal(await page.getByRole("status").filter({ hasText: "Loading requests…" }).count(), 0);
    assert.deepEqual(await rows(page), []);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("3 a 403 shows the problem's detail and offers no action", async () => {
    const { context, page, errors } = await fresh({ mode: "forbidden" });
    expectedStatus = [403];
    await open(page);
    await panel(page).getByRole("heading", { name: "You do not have permission to see requests." }).waitFor();
    assert.match(await panel(page).innerText(), /Missing permission requests:read: no role in your token grants it/);
    assert.equal(await panel(page).getByRole("button").count(), 0, "no button: no retry, no filter, no row");
    assert.equal(await panel(page).locator("table").count(), 0);
    assert.equal(calls("/api/v1/requests").length, 1, "the portal does not ask again");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("3 a 401: one silent renewal and the same call again; then, with the session ended, sign-in again", async () => {
    const { context, page, errors } = await fresh({ mode: "expire-once" });
    expectedStatus = [401, 400];
    await open(page);
    await page.locator("table[aria-label=Requests] tbody tr").first().waitFor();
    assert.deepEqual(issuer.state.seen.filter((s) => s.what === "token").map((s) => s.grant), ["authorization_code", "refresh_token"], "one renewal, with the refresh token");
    assert.equal(issuer.state.seen.filter((s) => s.what === "auth").length, 1, "no second visit to the issuer");
    assert.equal((await rows(page)).length, 25, "the rows are there: the person saw no error");

    // The session ends: the API refuses the token and the issuer refuses the refresh token.
    api.state.mode = "always401";
    issuer.state.sessions = false;
    issuer.state.user = null;
    await page.getByRole("group", { name: "Status" }).getByRole("button", { name: "Closed", exact: true }).click();
    await page.getByRole("heading", { name: "Sign-in did not complete." }).waitFor();
    await page.getByRole("button", { name: "Sign in again" }).click();
    await page.waitForURL((url) => url.href.startsWith(AUTH));
    assert.equal(issuer.state.seen.filter((s) => s.what === "token" && s.grant === "refresh_token").length, 2, "one more renewal try, and no more");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("3 a 5xx shows the problem's detail, and Try again sends the call again", async () => {
    const { context, page, errors } = await fresh({ mode: "error500" });
    expectedStatus = [500];
    await open(page);
    const alert = panel(page).locator(".pf-v6-c-alert");
    await alert.getByText("The requests did not load.").waitFor();
    assert.match(await alert.innerText(), /The database did not answer\./);
    assert.match(await alert.getAttribute("class"), /pf-m-danger/);
    assert.equal(calls("/api/v1/requests").length, 1, "no retry until the person asks");
    api.state.mode = "ok";
    await alert.getByRole("button", { name: "Try again" }).click();
    await page.locator("table[aria-label=Requests] tbody tr").first().waitFor();
    assert.equal(await alert.count(), 0);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("5 a role sees the tabs that GET /api/v1/me permits: a viewer, an approver, a requester, an operator, and the approval relay with no capacity:read", async () => {
    // The stand-in's access token is an opaque string, so the browser cannot read a role from it.
    // Namespaces needs objects:read, the permission of its first call (GET .../namespaces): every role that reads objects (#484).
    // Admin is clusters:read, every role's but the approval relay's (the owner's decision 24, answer 4; #26).
    const base = ["Workflow", "Namespaces", "Quotas", "Expiration", "Requests", "Policies", "Capacity"];
    const want = {
      viewer: base,
      approver: ["Workflow", "Namespaces", "Quotas", "Expiration", "Requests", "Approvals", "Policies", "Capacity"],
      requester: ["Workflow", "New namespace", "Namespaces", "Quotas", "Expiration", "Requests", "Policies", "Capacity"],
      // KPIs is operator and above: reports:read (docs/14).
      operator: ["Workflow", "New namespace", "Namespaces", "Quotas", "Expiration", "Requests", "Policies", "Capacity", "KPIs"],
      // requests:read and approvals:relay only (docs/14): no capacity:read, so no Capacity tab (#302).
      relay: ["Workflow", "Requests"]
    };
    // The tabs of the round of 2026-12-03 come last, in the mockup's order: Clusters (clusters:read) and Access (objects:read)
    // (#15), then Admin (clusters:read; #26): every role that reads objects, which the relay does not.
    for (const user of ["viewer", "approver", "requester", "operator"]) want[user] = [...want[user], "Clusters", "Access", "Admin"];
    for (const [user, tabs] of Object.entries(want)) {
      const { context, page, errors } = await fresh({ user });
      await open(page);
      assert.deepEqual(await tabNames(page), tabs, user);
      assert.match(await page.locator("header").innerText(), new RegExp(`${USERS[user].username}\\s*${USERS[user].role} \\(Keycloak roles\\)`), "the name and the roles come from /me");
      // A tab that the person does not hold is not reachable by its address either.
      await page.goto(`${portal.page}#approvals`);
      await page.reload();
      await page.locator("[role=tablist]").waitFor();
      const selected = await page.getByRole("tab", { selected: true }).innerText();
      assert.equal(selected, tabs.includes("Approvals") ? "Approvals" : "Workflow", `${user}: #approvals`);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("6 the tab says what the mockup says, and adds only what is listed", async () => {
    const { context, page, errors } = await fresh({ items: [recorded] });
    await open(page);
    // The mockup's block of the tab, as text: each tag out, each {{hole}} a break; a data-proposed region left out (#879).
    const mockup = withoutProposed(readFileSync(join(app, "..", "mockups", "portal", "Main.dc.html"), "utf8"));
    const block = mockup.slice(mockup.indexOf('<sc-if value="{{isRequests}}"'), mockup.indexOf('<sc-if value="{{isApprovals}}"'));
    const attrs = [...block.matchAll(/(?:placeholder|aria-label)="([^"{]+)"/g)].map((m) => m[1]);
    const texts = block.replace(/<[^>]+>/g, "\n").split(/\n|\{\{[^}]+\}\}/).map((s) => s.replace(/\s+/g, " ").trim()).filter(Boolean);
    const chips = ["All", "Open", "Closed"]; // reqFilters in the mockup's logic
    // The mockup's replay buttons open its sample scenarios. The portal has none (MOCKUP-CONTRACT.md).
    const MOCKUP_ONLY = ["Replay a policy rejection", "Replay a wrong-instance request",
      // The confirmation of an action (#150) is a Modal, outside the tab panel; check 150-R reads its words.
      "Close"];
    const fromMockup = [...texts, ...attrs, ...chips].filter((s) => !MOCKUP_ONLY.includes(s));
    assert.ok(fromMockup.length >= 20, `the mockup's block was read (${fromMockup.length} strings)`);
    const read = () => panel(page).evaluate((root) => {
      const found = [];
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) if (walker.currentNode.nodeValue.trim()) found.push(walker.currentNode.nodeValue.replace(/\s+/g, " ").trim());
      root.querySelectorAll("[placeholder]").forEach((el) => found.push(el.getAttribute("placeholder")));
      root.querySelectorAll("[aria-label]").forEach((el) => found.push(el.getAttribute("aria-label")));
      return found;
    });
    // Two states of the tab: one request, and no request. The mockup's sentence for an empty list shows only in the second.
    const shown = await read();
    api.state.mode = "empty";
    await page.getByRole("group", { name: "Status" }).getByRole("button", { name: "Closed", exact: true }).click();
    await waitRange(page, "0 requests");
    shown.push(...await read());
    const squeeze = (text) => text.replace(/\s+/g, "");
    const all = squeeze(shown.join(" "));
    const missing = fromMockup.filter((text) => !all.includes(squeeze(text)));
    assert.deepEqual(missing, [], "each string of the mockup's tab is on the page");
    // What the page adds: the data, PatternFly's own words for a screen reader, and the one line that MOCKUP-CONTRACT.md lists.
    const data = [...expectedRow(recorded), "plan_needs_approval", "by ola", "1–1 of 1 · newest first", "0 requests", "nonprod",
      // The mockup's reqActFoot (renderVals()) for the person signed in.
      "Cancel, Retry, Revert and Confirm prune show only where ola may take them, each with a confirmation step. Open a request to see why an action is not offered."];
    const LIBRARY = ["Reset", "Warning alert:"];
    // D5: the row's actions sit in a kebab, named for its request (MOCKUP-CONTRACT.md, "Requests").
    const ADDED = [`Actions on ${recorded.requestId}`];
    const known = [...fromMockup, ...data, ...LIBRARY, ...ADDED].sort((x, y) => y.length - x.length);
    const invented = shown.filter((text) => known.reduce((rest, k) => rest.split(k).join(""), text).trim() !== "");
    assert.deepEqual(invented, [], "no string that the mockup does not have");
    assert.deepEqual(errors, []);
    await context.close();
  });

  // The Workflow tab's requests: the recorded synced request of GET /api/v1/requests/{id}, cut at its applied event
  // (#286: applied before the merge), and the same cut followed by merge_failed. Written from the samples, not the page.
  const synced = SAMPLES.operations.requests_get_request.response.body;
  const upToApplied = synced.events.slice(0, synced.events.findIndex((e) => e.event === "applied") + 1);
  const applied = requestWith(synced, { requestId: "req-20261115-1002", namespace: "ledger-dev", status: "applied", events: upToApplied, mergeSha: null });
  const mergeFailed = requestWith(synced, { requestId: "req-20261115-1001", namespace: "billing-dev", status: "merge_failed", mergeSha: null,
    events: [...upToApplied, { at: "2026-11-15T07:44:10.000000Z", by: "worker", event: "merge_failed", note: "the PR head moved: 9f1c2d3e is not the plan's", status: "merge_failed" }] });
  const clock = (iso) => iso.slice(11, 19);
  // D6: each event's label first, then who, its note, and its name under it.
  const eventRows = (events) => events.map((e) => `${clock(e.at)} ${LABEL[e.event]} · ${e.by}${e.note ? ` ${e.note}` : ""} event ${e.event}`);
  const listed = (page) => page.locator("[role=tabpanel] .pf-v6-c-card").filter({ has: page.getByRole("heading", { name: "Events" }) }).locator("li")
    .evaluateAll((lis) => lis.map((li) => li.innerText.replace(/\s+/g, " ").trim()));
  const banner = (page) => panel(page).locator(".pf-v6-c-alert").filter({ hasText: "Current position." });
  const statusPill = (page) => panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: "Change request" }) }).locator(".pf-v6-c-label").first();

  await check("8 Workflow: Open at current step in Requests shows the request's events as its steps; applied and merge_failed keep their tones; an open request is followed to synced", async () => {
    const { context, page, errors } = await fresh({ items: [applied, mergeFailed] });
    await open(page);
    await page.locator("table[aria-label=Requests] tbody tr").filter({ hasText: applied.requestId }).getByRole("button", { name: "Open at current step" }).click();
    await banner(page).waitFor();
    assert.equal(new URL(page.url()).hash, `#workflow?request=${applied.requestId}`, "the address names the request");
    assert.equal(await page.getByRole("tab", { selected: true }).innerText(), "Workflow");
    assert.match(await banner(page).innerText(), new RegExp(`${applied.requestId} is at step 6 of 6: ${LABEL.applied}\\.`));
    assert.match(await statusPill(page).innerText(), /^applied$/);
    assert.match(await statusPill(page).getAttribute("class"), /pf-m-info/, "applied has the info tone of an open request");
    assert.deepEqual(await listed(page), eventRows(upToApplied), "each event, oldest first: time, event, actor and note");
    assert.deepEqual(await page.getByRole("list", { name: "Steps" }).locator("li").evaluateAll((lis) => lis.map((li) => li.innerText.replace(/\s+/g, " ").trim())),
      upToApplied.map((e, j) => `${j + 1} ${LABEL[e.event]}${j === upToApplied.length - 1 ? " current position" : ""} ${e.by}`), "one step for each event");
    assert.ok(calls(`/api/v1/requests/${applied.requestId}/events`).length >= 1 && calls(`/api/v1/requests/${applied.requestId}`).length >= 1, "the events and the request come from the API");

    // Playback, as the mockup's: Reset, Next step, Back, and Back to current step.
    const counter = () => panel(page).getByRole("group", { name: "Playback" }).locator("[aria-live]").innerText();
    assert.equal(await counter(), "6 / 6");
    assert.equal(await panel(page).getByRole("button", { name: "Next step" }).isDisabled(), true, "Next is off at the last step");
    await panel(page).getByRole("button", { name: "Reset" }).click();
    await panel(page).getByText("1 / 6", { exact: true }).waitFor();
    assert.equal(await counter(), "1 / 6");
    assert.equal(await panel(page).getByRole("button", { name: "Back", exact: true }).isDisabled(), true, "Back is off at the first step");
    await panel(page).getByRole("button", { name: "Next step" }).click();
    await panel(page).getByText("2 / 6", { exact: true }).waitFor();
    assert.equal(await counter(), "2 / 6");
    assert.equal(await panel(page).locator("article h2").innerText(), LABEL[upToApplied[1].event], "the detail shows the step in view, by its label");
    await banner(page).getByRole("button", { name: "Back to current step" }).click();
    await panel(page).getByText("6 / 6", { exact: true }).waitFor();
    assert.equal(await counter(), "6 / 6");

    // The request moves on. The tab reads its events again while it is open, and follows it to synced.
    api.state.items = api.state.items.map((r) => (r.requestId === applied.requestId ? { ...synced, requestId: applied.requestId, namespace: applied.namespace } : r));
    await page.waitForFunction((want) => document.querySelector("[role=tabpanel]")?.innerText.includes(want), `${applied.requestId} finished at step 9 of 9: ${LABEL.synced}.`, { timeout: 15000 });
    assert.match(await statusPill(page).getAttribute("class"), /pf-m-success/, "synced has the ok tone");
    assert.deepEqual(await listed(page), eventRows(synced.events));
    const prCard = panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: "Pull request · Git" }) });
    assert.match(await prCard.innerText(), new RegExp(`merged[\\s\\S]*#${synced.pr.number}[\\s\\S]*${synced.pr.branch} → main`));
    const polls = calls(`/api/v1/requests/${applied.requestId}/events`).length;
    await page.waitForTimeout(6000);
    assert.equal(calls(`/api/v1/requests/${applied.requestId}/events`).length, polls, "a finished request is not read again");

    // The other request ended in merge_failed: an open state with the bad tone.
    await panel(page).getByRole("group", { name: "Scenarios" }).getByRole("button", { name: new RegExp(mergeFailed.requestId) }).click();
    await page.waitForFunction((want) => document.querySelector("[role=tabpanel]")?.innerText.includes(want), `${mergeFailed.requestId} is at step 7 of 7: ${LABEL.merge_failed}.`);
    assert.match(await statusPill(page).getAttribute("class"), /pf-m-danger/, "merge_failed has the bad tone");
    assert.equal(new URL(page.url()).hash, `#workflow?request=${mergeFailed.requestId}`);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("8 Workflow states: loading, no request, a 404 with Try again, and a 403 with no action", async () => {
    {
      const { context, page, errors } = await fresh({ mode: "empty" });
      api.state.delayMs = 700;
      await page.goto(`${portal.page}#workflow`);
      await page.getByRole("status").filter({ hasText: "Loading the request…" }).waitFor();
      await panel(page).getByText("No requests on the nonprod instance yet.").waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ items: [applied] });
      expectedStatus = [404];
      await open(page, "#workflow?request=req-20261115-0404");
      const alert = panel(page).locator(".pf-v6-c-alert");
      await alert.getByText("The request did not load.").waitFor();
      assert.match(await alert.innerText(), /No request req-20261115-0404/);
      await panel(page).getByRole("group", { name: "Scenarios" }).getByRole("button", { name: new RegExp(applied.requestId) }).click();
      await banner(page).waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ items: [applied] });
      expectedStatus = [403];
      const denied = { type: "https://cmapi.ephico2real.com/problems/forbidden", title: "forbidden", status: 403, code: "forbidden", detail: "Missing permission requests:read: no role in your token grants it (roles: ['cmapi-none'])" };
      api.state.answers.push({ route: `GET /api/v1/requests/${applied.requestId}/events`, status: 403, body: denied });
      await open(page, `#workflow?request=${applied.requestId}`);
      await panel(page).getByRole("heading", { name: "You do not have permission to see this request." }).waitFor();
      assert.match(await panel(page).innerText(), /Missing permission requests:read/);
      assert.equal(await panel(page).getByRole("button").count(), 0, "no action");
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  const newTab = async (page) => {
    await open(page, "#new");
    await panel(page).getByRole("button", { name: "Check (dry run)" }).waitFor();
  };
  /** The required fields of the form of design section 3.1 (KEYS_479), with the mockup's values. */
  const fill479 = async (page, { mnemonic = "abc", desired = "payments" } = {}) => {
    await page.getByLabel("Mnemonic (required)").fill(mnemonic);
    await page.getByLabel("Namespace", { exact: true }).fill(desired);
    await page.getByLabel("Line of business (required)").fill("amgsst");
    await page.getByLabel("Critical level (required)").selectOption("1");
    await page.getByLabel("Team DL (required)").fill("payments-team@company.net");
    await page.getByLabel("Justification").fill("Payments service dev namespace");
  };
  /** A calendar date `days` after today (UTC), as the form counts it. */
  const isoAfter = (days) => new Date(Date.now() + days * 864e5).toISOString().slice(0, 10);
  // The status of the form's last Check (#479 P7), under the preview.
  const PASSED = "The check passed (dry run, 200)";
  const checkButton = (page) => panel(page).getByRole("button", { name: "Check (dry run)" });
  const submitButton = (page) => panel(page).getByRole("button", { name: "Submit request" });
  const fillForm = async (page, { team = "payments", dl = "payments-team@ephico2real.com" } = {}) => {
    await page.getByLabel("Team (required)").fill(team);
    await page.getByLabel("Team DL (required)").fill(dl);
    await page.getByLabel("Justification").fill("Payments service dev namespace");
  };
  const posts = () => api.state.seen.filter((c) => c.method === "POST" && c.path === "/api/v1/clusters/CRC/namespaces");
  const approvalCard = (page) => panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: "Preview", exact: true }) });
  const placementCard = (page) => panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: "Placement preview" }) });
  const holds = () => api.state.seen.filter((c) => c.method === "POST" && c.path === "/api/v1/capacity:place" && c.query.dryRun !== "true");

  await check("9 New namespace: the tiers and clusters of the API, the dry run's plan and approval, and a submit that opens the new request", async () => {
    const { context, page, errors } = await fresh();
    await newTab(page);
    const env = panel(page).getByRole("group", { name: "Environment" });
    assert.deepEqual(await env.getByRole("button").allInnerTexts(), ["rnd", "dev"]);
    assert.equal(await env.getByRole("button", { name: "dev" }).getAttribute("aria-pressed"), "true", "dev: the first environment with a cluster to write to");
    const tiers = SAMPLES.operations.tiers_tiers.response.body.environments.dev.tiers.filter((t) => !t.custom);
    assert.deepEqual((await panel(page).getByRole("group", { name: "Tier" }).getByRole("button").allInnerTexts()).map((t) => t.replace(/\s+/g, " ")),
      tiers.map((t) => `${t.name} ${t.quota["requests.cpu"]} cores · ${t.quota["requests.memory"]}`), "the tiers of GET /api/v1/tiers?environment=dev");
    assert.deepEqual(calls("/api/v1/tiers").map((c) => c.query), [{ environment: "dev" }]);
    assert.equal(await page.getByLabel("Cluster").count(), 0, "the person does not pick the cluster: placement does (#303)");
    assert.match(await panel(page).innerText(), /prod → prod portal/, "the other instances' portals, from config.json");
    assert.match(await panel(page).innerText(), /Requested by ola \(ola@ephico2real\.com\), from your sign-in\./, "the requester comes from /me");
    await fillForm(page);
    // The Placement preview ranks dev's clusters for the team and tier, holding nothing (#303).
    await placementCard(page).getByText("Submitting reserves CRC for 15 minutes.", { exact: false }).waitFor();
    assert.equal(await placementCard(page).getByRole("listitem").first().locator("b").first().innerText(), "CRC");
    const ranking = calls("/api/v1/capacity:place").at(-1);
    assert.deepEqual([ranking.query, ranking.body], [{ dryRun: "true" }, { environment: "dev", team: "payments", tier: "medium", constraints: {} }]);
    await waitValue(page.getByLabel("Namespace (required)"), "payments-dev");
    assert.equal(await page.getByLabel("Namespace (required)").inputValue(), "payments-dev", "no key makes an end of the name here: the suggestion, team and environment");
    assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true", "Submit is off until a check passes (#479 P7)");

    await checkButton(page).click();
    const callout = panel(page).locator(".pf-v6-c-alert").filter({ hasText: PASSED });
    await callout.waitFor();
    assert.deepEqual((await callout.locator("ul").first().locator(":scope > li").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim()), [
      "✓ Environment served dev in [rnd, dev]", "✓ Capacity fits on fresh data", "✓ Expiry none: permanent", "! Approval dev-create · 2 of approver-platform"
    ]);
    const plan = SAMPLES.operations["namespaces_create_namespace:dryRun"].response.body;
    assert.match(await callout.innerText(), new RegExp(`2 approvals in cmapi from approver-platform\\. ${plan.approval.reasons.join("; ").replace(/[+()]/g, "\\$&")}\\. Self-approval is allowed in dev\\.`));
    assert.match(await approvalCard(page).innerText(), /Cluster\s+CRC \(dev\), placed\s+Expires\s+never \(permanent\)\s+Quota\s+medium: 16 cores · 32Gi · 100 pods\s+Approval\s+dev-create · 2 of approver-platform\s+Lands in Git\s+clusters\/CRC\/namespaces\/payments-dev\//);
    assert.equal(await submitButton(page).getAttribute("aria-disabled"), null, "a passing check opens Submit");
    const dry = posts().filter((c) => c.query.dryRun === "true");
    assert.equal(dry.length, 1, "one dry run");
    assert.equal(dry[0].key, null, "a dry run sends no Idempotency-Key");
    assert.deepEqual(dry[0].body, { namespace: "payments-dev", tier: "medium", labels: { "cmapi.net/team": "payments" }, annotations: { "cmapi.net/team-dl": "payments-team@ephico2real.com" }, justification: "Payments service dev namespace" });
    // A change to the form hides the plan and closes Submit, as in the mockup: the form must be checked again.
    await panel(page).getByRole("group", { name: "Tier" }).getByRole("button", { name: /^small/ }).click();
    await panel(page).getByText("Changed since the last check. Press Check (dry run) again.").waitFor();
    assert.equal(await callout.count(), 0, "the plan is of the old form");
    assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
    await submitButton(page).click({ force: true });
    await page.waitForTimeout(300);
    assert.equal(posts().filter((c) => c.query.dryRun !== "true").length, 0, "Submit sends nothing for a form that is not checked");

    // The first submit meets a failure of the API; Submit again sends the same key. The answer of the second is lost on the
    // way, so the person submits a third time: the API answers with the request it made, and makes no second one.
    await checkButton(page).click();
    await callout.waitFor();
    expectedStatus = [502];
    api.state.answers.push({ route: "POST /api/v1/clusters/CRC/namespaces", status: 502, body: { type: "https://cmapi.ephico2real.com/problems/git-unavailable", title: "git-unavailable", status: 502, code: "git-unavailable", detail: "The Git host did not answer." } });
    await panel(page).getByRole("button", { name: "Submit request" }).click();
    const notSubmitted = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "Not submitted" });
    await notSubmitted.getByText(/The Git host did not answer\./).waitFor();
    // A 5xx is the API failing, not refusing: the page says that the same submit can be sent again.
    assert.match(await notSubmitted.innerText(), /The Git host did not answer\. Submit again: the same request is sent, and the API makes it at most once\./);
    // Chrome sends a POST again by itself when a reused connection closes with no answer; that retry is lost as well.
    api.state.lose.add("POST /api/v1/clusters/CRC/namespaces");
    await panel(page).getByRole("button", { name: "Submit request" }).click();
    await panel(page).locator(".pf-v6-c-alert").filter({ hasText: "Not submitted" }).getByText(/The network did not answer\./).waitFor();
    assert.equal(api.state.created, 1, "the lost answer's request was made");
    api.state.lose.clear();
    await panel(page).getByRole("button", { name: "Submit request" }).click();
    await banner(page).waitFor();
    const sent = posts().filter((c) => c.query.dryRun !== "true");
    assert.ok(sent.length >= 3, `the failure, the lost answer and the retry (${sent.length} calls)`);
    assert.match(sent[0].key, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/, "a random UUID");
    assert.deepEqual(sent.map((c) => c.key), sent.map(() => sent[0].key), "one key for the form, sent again on each retry");
    assert.equal(api.state.created, 1, "the API made one request");
    // One placement held for the form, before its first create, and the same placementId on each retry (#303).
    assert.equal(holds().length, 1, "the hold is taken once and reused while it lasts");
    assert.match(sent[0].body.placementId, /^pl-\d{8}-\d{8}$/);
    assert.deepEqual(sent.map((c) => c.body.placementId), sent.map(() => sent[0].body.placementId));
    assert.ok(api.state.seen.indexOf(holds()[0]) < api.state.seen.indexOf(sent[0]), "placed, then created");
    const made = api.state.items[0];
    assert.equal(new URL(page.url()).hash, `#workflow?request=${made.requestId}`, "the Workflow tab follows the new request");
    assert.match(await banner(page).innerText(), new RegExp(`${made.requestId} is at step 1 of 1: ${LABEL.plan_auto_approved}\\.`));

    // A new opening of the form is a new action: it has its own key.
    await page.getByRole("tab", { name: "New namespace" }).click();
    await fillForm(page, { team: "ledger" });
    await checkButton(page).click();
    await callout.waitFor();
    await submitButton(page).click();
    await banner(page).waitFor();
    const last = posts().at(-1);
    assert.notEqual(last.key, sent[0].key, "a new form, a new key");
    assert.equal(last.body.namespace, "ledger-dev");
    assert.equal(api.state.created, 2);
    assert.equal(holds().length, 2, "a new form holds its own placement");
    assert.notEqual(last.body.placementId, sent[0].body.placementId);
    // The lost answer is the one console error that this check causes on purpose.
    assert.deepEqual(errors.filter((e) => !/net::ERR_EMPTY_RESPONSE \(http:\/\/127\.0\.0\.1:\d+\/api\/v1\/clusters\/CRC\/namespaces\)$/.test(e)), []);
    await context.close();
  });

  await check("303 placement: the Placement preview's ranked and excluded clusters, a refused hold, and the New namespace and Capacity tabs at 390, 820 and 1440 px with no sideways scroll", async () => {
    // Two dev clusters ranked and one excluded, as the mockup's isNew block shows them; the figures are the API's shape.
    const recordedRank = SAMPLES.operations["capacity_place:dryRun"].response.body.ranked[0];
    const second = { ...recordedRank, clusterId: "OCP_GF15", score: recordedRank.score - 12, reserved: false,
      cpu: { ...recordedRank.cpu, quotaHeadroomBefore: 52000, quotaHeadroomAfter: 36000, usageP95: 0.62 },
      memory: { ...recordedRank.memory, quotaHeadroomBefore: 140 * 2 ** 30, quotaHeadroomAfter: 108 * 2 ** 30, usageP95: 0.41 } };
    const ranking = () => ({ ranked: [recordedRank, second],
      excluded: [{ clusterId: "OCP_GF7", reason: "stale-data", detail: "newest complete snapshot 95 min old, limit 60 min" }] });
    const shots = process.env.UPDATE_COMMITTED_SCREENSHOTS === "1" ? join(app, "screenshots", "303-placement") : join(out, "303-placement");
    mkdirSync(shots, { recursive: true });
    for (const width of [1440, 820, 390]) {
      const { context, page, errors } = await fresh({ width });
      try {
        api.state.placement = ranking;
        await newTab(page);
        await fillForm(page);
        await placementCard(page).getByText("Submitting reserves CRC for 15 minutes.", { exact: false }).waitFor();
        const rows = await placementCard(page).getByRole("listitem").allInnerTexts();
        assert.deepEqual(rows.map((t) => t.split("\n")[0].trim()), ["1", "2", "—"], "rank, rank, excluded");
        assert.match(rows[0].replace(/\s+/g, " "), /^1 CRC cpu [\d.]+ → [\d.]+ cores · memory [\d.]+ → [\d.]+ Gi · p95 (not measured|[\d.]+) \d+$/);
        assert.match(rows[1].replace(/\s+/g, " "), /^2 OCP_GF15 cpu 52 → 36 cores · memory 140 → 108 Gi · p95 0\.62 \d+$/);
        assert.match(rows[2].replace(/\s+/g, " "), /^— OCP_GF7 newest complete snapshot 95 min old, limit 60 min stale-data$/);
        await checkButton(page).click();
        await panel(page).locator(".pf-v6-c-alert").filter({ hasText: PASSED }).waitFor();
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, `New namespace: no sideways scroll at ${width} px`);
        await placementCard(page).scrollIntoViewIfNeeded();
        await page.screenshot({ path: join(shots, `new-namespace-${width}.png`) });
        await placementCard(page).screenshot({ path: join(shots, `placement-preview-${width}.png`) });
        await open(page, "#capacity");
        await page.locator("table[aria-label=Clusters] tbody tr").first().waitFor();
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, `Capacity: no sideways scroll at ${width} px`);
        await page.screenshot({ path: join(shots, `capacity-${width}.png`), fullPage: true });
        assert.deepEqual(errors, []);
      } finally { await context.close(); }
    }
    // A hold that the API refuses (no cluster can be held, or the team's three placements are held): nothing is created.
    const { context, page, errors } = await fresh();
    try {
      expectedStatus = [429];
      await newTab(page);
      await fillForm(page);
      await placementCard(page).getByText("Submitting reserves CRC for 15 minutes.", { exact: false }).waitFor();
      await checkButton(page).click();
      await panel(page).locator(".pf-v6-c-alert").filter({ hasText: PASSED }).waitFor();
      api.state.answers.push({ route: "POST /api/v1/capacity:place", status: 429, body: { type: "https://cmapi.ephico2real.com/problems/rate-limited", title: "rate-limited", status: 429, code: "rate-limited", detail: "payments already holds 3 active placements in dev", retryAfter: 60 } });
      await submitButton(page).click();
      await panel(page).locator(".pf-v6-c-alert").filter({ hasText: "Not placed" }).getByText("rate-limited: payments already holds 3 active placements in dev").waitFor();
      assert.equal(posts().filter((c) => c.query.dryRun !== "true").length, 0, "no create without a hold");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("9 New namespace refusals and states: a refused dry run, the browser's own checks, a 403, a 5xx and loading", async () => {
    {
      const { context, page, errors } = await fresh();
      expectedStatus = [422];
      await newTab(page);
      await fillForm(page);
      await page.getByLabel("Namespace (required)").fill("openshift-tools");
      await checkButton(page).click();
      const refused = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "The check failed: reserved-namespace" });
      await refused.waitFor();
      assert.match(await refused.innerText(), /openshift-tools is reserved/);
      assert.match(await refused.getAttribute("class"), /pf-m-danger/);
      // An empty Team DL, then one that is not an address: the browser refuses each, and nothing goes to the API.
      const before = posts().length;
      await page.getByLabel("Team DL (required)").fill("");
      await checkButton(page).click();
      await page.getByLabel("Team DL (required)").fill("not-an-address");
      await checkButton(page).click();
      await page.getByLabel("Expires (optional)").fill("2020-01-01");
      await page.getByLabel("Team DL (required)").fill("payments-team@ephico2real.com");
      await checkButton(page).click();
      const blocked = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "The check did not run. Fix these:" });
      await blocked.getByText("Expires: Pick a date after today.").waitFor();
      await submitButton(page).click({ force: true });
      await page.waitForTimeout(300);
      assert.equal(posts().length, before, "no check and no submit while a field is not valid");
      assert.equal(await page.getByLabel("Team DL (required)").evaluate((el) => el.required), true);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh();
      expectedStatus = [403];
      api.state.answers.push({ route: "GET /api/v1/clusters", status: 403, body: { type: "https://cmapi.ephico2real.com/problems/forbidden", title: "forbidden", status: 403, code: "forbidden", detail: "Missing permission clusters:read: no role in your token grants it (roles: ['cmapi-requester'])" } });
      await open(page, "#new");
      await panel(page).getByRole("heading", { name: "You do not have permission to request a namespace." }).waitFor();
      assert.match(await panel(page).innerText(), /Missing permission clusters:read/);
      assert.equal(await panel(page).getByRole("button").count(), 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh();
      expectedStatus = [500];
      api.state.delayMs = 500;
      api.state.answers.push({ route: "GET /api/v1/tiers", status: 500, body: { type: "https://cmapi.ephico2real.com/problems/internal-error", title: "internal-error", status: 500, code: "internal-error", detail: "The database did not answer." } });
      await page.goto(`${portal.page}#new`);
      await page.getByRole("status").filter({ hasText: "Loading the form…" }).waitFor();
      const alert = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "The form did not load." });
      await alert.waitFor();
      assert.match(await alert.innerText(), /The database did not answer\./);
      api.state.delayMs = 0;
      await alert.getByRole("button", { name: "Try again" }).click();
      await checkButton(page).waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("R1 New namespace: a form changed after a lost answer is another request, with its own Idempotency-Key", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [409];
    const passed = panel(page).locator(".pf-v6-c-alert").filter({ hasText: PASSED });
    await newTab(page);
    await fillForm(page);
    await checkButton(page).click();
    await passed.waitFor();
    // The API makes the request, and its answer is lost on the way.
    api.state.lose.add("POST /api/v1/clusters/CRC/namespaces");
    await panel(page).getByRole("button", { name: "Submit request" }).click();
    await panel(page).locator(".pf-v6-c-alert").filter({ hasText: "Not submitted" }).getByText(/The network did not answer\./).waitFor();
    api.state.lose.clear();
    assert.equal(api.state.created, 1, "the lost answer's request was made");
    const lost = posts().filter((c) => c.query.dryRun !== "true");
    // The person changes the form, plans it again and submits it: another body, so another request (docs/04, Idempotency-Key).
    await page.getByLabel("Justification").fill("Payments and ledger dev namespace");
    await checkButton(page).click();
    await passed.waitFor();
    await panel(page).getByRole("button", { name: "Submit request" }).click();
    const replay = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "idempotency-replay" });
    await Promise.race([banner(page).waitFor(), replay.waitFor()]);
    const last = posts().at(-1);
    assert.equal(last.body.justification, "Payments and ledger dev namespace");
    assert.ok(lost.every((c) => c.key === lost[0].key), "the lost answer's retries share one key");
    assert.notEqual(last.key, lost[0].key, "a changed body is sent with a new key, not the key of the lost request");
    assert.equal(await replay.count(), 0, "no 409 idempotency-replay");
    assert.equal(api.state.created, 2);
    await banner(page).waitFor();
    assert.deepEqual(errors.filter((e) => !/net::ERR_EMPTY_RESPONSE \(http:\/\/127\.0\.0\.1:\d+\/api\/v1\/clusters\/CRC\/namespaces\)$/.test(e)), []);
    await context.close();
  });

  await check("R2 New namespace: Submit is off until the check passes and off again after any change; it sends exactly the checked body", async () => {
    const { context, page, errors } = await fresh();
    const passed = panel(page).locator(".pf-v6-c-alert").filter({ hasText: PASSED });
    const writes = () => posts().filter((c) => c.query.dryRun !== "true");
    const dryRuns = () => posts().filter((c) => c.query.dryRun === "true");
    await newTab(page);
    await fillForm(page);
    // Not checked yet: Submit is aria-disabled (PatternFly isAriaDisabled: focusable, says why) and sends nothing.
    await panel(page).getByText("Not checked yet. Press Check (dry run) to ask cmapi whether this request passes.").waitFor();
    assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
    assert.equal(await submitButton(page).getAttribute("aria-describedby"), "ns-status", "the reason is the status in words");
    await submitButton(page).focus();
    await page.keyboard.press("Enter");
    await page.getByLabel("Team (required)").press("Enter");        // a text input's Enter submits a form (HTML implicit submission)
    await submitButton(page).click({ force: true });
    await page.waitForTimeout(300);
    assert.equal(writes().length + dryRuns().length, 0, "no submit, and no plan either: only Check plans");
    await checkButton(page).click();
    await passed.waitFor();
    assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
    // A change after the check: Submit is off again until the new form is checked.
    await panel(page).getByRole("group", { name: "Tier" }).getByRole("button", { name: /^small/ }).click();
    await passed.waitFor({ state: "detached" });
    assert.equal(await passed.count(), 0, "the plan is of the old form");
    assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
    await submitButton(page).click({ force: true });
    await page.waitForTimeout(300);
    assert.equal(writes().length, 0, "no submit of a plan that the person did not see");
    await checkButton(page).click();
    await passed.waitFor();
    assert.equal(dryRuns().at(-1).body.tier, "small", "the new form was planned");
    await submitButton(page).click();
    await banner(page).waitFor();
    assert.equal(writes().length, 1);
    // The checked body, and the placementId of the hold that Submit took for its cluster (#303).
    const { placementId, ...checkedBody } = writes()[0].body;
    assert.deepEqual(checkedBody, dryRuns().at(-1).body, "the submitted body is the dry run's");
    assert.match(placementId, /^pl-\d{8}-\d{8}$/, "with its placement");
    assert.deepEqual(errors, []);
    await context.close();
  });

  // #336: the labels and annotations of the form come from GET /api/v1/metadata-keys, the instance's own metadata-keys.yaml.
  // Each expectation is written from the API's answer and the validator's words, not from the page's code.
  const section = (page, title) => panel(page).locator(".pf-v6-c-form__section").filter({ has: page.locator(".pf-v6-c-form__section-title", { hasText: new RegExp(`^${title}$`) }) });
  const labelsOf = (where) => where.locator("label.pf-v6-c-form__label").evaluateAll((ls) => ls.map((l) => l.textContent.trim()));
  /** The error under a field, read through its aria-describedby, as a screen reader finds it; null when it has none. */
  const errorOf = async (input) => {
    const id = (await input.getAttribute("aria-describedby") ?? "").split(" ").find((x) => x.endsWith("-error"));
    return id ? (await input.page().locator(`#${id}`).textContent()).trim() : null;
  };
  // A value read after an action waits for it, as Playwright's auto-retrying assertions do: one read can come before the
  // re-render (#518; https://playwright.dev/docs/test-assertions, "using non-retrying assertions can lead to a flaky test").
  async function waitValue(input, want) {
    for (let i = 0; i < 40; i++) {
      if (await input.inputValue() === want) return;
      await input.page().waitForTimeout(100);
    }
    assert.equal(await input.inputValue(), want);
  }
  async function waitError(input, want) {
    for (let i = 0; i < 40; i++) {
      const text = await errorOf(input);
      if (want === null ? text === null : text !== null && want.test(text)) return text;
      await input.page().waitForTimeout(100);
    }
    assert.fail(`the field's error is ${JSON.stringify(await errorOf(input))}, not ${want}`);
  }
  const dryRuns = () => posts().filter((c) => c.query.dryRun === "true");
  const passed = (page) => panel(page).locator(".pf-v6-c-alert").filter({ hasText: PASSED });
  const refusedWith = (errors) => ({ route: "POST /api/v1/clusters/CRC/namespaces", status: 422, body: { ...SAMPLES.problems["policy-violation"].response.body, errors } });

  await check("OB3-368 New namespace: no field is in error before the person tries the form; an empty required field is, after a Dry run", async () => {
    // WAI-ARIA 1.2, aria-invalid: not on a required widget only because nothing was entered before the user tried to submit.
    for (const metadataKeys of [REFERENCE_KEYS, COMPANY_KEYS]) {
      const { context, page, errors } = await fresh({ metadataKeys });
      try {
        await newTab(page);
        await page.waitForTimeout(600);
        assert.deepEqual(await panel(page).locator("[aria-invalid=true]").count(), 0, "no field is invalid before the person tries the form");
        assert.deepEqual(await panel(page).locator("[id$=-error]").count(), 0, "and no error text");
        const first = page.locator("#ns-label-0");
        const before = posts().length;
        await checkButton(page).click();
        await waitError(first, /^Required: /);
        assert.equal(await first.getAttribute("aria-invalid"), "true");
        assert.equal(posts().length, before, "nothing is planned");
        assert.deepEqual(errors, []);
      } finally { await context.close(); }
    }
  });

  await check("18 New namespace on a company instance: the fields of GET /api/v1/metadata-keys, the keys cmapi sets read-only, refusals in the browser, and the body", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: COMPANY_KEYS });
    try {
      await newTab(page);
      // The key that starts the name (namespacePrefix) is in the Name section, before the name (#479 P2); the keys that cmapi
      // sets come first in their section (P3), then the required inputs, then the optional ones, as the mockup orders them.
      assert.deepEqual(await labelsOf(section(page, "Name")), ["company.net/mnemonic (required)", "Namespace (required)"]);
      assert.deepEqual(await labelsOf(section(page, "Labels")), ["name", "company.net/app-environment", "company.net/lob (required)", "company.net/cl (required)"]);
      assert.deepEqual(await labelsOf(section(page, "Annotations")), ["company.net/app-environment", "company.net/mnemonic-group-contact (optional)", "company.net/mnemonic-confluence (optional)"]);
      assert.doesNotMatch(await panel(page).locator("form").evaluate((el) => el.textContent), /cmapi\.net\/protected|cmapi\.net\/team|Team DL/, "no operator-only key, and none of the reference file's");
      const mnemonic = page.getByLabel("company.net/mnemonic (required)"), lob = page.getByLabel("company.net/lob (required)"), cl = page.getByLabel("company.net/cl (required)");
      assert.equal(await mnemonic.inputValue(), "", "an example is a placeholder, never a value");
      assert.equal(await mnemonic.getAttribute("placeholder"), "abc");
      assert.deepEqual(await Promise.all([mnemonic, lob, cl].map((f) => f.evaluate((el) => el.required))), [true, true, true]);
      assert.deepEqual(await cl.locator("option").allInnerTexts(), ["—", "0", "1", "2", "3", "4", "5", "6"]);
      const name = section(page, "Labels").getByLabel("name", { exact: true }), labelEnv = section(page, "Labels").getByLabel("company.net/app-environment", { exact: true });
      const annotationEnv = section(page, "Annotations").getByLabel("company.net/app-environment", { exact: true });
      assert.deepEqual(await Promise.all([name, labelEnv, annotationEnv].map((f) => f.evaluate((el) => [el.readOnly, el.disabled]))), [[true, false], [true, false], [true, false]],
        "read-only, not disabled: read by a screen reader, never sent");
      assert.equal(await annotationEnv.inputValue(), "dev", "the environment that cmapi writes");

      // A value that cmapi refuses is refused in the browser, in the validator's words, and nothing goes to the API.
      await mnemonic.fill("ABC");
      await page.getByLabel("Namespace (required)").fill("payments");
      await lob.fill("amg sst");
      await cl.selectOption("1");
      await waitError(mnemonic, /^Not valid: must match \^\[a-z\]\{3,4\}\$; the namespace name starts with this value and '-'/);
      await waitError(lob, /^Not a valid label value/);
      assert.equal(await mnemonic.getAttribute("aria-invalid"), "true");
      assert.equal(await name.inputValue(), "ABC-payments", "the name that cmapi copies follows the namespace");
      const before = posts().length;
      await checkButton(page).click();
      await submitButton(page).click({ force: true });
      await page.waitForTimeout(500);
      assert.equal(posts().length, before, "nothing is planned or sent while a field is refused");

      // The mnemonic starts the namespace name (namespacePrefix): the locked start follows it, so no other start can be typed.
      await mnemonic.fill("abc");
      await lob.fill("amgsst");
      await waitError(mnemonic, null);
      assert.equal((await page.locator("#ns-name-start").innerText()).trim(), "abc-");
      assert.equal(await page.getByLabel("Namespace (required)").inputValue(), "payments", "the person types the rest only");
      assert.equal(await page.locator("#ns-name-end").count(), 0, "this file makes no end of the name");

      // An optional URL that cmapi accepts and <input type=url> refuses (#336, design B): text with the URL keyboard.
      const wiki = page.getByLabel("company.net/mnemonic-confluence (optional)");
      assert.deepEqual([await wiki.getAttribute("type"), await wiki.getAttribute("inputmode")], ["text", "url"]);
      assert.equal(await page.getByLabel("company.net/mnemonic-group-contact (optional)").getAttribute("type"), "email");
      await wiki.fill("https://wiki.company.net:abc/x");
      await page.getByLabel("Justification").fill("ABC rnd namespace");
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.deepEqual(dryRuns().at(-1).body, { namespace: "abc-payments", tier: "medium",
        labels: { "company.net/mnemonic": "abc", "company.net/lob": "amgsst", "company.net/cl": "1" },
        annotations: { "company.net/mnemonic-confluence": "https://wiki.company.net:abc/x" }, justification: "ABC rnd namespace" },
        "the requester's keys only: no key that cmapi sets, no empty optional key");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("18 New namespace on the reference instance: Team and Team DL from GET /api/v1/metadata-keys with the mockup's words, the optional labels, and a revalidated read", async () => {
    const { context, page, errors } = await fresh();
    try {
      await newTab(page);
      const labels = REFERENCE_KEYS.labels;
      const optional = Object.keys(labels.properties).filter((k) => !labels.required.includes(k) && !labels.properties[k]["x-cmapi-operator-only"]);
      assert.deepEqual(await labelsOf(section(page, "Labels")), ["Team (required)", ...optional.map((k) => `${k} (optional)`)]);
      assert.deepEqual(await labelsOf(section(page, "Annotations")), ["Team DL (required)"]);
      assert.equal(optional.length, 3);
      // #479: the optional keys are fields in their section, as the mockup shows them; each starts empty.
      assert.deepEqual(await Promise.all(optional.map((k) => page.getByLabel(`${k} (optional)`).inputValue())), ["", "", ""]);
      const team = page.getByLabel("Team (required)");
      assert.deepEqual([await team.inputValue(), await team.getAttribute("placeholder")], ["", "payments"]);
      const help = await team.getAttribute("aria-describedby");
      assert.match((await page.locator(`#${help}`).textContent()).replace(/\s+/g, " "),
        /^cmapi\.net\/team Who owns it, for cost and notices: any team name\. Not checked against who you are; your Keycloak roles decide what you may do\. Must match \^\[a-z0-9-\]\{2,40\}\$\.$/,
        "the key, then the config's words: the mockup's hint, from the instance's file");
      // The answer has a strong ETag and private, no-cache: the next opening of the tab revalidates it.
      const first = calls("/api/v1/metadata-keys");
      assert.equal(first.length, 1);
      assert.equal(first[0].ifNoneMatch, null);
      await page.getByRole("tab", { name: "Requests" }).click();
      await page.getByRole("tab", { name: "New namespace" }).click();
      await checkButton(page).waitFor();
      await page.waitForFunction(() => true);
      for (let i = 0; i < 30 && calls("/api/v1/metadata-keys").length < 2; i++) await page.waitForTimeout(100);
      assert.match(calls("/api/v1/metadata-keys")[1]?.ifNoneMatch ?? "none", /^"[0-9a-f]{32}"$/, "the browser asks with the tag it holds, and the API answers 304");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("18 New namespace: a refused dry run's errors on their fields, the others in a summary that takes the focus; a key the form lacks reads the rules again", async () => {
    const { context, page, errors } = await fresh();
    expectedStatus = [422];
    try {
      await newTab(page);
      await fillForm(page);
      api.state.answers.push(refusedWith([{ code: "invalid_value", key: "cmapi.net/team", detail: "must match ^[a-z0-9-]{2,40}$" }, { code: "reserved_key", key: "cmapi.net/x" },
        { code: "missing_required_key", key: "cmapi.net/owner", kind: "label", detail: "must match ^[a-z]+$" }]));
      const reads = calls("/api/v1/metadata-keys").length;
      await checkButton(page).click();
      const refused = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "The check failed: policy-violation" });
      await refused.waitFor();
      const team = page.getByLabel("Team (required)");
      await waitError(team, /^must match \^\[a-z0-9-\]\{2,40\}\$/);
      assert.equal(await team.getAttribute("aria-invalid"), "true");
      assert.deepEqual((await refused.locator("li").allInnerTexts()).map((t) => t.trim()),
        ["cmapi.net/team: must match ^[a-z0-9-]{2,40}$", "cmapi.net/x: reserved_key", "cmapi.net/owner: must match ^[a-z]+$"]);
      assert.ok(await page.evaluate(() => Boolean(document.activeElement?.querySelector?.(".pf-v6-c-alert.pf-m-danger"))), "the summary has the focus");
      for (let i = 0; i < 30 && calls("/api/v1/metadata-keys").length === reads; i++) await page.waitForTimeout(100);
      assert.equal(calls("/api/v1/metadata-keys").length, reads + 1, "a missing key that the form does not show: the rules are read again");
      await refused.getByRole("button", { name: "cmapi.net/team: must match ^[a-z0-9-]{2,40}$" }).click();
      await page.waitForFunction(() => document.activeElement?.getAttribute("aria-describedby")?.includes("-error"));
      assert.equal(await team.evaluate((el) => el === document.activeElement), true, "the summary's link moves the focus to its field");
      // An edit is another form: the refusal and its field errors are of the old one.
      await team.fill("payments2");
      await waitError(team, null);
      assert.equal(await refused.count(), 0);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("18 New namespace: a configured pattern that backtracks is not checked here; the page stays responsive and the dry run decides", async () => {
    // main's loader accepts this pattern (#336, design B, redos-loader.log); V8 needs 944 ms for 26 characters, four times as long for each two more.
    const slow = "^(?:[a-z0-9]+-?)*[a-z0-9]$";
    const keys = structuredClone(REFERENCE_KEYS);
    Object.assign(keys.labels.properties["cmapi.net/team"], { pattern: `^(?:${slow})$`, "x-cmapi-rule": `must match ${slow}`, description: `Must match ${slow}.` });
    const { context, page, errors } = await fresh({ metadataKeys: keys });
    expectedStatus = [422];
    try {
      await newTab(page);
      await page.getByLabel("Team DL (required)").fill("payments-team@ephico2real.com");
      // A label value that the pattern almost matches: it backtracks on it for far longer than this suite runs.
      const value = `${"a".repeat(40)}A`;
      await page.getByLabel("Team (required)").fill(value);
      // The name is typed: the suggestion from this team would not be a DNS-1123 name, which the form checks (#479).
      await page.getByLabel("Namespace (required)").fill("payments-dev");
      await page.waitForTimeout(300);
      const started = Date.now();
      assert.equal(await Promise.race([page.evaluate(() => 1), new Promise((resolve) => setTimeout(() => resolve("no answer"), 1000))]), 1, "the page answers");
      await page.getByLabel("Justification").pressSequentially("ok", { timeout: 1000 });
      assert.equal(await page.getByLabel("Justification").inputValue(), "ok", "a field takes keys while the pattern runs");
      assert.ok(Date.now() - started < 2000, `answered in ${Date.now() - started} ms`);
      await page.waitForTimeout(400);
      assert.equal(await errorOf(page.getByLabel("Team (required)")), null, "not checked here: no error, cmapi decides");
      api.state.answers.push(refusedWith([{ code: "invalid_value", key: "cmapi.net/team", detail: `must match ${slow}` }]));
      await checkButton(page).click();
      await panel(page).locator(".pf-v6-c-alert").filter({ hasText: "The check failed: policy-violation" }).waitFor();
      await waitError(page.getByLabel("Team (required)"), new RegExp(`^must match ${slow.replace(/[\\^$.*+?()[\]{}|]/g, "\\$&")}`));
      assert.equal(dryRuns().at(-1).body.labels["cmapi.net/team"], value);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("18 New namespace: rules that change while the form is open; the fields follow them, a removed key is not sent, and a warning says so", async () => {
    const { context, page, errors } = await fresh();
    try {
      await newTab(page);
      await fillForm(page);
      const changed = structuredClone(REFERENCE_KEYS);
      delete changed.annotations.properties["cmapi.net/team-dl"];
      delete changed.annotations.required;
      changed.labels.properties["cmapi.net/owner"] = { type: "string", pattern: "^(?:^[a-z]+$)$", maxLength: 63, minLength: 1, description: "The owning group. Must match ^[a-z]+$.",
        "x-cmapi-rule": "must match ^[a-z]+$", examples: ["platform"] };
      changed.labels.required = [...changed.labels.required, "cmapi.net/owner"];
      api.state.metadataKeys = changed;
      // The window has the focus again: TanStack Query reads the rules again (useMetadataKeys, refetchOnWindowFocus).
      await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
      await panel(page).getByText("The label and annotation rules of this instance changed. Check the fields below.").waitFor();
      assert.equal(await page.getByLabel("Team DL (required)").count(), 0, "the removed key's field is gone");
      assert.equal(await page.getByLabel("Team (required)").inputValue(), "payments", "a key that remains keeps its value");
      const owner = page.getByLabel("cmapi.net/owner (required)");
      assert.deepEqual([await owner.inputValue(), await owner.evaluate((el) => el.required)], ["", true], "a new required key is empty and required");
      const before = posts().length;
      await checkButton(page).click();
      await page.waitForTimeout(400);
      assert.equal(posts().length, before, "the browser stops on the new required key");
      await owner.fill("platform");
      await checkButton(page).click();
      await passed(page).waitFor();
      const sent = dryRuns().at(-1).body;
      assert.deepEqual([sent.labels, sent.annotations], [{ "cmapi.net/team": "payments", "cmapi.net/owner": "platform" }, {}], "the removed key's value is not sent");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("18 New namespace states with the rules: a 403, a 5xx with Try again, an answer of another shape, and a role limited to rnd", async () => {
    {
      const { context, page, errors } = await fresh();
      expectedStatus = [403];
      api.state.answers.push({ route: "GET /api/v1/metadata-keys", status: 403, body: { ...SAMPLES.problems.forbidden.response.body, detail: "Missing permission objects:read: no role in your token grants it (roles: ['cmapi-approval-relay'])" } });
      await open(page, "#new");
      await panel(page).getByRole("heading", { name: "You do not have permission to request a namespace." }).waitFor();
      assert.match(await panel(page).innerText(), /Missing permission objects:read/);
      assert.equal(await panel(page).getByRole("button").count(), 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh();
      expectedStatus = [500];
      api.state.answers.push({ route: "GET /api/v1/metadata-keys", status: 500, body: { type: "https://cmapi.ephico2real.com/problems/internal-error", title: "internal-error", status: 500, code: "internal-error", detail: "The rules did not load." } });
      await open(page, "#new");
      const alert = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "The form did not load." });
      await alert.waitFor();
      assert.match(await alert.innerText(), /The rules did not load\./);
      await alert.getByRole("button", { name: "Try again" }).click();
      await page.getByLabel("Team (required)").waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ metadataKeys: { labels: [], annotations: {} } });
      await open(page, "#new");
      const alert = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "The form did not load." });
      await alert.waitFor();
      assert.match(await alert.innerText(), /The metadata rules of this instance are not in the form this portal reads/);
      assert.equal(await checkButton(page).count(), 0, "never a form with fields missing");
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // A role limited to rnd reads the rules: they are the instance's, the same for every caller (objects:read in any environment).
      const { context, page, errors } = await fresh({ user: "rndRequester" });
      await newTab(page);
      assert.equal(await page.getByLabel("Team (required)").count(), 1);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  // #479 (Phase 4): the New namespace form of the mockup mockups/portal/new-namespace-479.html, on an instance with the
  // configuration of design section 3.1 (KEYS_479, the service's answer for it). Each behaviour runs at 390, 820 and 1440 px
  // in each theme, on a fresh form, and each is written from the mockup, the design and the API's answer, not from the page.
  const RND_CLUSTER = { ...SAMPLES.operations.core_clusters.response.body.items[0], clusterId: "KIND_CMAPI_TEST", environment: "rnd", secretName: "cmapi-cluster-kind" };
  const TIERS_RND = { ...SAMPLES.operations.tiers_tiers.response.body, environments: { ...SAMPLES.operations.tiers_tiers.response.body.environments,
    rnd: SAMPLES.operations.tiers_tiers.response.body.environments.dev } };
  async function atEachView(run, { setup = () => undefined, ...options } = {}) {
    for (const width of [390, 820, 1440]) {
      for (const theme of ["light", "dark"]) {
        const { context, page, errors } = await fresh({ width, metadataKeys: KEYS_479, ...options });
        try {
          setup();
          await newTab(page);
          await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
          await run(page, `${width} ${theme}`);
          assert.deepEqual(errors, [], `${width} ${theme}`);
        } catch (error) {
          // Name the view in what the suite prints (Node prints the stack, which holds the first message).
          throw Object.assign(new Error(`${width} ${theme}: ${error.message}`, { cause: error }), { stack: `${width} ${theme}: ${error.stack}` });
        } finally { await context.close(); }
      }
    }
  }
  const groupOf = (page, label) => panel(page).locator(".pf-v6-c-form__group").filter({ has: page.getByLabel(label, { exact: true }) });
  const statusText = async (page) => (await page.locator("#ns-status").innerText()).replace(/\s+/g, " ");
  const code = (page) => panel(page).locator(".pf-v6-c-code-block").innerText();

  await check("479-P2 the name: both ends locked and filled from the mnemonic and the cluster's environment, the full name and its length", async () => {
    await atEachView(async (page, view) => {
      const name = page.getByLabel("Namespace", { exact: true });
      const start = page.locator("#ns-name-start"), end = page.locator("#ns-name-end");
      // The first environment with a cluster to write to is rnd here.
      assert.deepEqual([(await start.innerText()).trim(), (await end.innerText()).trim()], ["…-", "-rnd"], "nothing typed: the start waits for the mnemonic");
      assert.equal(await page.locator("#ns-name-start input, #ns-name-end input").count(), 0, "neither end is an input");
      await page.getByLabel("Mnemonic (required)").fill("abc");
      await start.filter({ hasText: "abc-" }).waitFor();
      assert.equal((await start.innerText()).trim(), "abc-", "the start follows the mnemonic");
      assert.match(await page.locator("#ns-name-help").innerText(), /Leave empty for a team-wide namespace: abc-rnd\./);
      await name.fill("payments");
      await page.locator("#ns-name-full").filter({ hasText: "Will be created as abc-payments-rnd (16 of 63 characters)" }).waitFor();
      assert.equal((await page.locator("#ns-name-full").innerText()).trim(), "Will be created as abc-payments-rnd (16 of 63 characters)");
      assert.equal(await name.inputValue(), "payments", "the person types the middle only");
      assert.match(await name.getAttribute("aria-describedby"), /ns-name-start.*ns-name-end/, "a screen reader hears both ends");
      // The suffix follows the environment at once (plan R6), and so do the keys that cmapi fills in.
      await panel(page).getByRole("group", { name: "Environment" }).getByRole("button", { name: "dev" }).click();
      await end.filter({ hasText: "-dev" }).waitFor();
      assert.equal((await end.innerText()).trim(), "-dev");
      await waitValue(section(page, "Labels").getByLabel("Name", { exact: true }), "abc-payments-dev");
      assert.equal(await section(page, "Labels").getByLabel("Name", { exact: true }).inputValue(), "abc-payments-dev");
      await waitValue(section(page, "Labels").getByLabel("App environment", { exact: true }), "dev");
      assert.equal(await section(page, "Labels").getByLabel("App environment", { exact: true }).inputValue(), "dev");
      // The whole name is a DNS-1123 label of at most 63 characters (core/naming.py): checked as it is typed.
      await name.fill("x".repeat(56));
      await waitError(name, /^The full name is longer than 63 characters\./);
      await name.fill("payments");
      await waitError(name, null);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      const sent = dryRuns().at(-1);
      assert.equal(sent.path, "/api/v1/clusters/CRC/namespaces", view);
      assert.equal(sent.body.namespace, "abc-payments-dev");
      assert.equal(["name", "company.net/app-environment"].filter((k) => k in sent.body.labels).length, 0, "cmapi fills in the keys that it sets");
    }, { setup: () => { api.state.clusters = [...api.state.clusters, RND_CLUSTER]; api.state.tiers = TIERS_RND; } });
  });

  await check("479-P2 a team-wide namespace with an empty middle is previewed and sent in the dry run", async () => {
    await atEachView(async (page) => {
      await fill479(page, { desired: "" });
      await page.locator("#ns-name-full").filter({ hasText: "Will be created as abc-dev (7 of 63 characters)" }).waitFor();
      assert.equal(await page.getByLabel("Namespace", { exact: true }).evaluate((input) => input.required), false);
      assert.match(await page.locator("#ns-name-help").innerText(), /Leave empty for a team-wide namespace: abc-dev\./);
      assert.equal((await page.locator("#ns-name-full").innerText()).trim(), "Will be created as abc-dev (7 of 63 characters)");
      assert.match(await code(page), /^  name: "abc-dev"$/m);
      assert.equal(await section(page, "Labels").getByLabel("Name", { exact: true }).inputValue(), "abc-dev");
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.equal(dryRuns().at(-1).body.namespace, "abc-dev");
    });
  });

  await check("512 the middle starts and ends with a letter or digit; inner dashes and team-wide names pass", async () => {
    await atEachView(async (page) => {
      await fill479(page);
      const name = page.getByLabel("Namespace", { exact: true });
      for (const desired of ["-x", "x-", "-"]) {
        await name.fill(desired);
        await waitError(name, /^Start and end with a letter or digit\./);
        const before = dryRuns().length;
        await checkButton(page).click();
        await panel(page).getByText("Namespace: Start and end with a letter or digit.", { exact: true }).waitFor();
        assert.equal(dryRuns().length, before, "a bad middle is refused before the dry run");
      }
      for (const desired of ["x-y", "x--y", "1", ""]) {
        await name.fill(desired);
        await waitError(name, null);
        await checkButton(page).click();
        await passed(page).waitFor();
        assert.equal(dryRuns().at(-1).body.namespace, desired ? `abc-${desired}-dev` : "abc-dev");
      }
    });
  });

  await check("479-P3-P5 the keys that cmapi sets are locked and marked automatic; Team copies Mnemonic until edited; each field checks as it is typed", async () => {
    await atEachView(async (page) => {
      for (const label of ["Name", "App environment"]) {
        const input = section(page, "Labels").getByLabel(label, { exact: true });
        assert.deepEqual(await input.evaluate((el) => [el.readOnly, el.disabled]), [true, false], `${label}: read-only, in the tab order`);
        assert.equal(await groupOf(page, label).getByText("automatic", { exact: true }).count(), 1, `${label} is marked automatic`);
      }
      const team = page.getByLabel("Team (required)"), mnemonic = page.getByLabel("Mnemonic (required)");
      const chip = () => groupOf(page, "Team (required)").getByText("from Mnemonic", { exact: true });
      assert.equal(await team.inputValue(), "");
      await mnemonic.fill("abc");
      await waitValue(team, "abc");
      assert.equal(await team.inputValue(), "abc", "the default copies the mnemonic");
      await chip().waitFor();
      assert.equal(await chip().count(), 1);
      await mnemonic.fill("xyz");
      await waitValue(team, "xyz");
      assert.equal(await team.inputValue(), "xyz", "and follows it while not edited");
      // Each field checks as it is typed, before any Check (P5): the validator's words.
      await page.getByLabel("Line of business (required)").fill("amg sst");
      await waitError(page.getByLabel("Line of business (required)"), /^Not a valid label value/);
      await fill479(page);
      await panel(page).locator(".pf-v6-c-code-block").filter({ hasText: /cmapi\.net\/team: "abc" {3}# from Mnemonic/ }).waitFor();
      assert.match(await code(page), /cmapi\.net\/team: "abc" {3}# from Mnemonic/);
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.equal(dryRuns().at(-1).body.labels["cmapi.net/team"], undefined, "an unedited default is not sent: cmapi fills it in");
      assert.match(await statusText(page), /cmapi\.net\/team = abc default from company\.net\/mnemonic/, "the dry run says where the value comes from (A7)");
      // An edit is the person's: the chip goes, and a later change of the mnemonic leaves it alone (plan R5).
      await team.fill("payments");
      await chip().waitFor({ state: "detached" });
      assert.equal(await chip().count(), 0);
      await mnemonic.fill("abcd");
      assert.equal(await team.inputValue(), "payments");
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.equal(dryRuns().at(-1).body.labels["cmapi.net/team"], "payments");
      assert.match(await statusText(page), /cmapi\.net\/team = payments from the request/);
    });
  });

  await check("479-P6-P7 the preview follows each keystroke; Check (dry run) replaces it with the plan's file; Submit opens only then, and closes on any change", async () => {
    await atEachView(async (page) => {
      assert.match(await code(page), /^apiVersion: v1\nkind: Namespace\nmetadata:\n {2}name: "…-…-dev"/);
      await fill479(page);
      await panel(page).locator(".pf-v6-c-code-block").filter({ hasText: 'cmapi.net/team-dl: "payments-team@company.net"' }).waitFor();
      const yaml = await code(page);
      for (const line of ['name: "abc-payments-dev"', 'name: "abc-payments-dev"   # automatic', 'company.net/app-environment: "dev"   # automatic', 'company.net/mnemonic: "abc"',
        'company.net/lob: "amgsst"', 'company.net/cl: "1"', 'cmapi.net/team: "abc"   # from Mnemonic', 'cmapi.net/team-dl: "payments-team@company.net"']) {
        assert.ok(yaml.includes(line), `the preview has ${line}`);
      }
      // The cluster is placement's (#303): it shows once the team, tier and region are ranked.
      await approvalCard(page).getByText("CRC (dev), placed").waitFor();
      assert.match(await approvalCard(page).innerText(), /Namespace\s+abc-payments-dev\s+Cluster\s+CRC \(dev\), placed\s+Expires\s+never \(permanent\)/);
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true", "not checked: Submit is off");
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.match(await approvalCard(page).innerText(), /From the dry run: clusters\/CRC\/namespaces\/abc-payments-dev\/namespace\.yaml/);
      assert.match(await code(page), /name: abc-payments-dev\n {2}labels:\n {4}cmapi\.net\/cluster-id: CRC/, "the plan's own namespace.yaml");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      await page.getByLabel("Critical level (required)").selectOption("2");
      await panel(page).getByText("Changed since the last check. Press Check (dry run) again.").waitFor();
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true", "a change closes Submit again");
      assert.match(await code(page), /company\.net\/cl: "2"/, "the preview is the form's again");
      await checkButton(page).click();
      await passed(page).waitFor();
      await submitButton(page).click();
      await banner(page).waitFor();
      const write = posts().filter((c) => c.query.dryRun !== "true").at(-1);
      // The checked body, with the placementId of the hold that Submit took (#303).
      const { placementId, ...checked } = write.body;
      assert.deepEqual(checked, dryRuns().at(-1).body, "Submit sends the checked body");
      assert.match(placementId, /^pl-\d{8}-\d{8}$/);
    });
  });

  await check("479-P9-P11 Additional labels and annotations: closed and empty by default; two key/value tables checked as typed; closing keeps the rows, which go in the same maps", async () => {
    await atEachView(async (page) => {
      const toggle = panel(page).getByRole("button", { name: /^Additional labels and annotations \(optional\)/ });
      assert.equal(await toggle.getAttribute("aria-expanded"), "false", "closed by default");
      assert.match(await toggle.innerText(), /none$/);
      assert.equal(await page.locator("[id^=ns-xl-], [id^=ns-xa-]").count(), 0, "empty by default: no row, no value");
      await toggle.click();
      assert.equal(await panel(page).getByText("None. Add one only if you need it.").count(), 2);
      assert.equal(await panel(page).getByText("0 of 50 · 0 of 65536 bytes").count(), 1);
      await panel(page).getByRole("button", { name: "+ Add label" }).click();
      const key = page.getByLabel("Key of additional label 1"), value = page.getByLabel("Value of additional label 1");
      assert.equal(await key.evaluate((el) => el === document.activeElement), true, "the new row's key has the focus");
      assert.deepEqual([await key.inputValue(), await value.inputValue(), await key.getAttribute("placeholder")], ["", "", "e.g. example.company.net/key"], "placeholder text only");
      assert.equal(await errorOf(key), null, "an empty new row is not in error before the person tries the form");
      for (const [typed, want] of [["kubernetes.io/team", "The prefix must be *.company.net/ (or none)."], ["cmapi.net/team", "This key has its own field above."],
        ["cmapi.net/protected", "Only an operator sets this key."], ["bad key", /^Not a valid key/]]) {
        await key.fill(typed);
        await waitError(key, typeof want === "string" ? new RegExp(`^${want.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`) : want);
        assert.equal(await key.getAttribute("aria-invalid"), "true");
      }
      await key.fill("team.company.net/squad");
      await value.fill("check out");
      await waitError(value, /^A label value: /);
      await value.fill("checkout");
      await waitError(value, null);
      await waitError(key, null);
      await panel(page).getByRole("button", { name: "+ Add label" }).click();
      await page.getByLabel("Key of additional label 2").fill("team.company.net/squad");
      await waitError(page.getByLabel("Key of additional label 2"), /^This key is already in the table\./);
      await panel(page).getByRole("button", { name: "Remove additional label 2" }).click();
      await waitError(key, null);
      await panel(page).getByRole("button", { name: "+ Add annotation" }).click();
      await page.getByLabel("Key of additional annotation 1").fill("runbook.company.net/url");
      await page.getByLabel("Value of additional annotation 1").fill("https://wiki.company.net/abc/runbook");
      // The counter is rendered from the new value; count() itself does not retry (#552).
      await panel(page).getByText("1 of 50 · 36 of 65536 bytes").waitFor();
      assert.equal(await panel(page).getByText("1 of 50 · 36 of 65536 bytes").count(), 1, "the bytes of the values, as cmapi counts them");
      await toggle.click();
      await toggle.and(page.locator("[aria-expanded=false]")).waitFor();
      assert.equal(await toggle.getAttribute("aria-expanded"), "false");
      assert.match(await toggle.innerText(), /1 label, 1 annotation$/, "closed, it counts what it holds");
      assert.match(await code(page), /team\.company\.net\/squad: "checkout" {3}# additional/);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      const body = dryRuns().at(-1).body;
      assert.equal(body.labels["team.company.net/squad"], "checkout", "closing the section keeps the rows (P11)");
      assert.equal(body.annotations["runbook.company.net/url"], "https://wiki.company.net/abc/runbook");
      // A refused row in a closed section: Check opens it, lists the row, and plans nothing.
      await toggle.click();
      await key.fill("kubernetes.io/team");
      await toggle.click();
      const before = dryRuns().length;
      await checkButton(page).click();
      await panel(page).getByText("The check did not run. Fix these:").waitFor();
      assert.equal(await toggle.getAttribute("aria-expanded"), "true", "the section opens on its problem");
      assert.match(await statusText(page), /Additional label 1 kubernetes\.io\/team: The prefix must be \*\.company\.net\/ \(or none\)\./);
      assert.equal(dryRuns().length, before);
    });
  });

  await check("479-P12 Expires: empty by default; a calendar from tomorrow; the date and the days left; a warning past maxLifetimeDays, never a refusal; No expiry clears it", async () => {
    await atEachView(async (page) => {
      const date = page.getByLabel("Expires (optional)");
      assert.equal(await date.inputValue(), "", "empty: a permanent namespace, never a date from the limit (D15)");
      assert.equal(await page.locator("#ns-exp-days").innerText(), "No expiry: the namespace is permanent.");
      assert.equal(await page.locator("#ns-exp-help").innerText(), "Notices to the team DL 14, 7 and 1 days before. It keeps running 7 days after the date.");
      // The calendar: today cannot be picked; the 15th of next month can.
      await panel(page).getByRole("button", { name: "Open the calendar" }).click();
      const calendar = page.getByRole("dialog");
      await calendar.waitFor();
      const now = new Date();
      assert.equal(await calendar.locator(".pf-v6-c-calendar-month__dates-cell.pf-m-current button").isDisabled(), true, "today is not offered");
      await calendar.getByRole("button", { name: "Next month" }).click();
      await calendar.locator(".pf-v6-c-calendar-month__dates-cell:not(.pf-m-adjacent-month) button").filter({ hasText: /^15$/ }).click();
      const next = new Date(now.getFullYear(), now.getMonth() + 1, 15);
      const picked = `${next.getFullYear()}-${String(next.getMonth() + 1).padStart(2, "0")}-15`;
      await waitValue(date, picked);
      assert.equal(await date.inputValue(), picked, "the calendar writes the date");
      const days = Math.round((Date.parse(picked) - Date.parse(isoAfter(0))) / 864e5);
      assert.equal(await page.locator("#ns-exp-days").innerText(), `Expires on ${picked}, in ${days} days.`);
      assert.match(await approvalCard(page).innerText(), new RegExp(`Expires\\s+${picked} \\(in ${days} days\\)`));
      assert.match(await code(page), new RegExp(`cmapi\\.net/expires-at: "${picked}" {3}# from Expires`));
      // Past maxLifetimeDays (180 here): a warning that one more approval is needed; the check runs and the API decides.
      await date.fill(isoAfter(200));
      await page.locator("#ns-exp-days").filter({ hasText: `Expires on ${isoAfter(200)}, in 200 days. More than 180 days: needs one more approval.` }).waitFor();
      assert.ok((await page.locator("#ns-exp-days").innerText()).startsWith(`Expires on ${isoAfter(200)}, in 200 days. More than 180 days: needs one more approval.`));
      assert.match(await page.locator("#ns-exp-days").getAttribute("class"), /pf-m-warning/);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.equal(dryRuns().at(-1).body.expiresAt, isoAfter(200), "a date past the limit is sent, not refused in the browser");
      assert.match(await statusText(page), new RegExp(`! Expiry ${isoAfter(200)}, 200 days \\(limit 180: one more approval\\)`));
      assert.match(await code(page), new RegExp(`cmapi\\.net/expires-at: '${isoAfter(200)}'`), "the plan writes the date on the namespace");
      await panel(page).getByRole("button", { name: "No expiry" }).click();
      await waitValue(date, "");
      assert.equal(await page.locator("#ns-exp-days").innerText(), "No expiry: the namespace is permanent.");
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.equal("expiresAt" in dryRuns().at(-1).body, false, "no date, no expiresAt");
    });
  });

  await check("479-P12 where x-cmapi-expiration turns expiration off for the environment, there is no date field, only why, and nothing is sent", async () => {
    // dev is off here by its flag, not by its name: the form reads enabled from the answer (A11), and names no environment.
    const off = { ...KEYS_479, "x-cmapi-expiration": { environments: { rnd: KEYS_479["x-cmapi-expiration"].environments.rnd, dev: { enabled: false } } } };
    await atEachView(async (page) => {
      // rnd, the first environment here, keeps its date field: the flag is per environment.
      await page.getByLabel("Expires (optional)").waitFor();
      await panel(page).getByRole("group", { name: "Environment" }).getByRole("button", { name: "dev" }).click();
      await page.getByLabel("Expires (optional)").waitFor({ state: "detached" });
      assert.equal(await page.getByLabel("Expires (optional)").count(), 0, "no date field");
      assert.equal(await page.locator("#ns-exp-off").innerText(), "Expiration is turned off for this environment (expiration.yaml: enabled: false). The namespace is permanent.");
      assert.match(await approvalCard(page).innerText(), /Expires\s+never \(expiration off here\)/);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.equal("expiresAt" in dryRuns().at(-1).body, false);
    }, { metadataKeys: off, setup: () => { api.state.clusters = [...api.state.clusters, RND_CLUSTER]; api.state.tiers = TIERS_RND; } });
  });

  // PR #506 review (reviewer 1 Codex gpt-6.2-astra, reviewer 2 Opus 5.5): the defects of findings 01, 02, 04, 11 and 12.
  // Each is one behaviour, not a layout, so each runs on one view.
  const waitFor = async (page, ready, what) => {
    for (let i = 0; i < 50 && !ready(); i++) await page.waitForTimeout(100);
    assert.ok(ready(), what);
  };
  const extraToggle = (page) => panel(page).getByRole("button", { name: /^Additional labels and annotations \(optional\)/ });

  await check("506-01 Submit is off again after a change that leaves the body as it was; Check on a checked form asks cmapi again", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    try {
      await newTab(page);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      const first = dryRuns().length;
      await checkButton(page).click();
      await waitFor(page, () => dryRuns().length === first + 1, "a second Check of the same form sends a second dry run");
      await passed(page).waitFor();
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      // Team emptied: unedited it was not sent, emptied it is sent as "" (finding 09), so the form is not the checked one.
      await page.getByLabel("Team (required)").fill("");
      await panel(page).getByText("Changed since the last check. Press Check (dry run) again.").waitFor();
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true", "an emptied Team closes Submit");
      await page.getByLabel("Team (required)").fill("abc");
      await checkButton(page).click();
      await passed(page).waitFor();
      // A row with no key yet: the body is as it was, but the form is not.
      await extraToggle(page).click();
      await page.getByRole("button", { name: "+ Add label" }).click();
      await panel(page).getByText("Changed since the last check. Press Check (dry run) again.").waitFor();
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true", "a new row closes Submit");
      await checkButton(page).click();
      await panel(page).getByText("The check did not run. Fix these:").waitFor();
      assert.equal(await passed(page).count(), 0, "the last pass is not shown beside the form's problems");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("N1 New namespace: returning to a checked draft asks cmapi again within the cache's stale time", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    try {
      await newTab(page);
      await fill479(page);
      const level = page.getByLabel("Critical level (required)");
      const started = Date.now();
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.equal(dryRuns().length, 1, "the first Check sends draft A");
      const draftA = dryRuns()[0].body;
      await level.selectOption("2");
      await panel(page).getByText("Changed since the last check. Press Check (dry run) again.").waitFor();
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      await level.selectOption("1");
      await checkButton(page).click();
      await waitFor(page, () => dryRuns().length === 2, "Check after editing A to B and back sends a second dry run");
      await passed(page).waitFor();
      assert.deepEqual(dryRuns().map((c) => c.body), [draftA, draftA]);

      // Also switch the query key to B: returning to A must not reuse its cached pass.
      await level.selectOption("2");
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.equal(dryRuns().length, 3, "Check sends draft B");
      await level.selectOption("1");
      await checkButton(page).click();
      await waitFor(page, () => dryRuns().length === 4, "returning from checked B to A sends a new dry run");
      await passed(page).waitFor();
      assert.deepEqual(dryRuns().at(-1).body, draftA);
      assert.ok(Date.now() - started < 15_000, "both returns to A happen within the app's cache freshness window");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      assert.equal(posts().filter((c) => c.query.dryRun !== "true").length, 0, "checking writes nothing");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  // #1016: what a page says while its dry run is held because the browser is offline. The portal's queries follow the window's
  // offline and online events (TanStack Query's onlineManager): offline, a dry run is not sent; online again, it is sent once.
  const HELD_CHECK = "The browser is offline: this check waits for a connection, and is sent when the browser is online again.";
  const HELD_PLAN = "The browser is offline: this plan waits for a connection, and is sent when the browser is online again.";
  const goOffline = (page) => page.evaluate(() => window.dispatchEvent(new Event("offline")));
  const goOnline = (page) => page.evaluate(() => window.dispatchEvent(new Event("online")));
  /** Holds the calls that `match` names in the stand-in until the returned function releases them. */
  const holdCalls = (match) => {
    let release;
    api.state.hold = { match, until: new Promise((resolve) => { release = resolve; }) };
    return () => { api.state.hold = null; release(); };
  };
  /**
   * The next dry run on `path` reaches the stand-in as usual, and its answer gives the approval `reason`: a check that the page
   * shows the new answer of a plan asked again, not the answer before it (review of PR #1032, finding 4).
   */
  const markNextPlan = async (page, path, reason) => {
    let used = false;
    await page.route((url) => url.pathname === path && url.searchParams.get("dryRun") === "true", async (route) => {
      if (used || route.request().method() === "OPTIONS") return route.fallback();
      used = true;
      const response = await route.fetch();
      const body = await response.json();
      await route.fulfill({ response, json: { ...body, approval: { ...body.approval, reasons: [reason] } } });
    });
  };

  await check("1016-N New namespace: a Check made again offline is no pass: Submit is off, its status says the check waits for a connection, and nothing is sent; online again the check is sent once, and while it is in flight, as while any Check again is, the pass before is not shown and Submit is off", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    try {
      await newTab(page);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      const status = async () => (await page.locator(`#${await submitButton(page).getAttribute("aria-describedby")}`).innerText()).replace(/\s+/g, " ").trim();
      const isDryRun = (c) => c.method === "POST" && c.path === "/api/v1/clusters/CRC/namespaces" && c.query.dryRun === "true";
      // Offline and online again with no Check: the plan on the page is not asked again by itself (DRY_RUN, refetchOnReconnect).
      await goOffline(page);
      await goOnline(page);
      await page.waitForTimeout(500);
      assert.equal(dryRuns().length, 1, "no dry run without a Check");
      await goOffline(page);
      await checkButton(page).click();
      await panel(page).getByText(HELD_CHECK).waitFor();
      assert.equal(await status(), HELD_CHECK, "the status that Submit names says so");
      assert.equal(await passed(page).count(), 0, "the pass before is not this check's");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      await submitButton(page).click({ force: true });
      assert.equal(dryRuns().length, 1, "no dry run is sent offline");
      assert.equal(posts().length, 1, "and no create");
      assert.equal(holds().length, 0, "and no placement");
      // Online again the held check is sent once; held in the stand-in it is in flight, and the pass before is still not this check's.
      let release = holdCalls(isDryRun);
      await goOnline(page);
      await waitFor(page, () => dryRuns().length === 2, "online again, the check that waited is sent");
      await panel(page).getByText("Checking with cmapi…").waitFor();
      assert.equal(await passed(page).count(), 0, "a check in flight shows no pass");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true", "Submit is off while the check is in flight");
      release();
      await passed(page).waitFor();
      assert.equal(dryRuns().length, 2, "sent once");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      assert.equal(await panel(page).getByText(HELD_CHECK).count(), 0);
      // A Check again online: the same while it is in flight.
      release = holdCalls(isDryRun);
      await checkButton(page).click();
      await waitFor(page, () => dryRuns().length === 3, "a Check again sends a dry run");
      await panel(page).getByText("Checking with cmapi…").waitFor();
      assert.equal(await passed(page).count(), 0, "a check in flight shows no pass");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      release();
      await passed(page).waitFor();
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      assert.equal(posts().filter((c) => c.query.dryRun !== "true").length, 0, "checking writes nothing");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("1016-K New namespace: a Check made offline when the ranking is older than its 60 s waits for the ranking: the pass before is not shown, Submit is off and the status says the check waits for a connection; online again the ranking and then the dry run are sent, once each", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    try {
      // The page's clock, so that the ranking's 60 s (PLACEMENT_FRESH_MS) pass without a real wait. Playwright installs it
      // before the page loads; time then runs as usual until fastForward jumps it.
      await page.clock.install();
      await newTab(page);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      const isRank = (c) => c.method === "POST" && c.path === "/api/v1/capacity:place" && c.query.dryRun === "true";
      const ranks = () => api.state.seen.filter(isRank).length;
      const status = async () => (await page.locator(`#${await submitButton(page).getAttribute("aria-describedby")}`).innerText()).replace(/\s+/g, " ").trim();
      const ranked = ranks();
      await page.clock.fastForward("01:01");
      await goOffline(page);
      await checkButton(page).click();
      await panel(page).getByText(HELD_CHECK).waitFor();
      assert.equal(await status(), HELD_CHECK, "the status that Submit names says so");
      assert.equal(await passed(page).count(), 0, "the pass before is not this check's");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      await submitButton(page).click({ force: true });
      assert.equal(ranks(), ranked, "no ranking is sent offline");
      assert.equal(dryRuns().length, 1, "nor a dry run");
      assert.equal(posts().length, 1, "nor a create");
      assert.equal(holds().length, 0, "nor a placement");
      // Online again the held ranking is sent; held in the stand-in it is in flight, and the check still waits for it.
      const release = holdCalls(isRank);
      await goOnline(page);
      await waitFor(page, () => ranks() === ranked + 1, "online again, the ranking that waited is sent");
      await panel(page).getByText("Checking with cmapi…").waitFor();
      assert.equal(await passed(page).count(), 0, "a check in flight shows no pass");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      assert.equal(dryRuns().length, 1, "the dry run waits for the ranking");
      release();
      await passed(page).waitFor();
      await page.waitForTimeout(300);
      assert.equal(ranks(), ranked + 1, "the ranking is sent once");
      assert.equal(dryRuns().length, 2, "and then the dry run, once");
      const seen = api.state.seen;
      assert.ok(seen.findLastIndex(isRank) < seen.findLastIndex((c) => c.path === "/api/v1/clusters/CRC/namespaces" && c.query.dryRun === "true"), "the ranking before the dry run");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  // Review of PR #1032 (reviewer 1 Codex gpt-6.2-astra, reviewer 2 Opus 5.5): a pass counts only for the write that this Check
  // asked, on the cluster that its ranking names, and only until the form changes (P7).
  const CHANGED = "Changed since the last check. Press Check (dry run) again.";
  const CRC_CLUSTER = SAMPLES.operations.core_clusters.response.body.items.find((c) => c.clusterId === "CRC");
  /** Each dry run of a create, on any cluster: its cluster, its name and its justification. */
  const plansMade = () => api.state.seen
    .filter((c) => c.method === "POST" && /^\/api\/v1\/clusters\/[^/]+\/namespaces$/.test(c.path) && c.query.dryRun === "true")
    .map((c) => [c.path.split("/")[4], c.body.namespace, c.body.justification]);
  /** The stand-in ranks these clusters, first to last, from now on. */
  const rankFirst = (...ids) => {
    const ranked = SAMPLES.operations["capacity_place:dryRun"].response.body.ranked[0];
    api.state.placement = () => ({ ranked: ids.map((clusterId) => ({ ...ranked, clusterId, reserved: false })), excluded: [] });
  };
  const WHY = "Payments service dev namespace";

  await check("1016-C New namespace: a Check whose ranking names the cluster and the body checked before asks cmapi again, also after the region changed: offline it waits for a connection with no pass and Submit off", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    try {
      await newTab(page);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      // The region of the only cluster: the ranking names the same cluster, and a body has no region, so the write is the same.
      const isRegionRank = (c) => c.method === "POST" && c.path === "/api/v1/capacity:place" && c.query.dryRun === "true" && c.body?.constraints?.region === "us-central";
      await page.locator("#ns-region").selectOption("us-central");
      await waitFor(page, () => api.state.seen.some(isRegionRank), "the region is ranked");
      await page.waitForTimeout(300);   // its answer, which the stand-in gives at once, is in the page's cache
      await panel(page).getByText(CHANGED).waitFor();
      await goOffline(page);
      await checkButton(page).click();
      await panel(page).getByText(HELD_CHECK).waitFor();
      assert.equal(await passed(page).count(), 0, "the pass before is not this check's");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      assert.equal(dryRuns().length, 1, "no dry run is sent offline");
      await goOnline(page);
      await passed(page).waitFor();
      assert.equal(dryRuns().length, 2, "online again, the check that waited is sent once");
      assert.deepEqual(dryRuns()[1].body, dryRuns()[0].body, "the same write");
      // Online, back to Any region, whose ranking is still fresh: Check asks cmapi again.
      await page.locator("#ns-region").selectOption("any");
      await panel(page).getByText(CHANGED).waitFor();
      await checkButton(page).click();
      await waitFor(page, () => dryRuns().length === 3, "a Check online sends a dry run");
      await passed(page).waitFor();
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("1016-V New namespace: a Check whose ranking, older than its 60 s, now names another cluster first plans on that cluster, not on the one checked before", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479, clusters: [CRC_CLUSTER, { ...CRC_CLUSTER, clusterId: "OTHER" }] });
    try {
      await page.clock.install();
      await newTab(page);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.deepEqual(plansMade(), [["CRC", "abc-payments-dev", WHY]]);
      rankFirst("OTHER", "CRC");
      await page.clock.fastForward("01:01");
      await checkButton(page).click();
      await waitFor(page, () => plansMade().length === 2, "the Check sends one dry run");
      assert.deepEqual(plansMade()[1], ["OTHER", "abc-payments-dev", WHY], "on the cluster that the ranking names");
      await passed(page).waitFor();
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      await page.waitForTimeout(300);
      assert.equal(plansMade().length, 2, "one dry run for one Check");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("1016-W New namespace: with a name that ends with the cluster's ID, a Check whose ranking names another cluster checks and plans the name on that cluster; a name too long there is not sent", async () => {
    const keys = structuredClone(KEYS_479);
    keys.labels.properties["company.net/app-environment"]["x-cmapi-derived-from"] = "cluster";
    const long = `c${"x".repeat(50)}`;
    const clusters = ["dev-a", "dev-b", long].map((clusterId) => ({ ...CRC_CLUSTER, clusterId }));
    const { context, page, errors } = await fresh({ metadataKeys: keys, clusters });
    try {
      await page.clock.install();
      await newTab(page);
      await fill479(page);
      await checkButton(page).click();
      await waitFor(page, () => plansMade().length === 1, "the Check sends one dry run");
      assert.deepEqual(plansMade(), [["dev-a", "abc-payments-dev-a", WHY]], "the name on the cluster that the ranking names");
      await passed(page).waitFor();
      rankFirst("dev-b");
      await page.clock.fastForward("01:01");
      await checkButton(page).click();
      await waitFor(page, () => plansMade().length === 2, "the Check sends one dry run");
      assert.deepEqual(plansMade()[1], ["dev-b", "abc-payments-dev-b", WHY], "the name on the cluster that the ranking names");
      await passed(page).waitFor();
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      // A first cluster whose ID makes the name longer than 63 characters: the form's own check stops the Check.
      rankFirst(long);
      await page.clock.fastForward("01:01");
      await checkButton(page).click();
      await panel(page).getByText("The check did not run. Fix these:").waitFor();
      assert.match(await statusText(page), /Namespace: The full name is longer than 63 characters\./);
      assert.equal(await passed(page).count(), 0);
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      await page.waitForTimeout(300);
      assert.equal(plansMade().length, 2, "a name that the form refuses is not sent");
      // The ranking moves back to a short ID: Check asks it, and the name on that cluster passes (review 2 of PR #1032, M6).
      rankFirst("dev-a");
      await page.clock.fastForward("01:01");
      await checkButton(page).click();
      await waitFor(page, () => plansMade().length === 3, "Check ranks again after the cluster before made the name too long");
      assert.deepEqual(plansMade()[2], ["dev-a", "abc-payments-dev-a", WHY]);
      await passed(page).waitFor();
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("1016-3N New namespace: the browser's own checks of a Check are of the cluster that its ranking names: a team-wide name with an end copied from that cluster is planned at the first press, not refused on the page before the ranking (review 3 of PR #1032)", async () => {
    const keys = structuredClone(KEYS_479);
    const suffix = "company.net/app-environment";
    keys.labels.properties[suffix]["x-cmapi-derived-from"] = "cluster";
    keys.labels.required = keys.labels.required.filter((key) => key !== suffix);
    const { context, page, errors } = await fresh({ metadataKeys: keys, clusters: [{ ...CRC_CLUSTER, clusterId: "dev-a" }] });
    try {
      // No pattern worker: the form's own checks then end at once (patterns.ts falls back to the API's own check).
      await page.addInitScript(() => { Object.defineProperty(window, "Worker", { configurable: true, value: undefined }); });
      await page.clock.install();
      rankFirst();
      await newTab(page);
      await page.getByLabel("Mnemonic (required)").fill("abc");
      await page.getByLabel("Line of business (required)").fill("amgsst");
      await page.getByLabel("Critical level (required)").selectOption("1");
      await page.getByLabel("Team DL (required)").fill("payments-team@company.net");
      await page.getByLabel("Justification").fill(WHY);
      await placementCard(page).getByText(/No dev cluster in scope has room/).waitFor();
      // No cluster: the optional end is absent, so the page asks for the middle of the name.
      const name = page.locator("#ns-name");
      assert.equal(await name.evaluate((el) => el.validity.valueMissing), true);
      // Capacity comes back on dev-a, and the ranking is older than its 60 s: the Check ranks it, and abc-dev-a is a whole name.
      rankFirst("dev-a");
      await page.clock.fastForward("01:01");
      await checkButton(page).click();
      await placementCard(page).getByText(/Submitting reserves dev-a/).waitFor();
      await waitFor(page, () => plansMade().length === 1, "the first press plans the team-wide name");
      assert.deepEqual(plansMade(), [["dev-a", "abc-dev-a", WHY]]);
      await passed(page).waitFor();
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("1016-T New namespace: a form changed and changed back is not the form checked (P7): no pass shows and Submit stays off until a new Check, which asks cmapi again", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    try {
      await newTab(page);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      const why = page.getByLabel("Justification");
      await why.fill("Another reason");
      await panel(page).getByText(CHANGED).waitFor();
      await why.fill(WHY);
      await page.waitForTimeout(300);
      assert.ok((await statusText(page)).endsWith(CHANGED), "the form changed since the last check");
      assert.equal(await passed(page).count(), 0, "the pass of the form before is not shown");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      assert.equal(dryRuns().length, 1, "a change sends nothing");
      await checkButton(page).click();
      await waitFor(page, () => dryRuns().length === 2, "the new Check asks cmapi again");
      await passed(page).waitFor();
      assert.deepEqual(dryRuns()[1].body, dryRuns()[0].body);
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("1016-U New namespace: a Check that the form left while it waited for its ranking plans nothing: no dry run of the form left, and the next Check's pass stands", async () => {
    const east = { ...CRC_CLUSTER, clusterId: "EAST", labels: { ...CRC_CLUSTER.labels, region: "east" } };
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479, clusters: [CRC_CLUSTER, east] });
    let release = () => {};
    try {
      await page.clock.install();
      await newTab(page);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      await page.getByLabel("Justification").fill("Reason B");
      // The ranking of Any region is older than its 60 s: Check asks it again, and the stand-in holds that ranking.
      await page.clock.fastForward("01:01");
      const isAnyRank = (c) => c.method === "POST" && c.path === "/api/v1/capacity:place" && c.query.dryRun === "true" && !c.body?.constraints?.region;
      const ranks = () => api.state.seen.filter(isAnyRank).length;
      const before = ranks();
      release = holdCalls(isAnyRank);
      await checkButton(page).click();
      await waitFor(page, () => ranks() === before + 1, "the Check asks its ranking");
      await panel(page).getByText("Checking with cmapi…").waitFor();
      // The form changes while that Check waits. The ranking shown moves to region east, and the page lets go of the ranking of
      // Any region: Query answers that Check with the ranking it had (a cancel that reverts), so it resumes now, on a form left.
      const isEastRank = (c) => c.method === "POST" && c.path === "/api/v1/capacity:place" && c.query.dryRun === "true" && c.body?.constraints?.region === "east";
      await page.locator("#ns-region").selectOption("east");
      await waitFor(page, () => api.state.seen.some(isEastRank), "the ranking shown moves to region east");
      await page.waitForTimeout(300);
      assert.deepEqual(plansMade(), [["CRC", "abc-payments-dev", WHY]], "the Check that the form left sends no dry run");
      assert.equal(await statusText(page).then((t) => t.endsWith(CHANGED)), true, "and the status says the form changed");
      // The next Check ranks region east and passes on EAST.
      await checkButton(page).click();
      await waitFor(page, () => plansMade().some(([cluster]) => cluster === "EAST"), "the next Check plans EAST");
      await passed(page).waitFor();
      // The stand-in answers the held ranking; the page let go of it when the ranking shown moved to region east.
      release();
      await page.waitForTimeout(500);
      assert.deepEqual(plansMade(), [["CRC", "abc-payments-dev", WHY], ["EAST", "abc-payments-dev", "Reason B"]], "no dry run of the form that was left");
      assert.equal(await passed(page).count(), 1, "the next Check's pass stands");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      assert.deepEqual(errors, []);
    } finally { release(); await context.close(); }
  });

  await check("1016-H New namespace: a Check held offline is ended by a change of the form: changed back, the form says it changed, not that a check waits, and online again the ended Check sends nothing", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    try {
      await page.clock.install();
      await newTab(page);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      const isRank = (c) => c.method === "POST" && c.path === "/api/v1/capacity:place" && c.query.dryRun === "true";
      const ranks = () => api.state.seen.filter(isRank).length;
      const ranked = ranks();
      // The ranking is older than its 60 s, and the browser offline: the Check waits for its ranking.
      await page.clock.fastForward("01:01");
      await goOffline(page);
      await checkButton(page).click();
      await panel(page).getByText(HELD_CHECK).waitFor();
      const why = page.getByLabel("Justification");
      await why.fill("Another reason");
      await panel(page).getByText(CHANGED).waitFor();
      await why.fill(WHY);
      await page.waitForTimeout(300);
      assert.ok((await statusText(page)).endsWith(CHANGED), "the form came back, and its Check was ended by the change");
      assert.equal(await panel(page).getByText(HELD_CHECK).count(), 0);
      assert.equal(await passed(page).count(), 0);
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      // Online again the ranking that the preview shows is sent; the Check that the change ended plans nothing.
      await goOnline(page);
      await waitFor(page, () => ranks() === ranked + 1, "online again, the held ranking is sent");
      await page.waitForTimeout(500);
      assert.equal(dryRuns().length, 1, "the ended Check sends no dry run");
      assert.ok((await statusText(page)).endsWith(CHANGED));
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      // A new Check of the form plans it.
      await checkButton(page).click();
      await waitFor(page, () => dryRuns().length === 2, "the new Check asks cmapi");
      await passed(page).waitFor();
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  // Review 2 of PR #1032 (Codex gpt-6.2-astra; reproduced and fixed by Opus 5.5): a Check is its own request from its first
  // answer on, a Check that plans nothing or that a change ended leaves no plan, and the form's stamp is its raw inputs.
  await check("1016-J New namespace: a Check pressed again before the first answer is its own: offline it waits for a connection with Submit off, the first answer is no pass for it, and online again it is sent (H1)", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    let release = () => {};
    try {
      await newTab(page);
      await fill479(page);
      release = holdCalls((c) => c.method === "POST" && c.path === "/api/v1/clusters/CRC/namespaces" && c.query.dryRun === "true");
      await checkButton(page).click();
      await waitFor(page, () => dryRuns().length === 1, "the first dry run reaches cmapi");
      await goOffline(page);
      await checkButton(page).click();
      await panel(page).getByText(HELD_CHECK).waitFor();
      release();
      await page.waitForTimeout(500);
      assert.equal(await passed(page).count(), 0, "the first answer is not this Check's");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      assert.equal(await panel(page).getByText(HELD_CHECK).count(), 1, "the Check still waits for a connection");
      await goOnline(page);
      await passed(page).waitFor();
      assert.equal(dryRuns().length, 2, "online again, the Check that waited is sent");
      assert.deepEqual(errors, []);
    } finally { release(); await context.close(); }
  });

  await check("1016-B New namespace: a Check that ranks no cluster leaves no plan: a ranking that comes back later does not bring the pass before back (M3)", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    try {
      await page.clock.install();
      await newTab(page);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      rankFirst();
      await page.clock.fastForward("01:01");
      await checkButton(page).click();
      await panel(page).getByText("No cluster is ranked for this request yet. The Placement preview says why.").waitFor();
      // Capacity comes back: the preview, older than its 60 s, is ranked again when the browser is online again.
      rankFirst("CRC");
      await page.clock.fastForward("01:01");
      await goOffline(page);
      await goOnline(page);
      await placementCard(page).getByText(/Submitting reserves CRC/).waitFor();
      await page.waitForTimeout(300);
      assert.equal(dryRuns().length, 1, "no dry run since the first Check");
      assert.equal(await passed(page).count(), 0, "the pass of the Check before the one that ranked nothing is not shown");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("1016-F New namespace: a dry run held offline is ended by a change of the form: online again it is not sent (M4)", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    try {
      await newTab(page);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      // The ranking is fresh, so the Check goes on to its dry run, which waits for a connection.
      await goOffline(page);
      await checkButton(page).click();
      await panel(page).getByText(HELD_CHECK).waitFor();
      await page.getByLabel("Justification").fill("Another reason");
      await panel(page).getByText(CHANGED).waitFor();
      await goOnline(page);
      await page.waitForTimeout(800);
      assert.equal(dryRuns().length, 1, "the dry run of the form left is not sent");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.equal(dryRuns().length, 2);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("1016-I New namespace: with an optional name end copied from the cluster, a middle emptied and typed again is a change of the form: Submit stays off until a new Check (M5)", async () => {
    const keys = structuredClone(KEYS_479);
    delete keys.labels.properties["company.net/mnemonic"]["x-cmapi-namespace-prefix"];
    keys.labels.properties["company.net/app-environment"]["x-cmapi-derived-from"] = "cluster";
    keys.labels.required = keys.labels.required.filter((k) => k !== "company.net/app-environment");
    const { context, page, errors } = await fresh({ metadataKeys: keys, clusters: [{ ...CRC_CLUSTER, clusterId: "dev-a" }] });
    try {
      await newTab(page);
      await page.getByLabel("Mnemonic (required)").fill("abc");
      await page.getByLabel("Line of business (required)").fill("amgsst");
      await page.getByLabel("Critical level (required)").selectOption("1");
      await page.getByLabel("Team DL (required)").fill("payments-team@company.net");
      await page.getByLabel("Justification").fill(WHY);
      await placementCard(page).getByText(/Submitting reserves dev-a/).waitFor();
      const middle = page.locator("#ns-name");
      await middle.fill("abc-dev");
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.deepEqual(plansMade(), [["dev-a", "abc-dev-dev-a", WHY]]);
      await middle.fill("");
      await page.waitForTimeout(200);
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      await middle.fill("abc-dev");
      await page.waitForTimeout(300);
      assert.equal(await passed(page).count(), 0, "the pass of the form before is not shown");
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), "true");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("1016-O New namespace: the calendar day turning is no change of a form with no expiry date: a Check that waits for its ranking then plans (M8)", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    let release = () => {};
    try {
      await page.clock.install();
      await newTab(page);
      await fill479(page);
      await checkButton(page).click();
      await passed(page).waitFor();
      await page.clock.fastForward("01:01");
      const isRank = (c) => c.method === "POST" && c.path === "/api/v1/capacity:place" && c.query.dryRun === "true";
      const before = api.state.seen.filter(isRank).length;
      release = holdCalls(isRank);
      await checkButton(page).click();
      await waitFor(page, () => api.state.seen.filter(isRank).length > before, "the ranking is held");
      // The next day for the form's calendar (new Date()), not for Query's clock (Date.now()).
      await page.evaluate(() => {
        const ClockDate = Date;
        window.Date = new Proxy(ClockDate, {
          construct(target, args, newTarget) { return Reflect.construct(target, args.length ? args : [ClockDate.now() + 864e5], newTarget); }
        });
      });
      await extraToggle(page).click();   // a render on the new day
      release();
      await waitFor(page, () => dryRuns().length === 2, "the Check plans on the next day");
      await passed(page).waitFor();
      assert.equal(await submitButton(page).getAttribute("aria-disabled"), null);
      assert.deepEqual(errors, []);
    } finally { release(); await context.close(); }
  });

  await check("1016-Z New namespace: the form's own checks of a Check that a change ended do not replace the checks of the form now (L7)", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    try {
      // The pattern worker's answers go through this, so one check of a pattern can be held.
      await page.addInitScript(() => {
        const Real = window.Worker;
        window.__held = null;
        window.Worker = class extends Real {
          addEventListener(type, fn, options) {
            if (type !== "message") return super.addEventListener(type, fn, options);
            const wrapped = (e) => (window.__held ? window.__held.push(() => fn(e)) : fn(e));
            (this.__wrapped ??= new Map()).set(fn, wrapped);
            return super.addEventListener(type, wrapped, options);
          }
          removeEventListener(type, fn, options) { return super.removeEventListener(type, this.__wrapped?.get(fn) ?? fn, options); }
        };
      });
      await newTab(page);
      await fill479(page);
      const dl = page.getByLabel("Team DL (required)");
      await dl.fill("not-an-address");
      await page.getByLabel("Cost center (optional)").fill("cc-1234");
      await page.getByLabel("App (optional)").fill("pay-app");
      await page.waitForTimeout(500);
      // Form A: a mnemonic not checked before, and Check at once. Its first pattern check waits in the worker.
      await page.evaluate(() => { window.__held = []; });
      await page.getByLabel("Mnemonic (required)").fill("abcd");
      await checkButton(page).click();
      await page.waitForFunction(() => window.__held.length > 0);
      // Form B: two fewer values to check. Its own checks run after A's first one, and end before A's.
      await page.getByLabel("Cost center (optional)").fill("");
      await page.getByLabel("App (optional)").fill("");
      await page.waitForTimeout(300);
      await page.evaluate(() => { const held = window.__held; window.__held = null; for (const go of held) go(); });
      await page.waitForTimeout(1000);
      assert.equal(await dl.getAttribute("aria-invalid"), "true", "the form now still shows its own problem");
      assert.equal(dryRuns().length, 0);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("506-02 a required default copied from a key that cmapi fills in is filled, and the check runs", async () => {
    const keys = structuredClone(KEYS_479);
    keys.labels.properties["cmapi.net/team"]["x-cmapi-default-from"] = "company.net/app-environment";
    const { context, page, errors } = await fresh({ metadataKeys: keys });
    try {
      await newTab(page);
      await fill479(page);
      assert.equal(await page.getByLabel("Team (required)").inputValue(), "dev", "the cluster's environment, as cmapi fills it");
      await checkButton(page).click();
      await passed(page).waitFor();
      assert.equal("cmapi.net/team" in dryRuns().at(-1).body.labels, false, "unedited: cmapi fills it in");
      assert.match(await statusText(page), /cmapi\.net\/team = dev default from company\.net\/app-environment/);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("506-04 a refusal of an extra row, of the name or of the date shows on that control (P8)", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    expectedStatus = [409, 422];
    try {
      await newTab(page);
      await fill479(page);
      await extraToggle(page).click();
      await page.getByRole("button", { name: "+ Add annotation" }).click();
      const key = page.getByLabel("Key of additional annotation 1");
      await key.fill("runbook");
      await extraToggle(page).click();
      api.state.answers.push(refusedWith([{ code: "reserved_key", key: "runbook" }]));
      await checkButton(page).click();
      await panel(page).getByText("The check failed: policy-violation").waitFor();
      assert.equal(await extraToggle(page).getAttribute("aria-expanded"), "true", "the refused row's section opens");
      await waitError(key, /^reserved_key/);
      await panel(page).getByRole("button", { name: "runbook: reserved_key" }).click();
      await page.waitForFunction(() => document.activeElement?.id.endsWith("-key"));
      await page.getByRole("button", { name: "Remove additional annotation 1" }).click();
      const exists = SAMPLES.problems["namespace-exists"].response.body;
      api.state.answers.push({ route: "POST /api/v1/clusters/CRC/namespaces", status: 409, body: exists });
      await checkButton(page).click();
      await panel(page).getByText("The check failed: namespace-exists").waitFor();
      await waitError(page.getByLabel("Namespace", { exact: true }), new RegExp(`^${exists.detail}`));
      await page.getByLabel("Expires (optional)").fill(isoAfter(3));
      api.state.answers.push({ route: "POST /api/v1/clusters/CRC/namespaces", status: 422,
        body: { type: "https://cmapi.ephico2real.com/problems/expiration-in-past", title: "expiration in past", status: 422, code: "expiration-in-past", detail: "The expiry must be after today" } });
      await checkButton(page).click();
      await panel(page).getByText("The check failed: expiration-in-past").waitFor();
      assert.match(await page.locator("#ns-exp-refused").innerText(), /^The expiry must be after today/);
      assert.equal(await page.getByLabel("Expires (optional)").getAttribute("aria-invalid"), "true");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("506-11 a region picked in one environment does not hide the clusters of another", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    try {
      api.state.clusters = [...api.state.clusters, { ...RND_CLUSTER, labels: { ...RND_CLUSTER.labels, region: "rnd-only" } }];
      api.state.tiers = TIERS_RND;
      await newTab(page);
      await page.getByLabel("Region").selectOption("rnd-only");
      await panel(page).getByRole("group", { name: "Environment" }).getByRole("button", { name: "dev" }).click();
      await waitValue(page.getByLabel("Region"), "any");
      assert.equal(await page.getByLabel("Region").inputValue(), "any");
      assert.equal(await checkButton(page).isEnabled(), true);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("506-12 a day that the month lacks (2099-02-30) is not a date: the picker says so on the field", async () => {
    const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
    try {
      await newTab(page);
      const date = page.getByLabel("Expires (optional)");
      const pickerError = panel(page).locator(".pf-v6-c-date-picker__helper-text");
      await date.fill("2099-02-30");
      await date.press("Tab");
      await pickerError.getByText("Enter a date as YYYY-MM-DD.").waitFor();
      assert.equal(await date.getAttribute("aria-invalid"), "true");
      await date.fill("2099-03-02");
      await date.press("Tab");
      await pickerError.waitFor({ state: "detached" });
      assert.equal(await pickerError.count(), 0, "a real day: no error");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  const ola = SAMPLES.operations.requests_list_requests.response.body.items[0];
  const second = { ...ola, requestId: "req-20261115-2002", namespace: "ledger-dev" };
  const cardOf = (page, id) => panel(page).locator(".pf-v6-l-grid").filter({ has: page.getByRole("heading", { name: new RegExp(`^${id} ·`) }) });

  await check("10 Approvals: the requests waiting for me; Approve records one approval; Reject needs a reason; Open at current step", async () => {
    const { context, page, errors } = await fresh({ user: "approver", items: [ola, second] });
    await open(page, "#approvals");
    await cardOf(page, ola.requestId).waitFor();
    assert.deepEqual(calls("/api/v1/requests").map((c) => c.query).sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b))),
      [{ decidedSince: "7d", limit: "10" }, { status: "pending_approval", approver: "me", limit: "25" }],
      "the pending requests that need my groups, and the decisions of the last week (#304)");
    const head = () => panel(page).locator(".pf-v6-c-label").first().innerText();
    assert.equal(await head(), "2 waiting for you");
    const card = cardOf(page, ola.requestId);
    const text = (await card.innerText()).replace(/\s+/g, " ");
    assert.ok(text.startsWith(`0 of 1 approvals ${ola.requestId} · ${ola.namespace} on ${ola.clusterId} update · requested by ola@ephico2real.com · `), text);
    assert.match(text, new RegExp(`Why it needs approval ${ola.approval.reasons.join(" ").replace(/[+()>]/g, "\\$&")}`));
    assert.match(text, /Your eligibility ✓ Role cmapi-approver Keycloak token ✓ Not the requester requested by ola Approvals so far Required 1 from approver-platform So far none/);

    await card.getByRole("button", { name: "Approve" }).click();
    const done = card.locator(".pf-v6-c-alert").filter({ hasText: "Approved · 1 of 1" });
    await done.waitFor();
    assert.match(await done.innerText(), /The request is approved\. The worker opens the bot PR now; it merges when CI and the cmapi check pass, and Argo CD applies it\./);
    assert.match(await card.locator(".pf-v6-c-label").first().getAttribute("class"), /pf-m-success/);
    assert.equal(await card.locator(".pf-v6-c-label").first().innerText(), "1 of 1 approvals");
    assert.equal(await card.getByRole("button", { name: "Approve" }).count(), 0, "a decided request has no more actions");
    assert.equal(await head(), "1 waiting for you");
    assert.deepEqual(api.state.seen.filter((c) => c.method === "POST").map((c) => c.path), [`/api/v1/requests/${ola.requestId}:approve`]);

    const other = cardOf(page, second.requestId);
    await other.getByRole("button", { name: "Reject" }).click();
    const reason = other.getByLabel("Why are you rejecting it? (required, sent to the requester)");
    await reason.waitFor();
    assert.match(await other.innerText(), /A reason is required before the request can be rejected\./);
    await other.getByRole("button", { name: "Confirm reject" }).click();
    assert.equal(api.state.seen.filter((c) => c.path.endsWith(":reject")).length, 0, "no reason, no call");
    await reason.fill("Use the medium tier");
    await other.getByRole("button", { name: "Confirm reject" }).click();
    const rejected = other.locator(".pf-v6-c-alert").filter({ hasText: "Rejected" });
    await rejected.waitFor();
    assert.match(await rejected.innerText(), /The requester sees your reason: “Use the medium tier”\. Nothing was written to Git, and any reservation is released\./);
    assert.deepEqual(api.state.seen.filter((c) => c.path.endsWith(":reject")).map((c) => c.body), [{ comment: "Use the medium tier" }]);
    assert.equal(await head(), "nothing waiting for you");

    await other.getByRole("button", { name: "Open at current step" }).click();
    await banner(page).waitFor();
    assert.equal(new URL(page.url()).hash, `#workflow?request=${second.requestId}`);
    assert.match(await banner(page).innerText(), new RegExp(`${second.requestId} finished at step 2 of 2: ${LABEL.rejected}\\.`));
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("236 a malformed address falls back to the first permitted tab; the tab alone and the instance then the tab still open it", async () => {
    // Codex's review of PR #1001: the last segment of any path selected its tab. Only "#<tab>" and "#<instance>/<tab>" name one.
    const { context, page, errors } = await fresh({ user: "approver", items: [ola] });
    try {
      for (const hash of ["#", "#unknown", "#one/two/approvals", "#/approvals", "#//evil.example/approvals", "#one%2Ftwo/approvals", "#one%2Fapprovals"]) {
        await open(page, "#approvals");
        await page.getByRole("tab", { name: "Approvals", selected: true }).waitFor();
        await page.evaluate((value) => { location.hash = value; }, hash);
        await page.getByRole("tab", { name: "Workflow", selected: true }).waitFor();
      }
      for (const hash of ["#approvals", `#${CONFIG.instance}/approvals`]) {
        await open(page, "#workflow");
        await page.evaluate((value) => { location.hash = value; }, hash);
        await page.getByRole("tab", { name: "Approvals", selected: true }).waitFor();
      }
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("236 a linked request beyond the first page of approvals is found through the same approver=me filter and takes the focus", async () => {
    // Codex's review of PR #1001: the tab reads 25 requests, so the 26th had no card to open.
    const firstPage = Array.from({ length: 25 }, (_, i) => ({ ...ola, requestId: `req-20261115-${3000 + i}` }));
    const { context, page, errors } = await fresh({ user: "approver", items: [...firstPage, second] });
    try {
      await open(page, `#${CONFIG.instance}/approvals?request=${second.requestId}`);
      await page.waitForFunction((rid) => document.activeElement?.id === `approval-${rid}`, second.requestId);
      assert.deepEqual(calls("/api/v1/requests").map((c) => c.query).filter((q) => q.q),
        [{ status: "pending_approval", approver: "me", q: second.requestId }], "one lookup, under the first page's filter");
      assert.deepEqual(api.state.seen.filter((c) => c.method !== "GET"), [], "the link opens the request and writes nothing");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("236 an emailed link opens its request through the sign-in: the instance first, then the tab; the request's Approvals card takes the focus, the link reaches no server, and the decision link opens the request's Workflow", async () => {
    // The two links of cmapi/src/cmapi/core/channels.py, EmailChannel: the instance first, then the tab and the request.
    const id = "1764892800.0123456789abcdef01234567";
    const pendingLink = `#${CONFIG.instance}/approvals?request=${second.requestId}&link=${id}`;
    let { context, page, errors } = await fresh({ user: "approver", items: [ola, second], width: 390 });
    await page.goto(portal.page + pendingLink);
    const card = cardOf(page, second.requestId);
    await card.waitFor();
    assert.equal(issuer.state.seen.filter((s) => s.what === "auth").length, 1, "a new browser signs in first");
    assert.equal(await page.evaluate(() => location.hash), pendingLink, "the sign-in brought the person back to the link");
    assert.equal(await page.getByRole("tab", { selected: true }).innerText(), "Approvals");
    await page.waitForFunction((rid) => document.activeElement?.id === `approval-${rid}`, second.requestId);
    assert.equal(await page.evaluate(() => document.activeElement.tabIndex), -1, "the card takes the focus, and stays out of the Tab order");
    assert.ok(await card.locator(".pf-v6-c-card").first().evaluate((el) => {
      const box = el.getBoundingClientRect();
      return box.top >= 0 && box.top < innerHeight;
    }), "the request's card is scrolled into view at phone width, under the first card");
    assert.equal(await cardOf(page, ola.requestId).locator(".pf-v6-c-card").first().getAttribute("tabindex"), null, "only the linked card is focusable");
    await page.screenshot({ path: join(out, "236-emailed-link-approvals-390.png") });
    // The fragment never leaves the browser, and the link is no credential: every call is the person's own, and none is a write.
    assert.ok(api.state.seen.every((c) => c.user === "cmapi.approver" && !JSON.stringify(c).includes(id)), JSON.stringify(api.state.seen));
    assert.deepEqual(api.state.seen.filter((c) => c.method !== "GET"), []);
    await card.getByRole("button", { name: "Approve" }).click();
    await card.locator(".pf-v6-c-alert").filter({ hasText: "Approved · 1 of 1" }).waitFor();
    assert.deepEqual(api.state.seen.filter((c) => c.method === "POST").map((c) => [c.path, c.user]), [[`/api/v1/requests/${second.requestId}:approve`, "cmapi.approver"]]);
    assert.deepEqual(errors, []);
    await context.close();

    ({ context, page, errors } = await fresh({ user: "requester", items: [ola, second] }));
    const decisionLink = `#${CONFIG.instance}/workflow?request=${second.requestId}`;
    await page.goto(portal.page + decisionLink);
    await banner(page).waitFor();
    assert.equal(await page.evaluate(() => location.hash), decisionLink);
    assert.equal(await page.getByRole("tab", { selected: true }).innerText(), "Workflow");
    assert.match(await banner(page).innerText(), new RegExp(`${second.requestId} (is at|finished at) step `));
    await page.screenshot({ path: join(out, "236-emailed-decision-link-workflow-1440.png") });
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("10 Approvals: Recently decided is GET /api/v1/requests?decidedSince=7d, newest decision first, in the mockup's form (#304)", async () => {
    const at = (hours) => new Date(Date.now() - hours * 3600e3).toISOString();
    const decision = (event, by, hours) => ({ at: at(hours), by, event, note: "", status: event === "rejected" ? "rejected" : "approved" });
    const auto = { ...requestWith(ola, { requestId: "req-20261202-0001", namespace: "payments-rnd", status: "pr_open", events: [decision("plan_auto_approved", "ola", 30)],
      pr: { number: 413, url: "https://git.test/pulls/413", branch: "cmapi/CRC/req-20261202-0001", head: "0a1b2c3d" } }),
      action: "create", approval: { ...ola.approval, auto: "auto:baseline-rnd-namespace", approvals: [] } };
    const byYou = { ...requestWith(ola, { requestId: "req-20261202-0002", namespace: "ledger-dev", status: "synced", events: [decision("approved", USERS.approver.username, 2)] }),
      action: "update", approval: { ...ola.approval, auto: null, approvals: [{ username: USERS.approver.username, sub: USERS.approver.sub, at: at(2), comment: "", relayedBy: null }] } };
    const rejected = { ...requestWith(ola, { requestId: "req-20261202-0003", namespace: "orders-dev", status: "rejected", events: [decision("rejected", "amy", 5)] }),
      action: "create", approval: { ...ola.approval, auto: null, approvals: [] } };
    const noneNeeded = { ...requestWith(ola, { requestId: "req-20261202-0004", namespace: "notes-dev", status: "approved", events: [decision("plan_auto_approved", "ola", 40)] }),
      action: "update", approval: { ...ola.approval, auto: "none-required", approvals: [] } };
    const { context, page, errors } = await fresh({ user: "approver", items: [], decided: [auto, rejected, byYou, noneNeeded] });
    await open(page, "#approvals");
    const card = panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: "Recently decided" }) });
    await card.getByText(byYou.requestId).waitFor();
    assert.equal((await card.innerText()).replace(/\s+/g, " "), "Recently decided "
      + `${byYou.requestId} ledger-dev update · approved by you · synced `
      + `${rejected.requestId} orders-dev create · rejected by amy `
      + `${auto.requestId} payments-rnd create · auto: baseline-rnd-namespace · bot PR #413 in CI `
      + `${noneNeeded.requestId} notes-dev update · no approval needed · the bot PR opens next`);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("10 Approvals: the API refuses a self-approval and the page shows it; empty, 403 and 5xx", async () => {
    {
      // The requester, here with the approver role, approves their own request where the rule allows no self-approval.
      USERS.owner = { ...USERS.requester, role: "cmapi-approver", groups: USERS.approver.groups };
      const own = { ...ola, approval: { ...ola.approval, selfApproval: false } };
      const { context, page, errors } = await fresh({ user: "owner", items: [own] });
      expectedStatus = [409];
      await open(page, "#approvals");
      const card = cardOf(page, own.requestId);
      await card.waitFor();
      assert.match((await card.innerText()).replace(/\s+/g, " "), /✕ Not the requester you opened this request/);
      await card.getByRole("button", { name: "Approve" }).click();
      const refused = card.locator(".pf-v6-c-alert").filter({ hasText: "Refused: self-approval" });
      await refused.waitFor();
      assert.match(await refused.innerText(), /Requesters cannot approve their own request here/);
      assert.equal(api.state.items[0].status, "pending_approval", "nothing was recorded");
      assert.equal(await card.getByRole("button", { name: "Approve" }).count(), 1, "the request still waits");
      assert.deepEqual(errors, []);
      await context.close();
      delete USERS.owner;
    }
    {
      const { context, page, errors } = await fresh({ user: "approver", items: [] });
      await open(page, "#approvals");
      await panel(page).getByRole("heading", { name: "Nothing waiting for you" }).waitFor();
      assert.match(await panel(page).innerText(), /Small and medium rnd and dev namespaces are auto-approved by baseline-rnd-namespace, and expired namespaces by expired-namespace\. Anything else waits here\./);
      assert.equal(await panel(page).locator(".pf-v6-c-label").first().innerText(), "nothing waiting for you");
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ user: "approver", mode: "forbidden" });
      expectedStatus = [403];
      await open(page, "#approvals");
      await panel(page).getByRole("heading", { name: "You do not have permission to see approvals." }).waitFor();
      assert.equal(await panel(page).getByRole("button").count(), 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ user: "approver", mode: "error500", items: [ola] });
      expectedStatus = [500];
      await open(page, "#approvals");
      const alert = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "The approvals did not load." });
      await alert.waitFor();
      api.state.mode = "ok";
      await alert.getByRole("button", { name: "Try again" }).click();
      await cardOf(page, ola.requestId).waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("R3 a double click on Submit, Approve or Confirm reject sends one write", async () => {
    const counts = {};
    {
      const { context, page, errors } = await fresh();
      await newTab(page);
      await fillForm(page);
      await checkButton(page).click();
      await panel(page).locator(".pf-v6-c-alert").filter({ hasText: PASSED }).waitFor();
      api.state.delayMs = 300;
      await panel(page).getByRole("button", { name: "Submit request" }).dblclick();
      await banner(page).waitFor();
      counts.submit = posts().filter((c) => c.query.dryRun !== "true").length;
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ user: "approver", items: [ola, second] });
      expectedStatus = [409];
      await open(page, "#approvals");
      const card = cardOf(page, ola.requestId);
      await card.waitFor();
      api.state.delayMs = 300;
      await card.getByRole("button", { name: "Approve" }).dblclick();
      await card.locator(".pf-v6-c-alert").filter({ hasText: "Approved · 1 of 1" }).waitFor();
      await page.waitForTimeout(800);
      counts.approve = api.state.seen.filter((c) => c.path.endsWith(":approve")).length;
      counts.approveRefusalShown = await card.locator(".pf-v6-c-alert").filter({ hasText: "Refused" }).count();
      const other = cardOf(page, second.requestId);
      await other.getByRole("button", { name: "Reject" }).click();
      await other.getByLabel("Why are you rejecting it? (required, sent to the requester)").fill("Use the medium tier");
      await other.getByRole("button", { name: "Confirm reject" }).dblclick();
      await other.locator(".pf-v6-c-alert").filter({ hasText: "Rejected" }).first().waitFor();
      await page.waitForTimeout(800);
      counts.reject = api.state.seen.filter((c) => c.path.endsWith(":reject")).length;
      counts.rejectRefusalShown = await other.locator(".pf-v6-c-alert").filter({ hasText: "Refused" }).count();
      assert.deepEqual(errors, []);
      await context.close();
    }
    console.log(`  writes on a double click: ${JSON.stringify(counts)}`);
    assert.deepEqual(counts, { submit: 1, approve: 1, approveRefusalShown: 0, reject: 1, rejectRefusalShown: 0 }, "one write for each double click, and no refusal of the second beside the decision");
  });

  await check("R4 Approvals: the eligibility's requester check compares the sub, as the API does (docs/14), not the username", async () => {
    // The requester of the recorded request (sub-ola, "ola") signs in after a rename in Keycloak: a new username, the same sub.
    USERS.renamed = { ...USERS.requester, username: "ola.renamed", role: "cmapi-approver", groups: USERS.approver.groups };
    const own = { ...ola, approval: { ...ola.approval, selfApproval: false } };
    const { context, page, errors } = await fresh({ user: "renamed", items: [own] });
    expectedStatus = [409];
    try {
      await open(page, "#approvals");
      const card = cardOf(page, own.requestId);
      await card.waitFor();
      assert.match((await card.innerText()).replace(/\s+/g, " "), /✕ Not the requester you opened this request/, "the same sub is the requester, whatever the username");
      await card.getByRole("button", { name: "Approve" }).click();
      await card.locator(".pf-v6-c-alert").filter({ hasText: "Refused: self-approval" }).waitFor();
      assert.deepEqual(errors, []);
    } finally {
      await context.close();
      delete USERS.renamed;
    }
  });

  // The text of one tab's block of the mockup: each tag out, each {{hole}} a break, and its placeholders and aria-labels.
  // A region marked data-proposed is mockup only, not built (#879), so it is left out here as in tests/parity.test.mjs.
  // `cut` leaves out a part that has a comparison of its own, from its first text to the end of its last (the Service accounts card).
  const mockupBlock = (from, to, cut = null) => {
    const mockup = withoutProposed(readFileSync(join(app, "..", "mockups", "portal", "Main.dc.html"), "utf8"));
    let block = mockup.slice(mockup.indexOf(`<sc-if value="{{${from}}}"`), mockup.indexOf(`<sc-if value="{{${to}}}"`));
    if (cut) block = block.slice(0, block.indexOf(cut[0])) + block.slice(block.indexOf(cut[1]) + cut[1].length);
    const attrs = [...block.matchAll(/(?:placeholder|aria-label)="([^"{]+)"/g)].map((m) => m[1]);
    const texts = block.replace(/<[^>]+>/g, "\n").split(/\n|\{\{[^}]+\}\}/).map((t) => t.replace(/\s+/g, " ").trim()).filter(Boolean);
    return [...new Set([...texts, ...attrs])];
  };
  // The tab's text, and the text of each open list that one of its comboboxes controls: the list is in document.body, outside
  // the tab panel, so that no card clips it (#535), and its menu holds it with any footer.
  // `within` reads one part of the tab, and `without` leaves one out: the Service accounts card has a comparison of its own.
  const shownText = (page, within = null, without = null) => (within ? page.locator(within) : panel(page)).evaluate((tab, without) => {
    const lists = [...tab.querySelectorAll("[role=combobox][aria-controls]")].map((box) => document.getElementById(box.getAttribute("aria-controls")))
      .filter((list) => list && !tab.contains(list)).map((list) => list.closest(".pf-v6-c-menu") ?? list);
    const found = [];
    const kept = (el) => !without || !el.closest(without);
    for (const root of [tab, ...lists]) {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) if (walker.currentNode.nodeValue.trim() && kept(walker.currentNode.parentElement)) found.push(walker.currentNode.nodeValue.replace(/\s+/g, " ").trim());
      root.querySelectorAll("[placeholder]").forEach((el) => kept(el) && found.push(el.getAttribute("placeholder")));
      root.querySelectorAll("[aria-label]").forEach((el) => kept(el) && found.push(el.getAttribute("aria-label")));
      root.querySelectorAll("input, textarea, select").forEach((el) => kept(el) && el.value && found.push(el.value));
    }
    return found;
  }, without);
  /** Both directions: each string of the mockup's block is shown (but those listed as mockup only), and each string shown is known. */
  function compare(tab, fromMockup, shown, known, patterns = []) {
    const squeeze = (text) => text.replace(/\s+/g, "");
    const all = squeeze(shown.join(" "));
    assert.deepEqual(fromMockup.filter((text) => !all.includes(squeeze(text))), [], `${tab}: each string of the mockup's tab is on the page`);
    const sorted = [...fromMockup, ...known].sort((x, y) => y.length - x.length);
    // A text that a pattern of the mockup's logic (or of the listed additions) matches whole is known.
    const invented = [...new Set(shown.filter((text) => !patterns.some((re) => re.test(text))).filter((text) => sorted.reduce((rest, k) => rest.split(k).join(""), text).replace(/[\s·→:;,.()]/g, "") !== ""))];
    assert.deepEqual(invented, [], `${tab}: no string that the mockup does not have`);
    return fromMockup.length;
  }
  // The approval cell in the mockup's form: "auto: <policy>", or "<rule> · <have> of <need>".
  const approvalOf = (r) => {
    if (r.approval.auto) return `auto: ${r.approval.auto.replace(/^auto:/, "")}`;
    const need = r.approval.slots.reduce((n, x) => n + x.count, 0), left = r.approval.remaining.reduce((n, x) => n + x.needed, 0);
    return `${r.approval.rule} · ${need - left} of ${need}`;
  };
  // PatternFly's own words for a screen reader.
  const LIBRARY = ["Info alert:", "Success alert:", "Danger alert:", "Warning alert:", "Reset", "Loading..."];

  await check("6 the Workflow, New namespace and Approvals tabs say what the mockup says, and add only what is listed", async () => {
    const counts = {};
    {
      // Workflow: the open request (applied) and the finished one (synced, with its PR), each at its current position and one step back.
      const done = { ...synced, requestId: "req-20261115-1003", namespace: "orders-dev" };
      const none = requestWith(synced, { requestId: "req-20261115-1004", namespace: "search-dev", status: "pending_approval", events: [], pr: null, mergeSha: null });
      const { context, page, errors } = await fresh({ items: [applied, done, none] });
      await open(page, `#workflow?request=${applied.requestId}`);
      await banner(page).waitFor();
      const shown = await shownText(page);
      await panel(page).getByRole("button", { name: "Back", exact: true }).click();
      shown.push(...await shownText(page));
      await panel(page).getByRole("group", { name: "Scenarios" }).getByRole("button", { name: new RegExp(done.requestId) }).click();
      await page.waitForFunction((id) => document.querySelector("[role=tabpanel]")?.innerText.includes(`${id} finished`), done.requestId);
      shown.push(...await shownText(page));
      await panel(page).getByRole("group", { name: "Scenarios" }).getByRole("button", { name: new RegExp(none.requestId) }).click();
      await panel(page).getByText("No events yet.").first().waitFor();
      shown.push(...await shownText(page));
      // #840: the Event names card, opened.
      await panel(page).getByRole("button", { name: /^Event names · what each one means/ }).click();
      await panel(page).locator("table[aria-label='Event names']").waitFor();
      shown.push(...await shownText(page));
      // The mockup's panels that the API has no data for, and its scenario playback words (MOCKUP-CONTRACT.md, "Workflow").
      const MOCKUP_ONLY = ["Capacity · cmapi-capacity", "Argo CD ·", "Not reached. The live objects below are unchanged.", "Wave", "Name", "Applied by",
        "Status", "Detail", "Systems involved", "+", "−",
        // The confirmation of an action (#150) is a Modal, outside the tab panel; checks 150-W, 150-V and 150-P read its words.
        "Close"];
      const fromMockup = mockupBlock("isWorkflow", "isNew").filter((t) => !MOCKUP_ONLY.includes(t));
      const data = [...[applied, done, none].flatMap((r) => [r.requestId, r.namespace, r.clusterId, r.instance, r.action, r.status, approvalOf(r)]),
        ...synced.events.flatMap((e) => [e.event, e.by, e.note, e.status, clock(e.at)]), `#${synced.pr.number}`, `${synced.pr.branch} → main`, ...Object.entries(synced.files).flat(),
        "merged", "open", "none", "applied", "synced", "pr_open", "approved"];
      // The mockup's words that its logic builds (Main.dc.html, workflow()): "Step N of M · lane", "N / M", the banner, Play.
      const FROM_LOGIC = [/^Step \d+ of \d+ · /, /^\d+ \/ \d+$/, /^req-\d{8}-\d{4} (is|finished) at step \d+ of \d+: /, /^\d+$/, /^\d+ min \d+ s$|^\d+ s$/];
      // The same logic's fixed words: its request card (reqHead, reqRows), its PR message and its play label.
      const LOGIC = ["No pull request yet. The worker opens one after the plan and approval are settled.", "Change request", "ID", "Instance", "Cluster", "Namespace",
        "Action", "Approval", "Pull request", "Lead time", "Play", "Pause", "—",
        // #150: ACT_DEFS' labels; #840: evNames.foot and every row of EVENT_LABELS.
        "Cancel", "Retry", "Revert", "Confirm prune", "Event names", // the labels of ACT_DEFS, and the Event names table's accessible name
        "Read from cmapi/src on main: RequestRepo.insert and .move write the state changes of core/lifecycle.py, and RequestRepo.event writes the notes. plan_failed is in the lifecycle table, and no code writes it.",
        ...EVENT_LABELS.flatMap((e) => [e.label, e.name, e.kind, e.note])];
      // #150: actionsFor()'s caption, as of the request now (MOCKUP-CONTRACT.md), and offerOf()'s reasons; #840: eventView()'s raw line.
      FROM_LOGIC.push(/^The request is [a-z_]+ now\. What [\w.]+ is offered, and why the rest is not:$/, /^event [a-z_-]+( · no label yet)?$/,
        /^(your request|as an operator|requests:retry in [a-z]+|opens a request that restores the folder|apply delivery: this call is the confirmation)$/,
        /^(only before an apply or a merge starts: |only a failed, merge_failed or sync_failed request\. |only a sync_failed request\. |only a delete awaiting its prune\. |only for a delete\.$|needs requests:[a-z]+ in [a-z]+\. The API answers 403 )/);
      counts.workflow = compare("Workflow", fromMockup, shown, [...data, ...LOGIC, ...LIBRARY], FROM_LOGIC);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // New namespace (#479): the mockup is mockups/portal/new-namespace-479.html, on an instance with the configuration of
      // design section 3.1 (KEYS_479). The form with the mockup's own values typed in, the additional keys open with a row
      // refused and then a row that passes, a date, the passing check, a change after it, and an environment with
      // expiration off.
      const { context, page, errors } = await fresh({ metadataKeys: KEYS_479 });
      const shown = [];
      try {
        await newTab(page);
        shown.push(...await shownText(page));
        await page.getByLabel("Mnemonic (required)").fill("abc");
        await page.getByLabel("Namespace", { exact: true }).fill("payments");
        await page.getByLabel("Line of business (required)").fill("amgsst");
        await page.getByLabel("Critical level (required)").selectOption("1");
        await page.getByLabel("Cost center (optional)").fill("cc-4410");
        await page.getByLabel("Team DL (required)").fill("payments-team@company.net");
        await page.getByLabel("Justification").fill("Payments service dev namespace");
        await panel(page).getByRole("group", { name: "Tier" }).getByRole("button", { name: /^small/ }).click();
        shown.push(...await shownText(page));
        await panel(page).getByRole("button", { name: /^Additional labels and annotations \(optional\)/ }).click();
        shown.push(...await shownText(page));
        await panel(page).getByRole("button", { name: "+ Add label" }).click();
        await page.getByLabel("Key of additional label 1").fill("cmapi.net/team");
        await panel(page).getByText("This key has its own field above.").waitFor();
        shown.push(...await shownText(page));
        await page.getByLabel("Key of additional label 1").fill("squad");
        await page.getByLabel("Value of additional label 1").fill("checkout");
        await page.getByLabel("Expires (optional)").fill(isoAfter(25));
        await panel(page).getByText(/^Expires on \d{4}-\d{2}-\d{2}, in 25 days\.$/).waitFor();
        shown.push(...await shownText(page));
        await checkButton(page).click();
        await panel(page).getByText(PASSED).waitFor();
        shown.push(...await shownText(page));
        await page.getByLabel("Justification").fill("Payments service dev namespace, for the settlement API");
        await panel(page).getByText("Changed since the last check. Press Check (dry run) again.").waitFor();
        shown.push(...await shownText(page));
        api.state.metadataKeys = { ...KEYS_479, "x-cmapi-expiration": { environments: { rnd: KEYS_479["x-cmapi-expiration"].environments.rnd, dev: { enabled: false } } } };
        await page.reload();
        await checkButton(page).waitFor();
        shown.push(...await shownText(page));
      } finally {
        api.state.metadataKeys = KEYS_479;
      }
      // The mockup's strings that the page does not show, each with its reason (MOCKUP-CONTRACT.md, "New namespace").
      const MOCKUP_ONLY = [
        // Its sample clusters, sizes and approval: the page shows the API's clusters and tiers, and the plan's approval.
        "KIND_CMAPI_TEST (rnd)", "OCP_PROD_1 (prod)", "small: cpu 4, memory 16Gi", "1 from approver-platform",
        // Its hints for keys whose words come from the instance's file (title, description, the rule in words).
        "A copy of the namespace name.", "The cluster's environment.", "Who owns it, for cost and notices. Filled from Mnemonic; you can change it.",
        "Your team's mnemonic, 3 or 4 lowercase letters. Every namespace name starts with it.", "0 to 6.", "Optional, like cc-1234.", "An address in company.net.",
        // A required mark: the page says "(required)" or "(optional)" in words (WCAG 2.2, 3.3.2); an empty optional select is "—".
        "*", "(none)", "▸",
        // Its group-contact placeholder: the answer has no example for that key.
        "abc-team@company.net",
        // Its expiry hint claims a delete request; x-cmapi-expiration does not say deleteAfterGrace, so the page says the grace only.
        "Notices to the team DL 14, 7 and 1 days before. It keeps running 7 days after the date, then a delete request is opened.",
        // Its extra-key hint names reserved prefixes; the answer names none where no allowed prefix meets one.
        "Allowed: no prefix, or *.company.net/. Not kubernetes.io/, openshift.io/ or a key that has its own field above.",
        // Its idle status is one sentence around a bold button name; the page says the same sentence whole.
        "Not checked yet. Press", "to ask cmapi whether this request passes."];
      const html = readFileSync(join(app, "..", "mockups", "portal", "new-namespace-479.html"), "utf8");
      const block = html.slice(html.indexOf("<h1>New namespace</h1>"), html.indexOf("</aside>"));
      const fromMockup = [...new Set([...block.replace(/<[^>]+>/g, "\n").split("\n").map((t) => t.replace(/\s+/g, " ").trim()).filter(Boolean),
        ...[...block.matchAll(/(?:placeholder|aria-label)="([^"]+)"/g)].map((m) => m[1])])].filter((t) => !MOCKUP_ONLY.includes(t));
      // The mockup's script says these in the states driven above (render(), invalidate(), the check's handler, drawRows(), keyError()).
      const SCRIPT = ["Changed since the last check. Press Check (dry run) again.", "The check passed (dry run, 200).", "cmapi will set:", "from the namespace",
        "from the environment", "from the request", "None. Add one only if you need it.", "This key has its own field above.", "1 label, 0 annotations", "1 of 50",
        "Not checked yet. Press Check (dry run) to ask cmapi whether this request passes.", "never (expiration off here)"];
      fromMockup.push(...SCRIPT);
      const plan = SAMPLES.operations["namespaces_create_namespace:dryRun"].response.body;
      const tiers = SAMPLES.operations.tiers_tiers.response.body.environments.dev.tiers.filter((t) => !t.custom);
      const rules = [KEYS_479.labels, KEYS_479.annotations].flatMap((map) => Object.entries(map.properties).filter(([, p]) => !p["x-cmapi-operator-only"])
        .map(([key, p]) => [key, p.title ?? key, `${p.title ?? key} (${(map.required ?? []).includes(key) ? "required" : "optional"})`, p.description, ...(p.examples ?? [])])).flat();
      const data = ["rnd", "dev", "CRC", "us-central", "any", "abc", "payments", "amgsst", "cc-4410", "checkout", "squad", "payments-team@company.net", "ola@ephico2real.com",
        "Non-production", "rnd, dev", ...tiers.map((t) => t.name), ...plan.approval.reasons, "prod portal", "staging portal", "qa, uat", "fits", "1", "true", "managed", "nonprod",
        "Payments service dev namespace, for the settlement API", "Prune=confirm,ServerSideApply=true", "(planned)", "ola", "e.g. value", "e.g. example.company.net/key",
        /^\d{4}-\d{2}-\d{2}$/, ...rules];
      // The portal's own words (MOCKUP-CONTRACT.md, "New namespace"): the environment, region and cluster of the API, the tier's
      // sizes, the plan's checks and approval, the key and words of each field from the answer, the name's length, the date's
      // rules from x-cmapi-expiration, the additional keys' rules from the answer, and the plan's own namespace.yaml.
      const ADDED = ["Environment", "Region", "Any region", "From clusters.yaml metadata.", "This is the Non-production portal: it serves rnd, dev only.",
        // The Placement preview (#303): the mockup's isNew card in Main.dc.html, from the API's ranking.
        "Placement preview", "Enter the team to rank this environment's clusters for it.", "Ranking the clusters…", ", placed",
        "Ranked clusters", "Excluded clusters",          // the two lists' accessible names
        "No cluster is ranked for this request yet. The Placement preview says why.",
        /^Ranked from this instance's stored snapshots, committed quota and active reservations; no Thanos call\. Submitting reserves [A-Z][A-Z0-9_]+ for 15 minutes\.$/,
        /^snapshot \d\d:\d\d · \d+ min old$/, /^cpu [\d.]+ → [\d.]+ cores · memory [\d.]+ → [\d.]+ Gi · p95 (not measured|[\d.]+)$/, /^\d+$/,
        "cmapi writes the tier's ResourceQuota and LimitRange (config/tiers.yaml) into the namespace folder.", "Leave empty for a team-wide namespace: abc-dev.", "Expires (optional)", "Open the calendar",
        "Requested by ola (ola@ephico2real.com), from your sign-in.", "Filled from Mnemonic; you can change it.", "Environment served", "Capacity", "fits on fresh data", "Expiry",
        "Approval", "Lands in Git", "Nothing is written yet.", "Check (dry run) asks cmapi which approval applies.", "Self-approval is allowed in dev.", "Key", "Value",
        "Not a reserved prefix, a key that cmapi sets, or a key that has its own field above.", "Allowed: no prefix, or *.company.net/.", "Notices to the team DL 14, 7 and 1 days before. It keeps running 7 days after the date.",
        "Expiration is turned off for this environment (expiration.yaml: enabled: false). The namespace is permanent.", "YYYY-MM-DD", "Key of additional label 1", "Value of additional label 1",
        "Remove additional label 1", "This is the", "portal: it serves", "only.", "prod", "…-",
        // PatternFly's words for a screen reader on an error line (HelperTextItem variant="error").
        "error status",
        /^From the dry run: clusters\/CRC\/namespaces\/abc-payments-dev\/namespace\.yaml$/, "apiVersion: v1", "kind: Namespace", "metadata:", "labels:", "annotations:", "name:",
        "# cmapi.net/managed, cluster-id, request-id, tier … added by cmapi", "# automatic", "# from Mnemonic", "# additional", "# from Expires", "# required, not set yet",
        "default from company.net/mnemonic", "Each value up to 4096 bytes, 65536 in all.", "0 of 50 · 0 of 65536 bytes", "never (permanent)",
        /^(Will be created as )?(abc|…)-(payments|…)-(dev|…)$/, /^\(\d+ of 63 characters\)$/, /^\d+ cores · \d+Gi$/, /^[a-z]+: \d+ cores · \d+Gi · \d+ pods$/, /^\d+ approvals? in cmapi from /,
        /^[a-z]+-create · \d+ of /, /^[a-z]+ in \[[a-z, ]+\]$/, /^Expires on \d{4}-\d{2}-\d{2}, in \d+ days\.$/, /^\d{4}-\d{2}-\d{2} \(in \d+ days\)$/,
        /^\d{4}-\d{2}-\d{2}, \d+ days \(limit 180\)$/, /^cpu \d+% · memory \d+% · binds on (cpu|memory)$/, /^Plan hash [0-9a-f]{4}…$/, /^[✓!✕]$/,
        /^clusters\/CRC\/namespaces\/abc-payments-dev\/(namespace\.yaml)?$/, /^[\w./-]+ = [\w.@-]+$/];
      const strings = [...data, ...ADDED].filter((k) => typeof k === "string");
      const patterns = [...data, ...ADDED].filter((k) => k instanceof RegExp);
      // The preview's YAML is one text: the form's lines or the plan's file, built from the data above. Check 479-P6 compares it
      // line by line; here it is set aside so that a key or value in it does not count as an invented string.
      counts.new = compare("New namespace", fromMockup, shown.filter((t) => !t.startsWith("apiVersion: v1")), [...strings, ...LIBRARY], patterns);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // Approvals: two requests waiting; one approved, one with its reason open, then rejected; then nothing waiting.
      // #840: a rebuilt request (#762) beside them, filed for adam, who started the reconcile run.
      const rebuiltOne = { ...requestWith(ola, { requestId: "req-20261202-0107", namespace: "orders-api-dev", status: "pending_approval",
        events: [{ ...ola.events[0], by: "adam" }, { at: ola.events[0].at, by: "svc-cmapi-workflows", event: "rebuilt", note: "rebuilt from cmapi/CRC/req-20261202-0107 at c3a9f01b; its approval is asked for again", status: "pending_approval" }],
        pr: { number: 426, url: "https://git.example/pulls/426", branch: "cmapi/CRC/req-20261202-0107", head: "c3a9f01b" } }), reason: "rebuild", baseSha: "5e1d0b4a9c",
        justification: "Rebuilt from cmapi/CRC/req-20261202-0107 by operation op-20261202-r3c1 after a database restore",
        requester: { ...ola.requester, requester: { ...ola.requester.requester, username: "adam", sub: "sub-adam", email: "adam@ephico2real.com" } } };
      const { context, page, errors } = await fresh({ user: "approver", items: [ola, second, rebuiltOne] });
      await open(page, "#approvals");
      await cardOf(page, ola.requestId).waitFor();
      await cardOf(page, rebuiltOne.requestId).waitFor();
      const shown = await shownText(page);
      await cardOf(page, ola.requestId).getByRole("button", { name: "Approve" }).click();
      await cardOf(page, ola.requestId).locator(".pf-v6-c-alert").filter({ hasText: "Approved · 1 of 1" }).waitFor();
      await cardOf(page, second.requestId).getByRole("button", { name: "Reject" }).click();
      shown.push(...await shownText(page));
      await cardOf(page, second.requestId).getByLabel("Why are you rejecting it? (required, sent to the requester)").fill("Use the medium tier");
      await cardOf(page, second.requestId).getByRole("button", { name: "Confirm reject" }).click();
      await cardOf(page, second.requestId).locator(".pf-v6-c-alert").filter({ hasText: "Rejected" }).waitFor();
      shown.push(...await shownText(page));
      api.state.items = [];
      await page.reload();
      await panel(page).getByRole("heading", { name: "Nothing waiting for you" }).waitFor();
      shown.push(...await shownText(page));
      // The mockup's live usage and its notice channels: the API has neither. Recently decided is the API's since #304.
      const MOCKUP_ONLY = ["Live usage · last 14 days", "Resource", "Now", "7d avg", "p95", "Peak", "Quota", "How approvers were told"];
      const fromMockup = mockupBlock("isApprovals", "isPolicies").filter((t) => !MOCKUP_ONLY.includes(t));
      const data = [...[ola, second, rebuiltOne].flatMap((r) => [r.requestId, r.namespace, r.clusterId, ...r.approval.reasons]), USERS.approver.username,
        // The rebuilt card's rows (MOCKUP-CONTRACT.md, "Approvals"): what the API holds of the rebuild's evidence.
        "Event", "Rebuilt", "Branch", "Base", "Rebuilt by", "First approval", "Rebuilt after a restore · rebuilt", "cmapi/CRC/req-20261202-0107 at c3a9f01b", "5e1d0b4a (one parent on main)", "#426",
        "operation op-20261202-r3c1, started by adam: may not approve it", "requested by adam", "adam@ephico2real.com"];
      // The mockup's logic builds these (Main.dc.html, approvalsView()).
      const FROM_LOGIC = [/^\d+ waiting for you$/, /^\d+ of \d+ approvals$/, /^req-\d{8}-\d{4} · [a-z-]+ on [A-Z_]+$/, /^update · requested by ola@ephico2real\.com · (\d{2}:\d{2}|[A-Z][a-z]{2} \d{1,2} \d{2}:\d{2})$/,
        /^Approved · \d+ of \d+$/, /^The requester sees your reason: “Use the medium tier”\. Nothing was written to Git, and any reservation is released\.$/, /^[✓!✕]$/, /^\d+ from approver-platform$/];
      // #840: approvalsView()'s rebuilt card (rb.title, rb.text, rows), and the call of listFoot and noneWhy for the person signed in.
      FROM_LOGIC.push(/^(update|create)( \(rebuild\))? · requested by adam@ephico2real\.com · /, /^Rebuilt$/, /^\S+ \d+ \d\d:\d\d by svc-cmapi-workflows$|^\d\d:\d\d by svc-cmapi-workflows$/,
        /^GET \/api\/v1\/requests\?status=pending_approval&approver=me lists only what :approve would accept from cmapi\.approver \(#846, #857\)\.$/);
      const LOGIC = ["Rebuilt after a database restore: its first approval was lost",
        "This request reached Git before the database was restored, and its row was lost with the database, together with the approval it had. Git still holds its branch and pull request, but no proof of who approved it, and Git carries no authority (docs/01, Approval of record). So it needs approval again: at least one person, no auto-approval, and no self-approval. Check the plan against the PR before you approve.",
        "Plan hash", "computed from the files = the commit's trailer = the PR body", "Pull request", "lost with the database; not taken from Git",
        "nothing waiting for you", "The request is approved. The worker opens the bot PR now; it merges when CI and the cmapi check pass, and Argo CD applies it.", "Rejected",
        "A reason is required before the request can be rejected.", "Reject", "Confirm reject", "Role cmapi-approver", "Keycloak token", "Not the requester", "requested by ola", "Required",
        "So far", "none", "rejected", "nonprod", "Use the medium tier", "No request was decided in the last 7 days."];
      counts.approvals = compare("Approvals", fromMockup, shown, [...data, ...LOGIC, ...LIBRARY], FROM_LOGIC);
      assert.deepEqual(errors, []);
      await context.close();
    }
    console.log(`  strings of the mockup compared: ${JSON.stringify(counts)}`);
  });

  // The theme class starts CSS transitions of PatternFly's colours. A screenshot or an axe scan in the next statement can read a
  // colour between the light value and the dark value: main's CI failed that way with a contrast finding on "Sign out" (#221).
  // animationsEnded() (axe-at-rest.mjs) waits for them.
  // PatternFly's Tabs show or hide their scroll buttons after two timers (react-core 6.7.0, Tabs.js): handleScrollButtons
  // decides 100 ms after a mount, a resize or a scroll of the tab list, and componentDidUpdate sets pf-m-scrollable 100 ms
  // after that, which starts the buttons' 125 ms margin, transform and opacity transitions. A transition exists only once its
  // style change happens, so document.getAnimations() cannot see one that a timer has not started yet: a read in that gap
  // passes with nothing running, or fails when the timer fires between two reads (#347, the six transitions of "new 390
  // light"). So the read first waits for the tab bars' end state, with the first and the last tab judged as PatternFly
  // judges them (helpers/util.js, isElementInView with partial false): when either is out of view, pf-m-scrollable is set;
  // when both are in view, no scroll button is rendered (hideScrollButtons removes them at their transitionend).
  const TABS_AT_REST = `[...document.querySelectorAll(".pf-v6-c-tabs:not(.pf-m-vertical)")].every((tabs) => {
    const list = tabs.querySelector(":scope > [role=tablist]");
    if (!list?.firstElementChild) return true;
    const box = list.getBoundingClientRect(), left = Math.ceil(box.left), right = Math.floor(box.right);
    const inView = (el) => {
      const r = el.getBoundingClientRect(), l = Math.ceil(r.left), rr = Math.floor(r.right);
      return (l >= left && rr <= right) || (box.width < r.width && ((l < left && rr > left) || (rr > right && l < right)));
    };
    const overflows = !inView(list.firstElementChild) || !inView(list.lastElementChild);
    const scrollable = tabs.classList.contains("pf-m-scrollable"), buttons = tabs.querySelector(":scope > .pf-v6-c-tabs__scroll-button") !== null;
    return overflows ? scrollable : !scrollable && !buttons;
  })`;
  /** Waits until nothing will move when the page is read: the tab bars at rest, then each finite animation ended. */
  async function settle(page) {
    try {
      await page.waitForFunction(TABS_AT_REST);
    } catch {
      assert.fail(`the tab bar's scroll buttons never came to rest: ${await page.evaluate(() => [...document.querySelectorAll(".pf-v6-c-tabs")].map((t) => t.className).join(" | "))}`);
    }
    // A click before the read (Reject, Plan change) starts transitions of its own, which can start after the first wait began.
    await animationsEnded(page);
  }

  await check("7 layout at 390, 820 and 1440 px in each theme, and axe at phone and desktop width", async () => {
    for (const width of [390, 820, 1440]) {
      const { context, page, errors } = await fresh({ width });
      await open(page);
      await page.locator("table[aria-label=Requests] tbody tr").first().waitFor();
      for (const theme of ["light", "dark"]) {
        await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
        await settle(page);
        assert.equal(await running(page), 0, `${width} ${theme}: no colour transition still runs when the page is read`);
        const layout = await page.evaluate(() => {
          const main = document.querySelector(".pf-v6-c-page__main-container") ?? document.documentElement;
          return { doc: document.documentElement.scrollWidth - document.documentElement.clientWidth, main: main.scrollWidth - main.clientWidth, text: document.body.innerText };
        });
        assert.ok(layout.doc <= 0 && layout.main <= 0, `${width} ${theme}: no sideways scroll (${layout.doc}, ${layout.main})`);
        assert.doesNotMatch(layout.text, /\{\{|undefined|NaN|\[object/, `${width} ${theme}: no leftover placeholder`);
        assert.ok(await page.getByRole("tab", { name: "Requests" }).count(), `${width}: the tab is reachable`);
        await page.screenshot({ path: join(out, `requests-${width}-${theme}.png`), fullPage: true });
        if (width !== 820) {
          const scan = await axeAtRest(page);
          assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe at ${width} ${theme}`);
        }
      }
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  // One check for each tab (#508, #521): the six views and their 24 axe scans took 67 s of the 90 s CHECK_TIMEOUT_MS on a
  // loaded Mac in one check. The time is the scans that the check asserts, so it is split, with the same assertions in each part.
  const NEW_LAYOUT_VIEWS = [
    ["workflow", "requester", [applied, mergeFailed], async (page) => { await open(page, `#workflow?request=${applied.requestId}`); await banner(page).waitFor(); }],
    ["new", "requester", undefined, async (page) => {
      await newTab(page);
      await fillForm(page);
      await checkButton(page).click();
      await panel(page).getByText(PASSED).waitFor();
    }],
    ["approvals", "approver", [ola, second], async (page) => {
      await open(page, "#approvals");
      // The reason field is a state that opens on a click: it is scanned too.
      await cardOf(page, second.requestId).getByRole("button", { name: "Reject" }).click();
      await cardOf(page, second.requestId).getByLabel("Why are you rejecting it? (required, sent to the requester)").waitFor();
    }],
    // The company instance's form (#336), with a value refused in the browser.
    ["new-company", "requester", undefined, async (page) => {
      await newTab(page);
      await page.getByLabel("company.net/mnemonic (required)").fill("ABC");
      await page.getByLabel("company.net/lob (required)").fill("amgsst");
      await page.getByLabel("company.net/cl (required)").selectOption("1");
      await waitError(page.getByLabel("company.net/mnemonic (required)"), /^Not valid: /);
    }, { metadataKeys: COMPANY_KEYS }],
    // #479: the form of design section 3.1 with the additional keys open, a row refused, a date past the limit (its
    // warning) and a check that did not run; then the same form fixed and checked, with the plan's file in the preview.
    ["new-479-problems", "requester", undefined, async (page) => {
      await newTab(page);
      await fill479(page);
      await panel(page).getByRole("button", { name: /^Additional labels and annotations \(optional\)/ }).click();
      await panel(page).getByRole("button", { name: "+ Add label" }).click();
      await page.getByLabel("Key of additional label 1").fill("kubernetes.io/team");
      await panel(page).getByRole("button", { name: "+ Add annotation" }).click();
      await page.getByLabel("Key of additional annotation 1").fill("runbook.company.net/url");
      await page.getByLabel("Value of additional annotation 1").fill("https://wiki.company.net/abc/runbook");
      await page.getByLabel("Expires (optional)").fill(isoAfter(200));
      await checkButton(page).click();
      await panel(page).getByText("The check did not run. Fix these:").waitFor();
    }, { metadataKeys: KEYS_479 }],
    ["new-479-checked", "requester", undefined, async (page) => {
      await newTab(page);
      await fill479(page);
      await panel(page).getByRole("button", { name: /^Additional labels and annotations \(optional\)/ }).click();
      await panel(page).getByRole("button", { name: "+ Add label" }).click();
      await page.getByLabel("Key of additional label 1").fill("team.company.net/squad");
      await page.getByLabel("Value of additional label 1").fill("checkout");
      await page.getByLabel("Expires (optional)").fill(isoAfter(25));
      await checkButton(page).click();
      await panel(page).getByText(PASSED).waitFor();
    }, { metadataKeys: KEYS_479 }]
  ];
  for (const [tab, user, items, reach, options = {}] of NEW_LAYOUT_VIEWS) {
    await check(`7 the Workflow, New namespace and Approvals tabs at 390, 820 and 1440 px in each theme, and axe at phone and desktop width: ${tab}`, async () => {
      let scans = 0;
      for (const width of [390, 820, 1440]) {
        const { context, page, errors } = await fresh({ user, items, width, ...options });
        await reach(page);
        // The #479 views are long forms in a scrolling main area: the window grows to the whole form, so the screenshot shows it.
        if (tab.startsWith("new-479")) {
          // The tallest scroller is the page's own (PatternFly's main area), whichever element it is at this width.
          const height = await page.evaluate(() => Math.max(...[...document.querySelectorAll("*")].map((el) => el.scrollHeight)));
          await page.setViewportSize({ width, height: height + 200 });
        }
        for (const theme of ["light", "dark"]) {
          await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
          await settle(page);
          assert.equal(await running(page), 0, `${tab} ${width} ${theme}: no colour transition still runs when the page is read`);
          const layout = await page.evaluate(() => {
            const main = document.querySelector(".pf-v6-c-page__main-container") ?? document.documentElement;
            return { doc: document.documentElement.scrollWidth - document.documentElement.clientWidth, main: main.scrollWidth - main.clientWidth, text: document.body.innerText };
          });
          assert.ok(layout.doc <= 0 && layout.main <= 0, `${tab} ${width} ${theme}: no sideways scroll (${layout.doc}, ${layout.main})`);
          assert.doesNotMatch(layout.text, /\{\{|undefined|NaN|\[object/, `${tab} ${width} ${theme}: no leftover placeholder`);
          await page.screenshot({ path: join(out, `${tab}-${width}-${theme}.png`), fullPage: true });
          if (width !== 820) {
            const scan = await axeAtRest(page);
            scans++;
            assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe on ${tab} at ${width} ${theme}`);
          }
        }
        assert.deepEqual(errors, []);
        await context.close();
      }
      console.log(`  ${tab}: 3 widths, 2 themes, ${scans} axe scans`);
    });
  }

  // Portal slice 3 (#301): the Quotas and KPIs tabs. The fleet is 70 namespaces of the stand-in, in dev and rnd, with the
  // catalog's tiers for both. Each expectation is written from the mockup's forms and the API's contract, not from the page.
  const fleet = quotasFrom(70);
  const withRnd = { ...SAMPLES.operations.tiers_tiers.response.body, environments: { ...SAMPLES.operations.tiers_tiers.response.body.environments, rnd: SAMPLES.operations.tiers_tiers.response.body.environments.dev } };
  const byName = (a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : a.clusterId < b.clusterId ? -1 : a.clusterId > b.clusterId ? 1 : 0);
  const named = [...fleet].sort(byName);
  const UNIT = { m: 1e-3, Mi: 1 / 1024, Gi: 1, "": 1 };
  const num = (q) => { const [, n, u = ""] = /^([\d.]+)(m|Mi|Gi)?$/.exec(q); return Number(n) * UNIT[u]; };
  const one = (n) => String(Math.round(n * 10) / 10);
  // The mockup's row (quotaView(): list): name, cluster, env, tier, "used / hard cores", "used / hard Gi", "used / hard" pods,
  // the usage verdict ("quota-tight · memory" when it holds for one resource, #310), and the row's button.
  const verdictText = (r) => (r.verdictResources.length === 1 ? `${r.verdict} · ${r.verdictResources[0]}` : r.verdict);
  const expectedQuota = (r, selected = false) => [r.name, r.clusterId, r.env, r.tier, `${one(num(r.cpu[0]))} / ${one(num(r.cpu[1]))} cores`, `${one(num(r.memory[0]))} / ${one(num(r.memory[1]))} Gi`,
    `${r.pods[0]} / ${r.pods[1]}`, verdictText(r), selected ? "Selected" : "Manage"];
  // cmapi/src/cmapi/core/listquery.py severity, written again from docs/01: quota-tight or 95% used 3, 80% used 2, idle or oversized 1.
  const severity = (r) => (r.used >= 0.95 || r.verdict === "quota-tight" ? 3 : r.used >= 0.8 ? 2 : ["idle", "quota-oversized", "requests-oversized"].includes(r.verdict) ? 1 : 0);
  const quotaRows = (page) => page.locator("table[aria-label=Quotas] tbody tr").evaluateAll((trs) => trs.map((tr) => [...tr.children].map((td) => td.innerText.replace(/\s+/g, " ").trim())));
  const quotaCalls = () => calls("/api/v1/quotas");
  // The tab also reads the counts of its heading and of All: the page's call is one of the calls, not always the last one.
  const sentQuery = (want, why) => assert.ok(quotaCalls().some((c) => isDeepStrictEqual(c.query, want)), `${why ?? "the page's call"}: ${JSON.stringify(want)} was not sent; the calls were ${JSON.stringify(quotaCalls().map((c) => c.query))}`);
  const openQuotas = async (page, hash = "#quotas") => {
    await open(page, hash);
    await page.locator("table[aria-label=Quotas] tbody tr").first().waitFor();
  };
  async function waitQuotaRange(page, want) {
    try {
      await page.waitForFunction((text) => document.querySelector("[role=tabpanel]")?.innerText.includes(text), want);
    } catch {
      assert.fail(`the Quotas pager never said "${want}"; the last call was ${JSON.stringify(quotaCalls().at(-1))}`);
    }
  }
  // exact: the tier catalog (#936) has a group "Catalog tier" beside the filter "Tier".
  const chips = async (page, name) => (await panel(page).getByRole("group", { name, exact: true }).getByRole("button").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim());
  const quotaFresh = async (options) => {
    const opened = await fresh({ quotas: fleet, ...options });
    api.state.tiers = withRnd;
    return opened;
  };

  await check("11 Quotas: the rows of GET /api/v1/quotas cell by cell; the page, the sort, the filters, the state chips, the letter jump and the search are API parameters", async () => {
    const { context, page, errors } = await quotaFresh();
    await openQuotas(page);
    assert.deepEqual(quotaCalls()[0].query, { limit: "50" }, "the first page: the mockup's 50 rows, sorted by name");
    const nearLimit = fleet.filter((r) => r.used >= 0.8).length;
    const attention = fleet.filter((r) => severity(r) > 0).length;
    assert.ok(attention > nearLimit, "the verdicts of level 1 count too");
    assert.match(await panel(page).innerText(), new RegExp(`70 namespaces in scope · ${attention} need attention`));
    assert.deepEqual(await quotaRows(page), named.slice(0, 50).map((r, i) => expectedQuota(r, i === 0)), "the first page, cell by cell; the first namespace is shown below");
    assert.match(await panel(page).innerText(), /1–50 of 70 · A–Z/);
    const count = (test) => fleet.filter(test).length;
    assert.deepEqual(await chips(page, "Needs attention"), ["All 70", `Quota tight ${count((r) => r.verdict === "quota-tight")}`, `Near limit ≥ 80% ${nearLimit}`,
      `Oversized ${count((r) => /oversized$/.test(r.verdict))}`, `Idle ${count((r) => r.verdict === "idle")}`, `Open request ${count((r) => r.openRequest)}`,
      `Tier outdated ${count((r) => r.tierOutdated)}`], "the mockup's chips in its order (ATTN), with the API's counts; no Recommendation (phase 6)");
    const near = page.locator("table[aria-label=Quotas] tbody tr").first().locator("[role=progressbar]").first();
    assert.equal(await near.getAttribute("aria-valuenow"), String(Math.round(num(named[0].cpu[0]) / num(named[0].cpu[1]) * 100)), "the CPU meter's value is used over hard");

    // Cursor paging: forward to the last page and back.
    const next = page.getByRole("button", { name: "Next ›" }).first(), prev = page.getByRole("button", { name: "‹ Previous" }).first();
    assert.equal(await prev.getAttribute("aria-disabled"), "true");
    await next.click();
    await waitQuotaRange(page, "51–70 of 70 · A–Z");
    assert.ok(quotaCalls().at(-1).query.cursor, "the next page sends the API's cursor");
    assert.deepEqual((await quotaRows(page)).map((r) => r[0]), named.slice(50).map((r) => r.name));
    assert.equal(await next.getAttribute("aria-disabled"), "true", "Next is off on the last page");
    await prev.click();
    await waitQuotaRange(page, "1–50 of 70 · A–Z");

    // The page size keeps the first namespace in view: the API places a page by name (startsWith).
    await panel(page).getByRole("group", { name: "Per page" }).getByRole("button", { name: "25", exact: true }).click();
    await waitQuotaRange(page, "1–25 of 70 · A–Z");
    sentQuery({ limit: "25", startsWith: named[0].name });
    await next.click();
    await waitQuotaRange(page, "26–50 of 70 · A–Z");
    assert.ok(await prev.isEnabled() && await next.isEnabled(), "the retained page has both cursors");
    // The sort: the highest use first. Until its answer arrives, the table keeps the A–Z rows (keepPreviousData): it is busy,
    // and the pager says the order of the rows it shows, not the one asked for (#392, #317). The stand-in holds the answer,
    // so that moment is always seen, and then the rows are read only once the pager says the new order.
    let answer;
    api.state.hold = { match: (c) => c.path === "/api/v1/quotas" && c.query.sort === "used", until: new Promise((resolve) => { answer = resolve; }) };
    await panel(page).getByRole("group", { name: "Sort" }).getByRole("button", { name: "% used" }).click();
    await page.locator("table[aria-label=Quotas][aria-busy=true]").waitFor();
    assert.match(await panel(page).innerText(), /26–50 of 70 · A–Z/, "the pager says the order of the rows shown");
    assert.doesNotMatch(await panel(page).innerText(), /most used first/, "no order that the rows shown do not have");
    assert.deepEqual((await quotaRows(page)).map((r) => r[0]), named.slice(25, 50).map((r) => r.name), "the A–Z rows stay while the sort loads");
    const letterBar = panel(page).getByRole("group", { name: "Jump to the first namespace starting with a letter" });
    assert.equal(await letterBar.locator("button.pf-m-primary").textContent(), named[25].name[0]);
    // Their cursor is the A–Z answer's: paging from it with the sort asked for is refused (400 invalid-cursor), so the pager is off.
    const pending = page.getByRole("button", { name: "Next ›" }).first();
    assert.equal(await prev.getAttribute("aria-disabled"), "true", "Previous stays off while the sort loads");
    await prev.click({ force: true });
    assert.equal(await pending.getAttribute("aria-disabled"), "true", "Next is off while the rows shown are the last answer's");
    await pending.click({ force: true });
    assert.deepEqual(quotaCalls().filter((c) => c.query.cursor && c.query.sort === "used").map((c) => c.query), [], "no page is asked for with the last answer's cursor and the new sort");
    answer();
    api.state.hold = null;
    await waitQuotaRange(page, "1–25 of 70 · most used first");
    assert.equal(await letterBar.locator("button.pf-m-primary").count(), 0);
    assert.ok(await next.isEnabled() && await prev.isDisabled());
    assert.equal(await page.locator("table[aria-label=Quotas]").getAttribute("aria-busy"), null, "the table is not busy once its rows are the answer's");
    sentQuery({ sort: "used", limit: "25" });
    const used = [...fleet].sort((a, b) => b.used - a.used || byName(a, b));
    assert.deepEqual((await quotaRows(page)).map((r) => r[0]), used.slice(0, 25).map((r) => r.name));
    // A state chip: the API filters, and the other chips and All keep their counts.
    await panel(page).getByRole("group", { name: "Needs attention" }).getByRole("button", { name: /^Near limit/ }).click();
    await waitQuotaRange(page, `1–25 of ${nearLimit} (filtered from 70) · most used first`);
    assert.deepEqual(quotaCalls().filter((c) => c.query.state).at(-1).query, { state: "near-limit", sort: "used", limit: "25" });
    // The rows are the near-limit ones of the fleet, in the sort; the eighth cell is the row's verdict now (#310).
    assert.deepEqual((await quotaRows(page)).map((r) => r[0]), used.filter((r) => r.used >= 0.8).slice(0, 25).map((r) => r.name));
    assert.equal((await chips(page, "Needs attention"))[0], "All 70", "All counts the rows of the other filters");
    await panel(page).getByRole("group", { name: "Needs attention" }).getByRole("button", { name: /^Near limit/ }).click();
    // The environment and the tier.
    await panel(page).getByRole("group", { name: "Env" }).getByRole("button", { name: "dev", exact: true }).click();
    await panel(page).getByRole("group", { name: "Tier", exact: true }).getByRole("button", { name: "small", exact: true }).click();
    const devSmall = fleet.filter((r) => r.env === "dev" && r.tier === "small");
    await waitQuotaRange(page, `1–${devSmall.length} of ${devSmall.length} (filtered from 70) · most used first`);
    sentQuery({ env: "dev", tier: "small", sort: "used", limit: "25" });
    assert.equal(new URL(page.url()).hash, "#quotas?env=dev&tier=small&sort=used&limit=25", "the address holds the view");
    assert.deepEqual(await chips(page, "Tier"), ["All", "small", "medium", "large", "custom"], "the tiers of the catalog, in its order");

    // The letter jump: sort by name, and the page starts at the first name with the letter.
    await panel(page).getByRole("group", { name: "Env" }).getByRole("button", { name: "All", exact: true }).click();
    await panel(page).getByRole("group", { name: "Tier", exact: true }).getByRole("button", { name: "All", exact: true }).click();
    const letters = panel(page).getByRole("group", { name: "Jump to the first namespace starting with a letter" });
    const ps = fleet.filter((r) => r.name.startsWith("p")).length;
    const p = letters.getByRole("button", { name: `P: ${ps} namespace${ps === 1 ? "" : "s"}` });
    await p.click();
    await page.waitForFunction(() => document.querySelector("table[aria-label=Quotas] tbody tr td")?.innerText.startsWith("p"));
    sentQuery({ limit: "25", startsWith: "p" });
    assert.match(await p.getAttribute("class"), /pf-m-primary/, "the letter of the page's first name is marked");
    assert.equal(await letters.getByRole("button", { name: "Z: 0 namespaces" }).getAttribute("aria-disabled"), "true", "a letter with no namespace is off");

    // Show all matches: the search is the API's q, and its chip clears it.
    await page.getByRole("combobox", { name: "Find a namespace, team or app" }).fill("LEDGER");
    await panel(page).getByRole("button", { name: "Show all matches" }).click();
    const ledger = fleet.filter((r) => r.name.includes("ledger"));
    await waitQuotaRange(page, `1–${ledger.length} of ${ledger.length} (filtered from 70) · A–Z`);
    sentQuery({ q: "LEDGER", limit: "25" });
    await panel(page).getByRole("button", { name: 'matching "LEDGER" ✕' }).click();
    await waitQuotaRange(page, "1–25 of 70 · A–Z");

    // The same address in a new page keeps the view.
    await panel(page).getByRole("group", { name: "Sort" }).getByRole("button", { name: "Needs attention" }).click();
    await waitQuotaRange(page, "1–25 of 70 · most urgent first");
    const again = await context.newPage();
    await again.goto(page.url());
    await again.locator("table[aria-label=Quotas] tbody tr").first().waitFor();
    assert.equal(await again.getByRole("group", { name: "Sort" }).getByRole("button", { name: "Needs attention" }).getAttribute("aria-pressed"), "true");
    assert.deepEqual(await quotaRows(again), await quotaRows(page));
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("11 Quotas type-ahead: GET /api/v1/quotas:suggest as one types; the keyboard picks a match, and the page starts at it", async () => {
    const { context, page, errors } = await quotaFresh();
    await openQuotas(page);
    const box = page.getByRole("combobox", { name: "Find a namespace, team or app" });
    await box.fill("p");
    await page.waitForTimeout(500);
    assert.equal(calls("/api/v1/quotas:suggest").length, 0, "one character asks nothing: the API answers fewer than two with no match");
    assert.equal(await box.getAttribute("aria-expanded"), "false");
    await box.fill("pay");
    const options = page.getByRole("listbox").getByRole("option");
    const want = quotaSuggest(fleet, "pay");
    await page.waitForFunction((n) => document.querySelectorAll("#q-sug [role=option]:not([aria-disabled=true])").length === n, want.length);
    assert.deepEqual(calls("/api/v1/quotas:suggest").map((c) => c.query), [{ q: "pay" }], "one call, for the text when the typing stopped");
    assert.equal(await box.getAttribute("aria-expanded"), "true");
    assert.deepEqual((await options.allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim()), want.map((s) => `${s.name} ${s.clusterId} ${s.why}`));
    assert.deepEqual(await hiddenOptions(page, "#q-sug"), [], "every match is on the screen, not clipped by the card (#535)");
    await box.press("ArrowDown");
    await box.press("ArrowDown");
    await box.and(page.locator('[aria-activedescendant="q-opt-1"]')).waitFor();
    assert.equal(await box.getAttribute("aria-activedescendant"), "q-opt-1", "the second match is active");
    assert.equal(await options.nth(1).getAttribute("aria-selected"), "true");
    await box.press("Enter");
    const picked = want[1];
    await page.waitForFunction((name) => document.querySelector("table[aria-label=Quotas] tbody tr td")?.innerText === name, picked.name);
    sentQuery({ limit: "50", startsWith: picked.name }, "the filters start again, and the page starts at the match");
    assert.deepEqual((await quotaRows(page))[0].at(-1), "Selected", "the match is the namespace shown below");
    assert.equal(new URL(page.url()).hash, `#quotas?ns=${encodeURIComponent(`${picked.clusterId}/${picked.name}`)}`);
    await waitValue(box, "");
    await panel(page).getByRole("heading", { name: `${picked.name} on ${picked.clusterId}` }).waitFor();
    // No match, and Escape.
    await box.fill("zzz");
    await page.getByRole("listbox").getByText('No namespace matches "zzz".').waitFor();
    await box.press("Escape");
    await box.and(page.locator("[aria-expanded=false]")).waitFor();
    assert.equal(await box.getAttribute("aria-expanded"), "false");
    await checkComboBoxLifecycle(page, box, "#q-sug", "pay", "#requests");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("11 Quotas export: GET /api/v1/quotas:export with the list's filters and sort; its rows, its first lines and the file", async () => {
    const { context, page, errors } = await quotaFresh();
    await openQuotas(page, "#quotas?env=dev&sort=used");
    await panel(page).getByRole("button", { name: "Export CSV" }).click();
    const csv = quotaCsv(fleet, quotaQueryOf(new URLSearchParams("env=dev&sort=used")));
    const lines = csv.split("\r\n").filter(Boolean);
    const file = `quotas-nonprod-${new Date().toISOString().slice(0, 10)}.csv`;
    const callout = panel(page).locator(".pf-v6-c-alert").filter({ hasText: file });
    await callout.waitFor();
    assert.deepEqual(calls("/api/v1/quotas:export").map((c) => c.query), [{ env: "dev", sort: "used" }], "one export, of the list's filters, with no page");
    assert.match(await callout.innerText(), new RegExp(`${file} · ${lines.length - 1} rows`));
    assert.match(await callout.innerText(), /GET \/api\/v1\/quotas:export\?env=dev&sort=used streams every row matching the current filters, not only this page, in the current sort order\. Capped at 10,000 rows and recorded in the audit log\./);
    assert.equal(await panel(page).locator(".pf-v6-c-code-block").innerText(), [...lines.slice(0, 5), `… ${lines.length - 5} more rows`].join("\n"));
    const [download] = await Promise.all([page.waitForEvent("download"), panel(page).getByRole("link", { name: "Download" }).click()]);
    assert.equal(download.suggestedFilename(), file);
    assert.equal(readFileSync(await download.path(), "utf8"), csv, "the file is the API's CSV, every row");
    await panel(page).getByRole("button", { name: "Close" }).click();
    await callout.waitFor({ state: "detached" });
    assert.equal(await callout.count(), 0);
    assert.equal(calls("/api/v1/quotas:export").length, 1, "the file came from the one export");
    assert.deepEqual(errors, []);
    await context.close();
  });

  // A dev namespace on the small tier with no open request: its change to medium raises CPU, so the platform group approves.
  const target = named.find((r) => r.env === "dev" && r.tier === "small" && !r.openRequest);
  const locked = named.find((r) => r.openRequest);
  // A tier is the namespace's PATCH, and custom sizes the PATCH of its quota (story #22): each is a change of the namespace.
  const patches = (r = target) => api.state.seen.filter((c) => c.method === "PATCH"
    && [`/api/v1/clusters/${r.clusterId}/namespaces/${r.name}`, `/api/v1/clusters/${r.clusterId}/namespaces/${r.name}/quota`].includes(c.path));
  const changeCard = (page) => panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: /^Change quota · / }) });
  const manage = async (page, r) => {
    await openQuotas(page, `#quotas?ns=${encodeURIComponent(`${r.clusterId}/${r.name}`)}`);
    await panel(page).getByRole("heading", { name: `${r.name} on ${r.clusterId}` }).waitFor();
  };
  const planOf = async (page, size) => {
    if (size) await changeCard(page).getByRole("group", { name: "New size" }).getByRole("button", { name: new RegExp(`^${size}`) }).click();
    await changeCard(page).getByRole("button", { name: "Plan change" }).click();
  };

  // #1223: the API plans a change that raises nothing over the limit (a lowering here) on a cluster over its limit, and keeps
  // `exceeded` for the approval rules. The plan passed, so the page shows a warning, not a capacity-exceeded failure.
  await check("1223 Quotas change: an accepted lowering on a cluster over its limit shows a warning, not a failure", async () => {
    const { context, page, errors } = await quotaFresh();
    const plan = api.state.planUpdate;
    api.state.planUpdate = { ...plan, capacity: { ...plan.capacity, status: "exceeded", cpu: 1.031 } };
    try {
      await manage(page, target);
      const card = changeCard(page);
      await card.getByRole("group", { name: "New size" }).getByRole("button", { name: /^custom/ }).click();
      await card.getByLabel("requests.cpu (cores)").fill("4");
      await planOf(page);
      const line = card.locator("li").filter({ hasText: "Capacity on" });
      await line.waitFor();
      assert.match(await line.innerText(), /^!\s*Capacity on \S+\s+Cluster over its limit\. This change fits\./);
      assert.doesNotMatch(await line.innerText(), /capacity-exceeded/);
      assert.deepEqual(errors, []);
    } finally {
      api.state.planUpdate = plan;
      await context.close();
    }
  });

  // The stand-in answers the dry run with the recorded one (standin.mjs, planUpdate), whose capacity fractions differ from one
  // recording to the next: the samples test holds them by shape only (#792). So they are read from it, rounded as plan.ts does.
  const recordedCapacity = SAMPLES.operations["namespaces_update_namespace:dryRun"].response.body.capacity;
  const recordedPct = { cpu: `${Math.round(recordedCapacity.cpu * 100)}%`, memory: `${Math.round(recordedCapacity.memory * 100)}%` };
  await check("12 Quotas change: the plan's checks and approval, then a submit of exactly the planned body with If-Match and an Idempotency-Key; the same size plans nothing", async () => {
    const { context, page, errors } = await quotaFresh();
    await manage(page, target);
    // The etag that GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/quota gave the page.
    const etag = api.state.etags.get(`${target.clusterId}/${target.name}`);
    assert.match(etag, /^[0-9a-f]{16}$/);
    assert.match(await panel(page).innerText(), new RegExp(`GET /api/v1/clusters/${target.clusterId}/namespaces/${target.name}/quota · ETag ${etag} · ResourceQuota and LimitRange for tier small live in the namespace folder in Git\\.`));
    const detail = panel(page).locator("table[aria-label=ResourceQuota] tbody tr");
    assert.deepEqual(await detail.evaluateAll((trs) => trs.map((tr) => [...tr.children].map((td) => td.innerText.replace(/\s+/g, " ").trim()))), [
      ["requests.cpu", `${one(num(target.cpu[0]))} cores`, "8 cores", `${Math.round(num(target.cpu[0]) / 8 * 100)}%`],
      ["requests.memory", `${one(num(target.memory[0]))} Gi`, "16 Gi", `${Math.round(num(target.memory[0]) / 16 * 100)}%`],
      ["pods", target.pods[0], "50", `${Math.round(Number(target.pods[0]) / 50 * 100)}%`]
    ]);
    assert.deepEqual((await changeCard(page).getByRole("group", { name: "New size" }).getByRole("button").allInnerTexts()).map((t) => t.replace(/\s+/g, " ")),
      ["small 8 cores · 16Gi · current", "medium 16 cores · 32Gi", "large 32 cores · 64Gi", "custom set cpu and memory"], "the catalog's tiers of the environment");

    // The current size: nothing to plan, and nothing is sent.
    await planOf(page);
    await changeCard(page).getByText("The new size equals the current quota; pick another tier or custom values.").waitFor();
    assert.equal(patches().length, 0);

    // Submit with no plan plans first and writes nothing; the next Submit sends the plan that is on the page.
    await changeCard(page).getByRole("group", { name: "New size" }).getByRole("button", { name: /^medium/ }).click();
    await changeCard(page).getByLabel("Justification").fill("Load test next sprint");
    await changeCard(page).getByRole("button", { name: "Submit change" }).click();
    const approval = changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi from approver-platform" });
    await approval.waitFor();
    assert.equal(patches().filter((c) => c.query.dryRun !== "true").length, 0, "a change that was not planned is planned first");
    const [dry] = patches();
    assert.deepEqual({ query: dry.query, ifMatch: dry.ifMatch, key: dry.key, body: dry.body },
      { query: { dryRun: "true" }, ifMatch: `"${etag}"`, key: null, body: { tier: "medium", justification: "Load test next sprint" } }, "the dry run: the etag of GET as If-Match, and no key");
    assert.deepEqual((await changeCard(page).locator("li").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim()), [
      "✓ Environment served dev in [rnd, dev]", `✓ If-Match matches the current ETag ${etag}`,
      `✓ Capacity on ${target.clusterId} fits on fresh data · cpu ${recordedPct.cpu} · memory ${recordedPct.memory} · binds on cpu`,
      "! New quota vs 14-day peak insufficient data", "! Approval dev-change"
    ], "the recorded plan: the test instance has no usage source (#310)");
    const update = SAMPLES.operations.namespaces_update_namespace.response.body;
    assert.match(await approval.innerText(), new RegExp(`${update.approval.reasons.join("; ").replace(/[+()>]/g, "\\$&")}\\. Nothing reaches Git until they approve\\. Self-approval is allowed in dev\\.`));
    await changeCard(page).getByRole("button", { name: "Submit change" }).click();
    const accepted = changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" });
    await accepted.waitFor();
    const writes = patches().filter((c) => c.query.dryRun !== "true");
    assert.equal(writes.length, 1);
    assert.deepEqual(writes[0].body, dry.body, "the submitted body is the planned one");
    assert.equal(writes[0].ifMatch, `"${etag}"`);
    assert.match(writes[0].key, /^[0-9a-f-]{36}$/, "an Idempotency-Key that the portal made");
    assert.match(await accepted.innerText(), /202 Accepted · req-\d{8}-8001 · pending_approval\s+Waiting for 1 approval in cmapi \(approver-platform\)\. The approvers are notified; nothing is written to Git until the count is met\./);
    assert.match(await changeCard(page).locator(".pf-v6-c-code-block").innerText(), /"requestId": "req-\d{8}-8001",\s+"status": "pending_approval"/);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("1016-Q Quotas change: a plan made offline waits for a connection: the page says so, the plan before is not shown, and neither Plan change nor Submit change sends anything; online again the plan is sent once", async () => {
    const { context, page, errors } = await quotaFresh();
    try {
      await manage(page, target);
      const approval = changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi from approver-platform" });
      const dryRuns = () => patches().filter((c) => c.query.dryRun === "true");
      await planOf(page, "medium");
      await approval.waitFor();
      // Another size and this one again: the plan of the size before is dropped, and Plan change asks for it again.
      await changeCard(page).getByRole("group", { name: "New size" }).getByRole("button", { name: /^large/ }).click();
      await changeCard(page).getByRole("group", { name: "New size" }).getByRole("button", { name: /^medium/ }).click();
      await goOffline(page);
      await planOf(page);
      await changeCard(page).getByText(HELD_PLAN).waitFor();
      assert.equal(await approval.count(), 0, "the plan before is not this plan");
      await changeCard(page).getByRole("button", { name: "Submit change" }).click();
      await page.waitForTimeout(200);
      assert.equal(dryRuns().length, 1, "no dry run is sent offline");
      assert.equal(patches().length, 1, "and no change");
      await goOnline(page);
      await approval.waitFor();
      assert.equal(dryRuns().length, 2, "online again, the plan that waited is sent once");
      assert.equal(await changeCard(page).getByText(HELD_PLAN).count(), 0);
      assert.equal(patches().length, 2, "nothing but the dry runs was sent");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("1016-Y Quotas change: Plan change on the change that is planned asks cmapi again (#527), and the page shows the new answer", async () => {
    const { context, page, errors } = await quotaFresh();
    try {
      await manage(page, target);
      const approval = changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi from approver-platform" });
      const dryRuns = () => patches().filter((c) => c.query.dryRun === "true");
      await planOf(page, "medium");
      await approval.waitFor();
      assert.equal(dryRuns().length, 1);
      // The second answer differs from the first, so the page is seen to show the new one.
      await markNextPlan(page, dryRuns()[0].path, "Capacity reviewed again for this quota");
      await planOf(page);
      await waitFor(page, () => dryRuns().length === 2, "Plan change on the change that is planned asks again");
      await approval.getByText(/Capacity reviewed again for this quota\./).waitFor();
      assert.deepEqual(dryRuns().map((c) => c.body), [{ tier: "medium", justification: null }, { tier: "medium", justification: null }]);
      assert.equal(patches().length, 2, "planning writes nothing");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("Quota controls use the two write grants in the namespace's environment", async () => {
    // A named tier is the namespace's PATCH (namespaces:write) and custom sizes the quota's (quotas:write): a grant held only
    // in another environment offers nothing here (docs/14, "environments"; review of #908, M6).
    for (const quotaOnly of [false, true]) {
      const row = { ...target, tier: "custom" };
      const { context, page } = await quotaFresh({ quotas: [row] });
      const me = SAMPLES.operations.core_me.response.body;
      const read = ["objects:read", "clusters:read"];
      const roles = [
        { role: "local", permissions: [...read, quotaOnly ? "quotas:write" : "namespaces:write"], environments: [row.env] },
        { role: "elsewhere", permissions: [quotaOnly ? "namespaces:write" : "quotas:write"], environments: ["rnd"] }
      ];
      api.state.answers.push({ route: "GET /api/v1/me", status: 200,
        body: { ...me, access: { roles, permissions: [...read, "quotas:write", "namespaces:write"] } } });
      await manage(page, row);
      // Since main's #884 the form group is a group named "New size" too, around the toggle group: wait for one of them.
      const choices = changeCard(page).getByRole("group", { name: "New size" });
      await choices.first().waitFor();
      assert.equal(await choices.getByRole("button", { name: /^custom/ }).count(), Number(quotaOnly));
      assert.equal(await choices.getByRole("button", { name: /^medium/ }).count(), Number(!quotaOnly));
      assert.equal(await changeCard(page).getByLabel("requests.cpu (cores)").count(), Number(quotaOnly));
      await context.close();
    }
  });

  await check("An explicit named tier move can drop overrides even at the same size", async () => {
    // D2: a custom namespace whose sizes equal a named tier moves to it with the namespace PATCH and `tier` (review of #908, M8).
    const row = { ...target, tier: "custom" };
    const { page, context } = await quotaFresh({ quotas: [row] });
    await manage(page, row);
    const before = patches(row).length;
    await planOf(page, "small");
    // The stand-in's record of the call (as check 12 reads it): the browser's request object may hold no body to read.
    await changeCard(page).locator(".pf-v6-c-alert").first().waitFor();
    const sent = patches(row).slice(before).filter((c) => c.query.dryRun === "true");
    assert.equal(sent.length, 1, "the named move is planned, not taken for no change");
    assert.equal(sent[0].path, `/api/v1/clusters/${row.clusterId}/namespaces/${row.name}`);
    assert.deepEqual(sent[0].body, { tier: "small", justification: null });
    await context.close();
  });

  await check("12 Quotas change: custom sizes within the catalog's bounds; a lock opens its request; a viewer has no change form", async () => {
    {
      const { context, page, errors } = await quotaFresh();
      await manage(page, target);
      await changeCard(page).getByRole("group", { name: "New size" }).getByRole("button", { name: /^custom/ }).click();
      const cpu = changeCard(page).getByLabel("requests.cpu (cores)"), mem = changeCard(page).getByLabel("requests.memory (Gi)");
      assert.deepEqual([await cpu.inputValue(), await mem.inputValue()], ["8", "16"], "custom starts at the current quota");
      assert.deepEqual(await cpu.evaluate((el) => [el.min, el.max, el.step, el.required]), ["2", "32", "1", true], "the custom tier's bounds of the catalog");
      // Below the custom tier's minimum: the browser refuses it, and nothing is sent.
      await cpu.fill("1");
      await planOf(page);
      await page.waitForTimeout(300);
      assert.equal(patches().length, 0, "no plan of a value that the browser refuses");
      await cpu.fill("12");
      await mem.fill("24");
      await planOf(page);
      await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "approval" }).waitFor();
      assert.equal(patches().at(-1).path, `/api/v1/clusters/${target.clusterId}/namespaces/${target.name}/quota`, "custom sizes are the PATCH of the quota");
      assert.deepEqual(patches().at(-1).body, { hard: { "requests.cpu": "12", "requests.memory": "24Gi" }, justification: null });
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await quotaFresh();
      await manage(page, locked);
      const lock = changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: `Change in progress: ${locked.openRequest}` });
      await lock.waitFor();
      assert.match(await lock.innerText(), new RegExp(`${locked.openRequest} holds this namespace in cmapi\\. cmapi holds one open request per namespace, so another change is refused with 409 change-pending until this one closes\\.`));
      assert.equal(await changeCard(page).getByRole("button", { name: "Plan change" }).count(), 0, "no form while a request holds the namespace");
      await lock.getByRole("button", { name: "Open at current step" }).click();
      await page.waitForFunction((id) => location.hash === `#workflow?request=${id}`, locked.openRequest);
      assert.deepEqual(errors.filter((e) => !/status of 404/.test(e)), []);
      await context.close();
    }
    {
      const { context, page, errors } = await quotaFresh({ user: "viewer" });
      await manage(page, target);
      assert.equal(await changeCard(page).count(), 0, "the viewer holds no namespaces:write, so the change form is not shown");
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  // #310: the usage verdicts of the list and the live 14-day usage of a plan. The plan's usage is the API's PlanUsage, in the
  // units of the contract (millicores and bytes); the page writes cores and Gi as the mockup's table does (qc.usage).
  const GiB = 2 ** 30;
  const USAGE_OK = { state: "ok", reason: null, window: "14d", coverage: 0.98, evaluatedAt: "2026-11-25T02:00:00+00:00", units: { cpu: "millicores", memory: "bytes" },
    cpu: { now: 1200, avg7d: 1100, p95: 1800, peak: 2000, quota: 8000, newQuota: 16000, newOverPeak: 8 },
    memory: { now: 3 * GiB, avg7d: 3 * GiB, p95: 4 * GiB, peak: 5 * GiB, quota: 16 * GiB, newQuota: 32 * GiB, newOverPeak: 6.4 } };
  const blank = { now: null, avg7d: null, p95: null, peak: null, newOverPeak: null };
  const NO_SOURCE = "No usage source is configured on this instance (capacity.yaml usage.source is none), so there is no 14-day usage.";
  const USAGE_NONE = { ...USAGE_OK, state: "insufficient-data", reason: NO_SOURCE, coverage: null, evaluatedAt: null,
    cpu: { ...USAGE_OK.cpu, ...blank }, memory: { ...USAGE_OK.memory, ...blank } };
  const USAGE_DOWN = { ...USAGE_NONE, state: "unavailable", reason: "Thanos did not answer: CRC: ReadTimeout: timed out" };
  const usageRows = (page) => changeCard(page).locator("table[aria-label='Live usage · last 14 days'] tbody tr")
    .evaluateAll((trs) => trs.map((tr) => [...tr.children].map((td) => td.innerText.replace(/\s+/g, " ").trim())));
  const verdictCard = (page, r) => panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: `${r.name} on ${r.clusterId}` }) });

  await check("310 Quotas usage: each row's verdict and why, and a plan's live 14-day usage when Thanos answers, with insufficient data, and when it does not", async () => {
    const { context, page, errors } = await quotaFresh({ usage: USAGE_OK });
    await manage(page, target);
    // The detail: the verdict's pill, "Usage verdict" with the API's sentence, and the sweep's day.
    const card = verdictCard(page, target);
    assert.match(await card.innerText(), new RegExp(`${verdictText(target).replace(/[·]/g, ".")}[\\s\\S]*Usage verdict\\s+${target.verdictReason.replace(/[.()%?+]/g, "\\$&")}\\s+From the usage sweep of 2026-11-25\\.`));
    // Thanos answers: the mockup's table, and the check that reads it.
    await planOf(page, "medium");
    await changeCard(page).getByRole("heading", { name: "Live usage · last 14 days" }).waitFor();
    assert.deepEqual(await usageRows(page), [["cpu (cores)", "1.2", "1.1", "1.8", "2", "8 → 16", "8×"], ["memory (Gi)", "3", "3", "4", "5", "16 → 32", "6.4×"]]);
    assert.ok((await changeCard(page).locator("li").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim()).includes("✓ New quota vs 14-day peak cpu 8× · memory 6.4×"));
    assert.match(await changeCard(page).innerText(), new RegExp(`Read live from ${target.clusterId}'s Thanos for this plan; cached 10 minutes and not stored\\.`));
    // The API's approval names the rule that reads the ratio: the check warns, and says why.
    const planned = { ...SAMPLES.operations["namespaces_update_namespace:dryRun"].response.body, usage: USAGE_OK,
      approval: { ...SAMPLES.operations.namespaces_update_namespace.response.body.approval, reasons: ["dev change: 0 from approver-platform", "threshold requestToPeakRatio > 3: +1 approver-platform"] } };
    api.state.answers.push({ route: `PATCH /api/v1/clusters/${target.clusterId}/namespaces/${target.name}`, status: 200, body: planned });
    await planOf(page, "large");
    await changeCard(page).getByText("cpu 8× · memory 6.4× · adds an approval").waitFor();
    assert.ok((await changeCard(page).locator("li").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim()).includes("! New quota vs 14-day peak cpu 8× · memory 6.4× · adds an approval"));

    // No usage source: insufficient data, said, and no figure.
    api.state.usage = USAGE_NONE;
    await planOf(page, "medium");
    const none = changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "Insufficient data" });
    await none.waitFor();
    assert.doesNotMatch(await changeCard(page).innerText(), /Read live from/);
    assert.match(await none.innerText(), new RegExp(NO_SOURCE.replace(/[.()]/g, "\\$&")));
    assert.deepEqual(await usageRows(page), [["cpu (cores)", "—", "—", "—", "—", "8 → 16", "—"], ["memory (Gi)", "—", "—", "—", "—", "16 → 32", "—"]]);
    assert.ok((await changeCard(page).locator("li").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim()).includes("! New quota vs 14-day peak insufficient data"));

    // Thanos does not answer: the plan says so, and the API's approval adds the platform group.
    api.state.usage = USAGE_DOWN;
    await planOf(page, "large");
    const down = changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "Live usage unavailable" });
    await down.waitFor();
    assert.doesNotMatch(await changeCard(page).innerText(), /Read live from/);
    assert.match(await down.innerText(), /Thanos did not answer: CRC: ReadTimeout: timed out/);
    assert.ok((await changeCard(page).locator("li").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim()).includes("! New quota vs 14-day peak Thanos did not answer: a platform approval is added"));
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("310 Quotas at 1440 and 390 px: the fleet with its verdicts and a plan with live usage, and CRC's state with no usage source: insufficient data on every row and in the plan", async () => {
    const crc = quotasFrom(70, { verdicts: false });
    assert.ok(crc.every((r) => r.verdict === "insufficient-data" && r.verdictReason === NO_SOURCE), "the recorded row: the test instance has no usage source");
    for (const [name, quotas, usage, size] of [["verdicts", fleet, USAGE_OK, "medium"], ["insufficient-data", crc, USAGE_NONE, "medium"]]) {
      for (const width of [1440, 390]) {
        const { context, page, errors } = await quotaFresh({ quotas, usage, width });
        const shown = quotas.find((r) => r.name === target.name);
        await manage(page, shown);
        const pill = await panel(page).innerText();
        if (name === "insufficient-data") {
          assert.match(pill, /70 namespaces in scope · \d+ need attention/);
          assert.deepEqual(await chips(page, "Needs attention").then((c) => c.filter((t) => /^(Quota tight|Oversized|Idle) /.test(t))), ["Quota tight 0", "Oversized 0", "Idle 0"]);
          assert.ok((await quotaRows(page)).every((r) => r[7] === "insufficient-data"), "every row says insufficient data");
          assert.match(await verdictCard(page, shown).innerText(), new RegExp(`Usage verdict\\s+${NO_SOURCE.replace(/[.()]/g, "\\$&")}`));
        }
        await planOf(page, size);
        await changeCard(page).getByRole("heading", { name: "Live usage · last 14 days" }).waitFor();
        await settle(page);
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
        assert.ok(overflow <= 0, `${name} ${width}: no sideways scroll (${overflow})`);
        // The tab scrolls inside PatternFly's main area: the window grows to the tallest scroller, so the picture is the whole tab.
        const height = await page.evaluate(() => Math.max(...[...document.querySelectorAll("*")].map((el) => el.scrollHeight)));
        await page.setViewportSize({ width, height: height + 200 });
        await settle(page);
        await page.screenshot({ path: join(out, `quotas-310-${name}-${width}.png`), fullPage: true });
        const scan = await axeAtRest(page);
        assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe ${name} ${width}`);
        assert.deepEqual(errors, []);
        await context.close();
      }
    }
  });

  await check("12 Quotas refusals and states: loading, empty, a 403, a 5xx with Try again, a stale cursor, a refused plan and a 412", async () => {
    {
      const { context, page, errors } = await quotaFresh();
      api.state.delayMs = 700;
      await page.goto(`${portal.page}#quotas`);
      await page.getByRole("status").filter({ hasText: "Loading quotas…" }).waitFor();
      await page.locator("table[aria-label=Quotas] tbody tr").first().waitFor();
      assert.equal(await page.getByRole("status").filter({ hasText: "Loading quotas…" }).count(), 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await quotaFresh({ mode: "empty" });
      await open(page, "#quotas");
      await panel(page).getByText("No namespace on the nonprod instance matches these filters.").waitFor();
      assert.match(await panel(page).innerText(), /0 namespaces/);
      assert.equal(await panel(page).getByRole("heading", { name: /^Change quota/ }).count(), 0, "no namespace, no detail");
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await quotaFresh();
      expectedStatus = [403];
      api.state.answers.push({ route: "GET /api/v1/quotas", status: 403, body: { type: "https://cmapi.ephico2real.com/problems/forbidden", title: "forbidden", status: 403, code: "forbidden", detail: "Missing permission objects:read: no role in your token grants it (roles: ['cmapi-none'])" } });
      await open(page, "#quotas");
      await panel(page).getByRole("heading", { name: "You do not have permission to see quotas." }).waitFor();
      assert.match(await panel(page).innerText(), /Missing permission objects:read/);
      assert.equal(await panel(page).getByRole("button").count(), 0, "no action");
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await quotaFresh();
      expectedStatus = [500];
      api.state.answers.push({ route: "GET /api/v1/quotas", status: 500, body: { type: "https://cmapi.ephico2real.com/problems/internal-error", title: "internal-error", status: 500, code: "internal-error", detail: "The watch cache did not answer." } });
      await open(page, "#quotas");
      const alert = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "The quotas did not load." });
      await alert.waitFor();
      assert.match(await alert.innerText(), /The watch cache did not answer\./);
      await alert.getByRole("button", { name: "Try again" }).click();
      await page.locator("table[aria-label=Quotas] tbody tr").first().waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // A cursor that the API no longer takes: the mockup's callout, and its way back to the first page.
      const { context, page, errors } = await quotaFresh();
      expectedStatus = [400];
      await openQuotas(page);
      api.state.answers.push({ route: "GET /api/v1/quotas", status: 400, body: { type: "https://cmapi.ephico2real.com/problems/invalid-cursor", title: "invalid-cursor", status: 400, code: "invalid-cursor", detail: "Filters or sort changed since this cursor was issued" } });
      await page.getByRole("button", { name: "Next ›" }).first().click();
      const stale = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "This page link is out of date" });
      await stale.waitFor();
      assert.match(await stale.innerText(), /The filters or sort changed after it was made, so the API refused it \(400 invalid-cursor\) rather than show the wrong rows\./);
      await stale.getByRole("button", { name: "Back to the first page" }).click();
      await waitQuotaRange(page, "1–50 of 70 · A–Z");
      assert.equal(await stale.count(), 0, "the first page, with no cursor, is shown again");
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // A plan that the API refuses, then a change of the folder after the plan: the submit gets 412 and writes nothing.
      const { context, page, errors } = await quotaFresh();
      expectedStatus = [422, 412];
      await manage(page, target);
      api.state.answers.push({ route: `PATCH /api/v1/clusters/${target.clusterId}/namespaces/${target.name}`, status: 422, body: { type: "https://cmapi.ephico2real.com/problems/capacity-exceeded", title: "capacity-exceeded", status: 422, code: "capacity-exceeded", detail: "requests.cpu 32 does not fit on CRC" } });
      await planOf(page, "large");
      const refused = changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "Refused: capacity-exceeded" });
      await refused.waitFor();
      assert.match(await refused.innerText(), /requests\.cpu 32 does not fit on CRC/);
      await planOf(page, "medium");
      await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi" }).waitFor();
      assert.equal(await refused.count(), 0, "the refusal was of the other plan");
      api.state.etags.set(`${target.clusterId}/${target.name}`, "0123456789abcdef");
      await changeCard(page).getByRole("button", { name: "Submit change" }).click();
      const failed = changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "412 precondition-failed · nothing written" });
      await failed.waitFor();
      assert.match(await failed.innerText(), /No request was stored and nothing was written to Git\. The namespace changed in Git since you read it/);
      assert.equal(api.state.created, 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("R5 Quotas: the same change sent again after a lost answer keeps its Idempotency-Key; a changed one gets a new key", async () => {
    const { context, page, errors } = await quotaFresh();
    expectedStatus = [409];
    const route = `PATCH /api/v1/clusters/${target.clusterId}/namespaces/${target.name}`;
    await manage(page, target);
    await planOf(page, "medium");
    await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi" }).waitFor();
    // The API makes the request, and its answer is lost on the way.
    api.state.lose.add(route);
    await changeCard(page).getByRole("button", { name: "Submit change" }).click();
    await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "Not submitted" }).getByText(/The network did not answer\. Submit again: the same request is sent, and the API makes it at most once\./).waitFor();
    api.state.lose.clear();
    assert.equal(api.state.created, 1, "the lost answer's request was made");
    // The same change again: the same key, so the API answers with the request it made.
    await changeCard(page).getByRole("button", { name: "Submit change" }).click();
    await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" }).waitFor();
    const writes = () => patches().filter((c) => c.query.dryRun !== "true");
    assert.ok(writes().every((c) => c.key === writes()[0].key), "the retries of one change share one key");
    assert.equal(api.state.created, 1, "no second request");
    // A changed form is another change: planned again, then sent with a new key. The namespace is held now, so the API refuses it.
    await changeCard(page).getByLabel("Justification").fill("Launch week");
    await planOf(page);
    await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi" }).waitFor();
    await changeCard(page).getByRole("button", { name: "Submit change" }).click();
    await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "409 change-pending · nothing written" }).waitFor();
    assert.notEqual(writes().at(-1).key, writes()[0].key, "a changed body is sent with a new key");
    assert.equal(writes().at(-1).body.justification, "Launch week");
    assert.deepEqual(errors.filter((e) => !/net::ERR_EMPTY_RESPONSE/.test(e)), []);
    await context.close();
  });

  await check("F1 Quotas: a 412 reads the namespace again and plans on its new ETag; Submit never sends the stale ETag again", async () => {
    const { context, page, errors } = await quotaFresh();
    expectedStatus = [412];
    const where = `${target.clusterId}/${target.name}`;
    const reads = () => api.state.seen.filter((c) => c.method === "GET" && c.path === `/api/v1/clusters/${where.replace("/", "/namespaces/")}/quota`).length;
    const until = async (ok, why) => {
      const end = Date.now() + 5000;
      while (!ok()) {
        if (Date.now() > end) assert.fail(why());
        await page.waitForTimeout(50);
      }
    };
    await manage(page, target);
    const old = api.state.etags.get(where);
    await planOf(page, "medium");
    await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi" }).waitFor();
    // Another change reaches the folder in Git after the plan, so its etag moves on.
    const now = "0123456789abcdef";
    api.state.etags.set(where, now);
    const readsBefore = reads();
    await changeCard(page).getByRole("button", { name: "Submit change" }).click();
    await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "412 precondition-failed · nothing written" }).waitFor();
    const writes = () => patches().filter((c) => c.query.dryRun !== "true");
    // problem_docs.py, precondition-failed: "For a change, read the object again, and send the change with the new ETag in If-Match".
    await until(() => reads() > readsBefore, () => `the namespace was not read again after the 412 (GETs: ${reads()})`);
    await until(() => patches().some((c) => c.query.dryRun === "true" && c.ifMatch === `"${now}"`),
      () => `the change was not planned again on the new etag; the PATCHes were ${JSON.stringify(patches().map((c) => [c.query.dryRun ?? "write", c.ifMatch]))}`);
    await changeCard(page).locator("li").filter({ hasText: `If-Match matches the current ETag ${now}` }).waitFor();
    await changeCard(page).getByRole("button", { name: "Submit change" }).click();
    await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" }).waitFor();
    assert.equal(writes().filter((c) => c.ifMatch === `"${old}"`).length, 1, "the stale etag was sent one time, never again");
    assert.equal(writes().at(-1).ifMatch, `"${now}"`, "the change went with the etag that the page read again");
    assert.ok(writes().every((c) => c.key === writes()[0].key), "the same body keeps its key across the new etag");
    assert.deepEqual(writes().at(-1).body, { tier: "medium", justification: null });
    assert.equal(api.state.created, 1);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("R6 a double click on Submit change sends one write", async () => {
    const { context, page, errors } = await quotaFresh();
    await manage(page, target);
    await planOf(page, "medium");
    await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi" }).waitFor();
    api.state.delayMs = 300;
    await changeCard(page).getByRole("button", { name: "Submit change" }).dblclick();
    await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" }).waitFor();
    await page.waitForTimeout(800);
    const writes = patches().filter((c) => c.query.dryRun !== "true").length;
    console.log(`  writes on a double click of Submit change: ${writes}`);
    assert.equal(writes, 1);
    assert.equal(await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "409" }).count(), 0);
    assert.deepEqual(errors, []);
    await context.close();
    // Two submits in one task: the page's "sending" state cannot have reached React yet, so only the one-at-a-time guard
    // of the hook (useOneAtATime) stands between them and a second write.
    const second = await quotaFresh();
    await manage(second.page, target);
    await planOf(second.page, "medium");
    await changeCard(second.page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi" }).waitFor();
    api.state.delayMs = 300;
    await changeCard(second.page).locator("form").evaluate((form) => { form.requestSubmit(); form.requestSubmit(); });
    await changeCard(second.page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" }).waitFor();
    await second.page.waitForTimeout(800);
    const together = patches().filter((c) => c.query.dryRun !== "true").length;
    console.log(`  writes on two submits in one task: ${together}`);
    assert.equal(together, 1);
    assert.deepEqual(second.errors, []);
    await second.context.close();
  });

  // #366: operators protect a namespace from deletion. The badge is everyone's, from the API's protectedBy; the control and the
  // create box are an operator's, from /me's operator and operatorEnvironments. Each body names the protection label only.
  const PROTECTION = "cmapi.net/protected=true";
  const protectedTarget = named.find((r) => r.env === "dev" && r.tier === "small" && !r.openRequest && r !== target);
  const detailCard = (page, r) => panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: `${r.name} on ${r.clusterId}` }) });
  const dialog = (page) => page.getByRole("dialog");
  const protectFresh = async (user, protection = []) => {
    const opened = await quotaFresh({ user });
    api.state.protection = new Map([[`${protectedTarget.clusterId}/${protectedTarget.name}`, protection]]);
    await manage(opened.page, protectedTarget);
    return opened;
  };

  await check("19 Protection: everyone sees the badge and why a delete request is refused; only an operator has the control", async () => {
    for (const [user, control] of [["viewer", null], ["requester", null], ["operator", "Remove protection"]]) {
      const { context, page, errors } = await protectFresh(user, [PROTECTION, "do-not-delete=true"]);
      const card = detailCard(page, protectedTarget);
      await card.getByText("Protected", { exact: true }).waitFor();
      assert.match(await card.innerText(), /cmapi refuses a delete request for this namespace \(422 namespace-protected\): cmapi\.net\/protected=true, do-not-delete=true\./, user);
      assert.equal(await card.getByRole("button", { name: /protect/i }).count(), control ? 1 : 0, `${user}: the control`);
      if (control) assert.equal(await card.getByRole("button", { name: control }).count(), 1);
      assert.deepEqual(errors, []);
      await context.close();
    }
    // Not protected: no badge, and the operator's control protects.
    const { context, page, errors } = await protectFresh("operator");
    const card = detailCard(page, protectedTarget);
    await card.getByRole("button", { name: "Protect from deletion" }).waitFor();
    assert.equal(await card.getByText("Protected", { exact: true }).count(), 0);
    assert.doesNotMatch(await card.innerText(), /cmapi refuses a delete request/);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("19 Protection: the operator's dialog plans exactly the label with If-Match, shows the approval, and submits that body with one key", async () => {
    const { context, page, errors } = await protectFresh("operator");
    const etag = api.state.etags.get(`${protectedTarget.clusterId}/${protectedTarget.name}`);
    const writes = () => patches(protectedTarget);
    await detailCard(page, protectedTarget).getByRole("button", { name: "Protect from deletion" }).click();
    await dialog(page).getByRole("heading", { name: "Protect from deletion" }).waitFor();
    assert.match(await dialog(page).innerText(), new RegExp(`This sends a request to add cmapi\.net/protected=true to ${protectedTarget.name}\.`));
    const approval = dialog(page).locator(".pf-v6-c-alert").filter({ hasText: "No approval needed" });
    await approval.waitFor();
    assert.deepEqual(writes().map((c) => ({ query: c.query, ifMatch: c.ifMatch, key: c.key, body: c.body })),
      [{ query: { dryRun: "true" }, ifMatch: `"${etag}"`, key: null, body: { labels: { "cmapi.net/protected": "true" } } }], "the plan: the label only");
    await dialog(page).getByLabel("Justification").fill("Shared ledger, never delete");
    // The first answer is lost on the way: Submit again sends the same request with the same key.
    const route = `PATCH /api/v1/clusters/${protectedTarget.clusterId}/namespaces/${protectedTarget.name}`;
    api.state.lose.add(route);
    await dialog(page).getByRole("button", { name: "Submit request" }).click();
    await dialog(page).locator(".pf-v6-c-alert").filter({ hasText: "Not submitted" }).waitFor();
    api.state.lose.clear();
    await dialog(page).getByRole("button", { name: "Submit request" }).click();
    await dialog(page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" }).waitFor();
    const sent = writes().filter((c) => c.query.dryRun !== "true");
    assert.ok(sent.length >= 2, `the lost write and the second (${sent.length})`);
    assert.deepEqual(sent.map((c) => c.key), sent.map(() => sent[0].key), "the same change keeps its Idempotency-Key");
    assert.equal(api.state.created, 1, "the API made one request");
    assert.deepEqual(sent[0].body, { labels: { "cmapi.net/protected": "true" }, justification: "Shared ledger, never delete" }, "the label and the reason, nothing else");
    assert.equal(sent.at(-1).ifMatch, `"${etag}"`);
    assert.match(sent[0].key, /^[0-9a-f-]{36}$/);
    assert.equal(await dialog(page).getByRole("status").filter({ hasText: "202 Accepted" }).count(), 1, "the outcome is a status message");
    await dialog(page).getByRole("button", { name: "Open at current step" }).click();
    await page.waitForFunction(() => location.hash.startsWith("#workflow?request="));
    assert.deepEqual(errors.filter((e) => !/net::ERR_EMPTY_RESPONSE/.test(e)), []);
    await context.close();
  });

  await check("1016-P Protection: a dialog opened offline waits for a connection: it says so, the plan of the opening before is not shown, Submit request is off and nothing is sent; online again the plan is sent once", async () => {
    const { context, page, errors } = await protectFresh("operator");
    try {
      const opener = detailCard(page, protectedTarget).getByRole("button", { name: "Protect from deletion" });
      const approval = dialog(page).locator(".pf-v6-c-alert").filter({ hasText: "No approval needed" });
      const submit = dialog(page).getByRole("button", { name: "Submit request" });
      const dryRuns = () => patches(protectedTarget).filter((c) => c.query.dryRun === "true");
      await opener.click();
      await approval.waitFor();
      await dialog(page).getByRole("button", { name: "Cancel" }).click();
      await dialog(page).waitFor({ state: "detached" });
      await goOffline(page);
      await opener.click();
      await dialog(page).getByText(HELD_PLAN).waitFor();
      assert.equal(await approval.count(), 0, "the plan of the opening before is not this one's");
      assert.equal(await submit.isDisabled(), true, "no submit without a plan");
      assert.equal(dryRuns().length, 1, "no dry run is sent offline");
      await goOnline(page);
      await approval.waitFor();
      assert.equal(dryRuns().length, 2, "online again, the plan that waited is sent once");
      assert.equal(await submit.isDisabled(), false);
      assert.equal(await dialog(page).getByText(HELD_PLAN).count(), 0);
      assert.equal(patches(protectedTarget).length, 2, "nothing but the dry runs was sent");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("19 Protection: an operator limited to rnd has the control and the create box in rnd, and neither in dev", async () => {
    const onRnd = named.find((r) => r.env === "rnd" && !r.openRequest);
    const { context, page, errors } = await quotaFresh({ user: "rndOperator" });
    await manage(page, protectedTarget);
    await detailCard(page, protectedTarget).getByText(/ETag [0-9a-f]{16}/).waitFor();     // the namespace was read
    assert.equal(await detailCard(page, protectedTarget).getByRole("button", { name: /protect/i }).count(), 0, "dev: not an operator there");
    await manage(page, onRnd);
    await detailCard(page, onRnd).getByRole("button", { name: "Protect from deletion" }).waitFor();
    // The create form: the box follows operatorEnvironments, not a permission held somewhere.
    await newTab(page);
    const envs = panel(page).getByRole("group", { name: "Environment" });
    await envs.getByRole("button", { name: "dev" }).click();
    await panel(page).getByLabel("Justification").waitFor();
    assert.equal(await panel(page).getByLabel("Protect from deletion").count(), 0, "dev: not an operator there");
    await envs.getByRole("button", { name: "rnd" }).click();
    await panel(page).getByLabel("Protect from deletion").waitFor();
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("19 Protection: removing it sends null, needs approver-platform, and says what still protects; Cancel sends nothing", async () => {
    const { context, page, errors } = await protectFresh("operator", [PROTECTION, "do-not-delete=true"]);
    const opener = detailCard(page, protectedTarget).getByRole("button", { name: "Remove protection" });
    await opener.click();
    await dialog(page).getByRole("heading", { name: "Remove protection" }).waitFor();
    await dialog(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi from approver-platform" }).waitFor();
    assert.match(await dialog(page).innerText(), /Still protected by do-not-delete=true/);
    assert.match(await dialog(page).innerText(), /threshold sensitiveKeyChanged: \+1 approver-platform/);
    assert.deepEqual(patches(protectedTarget).map((c) => c.body), [{ labels: { "cmapi.net/protected": null } }], "removal is null, never \"false\"");
    await dialog(page).getByRole("button", { name: "Cancel" }).click();
    await dialog(page).waitFor({ state: "detached" });
    assert.equal(patches(protectedTarget).filter((c) => c.query.dryRun !== "true").length, 0, "Cancel writes nothing");
    // PatternFly's focus trap gives the focus back after the dialog leaves the DOM, not with it: wait for it, with a bound.
    await page.waitForFunction(() => document.activeElement?.textContent === "Remove protection", null, { timeout: 5_000 });
    await opener.click();
    await dialog(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi" }).waitFor();
    await dialog(page).getByRole("button", { name: "Submit request" }).click();
    await dialog(page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" }).waitFor();
    assert.match(await dialog(page).innerText(), /Waiting for 1 approval in cmapi \(approver-platform\)/);
    assert.deepEqual(patches(protectedTarget).filter((c) => c.query.dryRun !== "true").map((c) => c.body), [{ labels: { "cmapi.net/protected": null }, justification: null }]);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("19 Protection: a 412 reads the namespace again and plans on its new ETag; a refusal shows its code", async () => {
    const { context, page, errors } = await protectFresh("operator");
    const key = `${protectedTarget.clusterId}/${protectedTarget.name}`;
    const old = api.state.etags.get(key);
    api.state.etags.set(key, "0123456789abcdef");
    expectedStatus = [412];
    await detailCard(page, protectedTarget).getByRole("button", { name: "Protect from deletion" }).click();
    await dialog(page).locator(".pf-v6-c-alert").filter({ hasText: "No approval needed" }).waitFor();
    assert.deepEqual(patches(protectedTarget).map((c) => c.ifMatch), [`"${old}"`, "\"0123456789abcdef\""], "the stale etag once, then the namespace's new one");
    assert.equal(await dialog(page).locator(".pf-v6-c-alert").filter({ hasText: "precondition-failed" }).count(), 0);
    expectedStatus = [412, 403];
    api.state.answers.push({ route: `PATCH /api/v1/clusters/${key.replace("/", "/namespaces/")}`, status: 403,
      body: { type: "https://cmapi.ephico2real.com/problems/forbidden", title: "forbidden", status: 403, code: "forbidden", detail: `Needs namespaces:protect in ${protectedTarget.env}. Keys: cmapi.net/protected.` } });
    const meBefore = calls("/api/v1/me").length;
    await dialog(page).getByRole("button", { name: "Submit request" }).click();
    await dialog(page).locator(".pf-v6-c-alert").filter({ hasText: "403 forbidden · nothing written" }).waitFor();
    for (let i = 0; i < 20 && calls("/api/v1/me").length === meBefore; i++) await page.waitForTimeout(100);
    assert.ok(calls("/api/v1/me").length > meBefore, "a 403 reads /me again");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("19 New namespace: Protect from deletion for an operator, absent for a requester; the body has the label only when checked", async () => {
    {
      const { context, page, errors } = await fresh();
      await newTab(page);
      assert.equal(await panel(page).getByLabel("Protect from deletion").count(), 0, "a requester has no box");
      assert.deepEqual(errors, []);
      await context.close();
    }
    const { context, page, errors } = await fresh({ user: "operator" });
    await newTab(page);
    await fillForm(page);
    const box = panel(page).getByLabel("Protect from deletion");
    assert.equal(await box.isChecked(), false);
    await checkButton(page).click();
    await panel(page).locator(".pf-v6-c-alert").filter({ hasText: PASSED }).waitFor();
    assert.deepEqual(posts().at(-1).body.labels, { "cmapi.net/team": "payments" }, "unchecked: no protection key at all");
    await box.check();
    assert.match(await panel(page).innerText(), /Operators only\. Adds cmapi\.net\/protected=true: cmapi refuses a delete request for this namespace until an operator removes it\./);
    await checkButton(page).click();
    await panel(page).locator(".pf-v6-c-alert").filter({ hasText: PASSED }).waitFor();
    assert.deepEqual(posts().at(-1).body.labels, { "cmapi.net/team": "payments", "cmapi.net/protected": "true" });
    await panel(page).getByRole("button", { name: "Submit request" }).click();
    await page.waitForFunction(() => location.hash.startsWith("#workflow?request="));
    assert.deepEqual(posts().at(-1).body.labels, { "cmapi.net/team": "payments", "cmapi.net/protected": "true" }, "the submit sends the planned body");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("19 Protection at 390 and 1440 px in each theme, with the dialog open, and axe", async () => {
    for (const width of [390, 1440]) {
      const { context, page, errors } = await quotaFresh({ user: "operator", width });
      api.state.protection = new Map([[`${protectedTarget.clusterId}/${protectedTarget.name}`, [PROTECTION]]]);
      await manage(page, protectedTarget);
      await detailCard(page, protectedTarget).getByText("Protected", { exact: true }).waitFor();
      for (const theme of ["light", "dark"]) {
        await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
        await settle(page);
        const card = detailCard(page, protectedTarget);
        await card.scrollIntoViewIfNeeded();
        await card.screenshot({ path: join(out, `protection-${width}-${theme}.png`) });
        const scan = await axeAtRest(page);
        assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe at ${width} ${theme}`);
        await card.getByRole("button", { name: "Remove protection" }).click();
        await dialog(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi" }).waitFor();
        await settle(page);
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
        assert.ok(overflow <= 0, `${width} ${theme}: no sideways scroll with the dialog open (${overflow})`);
        await page.screenshot({ path: join(out, `protection-dialog-${width}-${theme}.png`) });
        const modal = await axeAtRest(page, { include: [".pf-v6-c-modal-box"] });
        assert.deepEqual(modal.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe on the dialog at ${width} ${theme}`);
        await dialog(page).getByRole("button", { name: "Cancel" }).click();
        await dialog(page).waitFor({ state: "detached" });
      }
      assert.deepEqual(errors, []);
      await context.close();
    }
    for (const width of [390, 1440]) {
      const { context, page, errors } = await fresh({ user: "operator", width });
      await newTab(page);
      for (const theme of ["light", "dark"]) {
        await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
        await settle(page);
        const group = panel(page).locator(".pf-v6-c-form__group").filter({ hasText: "Deletion protection" });
        await group.getByLabel("Protect from deletion").check();
        await group.scrollIntoViewIfNeeded();
        await group.screenshot({ path: join(out, `protection-create-${width}-${theme}.png`) });
      }
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  // #150 and #840: the actions on a request and a namespace, the event labels and the rebuilt request, on the stand-in. Each
  // expectation is written from the mockup (Main.dc.html: ACT_DEFS, offerOf, actPanel, quotaView's qdel, EVENT_LABELS) and the
  // service's words (routers/requests.py, routers/admin.py, core/lifecycle.py, core/authz.py), not from the page's code.
  const ev = (event, status, by = "ola", note = "") => ({ at: "2026-12-02T09:00:00.000000Z", by, event, note, status });
  const pendingReq = requestWith(synced, { requestId: "req-20261202-0101", namespace: "cart-dev", status: "pending_approval", pr: null, mergeSha: null,
    events: [ev("plan_needs_approval", "pending_approval")] });
  const failedReq = requestWith(synced, { requestId: "req-20261202-0102", namespace: "carts-dev", status: "failed", mergeSha: null,
    events: [ev("plan_auto_approved", "approved"), ev("branch_pushed", "approved", "cmapi-bot"), ev("pr_opened", "pr_open", "cmapi-bot"), ev("pr_failed", "failed", "ci", "checks failed")] });
  const syncFailedReq = requestWith(synced, { requestId: "req-20261202-0103", namespace: "orders-dev", status: "sync_failed",
    events: [...synced.events.slice(0, -1), ev("sync_timeout", "sync_failed", "worker", "orders-dev does not match the plan")] });
  const pruneReq = { ...requestWith(synced, { requestId: "req-20261202-0104", namespace: "old-dev", status: "awaiting_prune",
    events: [...synced.events.slice(0, -1).map((e) => ({ ...e })), ev("prune_pending", "awaiting_prune", "cmapi-deliverer", "Prune=confirm: waiting for an operator to confirm the prune")] }), action: "delete" };
  const reqRow = (page, id) => panel(page).locator("table[aria-label=Requests] tbody tr").filter({ hasText: id });
  const kebab = (page, id) => reqRow(page, id).getByRole("button", { name: `Actions on ${id}` });
  const actCard = (page) => panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: "Actions on this request" }) });
  const actionPosts = (path) => api.state.seen.filter((c) => c.method === "POST" && c.path === path);
  // The dialog's own Close, in its footer: PatternFly's ModalHeader adds an X button with the same name.
  const closeOf = (page) => dialog(page).locator(".pf-v6-c-modal-box__footer").getByRole("button", { name: "Close" });
  const alertIn = (scope, text) => scope.locator(".pf-v6-c-alert").filter({ hasText: text });
  const actionShots = join(out, "actions");
  mkdirSync(actionShots, { recursive: true });
  const problem409 = (code, detail) => ({ type: `https://cmapi.ephico2real.com/problems/${code}`, title: code.replace(/-/g, " "), status: 409, code, detail });

  await check("150-R Requests: each row's kebab offers only what the person may take; Keep sends nothing; Cancel sends one :cancel and shows the API's 200", async () => {
    const { context, page, errors } = await fresh({ items: [pendingReq, synced] });
    await open(page, "#requests");
    await reqRow(page, pendingReq.requestId).waitFor();
    assert.equal(await kebab(page, synced.requestId).count(), 0, "a finished request has no menu");
    await panel(page).getByText("Cancel, Retry, Revert and Confirm prune show only where ola may take them, each with a confirmation step. Open a request to see why an action is not offered.").waitFor();
    await kebab(page, pendingReq.requestId).click();
    const items = page.getByRole("menuitem");
    await items.first().waitFor();
    assert.deepEqual((await items.allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim()), ["Cancel your request"], "the requester's own pending request: Cancel only, with why");
    await settle(page);
    await page.screenshot({ path: join(actionShots, "requests-kebab-1440-light.png") });
    await items.first().click();
    await dialog(page).getByRole("heading", { name: `Cancel ${pendingReq.requestId}?` }).waitFor();
    assert.match(await dialog(page).innerText(), /This withdraws the request\. Nothing is in Git yet, so nothing there changes\./);
    assert.match(await dialog(page).innerText(), /requests:cancel in dev, as the requester/);
    await dialog(page).getByRole("button", { name: "Keep request" }).click();
    await dialog(page).waitFor({ state: "detached" });
    assert.equal(actionPosts(`/api/v1/requests/${pendingReq.requestId}:cancel`).length, 0, "Keep sends nothing");
    await kebab(page, pendingReq.requestId).click();
    await page.getByRole("menuitem").first().click();
    await settle(page);
    await page.screenshot({ path: join(actionShots, "cancel-confirm-1440-light.png") });
    await dialog(page).getByRole("button", { name: "Cancel request" }).click();
    await alertIn(dialog(page), `200 OK · ${pendingReq.requestId} · cancelled`).waitFor();
    assert.match(await dialog(page).locator("pre, code").first().innerText(), /"status": "cancelled"/);
    await settle(page);
    await page.screenshot({ path: join(actionShots, "cancel-200-1440-light.png") });
    assert.equal(actionPosts(`/api/v1/requests/${pendingReq.requestId}:cancel`).length, 1, "one :cancel");
    await closeOf(page).click();
    await reqRow(page, pendingReq.requestId).getByText("cancelled", { exact: true }).waitFor();
    assert.equal(await kebab(page, pendingReq.requestId).count(), 0, "a cancelled request has no menu");
    assert.deepEqual(errors, []);
    await context.close();
    // A viewer is offered nothing.
    const viewer = await fresh({ user: "viewer", items: [pendingReq, synced] });
    await open(viewer.page, "#requests");
    await reqRow(viewer.page, pendingReq.requestId).waitFor();
    assert.equal(await panel(viewer.page).getByRole("button", { name: /^Actions on / }).count(), 0);
    assert.deepEqual(viewer.errors, []);
    await viewer.context.close();
  });

  await check("150-W Workflow: each action offered, or not with the API's reason; Retry asks first; a 409 change-pending in the API's words, then a 200", async () => {
    const { context, page, errors } = await fresh({ user: "operator", items: [failedReq] });
    await open(page, `#workflow?request=${failedReq.requestId}`);
    await actCard(page).waitFor();
    const text = (await actCard(page).innerText()).replace(/\s+/g, " ");
    assert.match(text, /The request is failed now\. What cmapi\.operator is offered, and why the rest is not:/);
    assert.match(text, /Cancel only before an apply or a merge starts: pending_approval, approved or pr_open\. This request is failed\./);
    assert.match(text, /Retry requests:retry in dev/);
    assert.match(text, /Revert only a sync_failed request\. This one is failed\./);
    assert.match(text, /Confirm prune only for a delete\./);
    assert.deepEqual(await actCard(page).getByRole("button").allInnerTexts(), ["Retry"], "only Retry is a button");
    await actCard(page).scrollIntoViewIfNeeded();
    await settle(page);
    await actCard(page).screenshot({ path: join(actionShots, "workflow-actions-1440-light.png") });
    const route = `POST /api/v1/requests/${failedReq.requestId}:retry`;
    api.state.answers.push({ route, status: 409, body: problem409("change-pending", `req-20261202-0999 holds ${failedReq.namespace}`) });
    expectedStatus = [409];
    await actCard(page).getByRole("button", { name: `Retry ${failedReq.requestId}` }).click();
    await dialog(page).getByRole("heading", { name: `Retry ${failedReq.requestId}?` }).waitFor();
    assert.match(await dialog(page).innerText(), /Pushes the branch and opens the pull request again\./);
    assert.equal(actionPosts(`/api/v1/requests/${failedReq.requestId}:retry`).length, 0, "D3: nothing is sent before the confirmation");
    await settle(page);
    await page.screenshot({ path: join(actionShots, "retry-confirm-1440-light.png") });
    await dialog(page).getByRole("button", { name: "Retry", exact: true }).click();
    await alertIn(dialog(page), "409 change-pending · not retried").waitFor();
    assert.match(await dialog(page).innerText(), new RegExp(`req-20261202-0999 holds ${failedReq.namespace}`));
    await settle(page);
    await page.screenshot({ path: join(actionShots, "retry-409-1440-light.png") });
    await closeOf(page).click();
    await actCard(page).getByRole("button", { name: `Retry ${failedReq.requestId}` }).click();
    await dialog(page).getByRole("button", { name: "Retry", exact: true }).click();
    await alertIn(dialog(page), `200 OK · ${failedReq.requestId} · retry queued`).waitFor();
    await closeOf(page).click();
    await actCard(page).getByText(/^The request is approved now\./).waitFor();
    assert.equal(actionPosts(`/api/v1/requests/${failedReq.requestId}:retry`).length, 2);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("150-V Revert: offered on a merged sync_failed request and queued with a 200; never merged says the API's 409", async () => {
    const neverMerged = requestWith(syncFailedReq, { requestId: "req-20261202-0105", status: "sync_failed", events: syncFailedReq.events, mergeSha: null });
    const { context, page, errors } = await fresh({ user: "operator", items: [syncFailedReq, neverMerged] });
    await open(page, `#workflow?request=${neverMerged.requestId}`);
    await actCard(page).waitFor();
    assert.match((await actCard(page).innerText()).replace(/\s+/g, " "),
      new RegExp(`Revert 409 invalid-transition: "${neverMerged.requestId} was never merged: there is nothing in Git to revert; :retry applies it again"\\.`));
    await open(page, `#workflow?request=${syncFailedReq.requestId}`);
    await actCard(page).getByRole("button", { name: `Revert ${syncFailedReq.requestId}` }).click();
    await dialog(page).getByRole("heading", { name: `Revert ${syncFailedReq.requestId}?` }).waitFor();
    assert.match(await dialog(page).innerText(), new RegExp(`restores clusters/CRC/namespaces/${syncFailedReq.namespace}/ as it was before the plan`));
    await dialog(page).getByRole("button", { name: "Revert request" }).click();
    await alertIn(dialog(page), `200 OK · ${syncFailedReq.requestId} · revert queued`).waitFor();
    await settle(page);
    await page.screenshot({ path: join(actionShots, "revert-200-1440-light.png") });
    assert.equal(actionPosts(`/api/v1/requests/${syncFailedReq.requestId}:revert`).length, 1);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("150-P Confirm prune: offered on a cluster in apply delivery only; off until the namespace's name is typed; sends the namespace and cluster", async () => {
    const { context, page, errors } = await fresh({ user: "operator", items: [pruneReq] });
    await open(page, `#workflow?request=${pruneReq.requestId}`);
    await actCard(page).getByRole("button", { name: `Confirm prune ${pruneReq.requestId}` }).click();
    await dialog(page).getByRole("heading", { name: `Confirm the prune of ${pruneReq.namespace}?` }).waitFor();
    const go = dialog(page).getByRole("button", { name: "Confirm prune", exact: true });
    assert.equal(await go.isDisabled(), true, "D4: off before the name is typed");
    await dialog(page).getByLabel(`Type ${pruneReq.namespace} to confirm`).fill("old");
    assert.equal(await go.isDisabled(), true, "off for another name");
    await dialog(page).getByLabel(`Type ${pruneReq.namespace} to confirm`).fill(pruneReq.namespace);
    assert.equal(await go.isDisabled(), false);
    await settle(page);
    await page.screenshot({ path: join(actionShots, "prune-confirm-1440-light.png") });
    await go.click();
    await alertIn(dialog(page), `200 OK · ${pruneReq.requestId} · prune confirmed`).waitFor();
    await settle(page);
    await page.screenshot({ path: join(actionShots, "prune-200-1440-light.png") });
    assert.deepEqual(actionPosts("/api/v1/admin/prune:confirm").map((c) => c.body), [{ namespace: pruneReq.namespace, clusterId: pruneReq.clusterId }]);
    assert.deepEqual(errors, []);
    await context.close();
    // D2: on a cluster that Argo CD delivers to, the worker writes prune_pending as argocd, and the prune is confirmed there.
    const argoReq = { ...pruneReq, events: pruneReq.events.map((e) => (e.event === "prune_pending" ? { ...e, by: "argocd" } : e)) };
    const argo = await fresh({ user: "operator", items: [argoReq] });
    await open(argo.page, `#workflow?request=${argoReq.requestId}`);
    await actCard(argo.page).getByText(/^CRC delivers through Argo CD, so the prune is confirmed in Argo CD \(Prune=confirm\)/).waitFor();
    assert.equal(await actCard(argo.page).getByRole("button", { name: /^Confirm prune/ }).count(), 0);
    assert.deepEqual(argo.errors, []);
    await argo.context.close();
  });

  const deleteTarget = named.find((r) => r.env === "dev" && !r.openRequest && r !== target && r !== protectedTarget);
  const deleteCard = (page) => panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: /^Delete namespace · / }) });
  const deletes = (r) => api.state.seen.filter((c) => c.method === "DELETE" && c.path === `/api/v1/clusters/${r.clusterId}/namespaces/${r.name}`);

  await check("150-D Delete namespace: not offered to a viewer, on a protected namespace or a held one, each with the API's reason", async () => {
    for (const [user, r, protection, want] of [
      ["viewer", deleteTarget, [], /^Not offered: your roles cannot delete a namespace.*Deleting needs namespaces:write in dev\. The API answers 403 forbidden: "Missing permission namespaces:write: no role in your token grants it \(roles: \['cmapi-viewer'\]\)"\./s],
      ["requester", deleteTarget, ["cmapi.net/protected=true"], /^Not offered: the namespace is protected.*It carries cmapi\.net\/protected=true\. The API answers 422 namespace-protected: "Protected namespaces cannot be deleted"\./s],
      ["requester", locked, [], new RegExp(`^Not offered: a request holds the namespace.*The API answers 409 change-pending: "${locked.openRequest} holds ${locked.name}"\\.`, "s")]]) {
      const { context, page, errors } = await quotaFresh({ user });
      api.state.protection = new Map([[`${r.clusterId}/${r.name}`, protection]]);
      await manage(page, r);
      const callout = deleteCard(page).locator(".pf-v6-c-alert");
      await callout.waitFor();
      assert.match((await callout.innerText()).replace(/[ \t]+/g, " ").replace(/^.*alert:\s*/, ""), want, `${user} on ${r.name}`);
      assert.equal(await deleteCard(page).getByRole("button", { name: "Delete namespace" }).count(), 0, `${user}: no button`);
      assert.equal(deletes(r).length, 0, "nothing sent");
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("150-D Delete namespace: the dry run with If-Match first, then one DELETE with that If-Match and one Idempotency-Key, sent again after a lost answer", async () => {
    const { context, page, errors } = await quotaFresh({ user: "requester" });
    await manage(page, deleteTarget);
    await deleteCard(page).getByRole("button", { name: "Delete namespace" }).click();
    await dialog(page).getByRole("heading", { name: `Delete ${deleteTarget.name} from ${deleteTarget.clusterId}?` }).waitFor();
    await dialog(page).getByText("1 from approver-platform", { exact: true }).waitFor();
    const etag = api.state.etags.get(`${deleteTarget.clusterId}/${deleteTarget.name}`);
    assert.deepEqual(deletes(deleteTarget).map((c) => ({ query: c.query, ifMatch: c.ifMatch, key: c.key })), [{ query: { dryRun: "true" }, ifMatch: `"${etag}"`, key: null }], "the dry run only");
    assert.match(await dialog(page).innerText(), new RegExp(`clusters/CRC/namespaces/${deleteTarget.name}/: .*namespace\\.yaml`));
    await settle(page);
    await page.screenshot({ path: join(actionShots, "delete-confirm-1440-light.png") });
    const route = `DELETE /api/v1/clusters/${deleteTarget.clusterId}/namespaces/${deleteTarget.name}`;
    api.state.lose.add(route);
    await dialog(page).getByRole("button", { name: "Delete namespace" }).click();
    await alertIn(dialog(page), "Not submitted").waitFor();
    api.state.lose.clear();
    await dialog(page).getByRole("button", { name: "Delete namespace" }).click();
    await alertIn(dialog(page), /^.*202 Accepted · req-/).waitFor();
    await settle(page);
    await page.screenshot({ path: join(actionShots, "delete-202-1440-light.png") });
    const sent = deletes(deleteTarget).filter((c) => c.query.dryRun !== "true");
    assert.ok(sent.length >= 2, `the lost delete and the second (${sent.length})`);
    assert.deepEqual(sent.map((c) => c.key), sent.map(() => sent[0].key), "the same delete keeps its Idempotency-Key");
    assert.match(sent[0].key, /^[0-9a-f-]{36}$/);
    assert.ok(sent.every((c) => c.ifMatch === `"${etag}"`), "each with the etag it was planned at");
    assert.equal(api.state.created, 1, "the API made one request");
    await closeOf(page).click();
    await deleteCard(page).getByText(/Delete requested · req-\d{8}-\d{4} · pending_approval$/).waitFor();
    assert.equal(await deleteCard(page).getByRole("button", { name: "Delete namespace" }).count(), 0, "not offered twice");
    assert.deepEqual(errors.filter((e) => !/net::ERR_EMPTY_RESPONSE/.test(e)), []);
    await context.close();
    // Another request took the namespace after the dry run: the API's 409 change-pending, and nothing was opened.
    const again = await quotaFresh({ user: "requester" });
    await manage(again.page, deleteTarget);
    await deleteCard(again.page).getByRole("button", { name: "Delete namespace" }).click();
    await dialog(again.page).getByText("1 from approver-platform", { exact: true }).waitFor();
    // The dry run has the same route: the refusal is queued after it answered.
    api.state.answers.push({ route, status: 409, body: problem409("change-pending", `req-20261202-0998 holds ${deleteTarget.name}`) });
    expectedStatus = [409];
    await dialog(again.page).getByRole("button", { name: "Delete namespace" }).click();
    await alertIn(dialog(again.page), "409 change-pending · not deleted").waitFor();
    assert.match(await dialog(again.page).innerText(), new RegExp(`req-20261202-0998 holds ${deleteTarget.name}`));
    assert.deepEqual(again.errors, []);
    await again.context.close();
  });

  await check("840-E Workflow: each event's label first and its name under it; the Event names table, closed until opened, with every name", async () => {
    const { context, page, errors } = await fresh({ items: [synced] });
    await open(page, `#workflow?request=${synced.requestId}`);
    await banner(page).waitFor();
    assert.deepEqual(await listed(page), eventRows(synced.events));
    const names = panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: "Event names · what each one means" }) });
    assert.equal(await names.locator("table").count(), 0, "closed until opened");
    await names.getByRole("button", { name: /^Event names · what each one means/ }).click();
    const table = names.locator("table[aria-label='Event names'] tbody tr");
    await table.first().waitFor();
    assert.equal(await table.count(), EVENT_LABELS.length);
    assert.deepEqual(await table.first().locator("td").allInnerTexts(), ["Waiting for approval", "plan_needs_approval", "state change", "The plan passed and the request needs approvals in cmapi. Nothing is in Git yet."]);
    await names.scrollIntoViewIfNeeded();
    await settle(page);
    await page.screenshot({ path: join(actionShots, "event-names-1440-light.png"), fullPage: true });
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("840-B Approvals: a rebuilt request shows what Git still holds and who may not approve it; the foot says what approver=me lists", async () => {
    const rebuilt = { ...requestWith(ola, { requestId: "req-20261202-0106", namespace: "orders-api-dev", status: "pending_approval",
      events: [ev("plan_needs_approval", "pending_approval", "adam"), ev("rebuilt", "pending_approval", "svc-cmapi-workflows", "rebuilt from cmapi/CRC/req-20261202-0106 at c3a9f01b; its approval is asked for again")],
      pr: { number: 426, url: "https://git.example/pulls/426", branch: "cmapi/CRC/req-20261202-0106", head: "c3a9f01b" } }),
    reason: "rebuild", baseSha: "5e1d0b4a9c", justification: "Rebuilt from cmapi/CRC/req-20261202-0106 by operation op-20261202-r3c1 after a database restore",
    requester: { ...ola.requester, requester: { ...ola.requester.requester, username: "adam", sub: "sub-adam" } } };
    const { context, page, errors } = await fresh({ user: "approver", items: [rebuilt] });
    await open(page, "#approvals");
    await cardOf(page, rebuilt.requestId).waitFor();
    const text = (await cardOf(page, rebuilt.requestId).innerText()).replace(/\s+/g, " ");
    for (const want of ["Rebuilt after a database restore: its first approval was lost", "What Git still holds · read by the reconcile run",
      "Rebuilt after a restore · rebuilt", "cmapi/CRC/req-20261202-0106 at c3a9f01b", "5e1d0b4a (one parent on main)", "#426",
      "operation op-20261202-r3c1, started by adam: may not approve it", "lost with the database; not taken from Git"]) {
      assert.ok(text.includes(want), `the card says: ${want}`);
    }
    await panel(page).getByText("GET /api/v1/requests?status=pending_approval&approver=me lists only what :approve would accept from cmapi.approver (#846, #857).").waitFor();
    await cardOf(page, rebuilt.requestId).scrollIntoViewIfNeeded();
    await settle(page);
    await cardOf(page, rebuilt.requestId).screenshot({ path: join(actionShots, "approvals-rebuilt-1440-light.png") });
    assert.deepEqual(errors, []);
    await context.close();
  });

  // One check for each width: each opens the actions' menu, dialogs and cards in both themes, with an axe scan of each.
  for (const width of [390, 820, 1440]) await check(`150-7 the actions' cards and dialogs at ${width} px in each theme: no sideways scroll, and axe`, async () => {
    {
      for (const theme of ["light", "dark"]) {
        const findings = [];
        const scan = async (page, where, include) => {
          await settle(page);
          const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
          if (overflow > 0) findings.push(`${where}: scrolls sideways by ${overflow}px`);
          const result = await axeAtRest(page, { include: include ? [include] : [] });
          for (const v of result.violations) if (v.impact === "serious" || v.impact === "critical") findings.push(`${where}: axe ${v.id} ${v.nodes[0]?.html}`);
        };
        const themed = async (page) => page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
        {
          const { context, page, errors } = await fresh({ user: "operator", items: [failedReq, pruneReq], width });
          await open(page, "#requests");
          await themed(page);
          await kebab(page, failedReq.requestId).click();
          await page.getByRole("menuitem").first().waitFor();
          await scan(page, "requests menu");
          await page.getByRole("menuitem").first().click();
          await dialog(page).waitFor();
          await scan(page, "retry dialog", ".pf-v6-c-modal-box");
          await dialog(page).getByRole("button", { name: "Not now" }).click();
          await open(page, `#workflow?request=${pruneReq.requestId}`);
          await themed(page);
          await actCard(page).waitFor();
          await scan(page, "workflow actions");
          await actCard(page).getByRole("button", { name: `Confirm prune ${pruneReq.requestId}` }).click();
          await dialog(page).waitFor();
          await scan(page, "prune dialog", ".pf-v6-c-modal-box");
          await dialog(page).getByRole("button", { name: "Not now" }).click();
          assert.deepEqual(errors, []);
          await context.close();
        }
        {
          const { context, page, errors } = await quotaFresh({ user: "requester", width });
          await manage(page, deleteTarget);
          await themed(page);
          await deleteCard(page).waitFor();
          await scan(page, "delete card");
          await deleteCard(page).getByRole("button", { name: "Delete namespace" }).click();
          await dialog(page).getByText("1 from approver-platform", { exact: true }).waitFor();
          await scan(page, "delete dialog", ".pf-v6-c-modal-box");
          if (width === 1440) await page.screenshot({ path: join(actionShots, `delete-confirm-${width}-${theme}.png`) });
          assert.deepEqual(errors, []);
          await context.close();
        }
        assert.deepEqual(findings, [], `${width} ${theme}`);
      }
    }
  });

  // The review of #922 (reviewer 1): where focus goes after each confirmation, the answer that stays on the page when its row
  // leaves the list, each state of a call (sending, no answer, 403, 401) and each refusal the API gives after the page offered
  // the action. Each expectation is written from MOCKUP-CONTRACT.md ("After the call the page shows the API's answer"), the
  // service's words, and the WAI-ARIA APG's Dialog (Modal) pattern, read 2026-12-03
  // (https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/): "When a dialog opens, focus moves to an element inside the
  // dialog", and "When a dialog closes, focus returns to the element that invoked the dialog unless either: The invoking
  // element no longer exists. Then, focus is set on another element that provides logical work flow."
  const focusOf = (page) => page.evaluate(() => {
    const el = document.activeElement;
    if (!el || el === document.body) return "body";
    return `${el.tagName.toLowerCase()}:${el.getAttribute("aria-label") ?? el.textContent.replace(/\s+/g, " ").trim()}`;
  });
  // While a Modal is open PatternFly hides the page under it from the accessibility tree, so a locator by role finds nothing
  // there: these read the page under the dialog by its markup.
  const under = (page) => page.locator("[role=tabpanel]");
  const rowUnder = (page, id) => under(page).locator("table[aria-label=Requests] tbody tr").filter({ hasText: id });
  // The dialog moves the focus in after it shows: wait for the focus itself, then answer (#1010).
  // Only the wait running out answers false; a closed page or an error in the page keeps its own error (#1011, reviewer 1).
  const focusInDialog = (page) => page.waitForFunction(() => Boolean(document.activeElement?.closest("[role=dialog]")), null, { timeout: 5000 })
    .then(() => true, (error) => { if (error instanceof playwrightErrors.TimeoutError) return false; throw error; });
  const statusOf = (page, text) => dialog(page).locator("[role=status] .pf-v6-c-alert").filter({ hasText: text });
  const held = (match) => {
    let release;
    api.state.hold = { match, until: new Promise((resolve) => { release = resolve; }) };
    return () => { api.state.hold = null; release(); };
  };

  await check("150-A1 focus, Requests: into the confirmation; back to the row's menu; to the row's next step when the answer removed the menu", async () => {
    {
      const { context, page, errors } = await fresh({ items: [pendingReq, synced] });
      await open(page, "#requests");
      await kebab(page, pendingReq.requestId).click();
      await page.getByRole("menuitem").first().click();
      await dialog(page).waitFor();
      assert.equal(await focusInDialog(page), true, "Requests: focus is in the confirmation");
      await dialog(page).getByRole("button", { name: "Keep request" }).click();
      await dialog(page).waitFor({ state: "detached" });
      assert.equal(await focusOf(page), `button:Actions on ${pendingReq.requestId}`, "Keep: back to the row's menu");
      await kebab(page, pendingReq.requestId).click();
      await page.getByRole("menuitem").first().click();
      await dialog(page).getByRole("button", { name: "Cancel request" }).click();
      await statusOf(page, `200 OK · ${pendingReq.requestId} · cancelled`).waitFor();
      await rowUnder(page, pendingReq.requestId).getByText("cancelled", { exact: true }).waitFor();
      await closeOf(page).click();
      await dialog(page).waitFor({ state: "detached" });
      // A cancelled request has no menu: the invoking element no longer exists.
      assert.equal(await kebab(page, pendingReq.requestId).count(), 0);
      assert.equal(await focusOf(page), "button:Open at current step", "the menu is gone: focus is on the row's next step, not lost");
      assert.equal(await page.evaluate(() => document.activeElement.closest("tr").innerText.split(/\s+/)[0]), pendingReq.requestId, "in the row of the request that was cancelled");
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("150-A2 focus, Workflow: into the confirmation; back to the action's button; to the actions' heading when the answer removed the button", async () => {
    {
      const { context, page, errors } = await fresh({ user: "operator", items: [failedReq] });
      await open(page, `#workflow?request=${failedReq.requestId}`);
      await actCard(page).getByRole("button", { name: `Retry ${failedReq.requestId}` }).click();
      await dialog(page).waitFor();
      assert.equal(await focusInDialog(page), true, "Workflow: focus is in the confirmation");
      await dialog(page).getByRole("button", { name: "Not now" }).click();
      await dialog(page).waitFor({ state: "detached" });
      assert.equal(await focusOf(page), `button:Retry ${failedReq.requestId}`, "Not now: back to the action's button");
      await actCard(page).getByRole("button", { name: `Retry ${failedReq.requestId}` }).click();
      await dialog(page).getByRole("button", { name: "Retry", exact: true }).click();
      await statusOf(page, `200 OK · ${failedReq.requestId} · retry queued`).waitFor();
      await under(page).getByText(/^The request is approved now\./).waitFor();
      await closeOf(page).click();
      await dialog(page).waitFor({ state: "detached" });
      assert.equal(await actCard(page).getByRole("button", { name: /^Retry / }).count(), 0, "an approved request has no Retry");
      assert.equal(await focusOf(page), "h3:Actions on this request", "the button is gone: focus is on the actions' heading, not lost");
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("150-A3 focus, Delete namespace: into the confirmation; back to Delete namespace; to the request it opened when the answer removed the button", async () => {
    {
      const { context, page, errors } = await quotaFresh({ user: "requester" });
      await manage(page, deleteTarget);
      await deleteCard(page).getByRole("button", { name: "Delete namespace" }).click();
      await dialog(page).getByText("1 from approver-platform", { exact: true }).waitFor();
      assert.equal(await focusInDialog(page), true, "Quotas: focus is in the confirmation");
      await dialog(page).getByRole("button", { name: "Keep namespace" }).click();
      await dialog(page).waitFor({ state: "detached" });
      assert.equal(await focusOf(page), "button:Delete namespace", "Keep: back to Delete namespace");
      await deleteCard(page).getByRole("button", { name: "Delete namespace" }).click();
      await dialog(page).getByText("1 from approver-platform", { exact: true }).waitFor();
      await dialog(page).getByRole("button", { name: "Delete namespace" }).click();
      await statusOf(page, /202 Accepted · req-/).waitFor();
      await closeOf(page).click();
      await dialog(page).waitFor({ state: "detached" });
      await deleteCard(page).getByText(/Delete requested · req-\d{8}-\d{4} · pending_approval$/).waitFor();
      assert.equal(await focusOf(page), "button:Open at current step", "Delete namespace is gone: focus is on the request it opened");
      assert.equal(await page.evaluate(() => /^Delete namespace · /.test(document.activeElement.closest(".pf-v6-c-card").querySelector("h2, h3").innerText)), true, "in the Delete namespace card");
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("150-B Requests: the API's answer stays on the page when the request leaves the list it was picked from", async () => {
    const other = requestWith(pendingReq, { requestId: "req-20261202-0109", namespace: "tills-dev", status: "pending_approval", events: [ev("plan_needs_approval", "pending_approval")] });
    for (const items of [[pendingReq], [pendingReq, other]]) {
      const { context, page, errors } = await fresh({ items });
      await open(page, "#requests?state=open");
      await kebab(page, pendingReq.requestId).click();
      await page.getByRole("menuitem").first().click();
      await dialog(page).getByRole("button", { name: "Cancel request" }).click();
      // The list of open requests is read again after the answer, and the cancelled request is no longer in it.
      await statusOf(page, `200 OK · ${pendingReq.requestId} · cancelled`).waitFor();
      await rowUnder(page, pendingReq.requestId).waitFor({ state: "detached" });
      await settle(page);
      assert.equal(await statusOf(page, `200 OK · ${pendingReq.requestId} · cancelled`).count(), 1, `the answer is still shown (${items.length} open)`);
      assert.match(await dialog(page).getByRole("heading").first().innerText(), new RegExp(`Cancel ${pendingReq.requestId}\\?`));
      await closeOf(page).click();
      await dialog(page).waitFor({ state: "detached" });
      assert.equal(await focusOf(page), "input:Find a request", "its row is gone: focus is on the list's search, not lost");
      if (items.length > 1) {
        // The row that moved up has its own menu, for its own request.
        await kebab(page, other.requestId).click();
        await page.getByRole("menuitem").first().click();
        await dialog(page).getByRole("heading", { name: `Cancel ${other.requestId}?` }).waitFor();
      }
      assert.equal(actionPosts(`/api/v1/requests/${pendingReq.requestId}:cancel`).length, 1);
      assert.equal(actionPosts(`/api/v1/requests/${other.requestId}:cancel`).length, 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("150-E each state of a call: sending once however often it is confirmed, no answer, a 5xx, a 403, and a 401 renewed or ended", async () => {
    const route = `POST /api/v1/requests/${pendingReq.requestId}:cancel`;
    const path = `/api/v1/requests/${pendingReq.requestId}:cancel`;
    const ask = async (page) => {
      await kebab(page, pendingReq.requestId).click();
      await page.getByRole("menuitem").first().click();
      await dialog(page).getByRole("button", { name: "Cancel request" }).waitFor();
    };
    {
      const { context, page, errors } = await fresh({ items: [pendingReq, synced] });
      await open(page, "#requests");
      await ask(page);
      // Sending: the call is held, the button says so, and more confirmations send nothing.
      const release = held((c) => c.method === "POST" && c.path === path);
      const go = dialog(page).getByRole("button", { name: "Cancel request" });
      await go.dblclick();
      await dialog(page).locator(".pf-v6-c-modal-box__footer .pf-m-in-progress").waitFor();
      await go.click({ force: true });
      assert.equal(actionPosts(path).length, 1, "one :cancel while the first is in flight");
      assert.equal(await dialog(page).locator("[role=status] .pf-v6-c-alert").count(), 0, "no answer is shown before the API's");
      release();
      await statusOf(page, `200 OK · ${pendingReq.requestId} · cancelled`).waitFor();
      assert.equal(actionPosts(path).length, 1, "one :cancel");
      assert.equal(await dialog(page).getByRole("button", { name: "Cancel request" }).count(), 0, "a done action cannot be confirmed again");
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // No answer, then a 5xx: neither is the API's decision, and the same call can be confirmed again.
      const { context, page, errors } = await fresh({ items: [pendingReq, synced] });
      await open(page, "#requests");
      await ask(page);
      await page.route(`**${path}`, (call) => call.abort("connectionfailed"));
      await dialog(page).getByRole("button", { name: "Cancel request" }).click();
      await statusOf(page, "No answer").waitFor();
      assert.match(await statusOf(page, "No answer").innerText(), /The network did not answer\. Nothing is known to have changed: confirm again to send the same call\./);
      assert.equal(actionPosts(path).length, 0, "the call never reached the API");
      await page.unroute(`**${path}`);
      api.state.answers.push({ route, status: 503, body: { type: "https://cmapi.ephico2real.com/problems/git-unavailable", title: "git unavailable", status: 503, code: "git-unavailable", detail: "The Git host did not answer." } });
      expectedStatus = [503];
      await dialog(page).getByRole("button", { name: "Cancel request" }).click();
      await statusOf(page, "No answer").filter({ hasText: "The Git host did not answer." }).waitFor();
      await dialog(page).getByRole("button", { name: "Cancel request" }).click();
      await statusOf(page, `200 OK · ${pendingReq.requestId} · cancelled`).waitFor();
      assert.deepEqual(errors.filter((e) => !/net::ERR_CONNECTION_FAILED/.test(e)), []);
      await context.close();
    }
    {
      // A 403: the roles changed after /me was read. The API's words, and nothing is cancelled.
      const { context, page, errors } = await fresh({ items: [pendingReq, synced] });
      await open(page, "#requests");
      await ask(page);
      api.state.answers.push({ route, status: 403, body: { ...SAMPLES.problems.forbidden.response.body, detail: "Missing permission requests:cancel: no role in your token grants it (roles: ['cmapi-viewer'])" } });
      expectedStatus = [403];
      await dialog(page).getByRole("button", { name: "Cancel request" }).click();
      await statusOf(page, "403 forbidden · not cancelled").waitFor();
      assert.match(await dialog(page).innerText(), /Missing permission requests:cancel: no role in your token grants it \(roles: \['cmapi-viewer'\]\)/);
      assert.equal(await dialog(page).getByRole("button", { name: "Cancel request" }).count(), 0, "a refusal is not sent again");
      await closeOf(page).click();
      await reqRow(page, pendingReq.requestId).getByText("pending_approval", { exact: true }).waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // A 401 for a token that just ended: one renewal, the same call again, and the request is cancelled one time.
      const { context, page, errors } = await fresh({ items: [pendingReq, synced] });
      await open(page, "#requests");
      await ask(page);
      api.state.refuseOnce.clear();
      api.state.mode = "expire-once";
      expectedStatus = [401];
      await dialog(page).getByRole("button", { name: "Cancel request" }).click();
      await statusOf(page, `200 OK · ${pendingReq.requestId} · cancelled`).waitFor();
      assert.equal(actionPosts(path).length, 2, "the refused call and the same call again");
      assert.equal(api.state.items.find((r) => r.requestId === pendingReq.requestId).events.filter((e) => e.event === "cancel").length, 1, "cancelled one time");
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // The session ended: the page asks for sign-in, and the dialog does not stay over it.
      const { context, page, errors } = await fresh({ items: [pendingReq, synced] });
      await open(page, "#requests");
      await ask(page);
      api.state.mode = "always401";
      issuer.state.sessions = false;
      issuer.state.user = null;
      expectedStatus = [401, 400];
      await dialog(page).getByRole("button", { name: "Cancel request" }).click();
      await page.getByRole("heading", { name: "Sign-in did not complete." }).waitFor();
      assert.equal(await dialog(page).count(), 0, "no dialog over the sign-in page");
      assert.equal(await page.locator(".pf-v6-c-backdrop").count(), 0, "and no backdrop");
      assert.equal(actionPosts(path).length, 1, "the call is not sent again without a session");
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("150-F each refusal the API gives after the page offered the action: its status, its code and its words, announced, and nothing sent again", async () => {
    const refusedWith = async ({ items, hash, pick, confirm, type, route, status, code, detail, title }) => {
      const { context, page, errors } = await fresh({ user: "operator", items });
      await open(page, hash);
      await pick(page);
      if (type) await dialog(page).getByLabel(`Type ${type} to confirm`).fill(type);
      api.state.answers.push({ route, status, body: { type: `https://cmapi.ephico2real.com/problems/${code}`, title: code.replace(/-/g, " "), status, code, detail } });
      expectedStatus = [status];
      await dialog(page).getByRole("button", { name: confirm, exact: true }).click();
      await statusOf(page, title).waitFor();
      assert.match(await statusOf(page, title).innerText(), new RegExp(detail.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")), `${title}: the API's detail`);
      assert.match(await dialog(page).locator("pre, code").first().innerText(), new RegExp(`HTTP ${status} · application/problem\\+json[\\s\\S]*"code": "${code}"`));
      assert.equal(await dialog(page).getByRole("button", { name: confirm, exact: true }).count(), 0, `${title}: a refusal is not sent again`);
      assert.equal(api.state.seen.filter((c) => `${c.method} ${c.path}` === route).length, 1, `${title}: one call`);
      assert.deepEqual(errors, []);
      await context.close();
    };
    const onWorkflow = (r, name) => async (page) => {
      await actCard(page).getByRole("button", { name: `${name} ${r.requestId}` }).click();
      await dialog(page).waitFor();
    };
    const mine = requestWith(pendingReq, { requestId: "req-20261202-0110", status: "pr_open", events: [ev("plan_needs_approval", "pending_approval"), ev("pr_opened", "pr_open", "cmapi-bot")] });
    // Cancel: an apply started after the page read the request (routers/requests.py cancel).
    await refusedWith({ items: [mine], hash: `#workflow?request=${mine.requestId}`, pick: onWorkflow(mine, "Cancel"), confirm: "Cancel request",
      route: `POST /api/v1/requests/${mine.requestId}:cancel`, status: 409, code: "invalid-transition",
      detail: `${mine.requestId}: an apply has started, so the cluster may be ahead of main; it can no longer be cancelled`, title: "409 invalid-transition · not cancelled" });
    // Retry from failed: the cluster can no longer take the hold (routers/requests.py retry, 422 capacity-exceeded).
    await refusedWith({ items: [failedReq], hash: `#workflow?request=${failedReq.requestId}`, pick: onWorkflow(failedReq, "Retry"), confirm: "Retry",
      route: `POST /api/v1/requests/${failedReq.requestId}:retry`, status: 422, code: "capacity-exceeded",
      detail: "CRC cannot take carts-dev: requests.cpu would be 104% of what the cluster can give", title: "422 capacity-exceeded · not retried" });
    // Revert: another operator queued it first (routers/requests.py revert).
    await refusedWith({ items: [syncFailedReq], hash: `#workflow?request=${syncFailedReq.requestId}`, pick: onWorkflow(syncFailedReq, "Revert"), confirm: "Revert request",
      route: `POST /api/v1/requests/${syncFailedReq.requestId}:revert`, status: 409, code: "invalid-transition",
      detail: `A revert of ${syncFailedReq.requestId} is already queued`, title: "409 invalid-transition · not queued" });
    // Confirm prune: the delete ended meanwhile (routers/admin.py prune_confirm).
    await refusedWith({ items: [pruneReq], hash: `#workflow?request=${pruneReq.requestId}`, pick: onWorkflow(pruneReq, "Confirm prune"), confirm: "Confirm prune", type: pruneReq.namespace,
      route: "POST /api/v1/admin/prune:confirm", status: 409, code: "nothing-to-prune",
      detail: `No delete of ${pruneReq.namespace} is awaiting a prune`, title: "409 nothing-to-prune · nothing confirmed" });
  });

  await check("150-G1 Delete namespace: a 412 is said, the namespace read again and the delete planned again at the new etag; one DELETE however often it is confirmed", async () => {
    const at = `${deleteTarget.clusterId}/${deleteTarget.name}`;
    const real = () => deletes(deleteTarget).filter((c) => c.query.dryRun !== "true");
    {
      const { context, page, errors } = await quotaFresh({ user: "requester" });
      await manage(page, deleteTarget);
      await deleteCard(page).getByRole("button", { name: "Delete namespace" }).click();
      await dialog(page).getByText("1 from approver-platform", { exact: true }).waitFor();
      const first = api.state.etags.get(at);
      // Git moved after the plan the person read: the folder has another etag now (RFC 9110, 13.1.1; docs/04, If-Match).
      const second = "feedfacefeedface";
      api.state.etags.set(at, second);
      expectedStatus = [412];
      await dialog(page).getByRole("button", { name: "Delete namespace" }).click();
      await statusOf(page, "412 precondition-failed · not deleted").waitFor();
      assert.match(await statusOf(page, "412 precondition-failed · not deleted").innerText(), /The namespace changed in Git since you read it\. Nothing was sent to Git\. The namespace was read again and the delete planned again: check the plan, then confirm again\./);
      assert.equal(api.state.created, 0, "nothing was opened");
      // The new plan is of the namespace now, and the next delete carries that etag and a key of its own.
      await dialog(page).getByText(second, { exact: true }).waitFor();
      assert.deepEqual(deletes(deleteTarget).filter((c) => c.query.dryRun === "true").map((c) => c.ifMatch), [`"${first}"`, `"${second}"`], "planned again at the etag read again");
      await dialog(page).getByRole("button", { name: "Delete namespace" }).dblclick();
      await statusOf(page, /202 Accepted · req-/).waitFor();
      assert.equal(await statusOf(page, "412 precondition-failed").count(), 0, "the old refusal is gone with the new answer");
      assert.deepEqual(real().map((c) => c.ifMatch), [`"${first}"`, `"${second}"`], "one delete at each etag: the double click sent one");
      assert.notEqual(real()[0].key, real()[1].key, "a delete at another etag is another call");
      assert.equal(api.state.created, 1, "the API made one request");
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("150-G2 Delete namespace: a 409 change-pending is announced, and the card then says who holds the namespace", async () => {
    const real = () => deletes(deleteTarget).filter((c) => c.query.dryRun !== "true");
    {
      // Another request took the namespace after the dry run (the dry run skips the lock): the API's 409, announced, and the
      // card then says who holds the namespace instead of offering the delete again.
      const { context, page, errors } = await quotaFresh({ user: "requester" });
      await manage(page, deleteTarget);
      await deleteCard(page).getByRole("button", { name: "Delete namespace" }).click();
      await dialog(page).getByText("1 from approver-platform", { exact: true }).waitFor();
      api.state.quotas = api.state.quotas.map((r) => (r.clusterId === deleteTarget.clusterId && r.name === deleteTarget.name ? { ...r, openRequest: "req-20261202-0997" } : r));
      expectedStatus = [409];
      await dialog(page).getByRole("button", { name: "Delete namespace" }).click();
      await statusOf(page, "409 change-pending · not deleted").waitFor();
      assert.match(await statusOf(page, "409 change-pending · not deleted").innerText(), new RegExp(`req-20261202-0997 holds ${deleteTarget.name}`));
      await closeOf(page).click();
      await dialog(page).waitFor({ state: "detached" });
      await deleteCard(page).getByText("Not offered: a request holds the namespace").waitFor();
      assert.match((await deleteCard(page).innerText()).replace(/\s+/g, " "), new RegExp(`The API answers 409 change-pending: "req-20261202-0997 holds ${deleteTarget.name}"\\.`));
      assert.equal(await deleteCard(page).getByRole("button", { name: "Delete namespace" }).count(), 0, "not offered again while it is held");
      assert.notEqual(await focusOf(page), "body", "Delete namespace is gone: focus is not lost");
      assert.equal(real().length, 1);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("150-G3 Delete namespace: each state of the dry run: planning, no plan with Try again, and a refusal in the API's words; no delete can be sent without a plan", async () => {
    const route = `DELETE /api/v1/clusters/${deleteTarget.clusterId}/namespaces/${deleteTarget.name}`;
    const real = () => deletes(deleteTarget).filter((c) => c.query.dryRun !== "true");
    const go = (page) => dialog(page).getByRole("button", { name: "Delete namespace" });
    {
      const { context, page, errors } = await quotaFresh({ user: "requester" });
      await manage(page, deleteTarget);
      // Planning: the dry run is held, the dialog says so, and Delete namespace is off.
      const release = held((c) => c.method === "DELETE" && c.query.dryRun === "true");
      await deleteCard(page).getByRole("button", { name: "Delete namespace" }).click();
      await dialog(page).getByText("Planning…", { exact: true }).waitFor();
      assert.equal(await go(page).isDisabled(), true, "no delete before its plan");
      // The API could not plan (a 5xx): said, with Try again, and still no delete.
      api.state.answers.push({ route, status: 503, body: { type: "https://cmapi.ephico2real.com/problems/git-unavailable", title: "git unavailable", status: 503, code: "git-unavailable", detail: "The Git host did not answer." } });
      expectedStatus = [503];
      release();
      await dialog(page).getByText("The plan did not complete.").waitFor();
      assert.match(await dialog(page).innerText(), /The Git host did not answer\./);
      assert.equal(await go(page).isDisabled(), true, "no delete without a plan");
      await dialog(page).getByRole("button", { name: "Try again" }).click();
      await dialog(page).getByText("1 from approver-platform", { exact: true }).waitFor();
      assert.equal(await go(page).isDisabled(), false);
      assert.equal(real().length, 0, "nothing but dry runs was sent");
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // The namespace was protected after the card read it: the dry run makes the delete's checks (422), and nothing can be sent.
      const { context, page, errors } = await quotaFresh({ user: "requester" });
      await manage(page, deleteTarget);
      await deleteCard(page).getByRole("button", { name: "Delete namespace" }).waitFor();
      api.state.protection = new Map([[`${deleteTarget.clusterId}/${deleteTarget.name}`, ["cmapi.net/protected=true"]]]);
      expectedStatus = [422];
      await deleteCard(page).getByRole("button", { name: "Delete namespace" }).click();
      await dialog(page).getByText("Refused: namespace-protected").waitFor();
      assert.match(await dialog(page).innerText(), /Protected namespaces cannot be deleted/);
      assert.equal(await go(page).isDisabled(), true, "a refused plan sends no delete");
      assert.equal(real().length, 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("1016-D Delete namespace: a dialog opened offline waits for a connection: it says so, the plan of the opening before is not shown, Delete namespace is off and nothing is sent; online again the plan is sent once", async () => {
    const { context, page, errors } = await quotaFresh({ user: "requester" });
    try {
      await manage(page, deleteTarget);
      const opener = deleteCard(page).getByRole("button", { name: "Delete namespace" });
      const go = dialog(page).getByRole("button", { name: "Delete namespace" });
      const planned = dialog(page).getByText("1 from approver-platform", { exact: true });
      const dryRuns = () => deletes(deleteTarget).filter((c) => c.query.dryRun === "true");
      await opener.click();
      await planned.waitFor();
      await dialog(page).getByRole("button", { name: "Keep namespace" }).click();
      await dialog(page).waitFor({ state: "detached" });
      await goOffline(page);
      await opener.click();
      await dialog(page).getByText(HELD_PLAN).waitFor();
      assert.equal(await planned.count(), 0, "the plan of the opening before is not this one's");
      assert.equal(await go.isDisabled(), true, "no delete without a plan");
      assert.equal(dryRuns().length, 1, "no dry run is sent offline");
      await goOnline(page);
      await planned.waitFor();
      assert.equal(dryRuns().length, 2, "online again, the plan that waited is sent once");
      assert.equal(await go.isDisabled(), false);
      assert.equal(await dialog(page).getByText(HELD_PLAN).count(), 0);
      assert.equal(deletes(deleteTarget).length, 2, "nothing but the dry runs was sent");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("150-H a lost answer: the call may have been done, so its refusal when sent again is not read as \"not done\", and the page says the state now", async () => {
    // :cancel, :retry, :revert and prune:confirm take no Idempotency-Key (docs/04), so the API cannot replay a call it already did.
    for (const [user, r, pickName, confirm, route, refusal, state] of [
      ["requester", pendingReq, "Cancel", "Cancel request", `POST /api/v1/requests/${pendingReq.requestId}:cancel`, "cancel is not allowed in state cancelled", "cancelled"],
      ["operator", failedReq, "Retry", "Retry", `POST /api/v1/requests/${failedReq.requestId}:retry`, "retry is not allowed in state approved", "approved"]]) {
      const { context, page, errors } = await fresh({ user, items: [r] });
      await open(page, `#workflow?request=${r.requestId}`);
      await actCard(page).getByRole("button", { name: `${pickName} ${r.requestId}` }).click();
      // The API does the call, and its answer is cut on the way back.
      api.state.cut.add(route);
      await dialog(page).getByRole("button", { name: confirm, exact: true }).click();
      await statusOf(page, "No answer").waitFor();
      assert.equal(api.state.items.find((x) => x.requestId === r.requestId).status, state, "the API did it");
      api.state.cut.clear();
      expectedStatus = [409];
      await dialog(page).getByRole("button", { name: confirm, exact: true }).click();
      const said = statusOf(page, "409 invalid-transition");
      await said.getByText(`The request is ${state} now.`, { exact: false }).waitFor();
      const text = (await said.innerText()).replace(/\s+/g, " ");
      assert.match(text, /409 invalid-transition · the call before this one may have done it/, "the title does not say it was not done");
      assert.doesNotMatch(text, /not cancelled|not retried/, "nothing says the request was not changed");
      assert.ok(text.includes(`${refusal}. The answer of the call before this one was lost, so the API may have done it then. The request is ${state} now.`), text);
      assert.deepEqual(errors.filter((e) => !/net::ERR_(CONTENT_LENGTH_MISMATCH|INCOMPLETE_CHUNKED_ENCODING|EMPTY_RESPONSE|CONNECTION_RESET)/.test(e)), []);
      await context.close();
    }
    // A first refusal keeps the mockup's words, with the state the request is in now under them.
    const { context, page, errors } = await fresh({ user: "operator", items: [failedReq] });
    await open(page, `#workflow?request=${failedReq.requestId}`);
    await actCard(page).getByRole("button", { name: `Retry ${failedReq.requestId}` }).click();
    api.state.answers.push({ route: `POST /api/v1/requests/${failedReq.requestId}:retry`, status: 409, body: problem409("change-pending", `req-20261202-0999 holds ${failedReq.namespace}`) });
    expectedStatus = [409];
    await dialog(page).getByRole("button", { name: "Retry", exact: true }).click();
    await statusOf(page, "409 change-pending · not retried").getByText(`req-20261202-0999 holds ${failedReq.namespace}. The request is failed now.`).waitFor();
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("150-N the state under a refusal is read after the refusal: the live region never says the state the page held before it", async () => {
    // The page read the request as pending_approval; someone else cancelled it since, so the API refuses this :cancel by state.
    // The read after the refusal is held: until it answers, the page knows the state only from before the call.
    const r = pendingReq;
    const { context, page, errors } = await fresh({ user: "requester", items: [r] });
    await open(page, `#workflow?request=${r.requestId}`);
    await actCard(page).getByRole("button", { name: `Cancel ${r.requestId}` }).click();
    await dialog(page).getByRole("button", { name: "Cancel request" }).waitFor();
    // Held first, so that no read of the page's own (it reads an open request every 5 s) sees the change before the call.
    const release = held((c) => c.method === "GET" && c.path === `/api/v1/requests/${r.requestId}`);
    api.state.items = api.state.items.map((x) => (x.requestId === r.requestId ? { ...x, status: "cancelled", events: [...x.events, ev("cancel", "cancelled", "vic")] } : x));
    // Every text the dialog's live region shows, from before the call to the end (role=status is aria-atomic: each change is said whole).
    await page.evaluate(() => {
      window.__said = [];
      const note = () => {
        const region = document.querySelector("[role=dialog] [role=status]");
        const text = region?.textContent.replace(/\s+/g, " ").trim();
        if (text && window.__said.at(-1) !== text) window.__said.push(text);
      };
      new MutationObserver(note).observe(document.body, { subtree: true, childList: true, characterData: true });
    });
    expectedStatus = [409];
    await dialog(page).getByRole("button", { name: "Cancel request" }).click();
    await statusOf(page, "409 invalid-transition · not cancelled").waitFor();
    await settle(page);
    release();
    await statusOf(page, "409 invalid-transition").getByText("cancel is not allowed in state cancelled. The request is cancelled now.").waitFor();
    const said = await page.evaluate(() => window.__said);
    assert.deepEqual(said.filter((text) => /pending_approval now/.test(text)), [], `the region said a state from before the refusal: ${JSON.stringify(said)}`);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("150-I1 a confirmation closed while its call is in flight, opened again and confirmed: the write is sent once, and the dialog shows its answer", async () => {
    {
      // :cancel takes no Idempotency-Key: a second POST would be refused by the state the first one made (409), read as "not cancelled".
      const path = `/api/v1/requests/${pendingReq.requestId}:cancel`;
      const { context, page, errors } = await fresh({ items: [pendingReq, synced] });
      await open(page, "#requests");
      const release = held((c) => c.method === "POST" && c.path === path);
      await kebab(page, pendingReq.requestId).click();
      await page.getByRole("menuitem").first().click();
      await dialog(page).getByRole("button", { name: "Cancel request" }).click();
      await dialog(page).locator(".pf-v6-c-modal-box__footer .pf-m-in-progress").waitFor();
      await dialog(page).getByRole("button", { name: "Keep request" }).click();
      await dialog(page).waitFor({ state: "detached" });
      // The list is not read again before the answer, so the row still offers Cancel.
      await kebab(page, pendingReq.requestId).click();
      await page.getByRole("menuitem").first().click();
      await dialog(page).getByRole("button", { name: "Cancel request" }).click();
      await settle(page);
      assert.equal(actionPosts(path).length, 1, "the second confirmation waits for the call in flight and sends nothing");
      release();
      await statusOf(page, `200 OK · ${pendingReq.requestId} · cancelled`).waitFor();
      assert.equal(actionPosts(path).length, 1, "one :cancel");
      assert.equal(await statusOf(page, "not cancelled").count(), 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("150-I2 Delete namespace: closed while the DELETE is in flight, opened again and confirmed: one DELETE, and the dialog shows its 202", async () => {
    {
      // The delete: a second DELETE from the dialog opened again would carry another Idempotency-Key, so the API could not replay it.
      const real = () => deletes(deleteTarget).filter((c) => c.query.dryRun !== "true");
      const { context, page, errors } = await quotaFresh({ user: "requester" });
      await manage(page, deleteTarget);
      const release = held((c) => c.method === "DELETE" && c.query.dryRun !== "true");
      await deleteCard(page).getByRole("button", { name: "Delete namespace" }).click();
      await dialog(page).getByText("1 from approver-platform", { exact: true }).waitFor();
      await dialog(page).getByRole("button", { name: "Delete namespace" }).click();
      await dialog(page).locator(".pf-v6-c-modal-box__footer .pf-m-in-progress").waitFor();
      await dialog(page).getByRole("button", { name: "Keep namespace" }).click();
      await dialog(page).waitFor({ state: "detached" });
      await deleteCard(page).getByRole("button", { name: "Delete namespace" }).click();
      await dialog(page).getByText("1 from approver-platform", { exact: true }).waitFor();
      await dialog(page).getByRole("button", { name: "Delete namespace" }).click();
      await settle(page);
      assert.equal(real().length, 1, "the second confirmation waits for the delete in flight and sends nothing");
      release();
      await statusOf(page, /202 Accepted · req-/).waitFor();
      assert.equal(real().length, 1, "one DELETE");
      assert.equal(api.state.created, 1, "the API made one request");
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("150-J Delete namespace: a delete the API refused is not offered again in its dialog; only a 412 or 428 plans it again", async () => {
    const real = () => deletes(deleteTarget).filter((c) => c.query.dryRun !== "true");
    const { context, page, errors } = await quotaFresh({ user: "requester" });
    await manage(page, deleteTarget);
    await deleteCard(page).getByRole("button", { name: "Delete namespace" }).click();
    await dialog(page).getByText("1 from approver-platform", { exact: true }).waitFor();
    api.state.quotas = api.state.quotas.map((r) => (r.clusterId === deleteTarget.clusterId && r.name === deleteTarget.name ? { ...r, openRequest: "req-20261202-0997" } : r));
    expectedStatus = [409];
    await dialog(page).getByRole("button", { name: "Delete namespace" }).click();
    await statusOf(page, "409 change-pending · not deleted").waitFor();
    await settle(page);
    // The card behind the dialog now says the delete is not offered: the dialog does not offer it either.
    assert.equal(await dialog(page).getByRole("button", { name: "Delete namespace" }).count(), 0, "a refusal is not sent again");
    assert.equal(await dialog(page).locator(".pf-v6-c-modal-box__footer").getByRole("button", { name: "Close" }).count(), 1, "the dialog closes with Close");
    assert.equal(real().length, 1);
    assert.deepEqual(errors, []);
    await context.close();
  });

  // Portal slice 4a (#318): the Expiration tab. The fleet is 40 namespaces of the stand-in in dev and rnd, over every state,
  // counted from the API's day. Each expectation is written from the mockup's forms (expirationView()) and the API's contract.
  const EXP_TODAY = SAMPLES.operations.expiration_expirations.response.body.today;
  const expFleet = expirationsFrom(40, EXP_TODAY);
  const EXP_WORD = { grace: "In grace", expiring: "Expiring", pending_delete: "Pending delete", active: "Active", permanent: "Permanent" };
  const EXP_RANK = { grace: 0, expiring: 1, pending_delete: 2, active: 3, permanent: 4 };
  const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const dayOf = (iso) => `${MON[Number(iso.slice(5, 7)) - 1]} ${Number(iso.slice(8, 10))}`;
  const plus = (iso, n) => new Date(Date.parse(iso) + n * 864e5).toISOString().slice(0, 10);
  const urgent = (a, b) => (EXP_RANK[a.state] - EXP_RANK[b.state]) || ((a.daysLeft ?? 99999) - (b.daysLeft ?? 99999)) || byName(a, b);
  const attention = (r) => ["expiring", "grace", "pending_delete"].includes(r.state);
  // The mockup's row: namespace, cluster, env, team, "Nov 3" or "never", days left (in grace: "-3 (grace 4 left)"), "75 of 180 d", the state, the button.
  const expectedExp = (r, selected = false) => [r.name, r.clusterId, r.env, r.team, r.expiresAt ? dayOf(r.expiresAt) : "never",
    r.daysLeft === null ? "—" : r.daysLeft >= 0 ? String(r.daysLeft) : r.state === "grace" ? `${r.daysLeft} (grace ${7 + r.daysLeft} left)` : `${r.daysLeft} (grace over)`,
    r.expiresAt ? `${r.lifetimeDays} of 180 d` : "—", EXP_WORD[r.state], selected ? "Selected" : "Manage"];
  const expRows = (page) => page.locator("table[aria-label=Expiration] tbody tr").evaluateAll((trs) => trs.map((tr) => [...tr.children].map((td) => td.innerText.replace(/\s+/g, " ").trim())));
  const expCalls = () => calls("/api/v1/expirations");
  const sentExp = (want, why) => assert.ok(expCalls().some((c) => isDeepStrictEqual(c.query, want)), `${why ?? "the page's call"}: ${JSON.stringify(want)} was not sent; the calls were ${JSON.stringify(expCalls().map((c) => c.query))}`);
  const expFresh = (options) => fresh({ expirations: expFleet, ...options });
  const openExp = async (page, hash = "#expiration") => {
    await open(page, hash);
    await page.locator("table[aria-label=Expiration] tbody tr").first().waitFor();
  };
  const expCard = (page) => panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: /^Change expiration · / }) });
  const dated = [...expFleet].filter((r) => r.state === "active" && r.env === "dev").sort(urgent)[0];
  const undated = [...expFleet].filter((r) => r.state === "permanent" && r.env === "dev").sort(byName)[0];
  // Open the tab on one namespace: the search narrows the list to it, as the mockup's Approvals link does (xq, xsel).
  const manageExp = async (page, r) => {
    await openExp(page, `#expiration?state=all&q=${r.name}&ns=${encodeURIComponent(`${r.clusterId}/${r.name}`)}`);
    await panel(page).getByRole("heading", { name: `${r.name} on ${r.clusterId}` }).waitFor();
  };
  const expPosts = (r, route) => api.state.seen.filter((c) => c.method === "POST" && c.path === `/api/v1/clusters/${r.clusterId}/namespaces/${r.name}/expiration:${route}`);
  const actOf = async (page, name) => {
    if (name) await expCard(page).getByRole("group", { name: "Action" }).getByRole("button", { name: new RegExp(`^${name}`) }).click();
    await expCard(page).getByRole("button", { name: "Plan change" }).click();
  };

  // Stories #23 and #24: the Service accounts card of the Quotas detail (mockups/portal/Main.dc.html, saView()). The stand-in
  // answers as plugins/serviceaccounts/router.py, core/access_plan.py and plugins/sa_tokens/router.py do (standin.mjs,
  // serviceAccountsOf). Each expectation is written from the mockup's forms and the API's contract, not from the page's code.
  const saTarget = target;
  const saPath = (r = saTarget) => `/api/v1/clusters/${r.clusterId}/namespaces/${r.name}/serviceaccounts`;
  const saCalls = (r = saTarget) => api.state.seen.filter((c) => c.path.startsWith(saPath(r)));
  const saCard = (page) => page.locator("#sa-card");
  const saPanel = (page) => page.locator("#sa-act");
  const saTok = (page) => page.locator("#sa-tok");
  const saTable = (page) => page.locator("table[aria-label='Service accounts']");
  const saRows = (page) => saTable(page).locator("tbody tr").evaluateAll((trs) => trs.map((tr) => [...tr.children].map((td) => td.innerText.replace(/\s+/g, " ").trim())));
  const saOpen = async (page, r = saTarget) => {
    await manage(page, r);
    await saTable(page).locator("tbody tr").first().waitFor();
  };
  const saMenu = async (page, sa, item) => {
    await saCard(page).getByRole("button", { name: `Actions for ${sa}` }).click();
    await page.getByRole("menuitem", { name: new RegExp(`^${item}`) }).click();
  };
  const ariaDisabled = (locator) => locator.getAttribute("aria-disabled");
  const BY_WORD = { cmapi: "cmapi", platform: "the platform", other: "by hand" };
  // The mockup's row (saView(): view): name, managed by, on cluster, the grants, the SCC grants, and the kebab or why there is none.
  const expectedSa = (s, { grant = true, del = true, tok = true, lock = null } = {}) => {
    const mine = s.managedBy === "cmapi", menu = mine && ((grant && !lock) || tok || (del && !lock));
    return [s.name, BY_WORD[s.managedBy], s.onCluster ? "yes" : "not yet", s.grants.map((g) => `${g.role} · ${g.kind}${s.managedBy === "other" ? " · by hand" : ""}`).join(" ") || "none",
      s.sccs.map((g) => g.scc).join(" ") || "none", menu ? "" : s.managedBy === "platform" ? "the platform's" : s.managedBy === "other" ? "not cmapi's" : lock ? `held by ${lock}` : "read only"];
  };
  const saList = (r = saTarget) => serviceAccountsOf(r);
  const deployer = `${saTarget.team}-deployer`, batch = `${saTarget.team}-batch`;
  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
  const etagOf = (r = saTarget) => api.state.etags.get(`${r.clusterId}/${r.name}`);

  await check("23-L the Service accounts card: GET .../serviceaccounts once, each row cell by cell with its grants and SCC grants, the mockup's tones, and other read as by hand (#920)", async () => {
    const { context, page, errors } = await quotaFresh();
    await saOpen(page);
    assert.deepEqual(await saRows(page), saList().map((s) => expectedSa(s)), "the rows of the API's answer, in its order, in the mockup's words");
    assert.deepEqual(saCalls().map((c) => [c.method, c.path]), [["GET", saPath()]], "one call: each row carries its grants and sccs (D1), no read per ServiceAccount");
    // The mockup's tones: cmapi ok, the platform plain, by hand warn; a managed grant info, a grant made by hand warn, anyuid warn.
    const tones = await saTable(page).locator(".pf-v6-c-label").evaluateAll((labels) => labels.map((l) => `${["success", "warning", "danger", "info"].find((t) => l.classList.contains(`pf-m-${t}`)) ?? "grey"}:${l.innerText.trim()}`));
    assert.deepEqual(tones.filter((t) => /^(success|grey|warning):(cmapi|the platform|by hand)$/.test(t)).length, saList().length, "a Managed by label on each row");
    for (const want of ["warning:by hand", "success:cmapi", "grey:the platform", "info:edit · ClusterRole", "info:nonroot-v2", "warning:admin · ClusterRole · by hand", "grey:system:deployer · ClusterRole"]) assert.ok(tones.includes(want), `${want} in ${tones}`);
    // Only a grant that cmapi manages has its ✕, named by what it removes; the platform's and the hand-made ones have none.
    assert.deepEqual(await saTable(page).getByRole("button", { name: /^Remove / }).evaluateAll((b) => b.map((x) => x.getAttribute("aria-label"))),
      [`Remove ClusterRole view from ${batch}`, `Remove SCC nonroot-v2 from ${batch}`, `Remove ClusterRole edit from ${deployer}`]);
    const text = await saCard(page).innerText();
    assert.match(text, new RegExp(`Service accounts · ${saTarget.name}`));
    assert.match(text, new RegExp(`GET ${saPath()} \\(objects:read\\): one call, each row with its grants and SCC grants\\. .* A DELETE also sends If-Match: "${etagOf()}"\\.`));
    assert.match(text, /Issue token: POST …\/serviceaccounts\/\{sa\}\/tokens · serviceaccounts:token in dev · no Idempotency-Key and no dry run/);
    // The menu of a managed ServiceAccount, in the mockup's order and words, appended to the body (no scroll box clips it).
    await saCard(page).getByRole("button", { name: `Actions for ${batch}` }).click();
    const items = await page.getByRole("menuitem").allInnerTexts();
    assert.deepEqual(items.map((t) => t.replace(/\s+/g, " ").trim()), [`Add role grant a Role of ${saTarget.name}, or a ClusterRole on the dev allowlist`, "Add SCC grant an SCC on the dev allowlist",
      "Issue token bound and short-lived, shown once · serviceaccounts:token", "Delete service account with its 2 grants, through a request"]);
    assert.equal(await page.evaluate(() => document.querySelector("[role=menu]")?.closest("#root")), null, "the menu is in the body, outside the table's scroll box");
    assert.ok(await page.getByRole("menuitem", { name: /^Delete service account/ }).evaluate((el) => !!el.closest(".pf-m-danger")), "Delete service account in the danger style");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("23-S the list's states: loading, empty, a 403 with no action, a 503 cluster-unreachable with Try again, and a 401 renewed once", async () => {
    const { context, page, errors } = await quotaFresh();
    expectedStatus = [401, 403, 503];
    const held = Promise.withResolvers();
    api.state.hold = { match: (call) => call.path === saPath(), until: held.promise };
    await manage(page, saTarget);
    await saCard(page).getByRole("status").filter({ hasText: "Loading the service accounts…" }).waitFor();
    api.state.hold = null;
    held.resolve();
    await saTable(page).waitFor();
    // Empty: no ServiceAccount at all, not even the platform's.
    api.state.serviceAccounts.set(`${saTarget.clusterId}/${saTarget.name}`, []);
    await page.reload();
    await saCard(page).getByText(`No ServiceAccount in ${saTarget.name} on ${saTarget.clusterId} yet.`).waitFor();
    api.state.serviceAccounts.delete(`${saTarget.clusterId}/${saTarget.name}`);
    // A 403 of the read itself: no retry, the problem's detail.
    api.state.answers.push({ route: `GET ${saPath()}`, status: 403, body: { ...SAMPLES.problems.forbidden.response.body, detail: "Your roles grant objects:read only in ['rnd'], not dev", code: "environment-forbidden" } });
    await page.reload();
    await saCard(page).getByText("You do not have permission to see the service accounts.").waitFor();
    assert.match(await saCard(page).innerText(), /Your roles grant objects:read only in \['rnd'\], not dev/);
    assert.equal(await saCard(page).getByRole("button", { name: "Try again" }).count(), 0);
    // The cluster does not answer: an error with its detail, never an empty list; Try again reads it again.
    api.state.saMode = "unreachable";
    await page.reload();
    await saCard(page).getByText("The service accounts did not load.").waitFor();
    assert.match(await saCard(page).innerText(), /Cannot list the ServiceAccounts of .* connection refused/);
    assert.equal(await saTable(page).count(), 0, "no rows: a cluster that cannot be read is not an empty namespace");
    api.state.saMode = "ok";
    await saCard(page).getByRole("button", { name: "Try again" }).click();
    await saTable(page).waitFor();
    // A 401: one silent renewal, and the same call again.
    const before = issuer.state.seen.filter((s) => s.what === "token" && s.grant === "refresh_token").length;
    api.state.answers.push({ route: `GET ${saPath()}`, status: 401, body: SAMPLES.problems.unauthenticated.response.body });
    await saCard(page).getByRole("button", { name: `Actions for ${deployer}` }).waitFor();
    await page.reload();
    await saTable(page).locator("tbody tr").first().waitFor();
    assert.equal(issuer.state.seen.filter((s) => s.what === "token" && s.grant === "refresh_token").length, before + 1, "one renewal");
    assert.deepEqual(await saRows(page), saList().map((s) => expectedSa(s)));
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("23-P what the card offers follows /me in the namespace's environment, its lock and plugins.yaml: a viewer, a requester limited to rnd, a held namespace, and sa-tokens off", async () => {
    {
      const { context, page, errors } = await quotaFresh({ user: "viewer" });
      await saOpen(page);
      assert.deepEqual(await saRows(page), saList().map((s) => expectedSa(s, { grant: false, del: false, tok: false })), "read only: no kebab");
      const text = await saCard(page).innerText();
      assert.match(text, /Read only for cmapi\.viewer/);
      assert.match(text, /Creating, granting and deleting need serviceaccounts:write or grants:write in dev, and a token needs serviceaccounts:token\. The API answers 403 forbidden\./);
      assert.match(text, /Issue token needs serviceaccounts:token in dev, which cmapi\.viewer's roles do not grant\./);
      assert.equal(await saCard(page).getByRole("button", { name: /^(Create service account|Remove )/ }).count(), 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // A role limited to rnd reads nothing of a dev namespace's ServiceAccounts, and has the card on an rnd one.
      const rnd = named.find((r) => r.env === "rnd" && !r.openRequest);
      const { context, page, errors } = await quotaFresh({ user: "rndRequester" });
      await manage(page, saTarget);
      await page.waitForTimeout(300);
      assert.equal(await saCard(page).count(), 0, "no card without objects:read in dev");
      assert.equal(saCalls().length, 0, "and no call");
      await saOpen(page, rnd);
      assert.equal(await saCard(page).getByRole("button", { name: "Create service account" }).count(), 1);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // A request holds the namespace: no change is offered, and Issue token is (a token is not a change request).
      const { context, page, errors } = await quotaFresh();
      await saOpen(page, locked);
      const text = await saCard(page).innerText();
      assert.match(text, new RegExp(`Changes not offered: a request holds the namespace`));
      assert.match(text, new RegExp(`Each change here is a request on ${locked.name}'s folder, and the API answers 409 change-pending: "${locked.openRequest} holds ${locked.name}" until it ends\\. A token is not a change request, so Issue token is still offered\\.`));
      assert.equal(await saCard(page).getByRole("button", { name: /^(Create service account|Remove )/ }).count(), 0);
      await saCard(page).getByRole("button", { name: `Actions for ${locked.team}-deployer` }).click();
      assert.deepEqual((await page.getByRole("menuitem").allInnerTexts()).map((t) => t.split("\n")[0]), ["Issue token"]);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // plugins.yaml turns sa-tokens off in dev: GET /api/v1/admin/plugins says so, and Issue token is not offered there.
      const { context, page, errors } = await quotaFresh();
      api.state.plugins = { ...api.state.plugins, items: api.state.plugins.items.map((p) => (p.name === "sa-tokens" ? { ...p, disabledEnvironments: ["dev"] } : p)) };
      await saOpen(page);
      assert.match(await saCard(page).innerText(), /Issue token is not offered on the nonprod instance: plugins\.yaml turns sa-tokens off in dev, and the API answers 422 plugin-disabled\./);
      await saCard(page).getByRole("button", { name: `Actions for ${deployer}` }).click();
      assert.deepEqual((await page.getByRole("menuitem").allInnerTexts()).map((t) => t.split("\n")[0]), ["Add role grant", "Add SCC grant", "Delete service account"]);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("23-C create: the portal's own checks send nothing; Check sends the dry run; Submit is aria-disabled until a check passes and after any change; it sends the checked body with one Idempotency-Key and no If-Match", async () => {
    const { context, page, errors } = await quotaFresh();
    await saOpen(page);
    const create = saCard(page).getByRole("button", { name: "Create service account" });
    assert.equal(await create.getAttribute("aria-expanded"), "false");
    // Check waits for the instance's governed keys: a create checked before they load would send a body without them.
    const rulesHeld = Promise.withResolvers();
    api.state.hold = { match: (call) => call.path === "/api/v1/metadata-keys", until: rulesHeld.promise };
    await create.click();
    assert.equal(await page.evaluate(() => document.activeElement?.id), "sa-name", "the focus starts in Name");
    await saPanel(page).getByRole("status").filter({ hasText: "Loading the form…" }).waitFor();
    await page.locator("#sa-name").fill("payments-ci");
    await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
    await page.waitForTimeout(300);
    assert.equal(saCalls().filter((c) => c.method === "POST").length, 0, "no check before the rules load");
    api.state.hold = null;
    rulesHeld.resolve();
    await saPanel(page).getByLabel("Team · label cmapi.net/team (required)").waitFor();
    await page.locator("#sa-name").fill("");
    await page.locator("#sa-name").focus();
    assert.equal(await create.getAttribute("aria-expanded"), "true");
    assert.equal(await page.evaluate(() => document.activeElement?.id), "sa-name", "Name has the focus");
    const submit = saPanel(page).getByRole("button", { name: "Submit request" });
    const status = saPanel(page).locator("#sa-act-status");
    assert.equal(await ariaDisabled(submit), "true");
    assert.equal(await status.innerText(), "Press Check (dry run) first: Submit request stays off until a check passes.");
    assert.equal(await submit.getAttribute("aria-describedby"), "sa-act-status");
    // The governed keys of GET /api/v1/metadata-keys, filled from the namespace in Git.
    await saPanel(page).getByLabel("Team · label cmapi.net/team (required)").waitFor();
    assert.equal(await saPanel(page).getByLabel("Team · label cmapi.net/team (required)").inputValue(), saTarget.team);
    assert.equal(await saPanel(page).getByLabel("Team DL · annotation cmapi.net/team-dl (required)").inputValue(), "payments-team@ephico2real.com");
    assert.equal(await saPanel(page).getByLabel("Team DL · annotation cmapi.net/team-dl (required)").getAttribute("type"), "email");
    // The portal's own checks: nothing is sent.
    const check1 = saPanel(page).getByRole("button", { name: "Check (dry run)" });
    await check1.click();
    await saPanel(page).getByText("The check did not run. Fix these:").waitFor();
    assert.match(await saPanel(page).innerText(), /Name: enter the ServiceAccount's name\./);
    assert.equal(await page.locator("#sa-name").getAttribute("aria-invalid"), "true");
    assert.equal(await status.innerText(), "The check did not pass: change the form and check again.");
    await page.locator("#sa-name").fill("Bad_Name");
    await check1.click();
    await saPanel(page).getByText("Name: 'Bad_Name' is not a ServiceAccount name: a DNS-1123 subdomain of at most 253 characters.").first().waitFor();
    await saPanel(page).getByLabel("Team · label cmapi.net/team (required)").fill("");
    await page.locator("#sa-name").fill("payments-ci");
    await check1.click();
    await saPanel(page).getByText("Team: the label cmapi.net/team is required.").first().waitFor();
    assert.equal(saCalls().filter((c) => c.method === "POST").length, 0, "the portal's own checks send nothing");
    await saPanel(page).getByLabel("Team · label cmapi.net/team (required)").fill(saTarget.team);
    // The dry run: no key, no If-Match; the plan's checks, its approval and the file it writes.
    await check1.click();
    await saPanel(page).getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    const dry = saCalls().filter((c) => c.method === "POST");
    assert.equal(dry.length, 1);
    assert.deepEqual([dry[0].path, dry[0].query, dry[0].key, dry[0].ifMatch], [saPath(), { dryRun: "true" }, null, null]);
    assert.deepEqual(dry[0].body, { name: "payments-ci", labels: { "cmapi.net/team": saTarget.team }, annotations: { "cmapi.net/team-dl": "payments-team@ephico2real.com" }, justification: null });
    const text = await saPanel(page).innerText();
    for (const line of ["Name allowed", "payments-ci: a DNS-1123 subdomain; not default, builder or deployer", "Not in Git, not on the cluster", `the ServiceAccounts of ${saTarget.name} listed live on CRC`,
      `cmapi.net/team=${saTarget.team} · cmapi.net/team-dl=payments-team@ephico2real.com · cmapi adds cmapi.net/managed, cmapi.net/cluster-id and cmapi.net/instance`, "dev-create: 1 from approver-platform",
      "1 approval in cmapi from approver-platform. dev create: 1 from approver-platform. Self-approval is allowed in dev. Nothing reaches Git until the count is met.",
      `From the dry run: clusters/CRC/namespaces/${saTarget.name}/serviceaccounts.yaml (added)`, "name: payments-ci"]) assert.ok(text.includes(line), `the plan shows "${line}"`);
    assert.equal(await ariaDisabled(submit), null, "Submit is on after a passing check");
    assert.equal(await status.innerText(), "The check passed. Submit request sends this plan.");
    // A change of the form turns Submit off again until another check.
    await page.locator("#sa-why").fill("The payments pipeline deploys with it");
    assert.equal(await ariaDisabled(submit), "true");
    assert.equal(await status.innerText(), "Press Check (dry run) first: Submit request stays off until a check passes.");
    await submit.click({ force: true });
    assert.equal(saCalls().filter((c) => c.method === "POST" && !c.query.dryRun).length, 0, "an aria-disabled Submit sends nothing");
    await check1.click();
    await saPanel(page).getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    // Submit: the body of the last check, with a new Idempotency-Key and no If-Match. A double click sends one write.
    await submit.dblclick();
    await saPanel(page).getByText(/202 Accepted · req-\d{8}-9\d{3} · pending_approval/).waitFor();
    const writes = saCalls().filter((c) => c.method === "POST" && !c.query.dryRun);
    assert.equal(writes.length, 1, "one write");
    assert.match(writes[0].key, UUID);
    assert.equal(writes[0].ifMatch, null, "a create takes no If-Match");
    assert.deepEqual(writes[0].body, saCalls().filter((c) => c.query.dryRun).at(-1).body, "exactly the checked body");
    assert.match(await saPanel(page).innerText(), new RegExp(`The approvers are notified\\. Once approved, the bot's pull request adds it to the namespace's folder, and the read that confirms the cluster ends the request\\. Until then the request holds ${saTarget.name}: another change is refused with 409 change-pending\\.`));
    assert.equal(await page.evaluate(() => document.activeElement?.closest("#sa-act") !== null && document.activeElement?.getAttribute("role") === "status"), true, "the focus moves to the answer");
    await saPanel(page).getByRole("button", { name: "Open at current step" }).click();
    await page.waitForURL(/#workflow\?request=req-\d{8}-9\d{3}$/);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("1016-S create: a Check made again offline is no pass: the check's line says it waits for a connection, Submit request is off and its status says to wait, and nothing is sent; online again the check is sent once and passes", async () => {
    const { context, page, errors } = await quotaFresh();
    try {
      await saOpen(page);
      await saCard(page).getByRole("button", { name: "Create service account" }).click();
      await saPanel(page).getByLabel("Team · label cmapi.net/team (required)").waitFor();
      await page.locator("#sa-name").fill("payments-ci");
      const checkIt = saPanel(page).getByRole("button", { name: "Check (dry run)" });
      const submit = saPanel(page).getByRole("button", { name: "Submit request" });
      const busy = saPanel(page).locator("span[role=status].cp-live");
      const status = async () => saPanel(page).locator(`#${await submit.getAttribute("aria-describedby")}`).innerText();
      const passed = saPanel(page).getByText("The check passed (dry run, 200). Nothing is written yet.");
      const posts = () => saCalls().filter((c) => c.method === "POST");
      await checkIt.click();
      await passed.waitFor();
      assert.equal(await ariaDisabled(submit), null);
      await goOffline(page);
      await checkIt.click();
      await busy.getByText(HELD_CHECK).waitFor();
      // The held check is sent by itself once the browser is online, so the status says to wait, not to press Check.
      assert.equal(await status(), "This check is waiting for a connection. Submit request stays off until it passes.");
      assert.equal(await passed.count(), 0, "the pass before is not this check's");
      assert.equal(await ariaDisabled(submit), "true");
      await submit.click({ force: true });
      assert.equal(posts().length, 1, "no dry run and no create is sent offline");
      await goOnline(page);
      await passed.waitFor();
      assert.equal(posts().length, 2, "online again, the check that waited is sent once");
      assert.equal(posts().filter((c) => c.query.dryRun !== "true").length, 0, "and nothing but dry runs");
      assert.equal(await ariaDisabled(submit), null);
      assert.equal(await status(), "The check passed. Submit request sends this plan.");
      assert.equal(await busy.innerText(), "");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("23-R create refusals: reserved, existing in Git, existing outside cmapi and Metadata refused as the check failed with the API's problem; 409 change-pending and a lost answer at submit", async () => {
    const { context, page, errors } = await quotaFresh();
    expectedStatus = [409, 422];
    await saOpen(page);
    await saCard(page).getByRole("button", { name: "Create service account" }).click();
    await saPanel(page).getByLabel("Team · label cmapi.net/team (required)").waitFor();
    const checkWith = async (name, team = saTarget.team, dl = "payments-team@ephico2real.com") => {
      await page.locator("#sa-name").fill(name);
      await saPanel(page).getByLabel("Team · label cmapi.net/team (required)").fill(team);
      await saPanel(page).getByLabel("Team DL · annotation cmapi.net/team-dl (required)").fill(dl);
      await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
      await saPanel(page).locator(".pf-v6-c-alert").filter({ hasText: /The check (failed|passed)/ }).waitFor();
      return saPanel(page).innerText();
    };
    assert.match(await checkWith("default"), /The check failed: 422 reserved-serviceaccount · nothing written[\s\S]*No request was stored and nothing was written to Git\./);
    assert.match(await checkWith(deployer), new RegExp(`The check failed: 409 serviceaccount-exists · nothing written[\\s\\S]*${deployer} is already a ServiceAccount of ${saTarget.name} in Git\\.`));
    assert.match(await checkWith("ci-runner"), /The check failed: 409 serviceaccount-exists-unmanaged · nothing written[\s\S]*ci-runner already exists in .* and cmapi does not manage it\./);
    const metadata = await checkWith("payments-ci", "Bad Team", "ops@example.test");
    assert.match(metadata, /The check failed: 422 policy-violation · nothing written/);
    assert.match(metadata, /Metadata refused: cmapi\.net\/team must match \^\[a-z0-9-\]\{2,40\}\$; cmapi\.net\/team-dl an address in \['ephico2real\.com'\]\./);
    assert.match(metadata, /HTTP 422 · application\/problem\+json/);
    assert.equal(await ariaDisabled(saPanel(page).getByRole("button", { name: "Submit request" })), "true", "a refused check leaves Submit off");
    // A request takes the namespace after the check: 409 change-pending, not submitted, and nothing stored.
    await checkWith("payments-ci");
    api.state.quotas = api.state.quotas.map((r) => (r.name === saTarget.name && r.clusterId === saTarget.clusterId ? { ...r, openRequest: "req-20261203-0777" } : r));
    await saPanel(page).getByRole("button", { name: "Submit request" }).click();
    await saPanel(page).getByText("409 change-pending · not submitted").waitFor();
    assert.match(await saPanel(page).innerText(), /Another request took the namespace after the check\. Wait for it to end, or cancel it, then submit again\. No request was stored and nothing was written to Git\./);
    api.state.quotas = api.state.quotas.map((r) => (r.name === saTarget.name && r.clusterId === saTarget.clusterId ? { ...r, openRequest: null } : r));
    // A lost answer: Not submitted; the same submit sends the same Idempotency-Key, and the API makes one request.
    api.state.lose.add(`POST ${saPath()}`);
    await saPanel(page).getByRole("button", { name: "Submit request" }).click();
    await saPanel(page).getByText("Not submitted").waitFor();
    assert.match(await saPanel(page).innerText(), /Submit again: the same request is sent, and the API makes it at most once\./);
    api.state.lose.clear();
    await saPanel(page).getByRole("button", { name: "Submit request" }).click();
    await saPanel(page).getByText(/202 Accepted/).waitFor();
    const keys = saCalls().filter((c) => c.method === "POST" && !c.query.dryRun).map((c) => c.key);
    assert.ok(keys.length >= 3 && new Set(keys).size === 1, `one key for the one write: ${keys}`);
    assert.deepEqual(errors.filter((e) => !/net::ERR_EMPTY_RESPONSE|Failed to fetch|status of 4(09|22)/.test(e)), []);
    await context.close();
  });

  await check("23-G role grants: a ClusterRole off the allowlist is refused with the allowlist named (D2); admin with its risk and one more approval; a Role of the namespace; an unsafe Role; a grant that exists", async () => {
    const { context, page, errors } = await quotaFresh();
    expectedStatus = [409, 422];
    await saOpen(page);
    await saMenu(page, deployer, "Add role grant");
    assert.equal(await page.evaluate(() => document.activeElement?.id), "sa-role", "the focus starts in the role's field");
    assert.match(await saPanel(page).innerText(), new RegExp(`Grant a role to ${deployer}`));
    const role = page.locator("#sa-role");
    const checkRole = async (name) => {
      await role.fill(name);
      await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
      await saPanel(page).locator(".pf-v6-c-alert").filter({ hasText: /The check (failed|passed)/ }).waitFor();
      return saPanel(page).innerText();
    };
    await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
    await saPanel(page).getByText("Role: enter the name of the ClusterRole.").first().waitFor();
    assert.equal(saCalls().filter((c) => c.method === "POST").length, 0);
    assert.match(await checkRole("cluster-admin"), /The check failed: 422 policy-violation · nothing written[\s\S]*ClusterRole cluster-admin is not on the dev allowlist: the ClusterRoles a ServiceAccount may get in dev are \['view', 'edit', 'admin'\]\./);
    const admin = await checkRole("admin");
    // The mockup's sentence, with no clause about drift: GET .../drift covers only what cmapi creates (decision 28, #973).
    assert.match(admin, /admin: its risk\s+admin can create Roles and RoleBindings in this namespace outside Git\n/);
    assert.match(admin, /2 approvals in cmapi from approver-platform\. dev create: 1 from approver-platform; threshold "admin" in clusterRoles and action != "remove": \+1 approver-platform\./);
    assert.match(admin, new RegExp(`From the dry run: clusters/CRC/namespaces/${saTarget.name}/rolebindings\\.yaml \\(added\\)`));
    assert.match(await checkRole("edit"), new RegExp(`The check failed: 409 grant-exists · nothing written[\\s\\S]*${deployer} already has ClusterRole edit through RoleBinding ${deployer}-edit\\.`));
    // A Role of the namespace: the kind's label and hint follow; an unsafe one is refused with why.
    await saPanel(page).getByRole("group", { name: "Kind of role" }).getByRole("button", { name: /^Role/ }).click();
    await saPanel(page).getByLabel("Role (required)").waitFor();
    assert.equal(await role.getAttribute("placeholder"), "e.g. secret-reader");
    assert.match(await checkRole("rbac-manager"), /The check failed: 422 policy-violation · nothing written[\s\S]*Role rbac-manager cannot be granted to a ServiceAccount: it may create\/delete\/patch\/update rolebindings\./);
    const reader = await checkRole("secret-reader");
    assert.match(reader, new RegExp(`A Role of ${saTarget.name}\\s+read live`));
    assert.match(reader, /Safe to grant, read live\s+it writes no RBAC object, cannot escalate, bind or impersonate, and uses no SCC/);
    await saPanel(page).getByRole("button", { name: "Submit request" }).click();
    await saPanel(page).getByText(/202 Accepted/).waitFor();
    const write = saCalls().filter((c) => c.method === "POST" && !c.query.dryRun).at(-1);
    assert.deepEqual([write.path, write.body], [`${saPath()}/${deployer}/grants`, { kind: "Role", name: "secret-reader", justification: null }]);
    assert.match(write.key, UUID);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("23-U SCC grants: anyuid with one more approval; an SCC off the allowlist refused with the allowlist named; one that exists; the body is {scc}", async () => {
    const { context, page, errors } = await quotaFresh();
    expectedStatus = [409, 422];
    await saOpen(page);
    await saMenu(page, batch, "Add SCC grant");
    const checkScc = async (name) => {
      await page.locator("#sa-scc").fill(name);
      await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
      await saPanel(page).locator(".pf-v6-c-alert").filter({ hasText: /The check (failed|passed)/ }).waitFor();
      return saPanel(page).innerText();
    };
    assert.match(await checkScc("privileged"), /The check failed: 422 policy-violation · nothing written[\s\S]*SCC privileged is not on the dev allowlist: the SCCs a ServiceAccount may get in dev are \['nonroot-v2', 'anyuid'\]\./);
    assert.match(await checkScc("nonroot-v2"), new RegExp(`409 grant-exists[\\s\\S]*${batch} already has ClusterRole system:openshift:scc:nonroot-v2 through RoleBinding ${batch}-scc-nonroot-v2\\.`));
    const anyuid = await checkScc("anyuid");
    assert.match(anyuid, /ClusterRole system:openshift:scc:anyuid\s+read live on CRC: only use on anyuid/);
    assert.match(anyuid, /2 approvals in cmapi from approver-platform/);
    await saPanel(page).getByRole("button", { name: "Submit request" }).click();
    await saPanel(page).getByText(/202 Accepted/).waitFor();
    const write = saCalls().filter((c) => c.method === "POST" && !c.query.dryRun).at(-1);
    assert.deepEqual([write.path, write.body], [`${saPath()}/${batch}/scc`, { scc: "anyuid", justification: null }]);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("23-D removals: a grant's ✕, an SCC grant's ✕ and Delete service account plan at once with If-Match and show the dry run; Delete is danger, with no typed name; each confirm sends DELETE with If-Match and a key", async () => {
    const { context, page, errors } = await quotaFresh();
    await saOpen(page);
    const etag = etagOf();
    // A grant's ✕: the dry run with If-Match, at once.
    await saCard(page).getByRole("button", { name: `Remove ClusterRole edit from ${deployer}` }).click();
    await saPanel(page).getByRole("heading", { name: `Remove edit from ${deployer}?` }).waitFor();
    const confirm = saPanel(page).getByRole("button", { name: "Remove grant" });
    await saPanel(page).getByText("If-Match matches the ETag").waitFor();
    let dry = saCalls().filter((c) => c.method === "DELETE").at(-1);
    assert.deepEqual([dry.path, dry.query, dry.ifMatch, dry.key], [`${saPath()}/${deployer}/grants/${deployer}-edit`, { dryRun: "true" }, `"${etag}"`, null]);
    let text = await saPanel(page).innerText();
    for (const line of [`This opens a request that removes RoleBinding ${deployer}-edit: ${deployer} loses ClusterRole edit in ${saTarget.name} once it is approved and delivered. Nothing changes before that.`,
      "grants:write in dev", `Removes RoleBinding ${deployer}-edit`, `DELETE ${saPath()}/${deployer}/grants/${deployer}-edit?dryRun=true · 200 · no request opened`,
      `clusters/CRC/namespaces/${saTarget.name}/rolebindings.yaml: ${deployer}-edit`, "No approval needed"]) assert.ok(text.includes(line), `"${line}"`);
    assert.equal(await ariaDisabled(confirm), null);
    await saPanel(page).getByRole("button", { name: "Keep grant" }).click();
    assert.equal(await saPanel(page).count(), 0, "Keep closes it and sends nothing");
    assert.equal(saCalls().filter((c) => c.method === "DELETE" && !c.query.dryRun).length, 0);
    // An SCC grant's ✕: DELETE .../scc/{scc}.
    await saCard(page).getByRole("button", { name: `Remove SCC nonroot-v2 from ${batch}` }).click();
    await saPanel(page).getByRole("button", { name: "Remove SCC grant" }).and(page.locator(":not([aria-disabled=true])")).waitFor();
    await saPanel(page).getByRole("button", { name: "Remove SCC grant" }).click();
    await saPanel(page).getByText(/202 Accepted/).waitFor();
    const unscc = saCalls().filter((c) => c.method === "DELETE" && !c.query.dryRun).at(-1);
    assert.deepEqual([unscc.path, unscc.ifMatch], [`${saPath()}/${batch}/scc/nonroot-v2`, `"${etag}"`]);
    assert.match(unscc.key, UUID);
    assert.match(await saPanel(page).innerText(), /Approved at once: the bot's pull request removes it from the namespace's folder/);
    await context.close();

    // Delete service account: the danger style, the grants that go with it, its tokens, and no typed name.
    const second = await quotaFresh();
    await saOpen(second.page);
    await saMenu(second.page, batch, "Delete service account");
    const panelOf = saPanel(second.page);
    await panelOf.getByRole("heading", { name: `Delete ${batch} from ${saTarget.name}?` }).waitFor();
    assert.equal(await second.page.evaluate(() => document.activeElement?.id), "sa-act", "the focus moves to the confirmation");
    const del = panelOf.getByRole("button", { name: "Delete service account" });
    await del.and(second.page.locator(":not([aria-disabled=true])")).waitFor();
    assert.ok((await del.getAttribute("class")).includes("pf-m-danger"), "the danger style");
    assert.equal(await panelOf.getByRole("textbox").count(), 0, "no typed name (the owner's rule: that is for irreversible cluster deletes)");
    text = await panelOf.innerText();
    for (const line of [`Removes RoleBinding ${batch}-view`, `Removes RoleBinding ${batch}-scc-nonroot-v2`, "every token issued for it stops working",
      `clusters/CRC/namespaces/${saTarget.name}/serviceaccounts.yaml: ${batch}; rolebindings.yaml: ${batch}-view, ${batch}-scc-nonroot-v2`, "Keep service account"]) assert.ok(text.includes(line), `"${line}"`);
    await del.click();
    await panelOf.getByText(/202 Accepted/).waitFor();
    const gone = saCalls().filter((c) => c.method === "DELETE" && !c.query.dryRun).at(-1);
    assert.deepEqual([gone.path, gone.ifMatch, gone.body], [`${saPath()}/${batch}`, `"${etagOf()}"`, null]);
    assert.match(gone.key, UUID);
    assert.deepEqual([...errors, ...second.errors], []);
    await second.context.close();
  });

  await check("1016-R removals: a removal opened offline waits for a connection: its line says so, the plan of the opening before is not shown, its confirm is off and its status says to wait, and nothing is sent; online again the plan is sent once", async () => {
    const { context, page, errors } = await quotaFresh();
    try {
      await saOpen(page);
      const opener = saCard(page).getByRole("button", { name: `Remove ClusterRole edit from ${deployer}` });
      const confirm = saPanel(page).getByRole("button", { name: "Remove grant" });
      const busy = saPanel(page).locator("span[role=status].cp-live");
      const status = async () => saPanel(page).locator(`#${await confirm.getAttribute("aria-describedby")}`).innerText();
      const planned = saPanel(page).getByText("If-Match matches the ETag");
      const removals = () => saCalls().filter((c) => c.method === "DELETE");
      await opener.click();
      await planned.waitFor();
      await saPanel(page).getByRole("button", { name: "Keep grant" }).click();
      await saPanel(page).waitFor({ state: "detached" });
      await goOffline(page);
      await opener.click();
      await busy.getByText(HELD_CHECK).waitFor();
      assert.equal(await status(), "This check is waiting for a connection. Remove grant stays off until it passes.");
      assert.equal(await planned.count(), 0, "the plan of the opening before is not this one's");
      assert.equal(await ariaDisabled(confirm), "true");
      await confirm.click({ force: true });
      assert.equal(removals().length, 1, "no dry run and no removal is sent offline");
      await goOnline(page);
      await planned.waitFor();
      assert.equal(removals().length, 2, "online again, the plan that waited is sent once");
      assert.equal(removals().filter((c) => c.query.dryRun !== "true").length, 0, "and nothing but dry runs");
      assert.equal(await ariaDisabled(confirm), null);
      assert.equal(await status(), "");
      assert.equal(await busy.innerText(), "");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("23-E a 412 reads the namespace again and plans the removal on its new etag; the stale etag is never sent again; the confirm keeps its Idempotency-Key", async () => {
    const { context, page, errors } = await quotaFresh();
    expectedStatus = [412];
    await saOpen(page);
    const first = etagOf();
    await saCard(page).getByRole("button", { name: `Remove ClusterRole edit from ${deployer}` }).click();
    const confirm = saPanel(page).getByRole("button", { name: "Remove grant" });
    await confirm.and(page.locator(":not([aria-disabled=true])")).waitFor();
    // Another change reaches the folder: the confirm is refused 412, the list is read again and the removal planned on the new etag.
    api.state.etags.set(`${saTarget.clusterId}/${saTarget.name}`, "feedfacecafe0412");
    const reads = saCalls().filter((c) => c.method === "GET").length;
    await confirm.click();
    await saPanel(page).getByText("412 precondition-failed · not submitted").waitFor();
    assert.match(await saPanel(page).innerText(), new RegExp(`Another change reached ${saTarget.name}'s folder after this one was read\\. Read the namespace again and confirm again\\. No request was stored and nothing was written to Git\\.`));
    await page.waitForFunction(() => document.querySelector("#sa-act")?.innerText.includes("feedfacecafe0412"));
    assert.ok(saCalls().filter((c) => c.method === "GET").length > reads, "the list is read again");
    const replanned = saCalls().filter((c) => c.method === "DELETE" && c.query.dryRun).at(-1);
    assert.equal(replanned.ifMatch, '"feedfacecafe0412"', "planned again on the new etag");
    await confirm.and(page.locator(":not([aria-disabled=true])")).waitFor();
    await confirm.click();
    await saPanel(page).getByText(/202 Accepted/).waitFor();
    const writes = saCalls().filter((c) => c.method === "DELETE" && !c.query.dryRun);
    assert.deepEqual(writes.map((c) => c.ifMatch), [`"${first}"`, '"feedfacecafe0412"'], "the stale etag once, then the new one");
    assert.equal(new Set(writes.map((c) => c.key)).size, 1, "the same Idempotency-Key: the key belongs to the removal");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("24-T Issue token: four presets, 1 hour by default (D3); no key, no dry run; the token once in a read-only field with Copy and the focus on the answer; Done discards it; never in storage, the address, a log or the page after", async () => {
    const { context, page, errors } = await quotaFresh();
    const logged = [];
    page.on("console", (m) => logged.push(m.text()));
    await context.grantPermissions(["clipboard-read", "clipboard-write"], { origin: portal.origin });
    await saOpen(page);
    await saMenu(page, deployer, "Issue token");
    await saTok(page).getByRole("heading", { name: `Issue a token for ${deployer}` }).waitFor();
    assert.equal(await page.evaluate(() => document.activeElement?.id), "sa-tok", "the focus moves to the panel");
    const lives = saTok(page).getByRole("group", { name: "Lifetime" }).getByRole("button");
    assert.deepEqual((await lives.allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim()), ["10 min the floor", "1 hour default", "8 hours 28800 s", "24 hours the most"]);
    assert.deepEqual(await saTok(page).getByRole("group", { name: "Lifetime" }).locator(".pf-m-selected").allInnerTexts().then((t) => t.map((x) => x.split("\n")[0])), ["1 hour"], "1 hour unless you choose");
    assert.match(await saTok(page).innerText(), new RegExp(`Call\\s+POST ${saPath()}/${deployer}/tokens`));
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await saTok(page).getByText(new RegExp(`200 OK · token for ${deployer} · expires \\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z`)).waitFor();
    const call = saCalls().filter((c) => c.path.endsWith("/tokens"));
    assert.equal(call.length, 1);
    assert.deepEqual([call[0].body, call[0].key, call[0].query], [{ expirationSeconds: 3600 }, null, {}], "no Idempotency-Key and no dry run");
    const token = api.state.tokens.at(-1);
    const field = saTok(page).getByLabel("Token · shown once");
    assert.equal(await field.inputValue(), token, "the API's token, in the field");
    assert.equal(await field.getAttribute("readonly"), "", "read-only");
    assert.match(await page.evaluate(() => document.activeElement?.innerText ?? ""), /200 OK · token for/, "the focus moves to the answer");
    assert.match(await saTok(page).innerText(), /Valid for 1 hour, for the cluster's API server\. The issuance is recorded in the audit log without the token\./);
    assert.match(await saTok(page).innerText(), /"token": "\(the token above: not shown again\)"/);
    await saTok(page).getByRole("button", { name: "Copy token" }).click();
    await saTok(page).getByText("Copied to the clipboard.").waitFor();
    assert.equal(await saTok(page).getByRole("button", { name: "Copied" }).count(), 1);
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), token, "the copy is the token");
    // Kept nowhere: no storage, no address, no log.
    const kept = await page.evaluate(() => JSON.stringify({ local: { ...localStorage }, session: { ...sessionStorage }, href: location.href, title: document.title }));
    assert.ok(!kept.includes(token), "not in storage or the address");
    assert.ok(!logged.some((line) => line.includes(token)), "not in the console");
    await saTok(page).getByRole("button", { name: "Done · discard the token" }).click();
    assert.equal(await saTok(page).count(), 0);
    assert.ok(!(await page.content()).includes(token), "Done removes it from the page");
    // A second token is a new call and a new token, with the lifetime and audiences chosen.
    await saMenu(page, deployer, "Issue token");
    await saTok(page).getByRole("group", { name: "Lifetime" }).getByRole("button", { name: /^8 hours/ }).click();
    await saTok(page).getByLabel("Audiences (optional)").fill("https://vault.example.test, ci");
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await saTok(page).getByText(/200 OK · token for/).waitFor();
    assert.deepEqual(saCalls().filter((c) => c.path.endsWith("/tokens")).at(-1).body, { expirationSeconds: 28800, audiences: ["https://vault.example.test", "ci"] });
    assert.match(await saTok(page).innerText(), /Valid for 8 hours, for https:\/\/vault\.example\.test, ci\./);
    assert.notEqual(await saTok(page).getByLabel("Token · shown once").inputValue(), token, "a new token");
    // Another panel drops the token too.
    const second = api.state.tokens.at(-1);
    await saCard(page).getByRole("button", { name: "Create service account" }).click();
    assert.ok(!(await page.content()).includes(second), "opening another panel removes it");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("24-C the copy is the browser's to refuse, and the panel says so; the token stays to be selected", async () => {
    const { context, page, errors } = await quotaFresh();
    await saOpen(page);
    await page.evaluate(() => { Object.defineProperty(navigator, "clipboard", { value: { writeText: () => Promise.reject(new DOMException("Write permission denied.", "NotAllowedError")) }, configurable: true }); });
    await saMenu(page, deployer, "Issue token");
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await saTok(page).getByRole("button", { name: "Copy token" }).click();
    await saTok(page).getByText("This browser did not allow the copy: select the token and copy it yourself.").waitFor();
    assert.equal(await saTok(page).getByRole("button", { name: "Copy token" }).count(), 1, "the button does not say Copied");
    assert.equal(await saTok(page).getByLabel("Token · shown once").inputValue(), api.state.tokens.at(-1));
    // No Clipboard API at all (an insecure context): the same words.
    await saTok(page).getByRole("button", { name: "Done · discard the token" }).click();
    await page.evaluate(() => { Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true }); });
    await saMenu(page, deployer, "Issue token");
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await saTok(page).getByRole("button", { name: "Copy token" }).click();
    await saTok(page).getByText("This browser did not allow the copy: select the token and copy it yourself.").waitFor();
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("24-R token refusals in the API's words: 422 validation-failed for the audiences, 422 token-issuer-not-bound, 422 plugin-disabled, and a 503 with Try again; no token issued", async () => {
    const { context, page, errors } = await quotaFresh();
    expectedStatus = [422, 503];
    await saOpen(page);
    await saMenu(page, deployer, "Issue token");
    await saTok(page).getByLabel("Audiences (optional)").fill("vault, vault");
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await saTok(page).getByText("422 validation-failed · no token issued").waitFor();
    assert.match(await saTok(page).innerText(), /Use up to 10 distinct audiences of 1–253 visible ASCII characters each\.[\s\S]*HTTP 422 · application\/problem\+json[\s\S]*audiences must be distinct/);
    assert.equal(await saTok(page).getByLabel("Token · shown once").count(), 0);
    await saTok(page).getByRole("button", { name: "Close" }).click();
    api.state.tokenMode = "not-bound";
    await saMenu(page, deployer, "Issue token");
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await saTok(page).getByText("422 token-issuer-not-bound · no token issued").waitFor();
    // The alert itself says the API's words (the problem's body below it says them too, so the panel's text alone proves nothing).
    assert.match(await saTok(page).locator(".pf-v6-c-alert.pf-m-danger").innerText(), /does not list .* for the token issuer yet \(annotation cmapi\.net\/token-serviceaccounts\): the namespace's next change delivers the list/);
    await saTok(page).getByRole("button", { name: "Close" }).click();
    api.state.tokenMode = "unavailable";
    await saMenu(page, deployer, "Issue token");
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await saCard(page).getByText("No token issued.").waitFor();
    assert.match(await saCard(page).innerText(), /refused the token issuer's TokenRequest \(HTTP 500\)/);
    api.state.tokenMode = "ok";
    await saCard(page).getByRole("button", { name: "Try again" }).click();
    await saTok(page).getByText(/200 OK · token for/).waitFor();
    await saTok(page).getByRole("button", { name: "Done · discard the token" }).click();
    // plugins.yaml turned sa-tokens off after the page read the plugins: the API's 422 plugin-disabled.
    api.state.plugins = { ...api.state.plugins, items: api.state.plugins.items.map((p) => (p.name === "sa-tokens" ? { ...p, disabledEnvironments: ["dev"] } : p)) };
    await saMenu(page, deployer, "Issue token");
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await saTok(page).getByText("422 plugin-disabled · no token issued").waitFor();
    assert.equal(api.state.tokens.length, 1, "one token issued, for the one call that the API answered 200");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("23-K keyboard: Enter on a kebab opens its menu with the first item focused; arrows move; Escape closes it and gives the focus back; Enter on an item opens its panel with the focus in it", async () => {
    const { context, page, errors } = await quotaFresh();
    await saOpen(page);
    const kebab = saCard(page).getByRole("button", { name: `Actions for ${deployer}` });
    assert.equal(await kebab.getAttribute("aria-haspopup"), "menu");
    assert.equal(await kebab.getAttribute("aria-expanded"), "false");
    await kebab.focus();
    await page.keyboard.press("Enter");
    await page.getByRole("menuitem", { name: /^Add role grant/ }).waitFor();
    await page.waitForFunction(() => document.activeElement?.getAttribute("role") === "menuitem");
    assert.equal(await kebab.getAttribute("aria-expanded"), "true");
    assert.equal(await kebab.getAttribute("aria-controls"), `sa-menu-${deployer}`);
    assert.equal(await page.evaluate((id) => !!document.getElementById(id)?.querySelector("[role=menuitem]"), `sa-menu-${deployer}`), true, "aria-controls names the menu");
    assert.match(await page.evaluate(() => document.activeElement?.innerText ?? ""), /^Add role grant/);
    await page.keyboard.press("ArrowDown");
    assert.match(await page.evaluate(() => document.activeElement?.innerText ?? ""), /^Add SCC grant/);
    await page.keyboard.press("Escape");
    await page.getByRole("menuitem").first().waitFor({ state: "detached" });
    assert.equal(await page.evaluate(() => document.activeElement?.getAttribute("aria-label")), `Actions for ${deployer}`, "Escape gives the focus back to the kebab");
    await page.keyboard.press("Enter");
    await page.waitForFunction(() => document.activeElement?.getAttribute("role") === "menuitem");
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    await saPanel(page).getByRole("heading", { name: `Grant an SCC to ${deployer}` }).waitFor();
    assert.equal(await page.evaluate(() => document.activeElement?.id), "sa-scc");
    assert.deepEqual(errors, []);
    await context.close();
  });

  // Review of #934 (reviewer 1). Each of these fails on the pull request's head and passes with its fix, or pins a guard
  // that no check of the pull request could fail on (tests/api/mutants.mjs, SA-R1).
  const focusName = (page) => page.evaluate(() => { const el = document.activeElement; return el?.getAttribute("aria-label") || el?.id || el?.innerText?.trim() || el?.tagName; });

  await check("23-F closing a panel gives the focus back to what opened it, and to the card when that is gone (APG: focus returns to the invoking element)", async () => {
    const { context, page, errors } = await quotaFresh();
    expectedStatus = [404, 412];
    await saOpen(page);
    // Create service account, then Cancel: the button that opened the form.
    await saCard(page).getByRole("button", { name: "Create service account" }).click();
    await saPanel(page).getByRole("button", { name: "Cancel" }).click();
    assert.equal(await saPanel(page).count(), 0);
    assert.equal(await page.evaluate(() => document.activeElement?.innerText?.trim()), "Create service account", "Cancel of the create gives the focus back to Create service account");
    // A kebab's item, then Cancel: the kebab (its menu item is gone with the menu).
    await saMenu(page, deployer, "Add role grant");
    await saPanel(page).getByRole("button", { name: "Cancel" }).click();
    assert.equal(await focusName(page), `Actions for ${deployer}`, "Cancel of a grant gives the focus back to the row's kebab");
    // A grant's ✕, then Keep grant: the ✕.
    await saCard(page).getByRole("button", { name: `Remove ClusterRole edit from ${deployer}` }).click();
    await saPanel(page).getByText("If-Match matches the ETag").waitFor();
    await saPanel(page).getByRole("button", { name: "Keep grant" }).click();
    assert.equal(await focusName(page), `Remove ClusterRole edit from ${deployer}`, "Keep grant gives the focus back to the grant's ✕");
    // Delete service account, then Keep service account: the kebab.
    await saMenu(page, batch, "Delete service account");
    await saPanel(page).getByText("If-Match matches the ETag").waitFor();
    await saPanel(page).getByRole("button", { name: "Keep service account" }).click();
    assert.equal(await focusName(page), `Actions for ${batch}`, "Keep service account gives the focus back to the row's kebab");
    // Issue token: Cancel, and Done after a token.
    await saMenu(page, deployer, "Issue token");
    await saTok(page).getByRole("button", { name: "Cancel" }).click();
    assert.equal(await focusName(page), `Actions for ${deployer}`, "Cancel of a token gives the focus back to the row's kebab");
    await saMenu(page, deployer, "Issue token");
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await saTok(page).getByRole("button", { name: "Done · discard the token" }).click();
    assert.equal(await focusName(page), `Actions for ${deployer}`, "Done gives the focus back to the row's kebab");
    // The trigger is gone: the grant was removed by another change while its confirmation was open. The 412 reads the list
    // again, the ✕ is no longer on the page, and Keep grant puts the focus on the card, never on <body>.
    await saCard(page).getByRole("button", { name: `Remove SCC nonroot-v2 from ${batch}` }).click();
    const confirm = saPanel(page).getByRole("button", { name: "Remove SCC grant" });
    await confirm.and(page.locator(":not([aria-disabled=true])")).waitFor();
    const where = `${saTarget.clusterId}/${saTarget.name}`;
    api.state.serviceAccounts.set(where, api.state.serviceAccounts.get(where).map((s) => (s.name === batch ? { ...s, sccs: [] } : s)));
    api.state.etags.set(where, "feedfacecafe0934");
    await confirm.click();
    await saCard(page).getByRole("button", { name: `Remove SCC nonroot-v2 from ${batch}` }).waitFor({ state: "detached" });
    await saPanel(page).getByRole("button", { name: "Keep grant" }).click();
    assert.equal(await saPanel(page).count(), 0);
    assert.equal(await page.evaluate(() => document.activeElement?.id), "sa-card", "with its ✕ gone, the focus goes to the card");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("23-A a refusal is said in a live region that is on the page before the refusal: a check's, a token's 422 and a token's 503 (WCAG ARIA22, step 1)", async () => {
    const { context, page, errors } = await quotaFresh();
    expectedStatus = [422, 503];
    await saOpen(page);
    const LIVE = "[role=status], [role=alert], [aria-live]";
    // Marks each live region that is on the page now; a message said later must be inside one of them.
    const mark = (root) => page.evaluate(([sel, live]) => document.querySelectorAll(`${sel} :is(${live})`).forEach((el) => { el.dataset.before = "yes"; }), [root, LIVE]);
    const regionOf = (text) => page.evaluate(([words, live]) => {
      const alert = [...document.querySelectorAll("#sa-card .pf-v6-c-alert")].find((el) => el.innerText.includes(words));
      return alert ? alert.closest(live)?.dataset.before ?? "a region that came with its message, or none" : "no such message";
    }, [text, LIVE]);
    await saMenu(page, deployer, "Add role grant");
    await page.locator("#sa-role").fill("cluster-admin");
    await mark("#sa-act");
    await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
    await saPanel(page).getByText(/The check failed: 422 policy-violation/).waitFor();
    assert.equal(await regionOf("The check failed: 422 policy-violation"), "yes", "the check's refusal is in a live region that was there before it");
    await saPanel(page).getByRole("button", { name: "Cancel" }).click();
    api.state.tokenMode = "not-bound";
    await saMenu(page, deployer, "Issue token");
    await mark("#sa-card");
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await saTok(page).getByText("422 token-issuer-not-bound · no token issued").waitFor();
    assert.equal(await regionOf("422 token-issuer-not-bound · no token issued"), "yes", "the token's refusal is in a live region that was there before it");
    await saTok(page).getByRole("button", { name: "Close" }).click();
    api.state.tokenMode = "unavailable";
    await saMenu(page, deployer, "Issue token");
    await mark("#sa-card");
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await saCard(page).getByText("No token issued.").waitFor();
    assert.equal(await regionOf("No token issued."), "yes", "the token's 503 is in a live region that was there before it");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("23-W a submit in flight: the form takes no change, so its answer is shown; the 202 is never lost", async () => {
    const { context, page, errors } = await quotaFresh();
    await saOpen(page);
    await saCard(page).getByRole("button", { name: "Create service account" }).click();
    await saPanel(page).getByLabel("Team · label cmapi.net/team (required)").waitFor();
    await page.locator("#sa-name").fill("payments-ci");
    await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
    await saPanel(page).getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    const held = Promise.withResolvers();
    api.state.hold = { match: (call) => call.method === "POST" && call.path === saPath() && !call.query.dryRun, until: held.promise };
    await saPanel(page).getByRole("button", { name: "Submit request" }).click();
    await page.waitForFunction(() => document.querySelector("#sa-act .pf-v6-c-button.pf-m-in-progress") !== null);
    // The person types on while the API answers: the keys go to the Justification, which must not take them.
    await page.locator("#sa-why").focus();
    await page.keyboard.type("late words");
    await page.locator("#sa-name").focus();
    await page.keyboard.type("x");
    api.state.hold = null;
    held.resolve();
    await saPanel(page).getByText(/202 Accepted · req-\d{8}-9\d{3} · pending_approval/).waitFor();
    assert.equal(await page.locator("#sa-why").inputValue(), "", "the Justification took nothing while the submit was in flight");
    assert.equal(await page.locator("#sa-name").inputValue(), "payments-ci", "nor did Name");
    assert.equal(saCalls().filter((c) => c.method === "POST" && !c.query.dryRun).length, 1, "one write");
    await saPanel(page).getByRole("button", { name: "Open at current step" }).waitFor();
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("24-D Issue token and a removal's confirm send one call on a double click; the token leaves the page with the tab and with the namespace", async () => {
    const { context, page, errors } = await quotaFresh();
    await saOpen(page);
    // Each call is a new credential: a double click issues one token, not two.
    await saMenu(page, deployer, "Issue token");
    await saTok(page).getByRole("button", { name: "Issue token" }).dblclick();
    await saTok(page).getByText(/200 OK · token for/).waitFor();
    await page.waitForTimeout(300);
    assert.equal(saCalls().filter((c) => c.path.endsWith("/tokens")).length, 1, "one token for a double click");
    assert.equal(api.state.tokens.length, 1);
    const token = api.state.tokens.at(-1);
    assert.equal(await saTok(page).getByLabel("Token · shown once").inputValue(), token);
    // Another tab: the Quotas tab is unmounted, and the token goes with it; coming back does not show it again.
    await page.getByRole("tab", { name: "Requests" }).click();
    await page.locator("table[aria-label=Requests]").waitFor();
    assert.ok(!(await page.content()).includes(token), "a tab change removes the token from the page");
    await saOpen(page);
    assert.equal(await saTok(page).count(), 0, "the panel is not open again");
    assert.ok(!(await page.content()).includes(token), "and the token is not back");
    // Another namespace: the card of the first is unmounted with its token.
    await saMenu(page, deployer, "Issue token");
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await saTok(page).getByText(/200 OK · token for/).waitFor();
    const second = api.state.tokens.at(-1);
    const other = named.find((r) => r.env === "dev" && !r.openRequest && r.name !== saTarget.name);
    await manage(page, other);
    await saTable(page).locator("tbody tr").first().waitFor();
    assert.ok(!(await page.content()).includes(second), "choosing another namespace removes the token from the page");
    const kept = await page.evaluate(() => JSON.stringify({ local: { ...localStorage }, session: { ...sessionStorage }, href: location.href, state: history.state }));
    assert.ok(!kept.includes(token) && !kept.includes(second), "neither token is in storage, the address or the history state");
    // A removal's confirm: a double click sends one DELETE.
    await manage(page, saTarget);
    await saTable(page).locator("tbody tr").first().waitFor();
    await saCard(page).getByRole("button", { name: `Remove ClusterRole edit from ${deployer}` }).click();
    const confirm = saPanel(page).getByRole("button", { name: "Remove grant" });
    await confirm.and(page.locator(":not([aria-disabled=true])")).waitFor();
    await confirm.dblclick();
    await saPanel(page).getByText(/202 Accepted/).waitFor();
    await page.waitForTimeout(300);
    assert.equal(saCalls().filter((c) => c.method === "DELETE" && !c.query.dryRun).length, 1, "one DELETE for a double click");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("24-P while GET /api/v1/admin/plugins is not answered, the card does not say that plugins.yaml turns sa-tokens off", async () => {
    const { context, page, errors } = await quotaFresh();
    const held = Promise.withResolvers();
    api.state.hold = { match: (call) => call.path === "/api/v1/admin/plugins", until: held.promise };
    await saOpen(page);
    await page.waitForFunction(() => document.querySelector("#sa-card")?.innerText.includes("Issue token"));
    const waiting = await saCard(page).innerText();
    assert.doesNotMatch(waiting, /plugins\.yaml turns sa-tokens off/, "nothing is said of plugins.yaml before it is read");
    // Not offered before the answer either: the API may refuse it there.
    await saCard(page).getByRole("button", { name: `Actions for ${deployer}` }).click();
    assert.deepEqual((await page.getByRole("menuitem").allInnerTexts()).map((t) => t.split("\n")[0]), ["Add role grant", "Add SCC grant", "Delete service account"]);
    await page.keyboard.press("Escape");
    api.state.hold = null;
    held.resolve();
    await saCard(page).getByRole("button", { name: `Actions for ${deployer}` }).click();
    await page.getByRole("menuitem", { name: /^Issue token/ }).waitFor();
    assert.deepEqual(errors, []);
    await context.close();
  });

  // Review of #934 (reviewer 2): what reviewer 1's checks leave open. Each fails with reviewer 1's fix alone.
  await check("23-H a submit in flight: Check (dry run) sends nothing and does not drop the answer; the 202 is shown", async () => {
    const { context, page, errors } = await quotaFresh();
    await saOpen(page);
    await saCard(page).getByRole("button", { name: "Create service account" }).click();
    await saPanel(page).getByLabel("Team · label cmapi.net/team (required)").waitFor();
    await page.locator("#sa-name").fill("payments-ci");
    await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
    await saPanel(page).getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    const held = Promise.withResolvers();
    api.state.hold = { match: (call) => call.method === "POST" && call.path === saPath() && !call.query.dryRun, until: held.promise };
    await saPanel(page).getByRole("button", { name: "Submit request" }).click();
    await page.waitForFunction(() => document.querySelector("#sa-act .pf-v6-c-button.pf-m-in-progress") !== null);
    // Check again while the API answers the submit: the answer of the submit must still be the panel's.
    await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
    await page.waitForTimeout(300);
    api.state.hold = null;
    held.resolve();
    await saPanel(page).getByText(/202 Accepted · req-\d{8}-9\d{3} · pending_approval/).waitFor();
    const posts = saCalls().filter((c) => c.method === "POST" && c.path === saPath());
    assert.equal(posts.filter((c) => c.query.dryRun).length, 1, "no dry run is sent while the submit is in flight");
    assert.equal(posts.filter((c) => !c.query.dryRun).length, 1, "one write");
    await saPanel(page).getByRole("button", { name: "Open at current step" }).waitFor();
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("23-B the panel's Checking… line is said in a live region that is on the page before it (WCAG ARIA22, step 1)", async () => {
    const { context, page, errors } = await quotaFresh();
    await saOpen(page);
    await saMenu(page, deployer, "Add SCC grant");
    await page.locator("#sa-scc").fill("nonroot-v2");
    const LIVE = "[role=status], [role=alert], [aria-live]";
    await page.evaluate((live) => document.querySelectorAll(`#sa-act :is(${live})`).forEach((el) => { el.dataset.before = "yes"; }), LIVE);
    const held = Promise.withResolvers();
    api.state.hold = { match: (call) => call.method === "POST" && call.query.dryRun === "true", until: held.promise };
    await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
    await saPanel(page).getByText("Checking…").waitFor();
    const region = await page.evaluate((live) => {
      const line = [...document.querySelectorAll(`#sa-act :is(${live})`)].find((el) => el.textContent.trim() === "Checking…");
      return line ? line.closest("[data-before]")?.dataset.before ?? "a region that came with its message" : "no region";
    }, LIVE);
    api.state.hold = null;
    held.resolve();
    assert.equal(region, "yes", "Checking… is in a live region that was there before it");
    await saPanel(page).getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("24-E the token's words are the call's that was sent and the answer's: a lifetime and audiences changed in flight, and a cluster that grants less (TokenRequestSpec: a client needs to check the expiration)", async () => {
    const { context, page, errors } = await quotaFresh();
    await saOpen(page);
    await saMenu(page, deployer, "Issue token");
    await saTok(page).getByLabel("Audiences (optional)").fill("https://vault.example.test");
    const held = Promise.withResolvers();
    api.state.hold = { match: (call) => call.method === "POST" && call.path === `${saPath()}/${deployer}/tokens`, until: held.promise };
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await page.waitForFunction(() => document.querySelector("#sa-tok .pf-v6-c-button.pf-m-in-progress") !== null);
    // The person changes the form while the API answers: the answer is still about the call that was sent.
    await saTok(page).getByRole("group", { name: "Lifetime" }).getByRole("button", { name: /^24 hours/ }).click();
    await page.locator("#sa-aud").focus();
    await page.keyboard.press("ControlOrMeta+A");
    await page.keyboard.press("Backspace");
    api.state.hold = null;
    held.resolve();
    await saTok(page).getByText(/200 OK · token for/).waitFor();
    assert.deepEqual(saCalls().filter((c) => c.path.endsWith("/tokens")).at(-1).body, { expirationSeconds: 3600, audiences: ["https://vault.example.test"] });
    const said = async () => (await saTok(page).innerText()).match(/Valid [^\n]*?\. The issuance/)?.[0];
    assert.equal(await said(), "Valid for 1 hour, for https://vault.example.test. The issuance", "the lifetime and the audience of the token that was issued");
    await saTok(page).getByRole("button", { name: "Done · discard the token" }).click();
    // The cluster grants less than was asked: the words say so, never the lifetime asked for.
    api.state.tokenCapSeconds = 3600;
    await saMenu(page, deployer, "Issue token");
    await saTok(page).getByRole("group", { name: "Lifetime" }).getByRole("button", { name: /^8 hours/ }).click();
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await saTok(page).getByText(/200 OK · token for/).waitFor();
    assert.equal(saCalls().filter((c) => c.path.endsWith("/tokens")).at(-1).body.expirationSeconds, 28800);
    assert.match(await said(), /^Valid until \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z \(the cluster granted less than the 8 hours asked\), for the cluster's API server\. The issuance$/,
      "not the lifetime asked for: the expiry the cluster granted");
    assert.deepEqual(errors, []);
    await context.close();
  });

  // The Service accounts block of the mockup, for the comparison below and to leave out of the Quotas tab's (#23, #24).
  const SA_FROM = '<sc-if value="{{qsa.canRead}}"', SA_TO = '<p class="foot">{{qsa.tokFoot}}</p>';
  // The cards of the round of #936 (#15, #22, #26, #27, #29, #481) have their own comparisons (tests/api/portal-quotas.test.mjs):
  // the Quotas and Capacity tabs' checks below leave them out of the mockup's block and of the page, as the Service accounts card.
  const ROUND_TO = "renders it again through ordinary requests.</p>";
  const OWN_CHECKS = "#sa-card, #nx-drift, #nx-analysis, #nx-limits, #nx-meta, #nx-roles, #tier-card";
  const CAPACITY_ROUND = ['<div class="card" data-component="row-list" data-dataset="fleetHistory">', "runs the day's sweep now. {{cx.an.range}}.</p>"];
  const saBlock = () => {
    const mockup = withoutProposed(readFileSync(join(app, "..", "mockups", "portal", "Main.dc.html"), "utf8"));
    const block = mockup.slice(mockup.indexOf(SA_FROM), mockup.indexOf(SA_TO) + SA_TO.length);
    const attrs = [...block.matchAll(/(?:placeholder|aria-label)="([^"{]+)"/g)].map((m) => m[1]);
    const texts = block.replace(/<[^>]+>/g, "\n").split(/\n|\{\{[^}]+\}\}/).map((t) => t.replace(/\s+/g, " ").trim()).filter(Boolean);
    return [...new Set([...texts, ...attrs])].map((t) => t.replaceAll("&lt;", "<").replaceAll("&gt;", ">"));
  };

  await check("23-6 the Service accounts card says what the mockup says, and adds only what is listed", async () => {
    const { context, page, errors } = await quotaFresh();
    expectedStatus = [409, 422];
    const shown = [];
    const take = async () => shown.push(...await shownText(page, "#sa-card"));
    await saOpen(page);
    await take();
    await saCard(page).getByRole("button", { name: `Actions for ${batch}` }).click();
    shown.push(...(await page.getByRole("menu").allInnerTexts()).flatMap((t) => t.split("\n")));
    await page.keyboard.press("Escape");
    await saCard(page).getByRole("button", { name: "Create service account" }).click();
    await saPanel(page).getByLabel("Team · label cmapi.net/team (required)").waitFor();
    await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
    await saPanel(page).getByText("The check did not run. Fix these:").waitFor();
    await take();
    await page.locator("#sa-name").fill("payments-ci");
    await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
    await saPanel(page).getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    await take();
    await saPanel(page).getByRole("button", { name: "Submit request" }).click();
    await saPanel(page).getByText(/202 Accepted/).waitFor();
    await take();
    await saMenu(page, deployer, "Add role grant");
    await page.locator("#sa-role").fill("cluster-admin");
    await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
    await saPanel(page).getByText(/The check failed/).waitFor();
    await take();
    await saMenu(page, deployer, "Add SCC grant");
    await page.locator("#sa-scc").fill("anyuid");
    await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
    await saPanel(page).getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    await take();
    await saCard(page).getByRole("button", { name: `Remove ClusterRole edit from ${deployer}` }).click();
    await saPanel(page).getByText("If-Match matches the ETag").waitFor();
    await take();
    await saMenu(page, batch, "Delete service account");
    await saPanel(page).getByText("If-Match matches the ETag").waitFor();
    await take();
    await saMenu(page, deployer, "Issue token");
    await take();
    await saTok(page).getByRole("button", { name: "Issue token" }).click();
    await saTok(page).getByText(/200 OK · token for/).waitFor();
    await saTok(page).getByRole("button", { name: "Copy token" }).click();
    // Either answer of the browser: bundled Chromium refuses the copy here, the installed Chrome allows it.
    await page.waitForFunction(() => !!document.querySelector("#sa-token-copy [role=status]")?.textContent.trim());
    await take();
    const token = api.state.tokens.at(-1);
    await saTok(page).getByRole("button", { name: "Done · discard the token" }).click();
    // The mockup's own controls ("Mockup only: show the …") and its one sample hint; the portal's words are listed below.
    // The ⋮ and ✕ glyphs are aria-hidden decoration of buttons that aria-label names; PatternFly's icons stand for them.
    const MOCKUP_ONLY = ["Filled from the namespace. The keys and their rules are this instance's (GET /api/v1/metadata-keys).", "⋮", "✕"];
    const fromMockup = saBlock().filter((t) => !MOCKUP_ONLY.includes(t));
    const data = [saTarget.name, saTarget.clusterId, saTarget.team, deployer, batch, "ci-runner", "builder", "default", "deployer", "payments-ci", "payments-team@ephico2real.com", "cluster-admin", "anyuid", token,
      ...saList().flatMap((s) => [...s.grants.map((g) => g.name), ...s.sccs.map((g) => g.name)])];
    // The mockup's logic builds these (saView()): titles, ledes, menu lines, checks, approvals, answers and footnotes.
    const FROM_LOGIC = [/^Service accounts · [a-z-]+$/, /^dev · [A-Z_]+$/, /^Each ServiceAccount of [a-z-]+, read live from [A-Z_]+ beside what Git holds\. /, /^(yes|not yet|the platform's|not cmapi's|read only|cmapi|the platform|by hand)$/,
      /^[a-z:-]+ · (ClusterRole|Role)( · by hand)?$/, /^a Role of [a-z-]+, or a ClusterRole on the dev allowlist$/, /^an SCC on the dev allowlist$/, /^bound and short-lived, shown once · serviceaccounts:token$/,
      /^with (its \d+ grants?|no grants), through a request$/, /^Add (role|SCC) grant$/, /^Submit request$/, /^The check did not run\. Fix these:$/, /^Create a service account in [a-z-]+$/, /^Check \(dry run\) asks cmapi for the plan and writes nothing\. /, /^Grant (a role|an SCC) to [a-z-]+$/,
      /^The RoleBinding gives [a-z-]+ the role in [a-z-]+ only\. /, /^A RoleBinding to the cluster's ClusterRole system:openshift:scc:<name> lets [a-z-]+ run pods under that SCC in [a-z-]+, /,
      /^(ClusterRole|Role) \(required\)$/, /^e\.g\. (edit|secret-reader)$/, /^Check \(dry run\) says when a ClusterRole is not on the dev allowlist, and names the ones that are\.$/,
      /^(What runs as it, for example the team's CI pipeline|What the ServiceAccount does with the role|Why the workload needs it, for example a vendor image that runs as a fixed UID)$/,
      /^Name: enter the ServiceAccount's name\.$/, /^The check (passed|did not pass)/, /^Press Check \(dry run\) first: Submit request stays off until a check passes\.$/,
      /^(Name allowed|Not in Git, not on the cluster|Labels and annotations|Approval|Subject|ServiceAccount managed by cmapi|Safe to grant, read live|admin: its risk|If-Match matches the ETag|Dry run|Removes)$/,
      /^[a-z-]+: a DNS-1123 subdomain; not default, builder or deployer$/, /^the ServiceAccounts of [a-z-]+ listed live on [A-Z_]+$/, /^cmapi\.net\/team=.* · cmapi adds cmapi\.net\/managed, cmapi\.net\/cluster-id and cmapi\.net\/instance$/,
      /^dev-(create|change): (\d+ from approver-platform|none needed)$/, /^On the dev allowlist$/, /^ClusterRole system:openshift:scc:[a-z0-9-]+$/, /^read live on [A-Z_]+: only use on [a-z0-9-]+$/,
      /^ServiceAccount [a-z-]+ in [a-z-]+ only(: the body has no subject|; the SCC's users and groups are never written)$/, /^access\.yaml (clusterRoles|sccs)$/,
      /^\d+ approvals? in cmapi from approver-platform/, /^No approval needed$/, /^dev (create|change): /, /^From the dry run: /, /^202 Accepted · req-\d{8}-\d+ · (pending_approval|approved)$/, /^(The approvers are notified|Approved at once)/,
      /^The check failed: \d{3} [a-z-]+ · nothing written$/, /^No request was stored and nothing was written to Git\. /, /^HTTP \d{3} · application\/(problem\+)?json/, /^Open at current step$/,
      /^Remove (SCC [a-z0-9-]+|[a-z-]+) from [a-z-]+\?$/, /^This opens a request that removes RoleBinding /, /^(grants|serviceaccounts):write in dev$/, /^cmapi-requester$/, /^No open request on [a-z-]+$/, /^Removes RoleBinding [a-z0-9-]+$/,
      /^(SCC [a-z0-9-]+|[a-z:-]+ · (ClusterRole|Role))$/, /^DELETE \/api\/v1\/clusters\/.*\?dryRun=true · 200 · no request opened$/, /^clusters\/[A-Z_]+\/namespaces\/[a-z-]+\/(rolebindings|serviceaccounts)\.yaml: /,
      /^(Remove grant|Remove SCC grant|Keep grant|Delete service account|Keep service account)$/, /^Delete [a-z-]+ from [a-z-]+\?$/, /^This opens a request; nothing is removed now\. /,
      /^Issue a token for [a-z-]+$/, /^A TokenRequest for [a-z-]+: /, /^(Call|Permission|Audit)$/, /^POST \/api\/v1\/clusters\/.*\/tokens$/, /^serviceaccounts:token in dev \(cmapi-requester\)$/,
      /^who asked, the ServiceAccount, the expiry and the audiences; never the token$/, /^(10 min|1 hour|8 hours|24 hours|the floor|default|28800 s|the most)$/, /^From 10 minutes to 24 hours; 1 hour unless you choose\. /,
      /^200 OK · token for [a-z-]+ · expires \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/, /^Valid for (10 min|1 hour|8 hours|24 hours), for /, /^(Copy token|Copied|Copied to the clipboard\.|This browser did not allow the copy: select the token and copy it yourself\.)$/,
      /^GET \/api\/v1\/clusters\/[A-Z_]+\/namespaces\/[a-z-]+\/serviceaccounts \(objects:read\): one call, /, /^Issue token: POST …\/serviceaccounts\/\{sa\}\/tokens · serviceaccounts:token in dev · /, /^[✓!✕]$/, /^Actions for [a-z-]+$/,
      /^Remove (ClusterRole|Role|SCC) [a-z0-9:-]+( [a-z0-9:-]+)? from [a-z-]+$/, /^Kind of role$/, /^(ClusterRole|Role)$/, /^(on the allowlist|of [a-z-]+)$/, /^[a-z0-9-]+$/, /^\{|^"|^\}|^\]|^\[|^(apiVersion|kind|metadata|name|namespace|labels|annotations|roleRef|subjects|apiGroup|- kind|---|cmapi\.net|argocd\.argoproj\.io|app\.)/];
      // The portal's own words, each in MOCKUP-CONTRACT.md.
      const ADDED = ["Service accounts", "Team · label cmapi.net/team (required)", "Team DL · annotation cmapi.net/team-dl (required)", /^Filled from the namespace; you can change it\. The same rule as the namespace's (label|annotation)\.$/,
        "The keys and their rules are this instance's (GET /api/v1/metadata-keys).", "Checking…", /^Team( DL)?: the (label|annotation) cmapi\.net\/team(-dl)? is required\.$/, "Action", "Info alert:", "Success alert:", "Danger alert:", "Warning alert:",
        /^\d+ approvals? in cmapi from approver-platform\. /, /^[a-z0-9.-]+ already (has|exists)/];
      const strings = [...data, ...ADDED].filter((k) => typeof k === "string");
      const patterns = [...FROM_LOGIC, ...ADDED].filter((k) => k instanceof RegExp);
      const counted = compare("Service accounts", fromMockup, shown, [...strings, ...LIBRARY], patterns);
      console.log(`  strings of the mockup's Service accounts card compared: ${counted}`);
      assert.deepEqual(errors, []);
      await context.close();
  });

  // #1059: main's CI failed on a tooltip that axe read while it faded. Plain axe reads a fade held at 10% as a finding; axeAtRest
  // reads the same tooltip at rest, keeps the pointer and the focus as they were, and still reports a tooltip with poor contrast.
  await check("1059 axe measures the hovered and the focused tooltip at rest", async () => {
    const { context, page } = await quotaFresh({ width: 390 });
    try {
      await saOpen(page);
      await page.evaluate(() => document.documentElement.classList.add("pf-v6-theme-dark"));
      await settle(page);
      const text = "system:image-builder · ClusterRole";
      const trigger = saCard(page).locator(".pf-v6-c-label__content").filter({ hasText: new RegExp(`^${text}$`) });
      const tip = page.locator(".pf-v6-c-tooltip").filter({ hasText: new RegExp(`^${text}$`) });
      const hits = (results) => results.filter((v) => v.id === "color-contrast").flatMap((v) => v.nodes).filter((n) => n.html.includes("pf-v6-c-tooltip__content") && n.html.includes(text));
      const opacity = () => tip.evaluate((t) => Number(getComputedStyle(t).opacity));

      await trigger.hover();
      await page.waitForFunction((value) => [...document.querySelectorAll(".pf-v6-c-tooltip")].some((t) => t.textContent === value && t.style.opacity === "1"), text);
      await animationsEnded(page);
      // A real opacity transition, held at 10%: the plain scan cannot miss it.
      await tip.evaluate((t) => {
        t.style.transition = "none";
        t.style.opacity = "0";
        void getComputedStyle(t).opacity;
        t.style.transition = "opacity 4s linear";
        t.style.opacity = "1";
        const fade = t.getAnimations().find((a) => a.transitionProperty === "opacity");
        if (!fade) throw new Error("the tooltip has no opacity transition");
        fade.pause();
        fade.currentTime = 400;
      });
      assert.ok(Math.abs(await opacity() - 0.1) < 0.001, "the fade is held at 10%");
      const plain = await new AxeBuilder({ page }).analyze();
      assert.equal(hits(plain.violations).length, 1, "plain axe reads the held fade");

      const shown = await axeAtRest(page);
      assert.equal(hits(shown.violations).length, 0, "the tooltip at rest has enough contrast");
      assert.equal(hits(shown.passes).length, 1, "axe measured the tooltip");
      assert.ok(await trigger.evaluate((el) => el.matches(":hover")), "the scan kept the hover");
      assert.equal(await opacity(), 1);

      // A tooltip that opens during the read has no transition either, and the style goes when the read ends.
      await page.mouse.move(0, 0);
      await tip.waitFor({ state: "detached" });
      await readAtRest(page, async () => {
        await trigger.focus();
        await tip.waitFor({ state: "attached" });
        assert.equal(await tip.evaluate((t) => getComputedStyle(t).transitionProperty), "none", "no transition during the read");
      });
      assert.equal(await tip.evaluate((t) => getComputedStyle(t).transitionProperty), "opacity", "the transition is back after the read");

      await page.addStyleTag({ content: ".pf-v6-c-tooltip__content { color: rgb(150, 150, 150) !important; }" });
      const bad = await axeAtRest(page);
      assert.equal(hits(bad.violations).length, 1, "poor contrast under keyboard focus is a finding");
      assert.ok(await trigger.evaluate((el) => el === document.activeElement), "the scan kept the keyboard focus");
    } finally {
      await context.close();
    }
  });

  // One check for each view, as the Quotas views (#508): the card's states at 390, 820 and 1440 px in each theme, with axe.
  const SA_LAYOUT_VIEWS = [
    ["sa-list", async (page) => { await saOpen(page); }],
    ["sa-menu", async (page) => { await saOpen(page); await saCard(page).getByRole("button", { name: `Actions for ${batch}` }).click(); await page.getByRole("menuitem").first().waitFor(); }],
    ["sa-create-checked", async (page) => {
      await saOpen(page);
      await saCard(page).getByRole("button", { name: "Create service account" }).click();
      await page.locator("#sa-name").fill("payments-ci");
      await saPanel(page).getByLabel("Team · label cmapi.net/team (required)").waitFor();
      await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
      await saPanel(page).getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    }],
    ["sa-grant-refused", async (page) => {
      await saOpen(page);
      await saMenu(page, deployer, "Add role grant");
      await page.locator("#sa-role").fill("cluster-admin");
      await saPanel(page).getByRole("button", { name: "Check (dry run)" }).click();
      await saPanel(page).getByText(/The check failed/).waitFor();
    }, [422]],
    ["sa-delete", async (page) => { await saOpen(page); await saMenu(page, batch, "Delete service account"); await saPanel(page).getByText("If-Match matches the ETag").waitFor(); }],
    ["sa-token-issued", async (page) => {
      await saOpen(page);
      await saMenu(page, deployer, "Issue token");
      await saTok(page).getByRole("button", { name: "Issue token" }).click();
      await saTok(page).getByText(/200 OK · token for/).waitFor();
    }],
    ["sa-viewer", async (page) => { await saOpen(page); }, [], "viewer"]
  ];
  for (const [view, reach, statuses = [], user = "requester"] of SA_LAYOUT_VIEWS) {
    await check(`23-V the Service accounts card at 390, 820 and 1440 px in each theme, and axe at phone and desktop width: ${view}`, async () => {
      let scans = 0;
      for (const width of [390, 820, 1440]) {
        const { context, page, errors } = await quotaFresh({ user, width });
        expectedStatus = statuses;
        await reach(page);
        for (const theme of ["light", "dark"]) {
          await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
          await settle(page);
          const layout = await page.evaluate(() => {
            const main = document.querySelector(".pf-v6-c-page__main-container") ?? document.documentElement;
            return { doc: document.documentElement.scrollWidth - document.documentElement.clientWidth, main: main.scrollWidth - main.clientWidth, text: document.body.innerText };
          });
          assert.ok(layout.doc <= 0 && layout.main <= 0, `${view} ${width} ${theme}: no sideways scroll (${layout.doc}, ${layout.main})`);
          assert.doesNotMatch(layout.text, /\{\{|undefined|NaN|\[object/, `${view} ${width} ${theme}: no leftover placeholder`);
          // The table's own scroll box: a page that does not scroll can still hide a column inside it (at 820 px the names
          // scrolled out of view after the kebab took the focus), so its rows must fit or stack.
          const inner = await saTable(page).evaluate((table) => { const box = table.closest(".pf-v6-c-scroll-inner-wrapper") ?? table.parentElement; return box.scrollWidth - box.clientWidth; });
          assert.ok(inner <= 0, `${view} ${width} ${theme}: the table does not scroll sideways in its box (${inner} px)`);
          // The card's part that the view is about, in the screenshot: an open panel, else the card.
          await page.evaluate(() => (document.querySelector("#sa-act, #sa-tok") ?? document.querySelector("#sa-card"))?.scrollIntoView({ block: "start" }));
          await page.screenshot({ path: join(out, `${view}-${width}-${theme}.png`), fullPage: true });
          if (width !== 820) {
            const scan = await axeAtRest(page);
            scans++;
            assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe on ${view} at ${width} ${theme}`);
          }
        }
        assert.deepEqual(errors, []);
        await context.close();
      }
      console.log(`  ${view}: 3 widths, 2 themes, ${scans} axe scans`);
    });
  }

  await check("14 Expiration: the rows of GET /api/v1/expirations cell by cell, most urgent first; the state and env chips, the search and the pages are API parameters", async () => {
    const { context, page, errors } = await expFresh();
    await openExp(page);
    const needs = expFleet.filter(attention).sort(urgent);
    sentExp({ limit: "25", state: "attention" }, "the mockup opens on Needs action, 25 rows");
    assert.deepEqual(await expRows(page), needs.slice(0, 25).map((r, i) => expectedExp(r, i === 0)), "the first page, cell by cell; the first namespace is shown below");
    const count = (s) => expFleet.filter((r) => r.state === s).length;
    assert.match(await panel(page).innerText(), new RegExp(`${count("expiring")} expiring · ${count("grace")} in grace · ${count("pending_delete")} pending delete`));
    assert.deepEqual(await chips(page, "State"), [`Needs action ${needs.length}`, `Expiring ≤ 14 d ${count("expiring")}`, `In grace ${count("grace")}`, `Pending delete ${count("pending_delete")}`,
      `Active ${count("active")}`, `Permanent ${count("permanent")}`, `All ${expFleet.length}`]);
    assert.match(await panel(page).innerText(), new RegExp(`1–${Math.min(25, needs.length)} of ${needs.length} · most urgent first`));
    assert.match(await panel(page).innerText(), new RegExp(`GET /api/v1/expirations\\?limit=25&state=attention · paged and searched like Quotas · today is ${dayOf(EXP_TODAY)}\\.`));
    // All, then the pages forward and back: each row one time.
    await panel(page).getByRole("group", { name: "State" }).getByRole("button", { name: /^All/ }).click();
    const all = [...expFleet].sort(urgent);
    await page.waitForFunction((t) => document.querySelector("[role=tabpanel]")?.innerText.includes(t), `1–25 of ${all.length} · most urgent first`);
    sentExp({ limit: "25" }, "All sends no state");
    assert.deepEqual((await expRows(page)).map((r) => r[0]), all.slice(0, 25).map((r) => r.name));
    await page.getByRole("button", { name: "Next ›" }).first().click();
    await page.waitForFunction((t) => document.querySelector("[role=tabpanel]")?.innerText.includes(t), `26–${all.length} of ${all.length}`);
    assert.deepEqual((await expRows(page)).map((r) => r[0]), all.slice(25).map((r) => r.name), "the second page follows the first, no row twice");
    assert.ok(expCalls().at(-1).query.cursor, "Next sends the API's cursor");
    await page.getByRole("button", { name: "‹ Previous" }).first().click();
    await page.waitForFunction((t) => document.querySelector("[role=tabpanel]")?.innerText.includes(t), `1–25 of ${all.length}`);
    // A state chip, an env chip and the search: each is a parameter of the call, and the rows are the API's.
    await panel(page).getByRole("group", { name: "State" }).getByRole("button", { name: /^In grace/ }).click();
    await page.waitForFunction((t) => document.querySelector("[role=tabpanel]")?.innerText.includes(t), `of ${count("grace")} · most urgent first`);
    sentExp({ limit: "25", state: "grace" });
    assert.deepEqual((await expRows(page)).map((r) => r[0]), expFleet.filter((r) => r.state === "grace").sort(urgent).map((r) => r.name));
    await panel(page).getByRole("group", { name: "Env" }).getByRole("button", { name: "rnd", exact: true }).click();
    const graceRnd = expFleet.filter((r) => r.state === "grace" && r.env === "rnd").sort(urgent);
    await page.waitForFunction((t) => document.querySelector("[role=tabpanel]")?.innerText.includes(t), graceRnd.length ? `of ${graceRnd.length} · most urgent first` : "0 namespaces");
    sentExp({ limit: "25", state: "grace", env: "rnd" });
    await panel(page).getByRole("group", { name: "Env" }).getByRole("button", { name: "All", exact: true }).click();
    await panel(page).getByRole("group", { name: "State" }).getByRole("button", { name: /^All/ }).click();
    await panel(page).getByPlaceholder("Find a namespace or team").fill("ledger");
    const ledger = expFleet.filter((r) => r.name.includes("ledger") || r.team.includes("ledger")).sort(urgent);
    await page.waitForFunction((t) => document.querySelector("[role=tabpanel]")?.innerText.includes(t), `of ${ledger.length} · most urgent first`);
    sentExp({ limit: "25", q: "ledger" }, "the search is the API's q");
    assert.deepEqual((await expRows(page)).map((r) => r[0]), ledger.map((r) => r.name));
    assert.equal(new URL(page.url()).hash, "#expiration?state=all&q=ledger", "the view is in the address");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("407 Expiration keeps both cursors off while an environment loads", async () => {
    const { context, page } = await expFresh({ expirations: expirationsFrom(61, EXP_TODAY) });
    await open(page, "#expiration?state=all");
    await checkHeldPage(page, {
      label: "Expiration", path: "/api/v1/expirations",
      change: () => panel(page).getByRole("group", { name: "Env" }).getByRole("button", { name: "rnd", exact: true }).click(),
      match: (q) => q.env === "rnd" && !q.cursor, after: /^1–25 of 30/
    });
    await context.close();
  });

  await check("15 Expiration detail and extend: the API's row, the plan's approval and date, then a submit of exactly the planned body with If-Match and an Idempotency-Key", async () => {
    const { context, page, errors } = await expFresh();
    await manageExp(page, dated);
    const etag = api.state.etags.get(`${dated.clusterId}/${dated.name}`);
    assert.match(etag, /^[0-9a-f]{16}$/);
    const detail = panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: `${dated.name} on ${dated.clusterId}` }) });
    const kv = (await detail.locator(".pf-v6-c-description-list__group").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim());
    assert.deepEqual(kv, [`Expires ${dayOf(dated.expiresAt)} (${dated.expiresAt})`, `Days left ${dated.daysLeft}`, `Created ${dayOf(dated.created)}`, `Lifetime ${dated.lifetimeDays} of 180 days`,
      dated.noticesSent ? `Notices sent ${dated.noticesSent} of 3 (14, 7, 1 days)` : "Notices sent none yet", "After grace delete request (expired-namespace), then an operator confirms the prune"]);
    assert.match(await detail.innerText(), new RegExp(`GET /api/v1/clusters/${dated.clusterId}/namespaces/${dated.name}/expiration · ETag ${etag} · the date lives in Git as cmapi.net/expires-at`));
    assert.deepEqual((await expCard(page).getByRole("group", { name: "Action" }).getByRole("button").allInnerTexts()).map((t) => t.replace(/\s+/g, " ")),
      ["Extend 7 days +7", "Extend 14 days +14", "Extend 30 days +30, the most per step", "Make permanent adds approver-platform"]);
    // Submit with no plan plans first and writes nothing; the next Submit sends the plan that is on the page.
    await expCard(page).getByRole("group", { name: "Action" }).getByRole("button", { name: /^Extend 14 days/ }).click();
    const to = plus(dated.expiresAt, 14);
    assert.deepEqual((await expCard(page).locator("li").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim()).slice(0, 3),
      [`✓ Non-prod namespace dev allows expiration`, `✓ Extension within 30 days +14 days, to ${dayOf(to)}`, `✓ Lifetime within 180 days ${dated.lifetimeDays + 14} days from creation (${dayOf(dated.created)})`]);
    await expCard(page).getByRole("button", { name: "Extend", exact: true }).click();
    const approval = expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "No approval needed" });
    await approval.waitFor();
    assert.equal(expPosts(dated, "extend").filter((c) => c.query.dryRun !== "true").length, 0, "a change that was not planned is planned first");
    const [dry] = expPosts(dated, "extend");
    assert.deepEqual({ query: dry.query, ifMatch: dry.ifMatch, key: dry.key, body: dry.body }, { query: { dryRun: "true" }, ifMatch: `"${etag}"`, key: null, body: { days: 14 } });
    await expCard(page).locator("li").filter({ hasText: `The plan writes cmapi.net/expires-at: ${to}` }).waitFor();
    await expCard(page).locator("li").filter({ hasText: `If-Match matches the current ETag ${etag}` }).waitFor();
    await expCard(page).getByRole("button", { name: "Extend", exact: true }).click();
    const accepted = expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" });
    await accepted.waitFor();
    const writes = expPosts(dated, "extend").filter((c) => c.query.dryRun !== "true");
    assert.equal(writes.length, 1);
    assert.deepEqual(writes[0].body, dry.body, "the submitted body is the planned one");
    assert.equal(writes[0].ifMatch, `"${etag}"`);
    assert.match(writes[0].key, /^[0-9a-f-]{36}$/, "an Idempotency-Key that the portal made");
    assert.match(await accepted.innerText(), /202 Accepted · req-\d{8}-7001 · approved\s+Approved at once; the bot PR updates cmapi\.net\/expires-at when CI passes\./);
    assert.match(await expCard(page).locator(".pf-v6-c-code-block").innerText(), new RegExp(`POST /api/v1/clusters/${dated.clusterId}/namespaces/${dated.name}/expiration:extend[\\s\\S]*"expiresAt": "${to}"`));
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("1016-E Expiration: a change planned before, planned again offline, is no pass: the page says the plan waits for a connection and Extend sends nothing; online again the plan is sent once, and while it is in flight the plan before is not shown and Extend sends nothing", async () => {
    const { context, page, errors } = await expFresh();
    try {
      await manageExp(page, dated);
      const extend = expCard(page).getByRole("button", { name: "Extend", exact: true });
      const planned = expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "No approval needed" });
      const dryRuns = () => expPosts(dated, "extend").filter((c) => c.query.dryRun === "true");
      const writes = () => expPosts(dated, "extend").filter((c) => c.query.dryRun !== "true");
      await actOf(page, "Extend 7 days");
      await planned.waitFor();
      assert.equal(dryRuns().length, 1);
      // Plan change on the change that is planned asks cmapi again: offline, that plan is held.
      await goOffline(page);
      await expCard(page).getByRole("button", { name: "Plan change" }).click();
      await expCard(page).getByText(HELD_PLAN).waitFor();
      assert.equal(await planned.count(), 0, "the plan before is not this plan");
      await extend.click();
      await page.waitForTimeout(200);
      assert.equal(dryRuns().length, 1, "no dry run is sent offline");
      assert.equal(writes().length, 0, "and Extend sends nothing");
      // Online again the held plan is sent once; held in the stand-in it is in flight, and the plan before is still not shown.
      const release = holdCalls((c) => c.method === "POST" && c.path === `/api/v1/clusters/${dated.clusterId}/namespaces/${dated.name}/expiration:extend` && c.query.dryRun === "true");
      await goOnline(page);
      await waitFor(page, () => dryRuns().length === 2, "online again, the plan that waited is sent");
      await expCard(page).getByText("Planning…", { exact: true }).waitFor();
      assert.equal(await planned.count(), 0, "a plan in flight shows no plan");
      await extend.click();
      await page.waitForTimeout(200);
      assert.equal(writes().length, 0, "Extend sends nothing while the plan is in flight");
      release();
      await planned.waitFor();
      assert.equal(dryRuns().length, 2, "sent once");
      assert.equal(await expCard(page).getByText(HELD_PLAN).count(), 0);
      assert.equal(writes().length, 0);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("1016-X Expiration: each Plan change asks cmapi again (#527): a change planned, another action, then the first planned again within the cache's 15 s, and Plan change on the change that is planned", async () => {
    const { context, page, errors } = await expFresh();
    try {
      await manageExp(page, dated);
      const pick = (name) => expCard(page).getByRole("group", { name: "Action" }).getByRole("button", { name: new RegExp(`^${name}`) }).click();
      const planned = expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "No approval needed" });
      const dryRuns = () => expPosts(dated, "extend").filter((c) => c.query.dryRun === "true");
      const started = Date.now();
      await actOf(page, "Extend 7 days");
      await planned.waitFor();
      assert.equal(dryRuns().length, 1);
      await pick("Extend 14 days");
      await pick("Extend 7 days");
      await expCard(page).getByRole("button", { name: "Plan change" }).click();
      await waitFor(page, () => dryRuns().length === 2, "the change planned again is asked again, not answered from the cache");
      await planned.waitFor();
      // The third answer differs from the ones before, so the page is seen to show the new one.
      await markNextPlan(page, dryRuns()[0].path, "Policy reviewed again for this extension");
      await expCard(page).getByRole("button", { name: "Plan change" }).click();
      await waitFor(page, () => dryRuns().length === 3, "Plan change on the change that is planned asks again");
      await planned.getByText(/Policy reviewed again for this extension\./).waitFor();
      assert.ok(Date.now() - started < 15_000, "within the portal's default staleTime of 15 s");
      assert.deepEqual(dryRuns().map((c) => c.body), [{ days: 7 }, { days: 7 }, { days: 7 }]);
      assert.equal(expPosts(dated, "extend").length, 3, "planning writes nothing");
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("15 Expiration: a date for a permanent namespace through :set, and make permanent through :makePermanent with its approval", async () => {
    {
      const { context, page, errors } = await expFresh();
      await manageExp(page, undated);
      assert.deepEqual((await expCard(page).getByRole("group", { name: "Action" }).getByRole("button").allInnerTexts()).map((t) => t.replace(/\s+/g, " ")), ["Set a date at most 30 days from today"]);
      const field = expCard(page).getByLabel("New expiry date");
      assert.deepEqual([await field.getAttribute("min"), await field.getAttribute("max"), await field.inputValue()], [plus(EXP_TODAY, 1), plus(EXP_TODAY, 30), plus(EXP_TODAY, 30)], "the rules' limits, from the API's day");
      const until = plus(EXP_TODAY, 12);
      await field.fill(until);
      await expCard(page).getByRole("button", { name: "Set expiry" }).click();
      await expCard(page).locator("li").filter({ hasText: `The plan writes cmapi.net/expires-at: ${until}` }).waitFor();
      await expCard(page).getByRole("button", { name: "Set expiry" }).click();
      await expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" }).waitFor();
      const posts = expPosts(undated, "set");
      assert.deepEqual(posts.map((c) => [c.query.dryRun ?? "write", c.body]), [["true", { until }], ["write", { until }]]);
      assert.equal(expPosts(undated, "extend").length, 0, "a date for a permanent namespace is :set, not :extend");
      // A date that is not after today is refused by the page, and nothing is sent.
      await field.fill(EXP_TODAY);
      await expCard(page).getByRole("button", { name: "Set expiry" }).click();
      await expCard(page).locator("li").filter({ hasText: "Date must be tomorrow or later" }).waitFor();
      assert.equal(expPosts(undated, "set").length, 2);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await expFresh();
      await manageExp(page, dated);
      await actOf(page, "Make permanent");
      const approval = expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi from approver-platform" });
      await approval.waitFor();
      assert.match(await approval.innerText(), /threshold expirationBeyondLimits: \+1 approver-platform\. Nothing reaches Git until they approve\./);
      await expCard(page).locator("li").filter({ hasText: "The plan writes no cmapi.net/expires-at" }).waitFor();
      await expCard(page).getByRole("button", { name: "Request make permanent" }).click();
      const accepted = expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" });
      await accepted.waitFor();
      assert.match(await accepted.innerText(), /pending_approval\s+The approvers are notified; the expiry changes in Git once they approve\./);
      assert.deepEqual(expPosts(dated, "makePermanent").map((c) => [c.query.dryRun ?? "write", c.body]), [["true", {}], ["write", {}]]);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("F3 Expiration: a 412 reads the namespace again and plans on its new ETag; Submit never sends the stale ETag again", async () => {
    const { context, page, errors } = await expFresh();
    expectedStatus = [412];
    const where = `${dated.clusterId}/${dated.name}`;
    const reads = () => api.state.seen.filter((c) => c.method === "GET" && c.path === `/api/v1/clusters/${dated.clusterId}/namespaces/${dated.name}/expiration`).length;
    const until = async (ok, why) => {
      const end = Date.now() + 5000;
      while (!ok()) {
        if (Date.now() > end) assert.fail(why());
        await page.waitForTimeout(50);
      }
    };
    await manageExp(page, dated);
    const old = api.state.etags.get(where);
    await actOf(page);
    await expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "No approval needed" }).waitFor();
    const now = "0123456789abcdef";
    api.state.etags.set(where, now);
    const readsBefore = reads();
    await expCard(page).getByRole("button", { name: "Extend", exact: true }).click();
    await expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "412 precondition-failed · nothing written" }).waitFor();
    const writes = () => expPosts(dated, "extend").filter((c) => c.query.dryRun !== "true");
    await until(() => reads() > readsBefore, () => `the namespace was not read again after the 412 (GETs: ${reads()})`);
    await until(() => expPosts(dated, "extend").some((c) => c.query.dryRun === "true" && c.ifMatch === `"${now}"`),
      () => `the change was not planned again on the new etag; the POSTs were ${JSON.stringify(expPosts(dated, "extend").map((c) => [c.query.dryRun ?? "write", c.ifMatch]))}`);
    await expCard(page).locator("li").filter({ hasText: `If-Match matches the current ETag ${now}` }).waitFor();
    await expCard(page).getByRole("button", { name: "Extend", exact: true }).click();
    await expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" }).waitFor();
    assert.equal(writes().filter((c) => c.ifMatch === `"${old}"`).length, 1, "the stale etag was sent one time, never again");
    assert.equal(writes().at(-1).ifMatch, `"${now}"`);
    assert.ok(writes().every((c) => c.key === writes()[0].key), "the same body keeps its key across the new etag");
    assert.equal(api.state.created, 1);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("R7 Expiration: a double click sends one write; the same change after a lost answer keeps its key, a changed one gets a new key", async () => {
    {
      const { context, page, errors } = await expFresh();
      await manageExp(page, dated);
      await actOf(page);
      await expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "No approval needed" }).waitFor();
      api.state.delayMs = 300;
      await expCard(page).locator("form").evaluate((form) => { form.requestSubmit(); form.requestSubmit(); });
      await expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" }).waitFor();
      await page.waitForTimeout(800);
      const together = expPosts(dated, "extend").filter((c) => c.query.dryRun !== "true").length;
      console.log(`  expiry writes on two submits in one task: ${together}`);
      assert.equal(together, 1);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await expFresh();
      expectedStatus = [409];
      const route = `POST /api/v1/clusters/${dated.clusterId}/namespaces/${dated.name}/expiration:extend`;
      await manageExp(page, dated);
      await actOf(page);
      await expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "No approval needed" }).waitFor();
      api.state.lose.add(route);
      await expCard(page).getByRole("button", { name: "Extend", exact: true }).click();
      await expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "Not submitted" }).getByText(/Submit again: the same request is sent, and the API makes it at most once\./).waitFor();
      api.state.lose.clear();
      assert.equal(api.state.created, 1, "the lost answer's request was made");
      await expCard(page).getByRole("button", { name: "Extend", exact: true }).click();
      await expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" }).waitFor();
      const writes = () => expPosts(dated, "extend").filter((c) => c.query.dryRun !== "true");
      assert.ok(writes().every((c) => c.key === writes()[0].key), "the retries of one change share one key");
      assert.equal(api.state.created, 1, "no second request");
      await actOf(page, "Extend 30 days");
      await expCard(page).locator("li").filter({ hasText: `The plan writes cmapi.net/expires-at: ${plus(dated.expiresAt, 30)}` }).waitFor();
      await expCard(page).getByRole("button", { name: "Extend", exact: true }).click();
      await expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "409 change-pending · nothing written" }).waitFor();
      assert.notEqual(writes().at(-1).key, writes()[0].key, "a changed body is sent with a new key");
      assert.deepEqual(writes().at(-1).body, { days: 30 });
      assert.deepEqual(errors.filter((e) => !/net::ERR_EMPTY_RESPONSE/.test(e)), []);
      await context.close();
    }
  });

  await check("16 Expiration states: loading, empty, a 403, a 5xx with Try again, a stale cursor, a lock, a viewer, and an instance where nothing expires", async () => {
    {
      const { context, page, errors } = await expFresh();
      api.state.delayMs = 700;
      await page.goto(`${portal.page}#expiration`);
      await page.getByRole("status").filter({ hasText: "Loading expirations…" }).waitFor();
      await page.locator("table[aria-label=Expiration] tbody tr").first().waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await expFresh({ mode: "empty" });
      await open(page, "#expiration");
      await panel(page).getByText("No namespace matches this state and search.").waitFor();
      assert.match(await panel(page).innerText(), /0 namespaces/);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await expFresh();
      expectedStatus = [403];
      api.state.answers.push({ route: "GET /api/v1/expirations", status: 403, body: { type: "https://cmapi.ephico2real.com/problems/forbidden", title: "forbidden", status: 403, code: "forbidden", detail: "Missing permission objects:read: no role in your token grants it (roles: ['cmapi-none'])" } });
      await open(page, "#expiration?state=grace");
      await panel(page).getByRole("heading", { name: "You do not have permission to see expirations." }).waitFor();
      assert.match(await panel(page).innerText(), /Missing permission objects:read/);
      assert.equal(await panel(page).getByRole("button").count(), 0, "no action");
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await expFresh();
      expectedStatus = [500];
      api.state.answers.push({ route: "GET /api/v1/expirations", status: 500, body: { type: "https://cmapi.ephico2real.com/problems/internal-error", title: "internal-error", status: 500, code: "internal-error", detail: "The watch cache did not answer." } });
      await open(page, "#expiration?state=grace");
      const alert = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "The expirations did not load." });
      await alert.waitFor();
      assert.match(await alert.innerText(), /The watch cache did not answer\./);
      await alert.getByRole("button", { name: "Try again" }).click();
      await page.locator("table[aria-label=Expiration] tbody tr").first().waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await expFresh();
      expectedStatus = [400];
      await openExp(page, "#expiration?state=all");
      api.state.answers.push({ route: "GET /api/v1/expirations", status: 400, body: { type: "https://cmapi.ephico2real.com/problems/invalid-cursor", title: "invalid-cursor", status: 400, code: "invalid-cursor", detail: "Filters or sort changed since this cursor was issued" } });
      await page.getByRole("button", { name: "Next ›" }).first().click();
      const stale = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "This page link is out of date" });
      await stale.waitFor();
      await stale.getByRole("button", { name: "Back to the first page" }).click();
      await page.waitForFunction((t) => document.querySelector("[role=tabpanel]")?.innerText.includes(t), `1–25 of ${expFleet.length}`);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // A namespace that a request holds: the lock, and its way to the request. No form.
      const held = { ...dated, openRequest: "req-20261116-0042" };
      const { context, page, errors } = await expFresh({ expirations: expFleet.map((r) => (r === dated ? held : r)) });
      await manageExp(page, held);
      const lock = expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "Open request: req-20261116-0042" });
      await lock.waitFor();
      assert.match(await lock.innerText(), /req-20261116-0042 holds this namespace in cmapi\. One open request per namespace, so another change waits until it closes\./);
      assert.equal(await expCard(page).getByRole("button", { name: "Plan change" }).count(), 0);
      await lock.getByRole("button", { name: "Open at current step" }).click();
      await page.waitForURL(/#workflow\?request=req-20261116-0042$/);
      assert.deepEqual(errors.filter((e) => !/status of 404/.test(e)), []);
      await context.close();
    }
    {
      // A viewer reads the list and the detail, and has no change form: the permission of :extend is not in /me.
      const { context, page, errors } = await expFresh({ user: "viewer" });
      await manageExp(page, dated);
      assert.equal(await panel(page).getByRole("heading", { name: /^Change expiration/ }).count(), 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // An instance where no namespace can expire (prod): the API's rules are empty, and the mockup's prod callout shows.
      const { context, page, errors } = await expFresh({ never: true });
      await open(page, "#expiration");
      await panel(page).getByText("Production namespaces never expire").waitFor();
      assert.match(await panel(page).innerText(), /Expiration is optional for rnd, dev, qa and uat namespaces, and never applies in prod\.[\s\S]*nonprod · never expires/);
      assert.equal(await panel(page).locator("table").count(), 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("17 Expiration: a role limited to rnd has the change form on an rnd namespace and not on a dev one", async () => {
    // docs/14, "environments": the API answers 403 environment-forbidden outside the role's environments, so the form is not shown there.
    const rndRow = [...expFleet].filter((r) => r.state === "active" && r.env === "rnd").sort(urgent)[0];
    const { context, page, errors } = await expFresh({ user: "rndRequester" });
    await manageExp(page, rndRow);
    await page.getByText("rnd.requester", { exact: true }).waitFor();
    await panel(page).getByRole("heading", { name: `Change expiration · ${rndRow.name}` }).waitFor();
    await manageExp(page, dated);
    await page.getByText("rnd.requester", { exact: true }).waitFor();
    const etag = api.state.etags.get(`${dated.clusterId}/${dated.name}`);
    await panel(page).getByText(new RegExp(`ETag ${etag}`)).waitFor();
    assert.equal(dated.env, "dev");
    assert.equal(await panel(page).getByRole("heading", { name: /^Change expiration/ }).count(), 0, "no form where the role does not reach");
    assert.equal(expPosts(dated, "extend").length, 0);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("6 the Expiration tab says what the mockup says, and adds only what is listed", async () => {
    const { context, page, errors } = await expFresh();
    const shown = [];
    await openExp(page);
    shown.push(...await shownText(page));
    await manageExp(page, dated);
    await actOf(page, "Make permanent");
    await expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi" }).waitFor();
    shown.push(...await shownText(page));
    await expCard(page).getByRole("button", { name: "Request make permanent" }).click();
    await expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" }).waitFor();
    shown.push(...await shownText(page));
    await manageExp(page, undated);
    await expCard(page).getByRole("button", { name: "Set expiry" }).click();
    await expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "No approval needed" }).waitFor();
    shown.push(...await shownText(page));
    await manageExp(page, { ...dated });
    api.state.mode = "empty";
    await panel(page).getByRole("group", { name: "Env" }).getByRole("button", { name: "dev", exact: true }).click();
    await panel(page).getByText("No namespace matches this state and search.").waitFor();
    shown.push(...await shownText(page));
    await context.close();
    // An instance where nothing expires: the mockup's prod card.
    const prod = await expFresh({ never: true });
    await open(prod.page, "#expiration");
    await panel(prod.page).getByText("Production namespaces never expire").waitFor();
    shown.push(...await shownText(prod.page));
    // The mockup's prod card names sample policies and clusters; its detail has an Extensions count that the API does not give,
    // a footnote on GET .../expiration (not built) and expire_check (not built), and a lede that names platform-leads.
    const MOCKUP_ONLY = ["Extensions"];
    const fromMockup = mockupBlock("isExpiration", "isRequests").filter((t) => !MOCKUP_ONLY.includes(t));
    const data = [...expFleet.flatMap((r) => [r.name, r.clusterId, r.env, r.team])].filter(Boolean);
    // The mockup's logic builds these (expirationView()).
    const FROM_LOGIC = [/^\d+$/, /^-\d+ \(grace \d+ left\)$/, /^[A-Z][a-z]{2} \d{1,2}$/, /^[A-Z][a-z]{2} \d{1,2} \(\d{4}-\d{2}-\d{2}\)$/, /^\d+ of 180 d(ays)?$/, /^\d+–\d+ of \d+ · most urgent first$/,
      /^\d+ expiring · \d+ in grace · \d+ pending delete$/, /^[a-z-]+ on [A-Z_]+$/, /^Change expiration · [a-z-]+$/, /^(dev|rnd) · [A-Z_]+$/, /^(dev|rnd) allows expiration$/, /^\+\d+ days, to [A-Z][a-z]{2} \d{1,2}$/,
      /^\d+ days from creation \([A-Z][a-z]{2} \d{1,2}\)$/, /^Extension within 30 days$/, /^Lifetime within 180 days$/, /^Extend \d+ days$/, /^\+\d+(, the most per step)?$/, /^\d+ approvals? in cmapi from /,
      /^202 Accepted · req-\d{8}-\d{4} · (pending_approval|approved)$/, /^POST \/api\/v1\/clusters\/[A-Z_]+\/namespaces\/[a-z-]+\/expiration:(extend|set|makePermanent) \{/, /^past the date; \d+ grace days left$/, /^Open request: req-\d{8}-\d+$/, /^[✓!✕]$/, /^\d+ of 3 \(14, 7, 1 days\)$/,
      /^\{|^"|^\}|^\]|^\[/, /^\d{4}-\d{2}-\d{2}$/];
    const LOGIC = ["Needs action", "Expiring ≤ 14 d", "In grace", "Pending delete", "Active", "Permanent", "Expiring", "All", "Selected", "Manage", "never", "—", "never (permanent)", "none yet",
      "delete request (expired-namespace), then an operator confirms the prune", "nothing: permanent", "Expires", "Days left", "Created", "Lifetime", "Notices sent", "After grace",
      "Make permanent", "Set a date", "Non-prod namespace", "Removes cmapi.net/expires-at and cmapi.net/expiry", "No open request on the namespace", "Request make permanent", "Set expiry", "Extend",
      "No approval needed", "The approvers are notified; the expiry changes in Git once they approve.", "Approved at once; the bot PR updates cmapi.net/expires-at when CI passes.", "0 namespaces",
      "New expiry date", "Action", "Expiration is optional for rnd, dev, qa and uat namespaces, and never applies in prod."];
    // The portal's own words, each in MOCKUP-CONTRACT.md.
    const ADDED = ["Plan change", "Planning…", "If-Match matches the current ETag", "The plan writes", /^cmapi\.net\/expires-at: \d{4}-\d{2}-\d{2}$/, "no cmapi.net/expires-at", "adds approver-platform",
      /^at most 30 days from today$/, /^-\d+ \(grace over\)$/, /^[0-9a-f]{16}$/, /^GET \/api\/v1\/expirations\?[\w=&-]+ · paged and searched like Quotas · today is [A-Z][a-z]{2} \d{1,2}\.$/,
      /^GET \/api\/v1\/clusters\/[A-Z_]+\/namespaces\/[a-z-]+\/expiration · ETag [0-9a-f]{16} · the date lives in Git as cmapi\.net\/expires-at; this list reads it from the watch cache\.$/,
      /^Every namespace on the nonprod instance that has, or could have, an expiry date\. Expiry is optional and prod never has it\. Extend in steps of up to 30 days, up to 180 days from creation; past that, or to make a namespace permanent, approver-platform approves\. Notices go out at 14, 7 and 1 days, a 7-day grace follows the date, and then cmapi opens a delete request that an operator confirms\.$/,
      /^dev change: 0 from approver-platform; threshold expirationBeyondLimits: \+1 approver-platform\. Nothing reaches Git until they approve\.$/, /^dev change: 0 from approver-platform\. The bot PR merges when CI passes\.$/,
      /^nonprod · never expires$/, /^req-\d{8}-\d+ holds this namespace in cmapi\. One open request per namespace, so another change waits until it closes\.$/, "Open at current step", "rnd", "dev", "nonprod", "approver-platform", "Search input", "Reset", "Used of hard"];
    const strings = [...data, ...LOGIC, ...ADDED].filter((k) => typeof k === "string");
    const patterns = [...FROM_LOGIC, ...ADDED].filter((k) => k instanceof RegExp);
    const n = compare("Expiration", fromMockup, shown, [...strings, ...LIBRARY], patterns);
    console.log(`  strings of the mockup compared on the Expiration tab: ${n}`);
    assert.deepEqual([...errors, ...prod.errors], []);
    await prod.context.close();
  });

  await check("7 the Expiration tab at 390, 820 and 1440 px in each theme, and axe at phone and desktop width", async () => {
    const VIEWS = [
      ["expiration", async (page) => {
        await manageExp(page, dated);
        await actOf(page, "Make permanent");
        await expCard(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi" }).waitFor();
      }],
      ["expiration-set", async (page) => { await manageExp(page, undated); await expCard(page).getByLabel("New expiry date").waitFor(); }],
      ["expiration-list", async (page) => { await openExp(page, "#expiration?state=all"); }]
    ];
    let scans = 0;
    for (const [view, reach] of VIEWS) {
      for (const width of [390, 820, 1440]) {
        const { context, page, errors } = await expFresh({ width });
        await reach(page);
        for (const theme of ["light", "dark"]) {
          await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
          await settle(page);
          assert.equal(await running(page), 0, `${view} ${width} ${theme}: no colour transition still runs when the page is read`);
          const layout = await page.evaluate(() => {
            const main = document.querySelector(".pf-v6-c-page__main-container") ?? document.documentElement;
            return { doc: document.documentElement.scrollWidth - document.documentElement.clientWidth, main: main.scrollWidth - main.clientWidth, text: document.body.innerText };
          });
          assert.ok(layout.doc <= 0 && layout.main <= 0, `${view} ${width} ${theme}: no sideways scroll (${layout.doc}, ${layout.main})`);
          assert.doesNotMatch(layout.text, /\{\{|undefined|NaN|\[object/, `${view} ${width} ${theme}: no leftover placeholder`);
          await page.screenshot({ path: join(out, `${view}-${width}-${theme}.png`), fullPage: true });
          if (width !== 820) {
            const scan = await axeAtRest(page);
            scans++;
            assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe on ${view} at ${width} ${theme}`);
          }
        }
        assert.deepEqual(errors, []);
        await context.close();
      }
    }
    console.log(`  ${VIEWS.length} views, 3 widths, 2 themes, ${scans} axe scans`);
  });

  // The KPIs of two pods: the recorded answer with the cgroup figures that containers have (the sample was recorded on macOS),
  // the api's with a throttling to watch and the worker's within every threshold, both with the rates between two samples (#311).
  const recordedKpi = SAMPLES.operations.admin_kpi.response.body;
  const measuredAt = Date.parse("2026-11-15T17:30:12Z") / 1000;
  const podKpi = { ...recordedKpi, components: [
    { ...recordedKpi.components[0], component: "api", pod: "cmapi-api-7d9f8b6c5-x2k4q", memoryBytes: 612 * 2 ** 20, memoryLimitBytes: 2 ** 30, memoryRatio: 0.6,
      cpuUsageSeconds: 412.6, cpuLimitCores: 2, cpuCores: 0.82, cpuRatio: 0.41, cpuPeriods: 1000, cpuThrottledPeriods: 16, cpuThrottledSeconds: 0.8,
      cpuThrottledRatio: 0.016, intervalSeconds: 30, measuredAt },
    { ...recordedKpi.components[0], component: "worker", pod: "cmapi-worker-5c6d7e8f9-q7r8s", memoryBytes: 300 * 2 ** 20, memoryLimitBytes: 2 ** 30, memoryRatio: 0.29,
      cpuUsageSeconds: 90, cpuLimitCores: 1, cpuCores: 0.1, cpuRatio: 0.1, cpuPeriods: 500, cpuThrottledPeriods: 0, cpuThrottledSeconds: 0,
      cpuThrottledRatio: 0, intervalSeconds: null, measuredAt: measuredAt - 4 }],
    // The API names a component as absent only when no process of it reports: here cmapi-capacity alone.
    absentComponents: recordedKpi.absentComponents.filter((a) => a.component === "capacity"),
    // The sizes are pinned like the rest: a recorded run's database size and WAL differ from run to run (test_api_samples.py).
    database: { ...recordedKpi.database, connections: 90, sizeBytes: 10117647, walBytes: 80 * 2 ** 20 } };
  const kpiCards = (page) => panel(page).locator(".pf-v6-l-gallery > .pf-v6-c-card").filter({ has: page.locator("h3") }).evaluateAll((cards) => cards.map((c) => c.innerText.replace(/\s+/g, " ").trim()));
  // The mockup's forms of a KPI value: "6 min", "9.5 h", "84%", "0", and "unavailable" for one that is not measured.
  const kpiText = (k) => (k.value === null ? "unavailable" : k.unit === "ratio" ? `${one(k.value * 100)}%` : k.unit === "count" ? one(k.value)
    : k.value < 60 ? `${one(k.value)} s` : k.value < 3600 ? `${one(k.value / 60)} min` : `${one(k.value / 3600)} h`);
  // The mockup's kpi() status for the API's result; a value not measured reads "tracked", as the mockup's Backup freshness.
  const kpiStatus = (k) => ({ "on-target": "on target", "off-target": "off target", tracked: "tracked", "not-measured": "tracked" })[k.result];
  const kpiCard = (k) => `${k.name} ${kpiStatus(k)} ${kpiText(k)} Target: ${k.target} (${k.targetStatus}) ${k.source}${k.unavailableReason ? ` Unavailable: ${k.unavailableReason}` : ""}`;

  await check("13 KPIs: the operator's tab shows GET /api/v1/admin/kpi: each process with its CPU rate, the absent component, the database, every KPI with its result; a null is unavailable; the thresholds mark a watch", async () => {
    const { context, page, errors } = await fresh({ user: "operator", kpi: podKpi });
    await open(page, "#kpis");
    await panel(page).getByRole("heading", { name: "cmapi-api" }).waitFor();
    assert.equal(calls("/api/v1/admin/kpi").length, 1);
    assert.match(await panel(page).innerText(), /30 days · nonprod/, "the window of the KPIs (#311)");
    const system = panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: "System status · each component's own cgroup" }) }).first();
    const card = (name) => system.locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name }) });
    const text = (await card("cmapi-api").innerText()).replace(/\s+/g, " ");
    assert.match(text, /^watch cmapi-api cmapi-api-7d9f8b6c5-x2k4q · rates over the last 30 s · measured at 17:30:12/);
    assert.match(text, /Memory 60% · 612 MiB of 1 GiB CPU 41% · 0\.82 of 2 cores Throttled 1\.6% of periods \(limit 1%\) Event-loop lag p99 unavailable watch: throttled 1\.6% > 1%/);
    const meters = await card("cmapi-api").locator("[role=progressbar]").evaluateAll((bars) => bars.map((b) => b.getAttribute("aria-valuenow")));
    assert.deepEqual(meters, ["60", "41", "40", "0"], "memory 60%, CPU 41%; throttling at four times its share, as the mockup draws it; nothing for what is not measured");
    assert.match((await card("cmapi-worker").innerText()).replace(/\s+/g, " "), /^healthy cmapi-worker cmapi-worker-5c6d7e8f9-q7r8s · one sample, no rate yet · measured at 17:30:08 .* within every threshold$/);
    const capacity = (await card("cmapi-capacity").innerText()).replace(/\s+/g, " ");
    assert.equal(capacity, `unavailable cmapi-capacity ${recordedKpi.absentComponents.find((a) => a.component === "capacity").reason} Memory unavailable CPU unavailable Throttled unavailable Event-loop lag p99 unavailable`);
    const db = panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: "Database · PostgreSQL, schemas cmapi and capacity" }) });
    assert.match((await db.innerText()).replace(/\s+/g, " "), /^watch Database · PostgreSQL, schemas cmapi and capacity Connections 90 of 100 \(max_connections\) Volume unavailable Size 10 MiB · WAL 80 MiB Pools 0 in use of 5 Oldest transaction 0 s Volume trend unavailable Last backup unavailable: no backup tool reports for this database yet \(open question\), so Backup freshness shows unavailable rather than 0 watch: connections 90% > 80%/);
    assert.match(await system.innerText(), /2 to watch · updated 17:30:12/, "the api process and the database are each one to watch");
    assert.equal(recordedKpi.kpis.length, 21, "every KPI of docs/17 (#147)");
    assert.deepEqual(await kpiCards(page), recordedKpi.kpis.map(kpiCard), "each KPI of the API, in its order, with its result");
    assert.ok((await kpiCards(page)).some((c) => c.includes(" unavailable ")), "a KPI with no value reads unavailable, never 0");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("13 KPIs results: on target, off target and tracked are the API's result, in the mockup's words and tones", async () => {
    const at = (id, value, result) => ({ ...recordedKpi.kpis.find((k) => k.id === id), value, result, unavailableReason: null });
    const kpis = [at("change-failure-rate", 0.021, "on-target"), at("lead-time-approved-p90", 93600, "off-target"), at("auto-approval-rate", 0.84, "tracked"),
      at("drift-events", 0, "on-target")];
    const { context, page, errors } = await fresh({ user: "operator", kpi: { ...podKpi, kpis } });
    await open(page, "#kpis");
    await panel(page).getByRole("heading", { name: "cmapi-api" }).waitFor();
    assert.deepEqual(await kpiCards(page), kpis.map(kpiCard));
    assert.match((await kpiCards(page))[1], /^Lead time, with approval \(p90\) off target 26 h /);
    assert.match((await kpiCards(page))[3], /^Drift events \(7 d\) on target 0 /, "a count is a number, never a unit");
    const tones = await panel(page).locator(".pf-v6-l-gallery > .pf-v6-c-card").filter({ has: page.locator("h3") }).evaluateAll((cards) =>
      cards.map((c) => c.querySelector(".pf-v6-c-label")?.className.match(/pf-m-(green|orange|blue|grey|red|success|warning|info|danger)/)?.[1] ?? ""));
    assert.equal(new Set(tones).size, 3, "on target, off target and tracked have three tones");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("13 KPIs states: loading, a 403 with no action, a 5xx with Try again; the requester has no KPIs tab", async () => {
    {
      const { context, page, errors } = await fresh({ user: "operator" });
      api.state.delayMs = 700;
      await page.goto(`${portal.page}#kpis`);
      await page.getByRole("status").filter({ hasText: "Loading the KPIs…" }).waitFor();
      await panel(page).getByRole("heading", { name: "cmapi-api" }).waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ user: "operator" });
      expectedStatus = [403];
      api.state.answers.push({ route: "GET /api/v1/admin/kpi", status: 403, body: { type: "https://cmapi.ephico2real.com/problems/forbidden", title: "forbidden", status: 403, code: "forbidden", detail: "Missing permission reports:read: no role in your token grants it (roles: ['cmapi-operator'])" } });
      await open(page, "#kpis");
      await panel(page).getByRole("heading", { name: "You do not have permission to see the KPIs." }).waitFor();
      assert.match(await panel(page).innerText(), /Missing permission reports:read/);
      assert.equal(await panel(page).getByRole("button").count(), 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ user: "operator" });
      expectedStatus = [500];
      api.state.answers.push({ route: "GET /api/v1/admin/kpi", status: 500, body: { type: "https://cmapi.ephico2real.com/problems/internal-error", title: "internal-error", status: 500, code: "internal-error", detail: "The database did not answer." } });
      await open(page, "#kpis");
      const alert = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "The KPIs did not load." });
      await alert.waitFor();
      assert.match(await alert.innerText(), /The database did not answer\./);
      await alert.getByRole("button", { name: "Try again" }).click();
      await panel(page).getByRole("heading", { name: "cmapi-api" }).waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ user: "requester" });
      await page.goto(`${portal.page}#kpis`);
      await page.locator("[role=tablist]").waitFor();
      assert.equal(await page.getByRole("tab", { name: "KPIs" }).count(), 0);
      assert.equal(await page.getByRole("tab", { selected: true }).innerText(), "Workflow");
      assert.equal(calls("/api/v1/admin/kpi").length, 0, "no call that the person cannot make");
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("6 the Quotas and KPIs tabs say what the mockup says, and add only what is listed", async () => {
    const counts = {};
    {
      const { context, page, errors } = await quotaFresh();
      const shown = [];
      await manage(page, target);
      shown.push(...await shownText(page, null, OWN_CHECKS));
      // The type-ahead, open with its matches, and with none.
      const box = page.getByRole("combobox", { name: "Find a namespace, team or app" });
      await box.fill("pay");
      await page.locator("#q-sug [role=option]:not([aria-disabled=true])").first().waitFor();
      shown.push(...await shownText(page, null, OWN_CHECKS));
      await box.fill("zzz");
      await page.getByRole("listbox").getByText('No namespace matches "zzz".').waitFor();
      shown.push(...await shownText(page, null, OWN_CHECKS));
      await box.press("Escape");
      await box.fill("ledger");
      await panel(page).getByRole("button", { name: "Show all matches" }).click();
      await panel(page).getByRole("button", { name: 'matching "ledger" ✕' }).waitFor();
      shown.push(...await shownText(page, null, OWN_CHECKS));
      await panel(page).getByRole("button", { name: 'matching "ledger" ✕' }).click();
      // The export, the plan, a custom size, the same size and the 202.
      await panel(page).getByRole("button", { name: "Export CSV" }).click();
      await panel(page).getByRole("link", { name: "Download" }).waitFor();
      shown.push(...await shownText(page, null, OWN_CHECKS));
      await panel(page).getByRole("button", { name: "Close" }).click();
      await manage(page, target);
      await planOf(page);
      await changeCard(page).getByText("The new size equals the current quota; pick another tier or custom values.").waitFor();
      shown.push(...await shownText(page, null, OWN_CHECKS));
      await changeCard(page).getByRole("group", { name: "New size" }).getByRole("button", { name: /^custom/ }).click();
      shown.push(...await shownText(page, null, OWN_CHECKS));
      await planOf(page, "medium");
      await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi" }).waitFor();
      shown.push(...await shownText(page, null, OWN_CHECKS));
      await changeCard(page).getByRole("button", { name: "Submit change" }).click();
      await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "202 Accepted" }).waitFor();
      shown.push(...await shownText(page, null, OWN_CHECKS));
      // A namespace that a request holds, and a stale cursor.
      await manage(page, locked);
      await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "Change in progress" }).waitFor();
      shown.push(...await shownText(page, null, OWN_CHECKS));
      expectedStatus = [400];
      api.state.answers.push({ route: "GET /api/v1/quotas", status: 400, body: { type: "https://cmapi.ephico2real.com/problems/invalid-cursor", title: "invalid-cursor", status: 400, code: "invalid-cursor", detail: "Filters or sort changed" } });
      await page.getByRole("button", { name: "Next ›" }).first().click();
      await panel(page).getByText("This page link is out of date").waitFor();
      shown.push(...await shownText(page, null, OWN_CHECKS));
      // No namespace matches.
      api.state.mode = "empty";
      await panel(page).getByRole("group", { name: "Env" }).getByRole("button", { name: "dev", exact: true }).click();
      await panel(page).getByText("No namespace on the nonprod instance matches these filters.").waitFor();
      shown.push(...await shownText(page, null, OWN_CHECKS));
      // The mockup's recommendation (docs/03 phase 6, #12), its cmapi-capacity footnote and its 02:00 sweep: not built (#310).
      const MOCKUP_ONLY = ["Recommendation", "/quota · ETag",
        "Read live from", "'s Thanos by cmapi-capacity for this plan; cached 10 minutes and not stored. Cluster headroom comes from the 17:00 snapshot, committed quota and reservations, with no Thanos call.",
        "Quota status from the watch cache, verdicts from the 02:00 usage sweep; no Thanos call. Pages follow a cursor on the sort key, so namespaces created or deleted between pages never cause a skip or a repeat. Bars turn amber at 80% and red at 95% of the hard limit."];
      const fromMockup = mockupBlock("isQuotas", "isExpiration", [SA_FROM, ROUND_TO]).filter((t) => !MOCKUP_ONLY.includes(t));
      const data = [...fleet.flatMap((r) => [r.name, r.clusterId, r.env, r.tier, r.openRequest, verdictText(r), r.verdictReason].filter(Boolean)), "rnd", "dev", "nonprod", "small", "medium", "large", "custom", "CRC", "pay", "zzz", "ledger",
        ...SAMPLES.operations.namespaces_update_namespace.response.body.approval.reasons, "approver-platform", "dev-change", "pending_approval", locked.openRequest];
      // The mockup's logic builds these (quotaView()): chips, sizes, range, pager call, detail, change, the 202 and the export.
      // A letter button is matched whole: as a known text, each letter would erase every other text from the check.
      const FROM_LOGIC = [/^\d+$/, /^[a-z]$/, /^\d+(\.\d+)? \/ \d+( cores| Gi)?$/, /^\d+(\.\d+)?( cores| Gi)?$/, /^\d+%$/, /^\d+–\d+ of \d+( \(filtered from \d+\))? · (A–Z|most used first|most urgent first)$/, /^GET \/api\/v1\/quotas\?/,
        /^[A-Z]: \d+ namespaces?$/, /^\d+ cores · \d+Gi( · current)?$/, /^[a-z-]+ on [A-Z_]+$/, /^(dev|rnd) · tier [a-z]+ · ResourceQuota [a-z-]+-quota · read from the watch cache, current to the second$/,
        /^GET \/api\/v1\/clusters\/[A-Z_]+\/namespaces\/[a-z-]+\/quota · ETag [0-9a-f]{16} · ResourceQuota and LimitRange for tier [a-z]+ live in the namespace folder in Git\.$/, /^Change quota · [a-z-]+$/, /^(dev|rnd) · [A-Z_]+$/,
        /^202 Accepted · req-\d{8}-\d{4} · pending_approval$/, /^quotas-nonprod-\d{4}-\d{2}-\d{2}\.csv · \d+ rows$/, /^GET \/api\/v1\/quotas:export streams every row matching the current filters, not only this page, in the current sort order\. Capped at 10,000 rows and recorded in the audit log\.$/,
        /^Change in progress: req-\d{8}-\d+$/, /^[✓!✕]$/, /^\d+(\.\d+)? → \d+(\.\d+)?$/, /^[a-z]+ in \[rnd, dev\]$/, /^[0-9a-f]{16}$/, /^\d+ approvals? in cmapi from /, /^No namespace matches "[a-z]+"\.$/, /^matching "[a-z]+" ✕$/,
        // #150: quotaView()'s qdel: its foot, and the refusal of a namespace that a request holds.
        /^DELETE \/api\/v1\/clusters\/[A-Z_]+\/namespaces\/[a-z-]+ · namespaces:write in (dev|rnd) · If-Match [0-9a-f]{16} · Idempotency-Key · the confirmation step shows its dry run \(\?dryRun=true\)$/,
        /^The API answers 409 change-pending: "req-\d{8}-\d+ holds [a-z-]+"\. Wait for it to end, or cancel it\.$/];
      const LOGIC = ["requests.cpu", "requests.memory", "pods", "requests.cpu used of hard", "requests.memory used of hard", "pods used of hard", "Selected", "Manage", "All", "Name A–Z", "% used", "Needs attention", "Near limit ≥ 80%", "Open request", "Quota tight", "Oversized", "Idle", "set cpu and memory", "cpu (cores)", "memory (Gi)", "New quota vs 14-day peak", "Environment served", "If-Match matches the current ETag",
        "Waiting for 1 approval in cmapi (approver-platform). The approvers are notified; nothing is written to Git until the count is met.", "0 namespaces", "Change in progress", "—", "25", "50", "100",
        "Opens a delete request. Nothing is removed until it is approved, merged, and an operator confirms the prune.", "Not offered: a request holds the namespace"];
      // The portal's own words, each in MOCKUP-CONTRACT.md.
      const ADDED = ["Searching…", "…", "tier-outdated", "Tier outdated", "Download", "Matching namespaces", "Planning…", "Approval", "Capacity on CRC", /^fits on fresh data · cpu \d+% · memory \d+% · binds on cpu$/,
        /^\d+ namespaces in scope · \d+ need attention$/,
        "Quota status from the watch cache, verdicts from the daily usage sweep; no Thanos call. Pages follow a cursor on the sort key, so namespaces created or deleted between pages never cause a skip or a repeat. Bars turn amber at 80% and red at 95% of the hard limit.",
        /^From the usage sweep of \d{4}-\d{2}-\d{2}\.$/, "Insufficient data", "insufficient data", NO_SOURCE,
        /^Read live from [A-Z_]+'s Thanos for this plan; cached 10 minutes and not stored\. Cluster headroom comes from the watch cache's committed quota, with no Thanos call\.$/,
        /^req-\d{8}-\d+ holds this namespace in cmapi\. cmapi holds one open request per namespace, so another change is refused with 409 change-pending until this one closes\.$/,
        /^dev change: 0 from approver-platform; threshold quotaIncreasePct > 100: \+1 approver-platform\. Nothing reaches Git until they approve\. Self-approval is allowed in dev\.$/,
        /^GET \/api\/v1\/quotas:export(\?[a-zA-Z=&-]+)? streams every row/, /^(name,clusterId|[a-z-]+,CRC,|… \d+ more rows)/, /^\{|^"|^\}|^\]|^\[/, "Used of hard", "Action"];
      const strings = [...data, ...LOGIC, ...ADDED].filter((k) => typeof k === "string");
      const patterns = [...FROM_LOGIC, ...ADDED].filter((k) => k instanceof RegExp);
      counts.quotas = compare("Quotas", fromMockup, shown, [...strings, ...LIBRARY], patterns);
      assert.deepEqual(errors.filter((e) => !/status of 400/.test(e)), []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ user: "operator", kpi: podKpi });
      await open(page, "#kpis");
      await panel(page).getByRole("heading", { name: "cmapi-api" }).waitFor();
      // The Reports card (#27) has its own comparison: tests/api/portal-admin.test.mjs, A-6.
      const shown = await shownText(page, null, "#kpi-reports");
      const mockup = withoutProposed(readFileSync(join(app, "..", "mockups", "portal", "Main.dc.html"), "utf8"));
      // Reports is compared separately in portal-admin.test.mjs; the later tabs follow KPIs.
      const block = mockup.slice(mockup.indexOf('<sc-if value="{{isKpis}}"'), mockup.indexOf('<div class="card" data-component="row-list" data-dataset="kpiExport">'));
      const texts = [...new Set(block.replace(/<[^>]+>/g, "\n").split(/\n|\{\{[^}]+\}\}/).map((t) => t.replace(/\s+/g, " ").trim()).filter(Boolean))];
      // The mockup's event loop and recording rules, its worker's 30 s measure of the database and its dashboards: the API has
      // none (MOCKUP-CONTRACT.md). The 30-day window is the API's since #311.
      const MOCKUP_ONLY = ["instance's KPI board: first whether cmapi itself has room (each component's memory, CPU, throttling and event loop, and the database), then the service KPIs from the recording rules over the last 30 days. The page and /metrics read the same collectors, so they cannot disagree.",
        "Measured every 30 s by the worker that holds the discovery lock (pg_monitor role); volume fill from kubelet_volume_stats through the hub's Thanos. A value nothing reports reads unavailable, never 0.",
        "Dashboards · OpenShift console, Observe › Dashboards (Perses) · eight per instance", "Dashboard", "PersesDashboard", "Shows", "cmapi/",
        "Shipped by the Helm chart as PersesDashboards in the cmapi namespace, reading the hub's Thanos Querier. Sites that use Grafana set dashboards.provider to grafana or both."];
      const fromMockup = texts.filter((t) => !MOCKUP_ONLY.includes(t));
      const data = ["nonprod", "cmapi-api", "cmapi-worker", "cmapi-capacity", ...podKpi.absentComponents.map((a) => a.reason),
        ...recordedKpi.kpis.flatMap((k) => [k.name, k.target, k.source, kpiText(k), ...(k.unavailableReason ? [`Unavailable: ${k.unavailableReason}`] : [])]), recordedKpi.unavailable];
      // The mockup's logic builds these (systemView(), meterOf(), kpi()).
      const FROM_LOGIC = [/^\d+ to watch · updated \d{2}:\d{2}:\d{2}$/, /^all healthy · updated \d{2}:\d{2}:\d{2}$/, /^\d+% · \d+ MiB of \d+(\.\d)? GiB$/, /^\d+\.\d% of periods \(limit \d+%\)$/, /^\d+ of \d+ \(max_connections\)$/,
        /^\d+% · \d\.\d\d of \d+(\.\d)? cores$/, /^watch: [a-zA-Z ]+ \d+(\.\d)?% > \d+%(, [a-zA-Z ]+ \d+(\.\d)?% > \d+%)*$/, /^Target: /, /^30 days · /];
      const LOGIC = ["healthy", "watch", "within every threshold", "Memory", "CPU", "Throttled", "Event-loop lag p99", "Connections", "Volume", "unavailable", "Pools", "Oldest transaction", "Volume trend", "Last backup",
        "unavailable: no backup tool reports for this database yet (open question), so Backup freshness shows unavailable rather than 0", "backup unavailable", "on target", "off target", "tracked",
        "Thresholds from kpi.thresholds: memory and CPU 80% of the limit, throttling 1% of periods (the saturation signal: a pod can be throttled while CPU still reads as headroom). The black tick on each bar is the threshold."];
      // The portal's own words, each in MOCKUP-CONTRACT.md.
      const ADDED = ["instance's KPI board: first whether cmapi itself has room (each component's memory, CPU and throttling, and the database), then the service KPIs over the last 30 days. The page and /metrics read the same collectors, so they cannot disagree.",
        "Size", /^\d+ MiB · WAL \d+ MiB$/, /^\d+ in use of \d+$/, /^\d+(\.\d)? s$/,
        /^cmapi-[a-z0-9-]+ · (rates over the last \d+(\.\d)? s|one sample, no rate yet) · measured at \d{2}:\d{2}:\d{2}$/,
        "Measured by the process that answered, when the page asked. A value nothing reports reads unavailable, never 0."];
      const strings = [...data, ...LOGIC, ...ADDED].filter((k) => typeof k === "string");
      const patterns = [...FROM_LOGIC, ...ADDED].filter((k) => k instanceof RegExp);
      counts.kpis = compare("KPIs", fromMockup, shown, [...strings, ...LIBRARY], patterns);
      assert.deepEqual(errors, []);
      await context.close();
    }
    console.log(`  strings of the mockup compared: ${JSON.stringify(counts)}`);
  });

  // One check for each view (#508): the 16 axe scans of the four views took 73 s of the 91 s that the whole took on a
  // loaded Mac (one AxeBuilder.analyze() of the Quotas page: 5.3 s, in runPartial and finishRun), past CHECK_TIMEOUT_MS.
  // That time is the scans that the check asserts, so it is split, with the same assertions in each part.
  const QUOTA_LAYOUT_VIEWS = [
    ["quotas", "requester", async (page) => {
      await manage(page, target);
      await planOf(page, "medium");
      await changeCard(page).locator(".pf-v6-c-alert").filter({ hasText: "1 approval in cmapi" }).waitFor();
    }],
    ["quotas-typeahead", "requester", async (page) => {
      // The type-ahead's list is a state that opens on typing: it is scanned too.
      await openQuotas(page);
      await page.getByRole("combobox", { name: "Find a namespace, team or app" }).fill("pay");
      await page.locator("#q-sug [role=option]:not([aria-disabled=true])").first().waitFor();
    }],
    ["quotas-export", "requester", async (page) => {
      await openQuotas(page);
      await panel(page).getByRole("button", { name: "Export CSV" }).click();
      await panel(page).getByRole("link", { name: "Download" }).waitFor();
    }],
    ["kpis", "operator", async (page) => { await open(page, "#kpis"); await panel(page).getByRole("heading", { name: "cmapi-api" }).waitFor(); }]
  ];
  for (const [view, user, reach] of QUOTA_LAYOUT_VIEWS) {
    await check(`7 the Quotas and KPIs tabs at 390, 820 and 1440 px in each theme, and axe at phone and desktop width: ${view}`, async () => {
      let scans = 0;
      for (const width of [390, 820, 1440]) {
        const { context, page, errors } = await quotaFresh({ user, width, kpi: podKpi });
        await reach(page);
        for (const theme of ["light", "dark"]) {
          await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
          await settle(page);
          assert.equal(await running(page), 0, `${view} ${width} ${theme}: no colour transition still runs when the page is read`);
          const layout = await page.evaluate(() => {
            const main = document.querySelector(".pf-v6-c-page__main-container") ?? document.documentElement;
            return { doc: document.documentElement.scrollWidth - document.documentElement.clientWidth, main: main.scrollWidth - main.clientWidth, text: document.body.innerText };
          });
          assert.ok(layout.doc <= 0 && layout.main <= 0, `${view} ${width} ${theme}: no sideways scroll (${layout.doc}, ${layout.main})`);
          assert.doesNotMatch(layout.text, /\{\{|undefined|NaN|\[object/, `${view} ${width} ${theme}: no leftover placeholder`);
          await page.screenshot({ path: join(out, `${view}-${width}-${theme}.png`), fullPage: true });
          if (width !== 820) {
            const scan = await axeAtRest(page);
            scans++;
            assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe on ${view} at ${width} ${theme}`);
          }
        }
        assert.deepEqual(errors, []);
        await context.close();
      }
      console.log(`  ${view}: 3 widths, 2 themes, ${scans} axe scans`);
    });
  }

  // Portal slice 4, the Policies part (#302). The fleet is CRC with 30 failing, warning and erroring rows built from the recorded
  // row of GET /api/v1/policies/results, and one cluster in each other state of the API. Each expectation is written from the
  // mockup's forms (policiesView()) and the API's contract, not from the page's code.
  const polCalls = () => calls("/api/v1/policies/results");
  const refusedCalls = () => calls("/api/v1/policies/rejections");
  const sentPol = (want, why) => assert.ok(polCalls().some((c) => isDeepStrictEqual(c.query, want)), `${why}: ${JSON.stringify(want)} was not sent; the calls were ${JSON.stringify(polCalls().map((c) => c.query))}`);
  const tableRows = (page, label) => page.locator(`table[aria-label="${label}"] tbody tr`).evaluateAll((trs) => trs.map((tr) => [...tr.children].map((td) => td.innerText.replace(/\s+/g, " ").trim())));
  // The rows once the answer of the current filters is in (#600). After a filter or a page changes, the table keeps the last
  // answer's rows, marked aria-busy, until the new one arrives (keepPreviousData; DataTable's busy). The heading and the range
  // can show the new filters while the rows are still the old ones, so a read after a change waits for the table to settle.
  const settledRows = async (page, label) => {
    await page.locator(`table[aria-label="${label}"]:not([aria-busy="true"])`).waitFor();
    return tableRows(page, label);
  };
  const polCard = (page, title) => panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: title }) });
  const openPol = async (page, hash = "#policies") => {
    await open(page, hash);
    await page.locator("table[aria-label=Clusters] tbody tr").first().waitFor();
  };
  // #537: Results by policy is last and starts closed, 25 rows a page. The checks that read every policy open it with 100 a page.
  const polToggle = (page, title) => polCard(page, title).locator(".pf-v6-c-card__header-toggle button");
  const openPolicies = async (page, perPage = 25) => {
    await polToggle(page, "Results by policy").click();
    await page.locator("table[aria-label='Results by policy']").waitFor();
    if (perPage !== 25) {
      await panel(page).getByRole("group", { name: "Per page" }).getByRole("button", { name: String(perPage), exact: true }).click();
      await page.waitForFunction((n) => document.querySelector("[aria-label='Per page'] .pf-m-selected")?.innerText === String(n), perPage);
    }
  };
  // The mockup's cluster row: id, env, the mode, the bundle, ready, the four counts ("—", never 0, when unknown) and the state's word.
  const STATE_WORD = { ok: () => "ok", "not-installed": () => "Kyverno not installed", forbidden: () => "no access to the reports", "not-imported": () => "not imported", unreachable: (c) => `unreachable since ${c.asOf.slice(11, 16)}`,
    stale: (c) => `stale since ${c.asOf.slice(11, 16)}`, capped: (c) => `${c.dropped} rows not listed`, drift: () => "off the bundle", loading: () => "loading", "mode-off": () => "mode off", "engine-off": () => "Kyverno off" };
  const n = (v) => (v === null || v === undefined ? "—" : String(v));
  const expectedCluster = (c) => {
    const b = c.bundle, off = b ? [b.expected - b.live && `${b.expected - b.live} missing`, b.live - b.current && `${b.live - b.current} differ`, b.actionsDifferTotal && `${b.actionsDifferTotal} with other actions`].filter(Boolean) : [];
    return [c.clusterId, c.env, c.mode, b ? (off.length ? off.join(", ") : "current") : "—", b ? `${b.ready} / ${b.expected}` : "—", n(c.counts?.pass), n(c.counts?.fail), n(c.counts?.warn), n(c.counts?.error), STATE_WORD[c.state](c)];
  };
  const keyOfRow = (r) => [r.namespace, r.resource.kind, r.resource.name, r.policy, r.kyvernoRule ?? ""].join("/");
  const byKey = (a, b) => (keyOfRow(a) < keyOfRow(b) ? -1 : keyOfRow(a) > keyOfRow(b) ? 1 : 0);
  const expectedResult = (r) => [r.namespace, `${r.resource.kind}/${r.resource.name}`, `${r.policy}${r.rule ? ` rule ${r.rule}` : ""}`, r.result, r.message, r.clusterId];

  await check("20 Policies: the clusters, the policies and the rows of GET /api/v1/policies/results cell by cell; a state is never a zero; the cluster chips, Show failures and the pages are API parameters", async () => {
    const fleet = policyFleet();
    const { context, page, errors } = await fresh({ policies: fleet });
    await openPol(page);
    assert.deepEqual(await tableRows(page, "Clusters"), fleet.clusters.map(expectedCluster));
    const unknown = (await tableRows(page, "Clusters")).filter((r) => ["Kyverno not installed", "no access to the reports", "not imported"].includes(r[9]) || r[9].startsWith("unreachable"));
    assert.equal(unknown.length, 4);
    assert.ok(unknown.every((r) => r.slice(5, 9).every((v) => v === "—")), "a cluster whose counts are unknown shows —, never 0");
    // Each state's tone: unreachable and forbidden danger, capped, stale and drift warning, the rest (not imported among them) info, ok success (the mockup's stateTone).
    const tones = await polCard(page, "Clusters").locator("tbody tr").evaluateAll((trs) => trs.map((tr) => tr.lastElementChild.querySelector(".pf-v6-c-label").className.match(/pf-m-(success|warning|danger|info)/)?.[1] ?? "grey"));
    assert.deepEqual(tones, ["success", "warning", "danger", "info", "danger", "warning", "warning", "info"]);
    const lede = await panel(page).locator("p").first().innerText();
    assert.equal(lede, `What the Kyverno bundle decided on each cluster of the nonprod instance, read from the policy reports, beside cmapi's own refusals at plan time and in CI. The same bundle runs in all three places. Pinned for this instance: ${fleet.policy.kyvernoVersion ? `Kyverno ${fleet.policy.kyvernoVersion}` : "no Kyverno CLI pinned (outside the image)"}; audit in dev, rnd.`);
    const failing = fleet.clusters.reduce((t, c) => t + (c.counts?.fail ?? 0), 0);
    await panel(page).getByText(`${failing} failing · 1 cluster off the bundle`).waitFor();
    // The policies: the API's, from the bundle, each with what it checks and its counts. None is named by the page.
    await openPolicies(page, 100);
    await panel(page).getByText("1840 results on namespaces that cmapi does not manage, 41 of other policies and 2 of policies no longer on the cluster are counted and not shown.").waitFor();
    const policyRows = await tableRows(page, "Results by policy");
    assert.equal(policyRows.length, fleet.policies.length);
    const first = fleet.policies[0];
    assert.deepEqual(policyRows[0].slice(0, 3), [first.name, first.kind, `${first.check.kind} ${first.check.key ?? "keys that no stanza declares"}: ${first.check.rule}`]);
    // The rows: by namespace, 25 a page, then the rest.
    const ordered = [...fleet.items].sort(byKey);
    assert.deepEqual(await tableRows(page, "Failing resources"), ordered.slice(0, 25).map(expectedResult));
    sentPol({ result: "fail,warn,error", limit: "25" }, "the first call");
    const pills = await polCard(page, /^Failing, warning and erroring resources/).locator("tbody tr").evaluateAll((trs) => trs.map((tr) => tr.children[3].querySelector(".pf-v6-c-label").className.match(/pf-m-(success|warning|danger|info)/)?.[1]));
    assert.deepEqual(pills, ordered.slice(0, 25).map((r) => ({ fail: "danger", warn: "warning", error: "info" })[r.result]), "fail danger, warn warning, error info");
    await polCard(page, /^Failing, warning and erroring resources/).getByRole("button", { name: "Next ›" }).click();
    await panel(page).getByText("26–30 of 30 · by namespace").waitFor();
    assert.deepEqual(await settledRows(page, "Failing resources"), ordered.slice(25).map(expectedResult));
    await polCard(page, /^Failing, warning and erroring resources/).getByRole("button", { name: "‹ Previous" }).click();
    await panel(page).getByText("1–25 of 30 · by namespace").waitFor();
    // A chip is the API's clusterId; Show failures is its policy. Each is a new first page, and in the address.
    await panel(page).getByRole("group", { name: "Cluster" }).getByRole("button", { name: "CRC", exact: true }).click();
    await page.waitForFunction(() => location.hash === "#policies?cluster=CRC");
    await settledRows(page, "Failing resources");      // the answer is in, so the call was sent: the stand-in records it on arrival
    sentPol({ result: "fail,warn,error", limit: "25", clusterId: "CRC" }, "the chip");
    const second = ordered.find((r) => r.policy !== ordered[0].policy).policy;
    await polCard(page, "Results by policy").locator("tbody tr").filter({ hasText: second }).getByRole("button", { name: "Show failures" }).click();
    await panel(page).getByRole("heading", { name: `Failing, warning and erroring resources · ${second} · CRC` }).waitFor();
    const filtered = await settledRows(page, "Failing resources");
    sentPol({ result: "fail,warn,error", limit: "25", clusterId: "CRC", policy: second }, "Show failures");
    assert.deepEqual(filtered, ordered.filter((r) => r.policy === second).slice(0, 25).map(expectedResult));
    await panel(page).getByText(`GET /api/v1/policies/results?result=fail,warn,error&clusterId=CRC&policy=${second} · filtered to the environments your roles cover · paged like every list.`).waitFor();
    await polCard(page, "Results by policy").getByRole("button", { name: "Showing" }).click();
    await panel(page).getByRole("heading", { name: "Failing, warning and erroring resources · CRC", exact: true }).waitFor();
    // Clusters whose counts are unknown are no chip: the mockup's chips are the live clusters.
    assert.deepEqual(await panel(page).getByRole("group", { name: "Cluster" }).getByRole("button").allInnerTexts(), ["All clusters", ...fleet.clusters.filter((c) => c.counts !== null).map((c) => c.clusterId)]);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("20 Policies: the refusals of GET /api/v1/policies/rejections, with the stage, the policy or check, Kyverno's warnings beside cmapi's errors, and the username only", async () => {
    const rejections = rejectionsFrom(3);
    const { context, page, errors } = await fresh({ rejections });
    await openPol(page);
    await page.locator("table[aria-label='Refused by cmapi'] tbody tr").first().waitFor();
    const got = await tableRows(page, "Refused by cmapi");
    const [plan, warned, ci] = rejections;
    assert.equal(got.length, 3);
    assert.deepEqual(got[0].slice(1, 3), [`${plan.clusterId} · ${plan.namespace}`, "plan (422)"]);
    assert.equal(got[0][3], "metadata-keys rule reserved_key");
    assert.equal(got[0][4], `kubernetes.io/team is reserved; use cmapi.net/team (2 times that day) warning: ${plan.findings[1].policy} ${plan.findings[1].rule}: ${plan.findings[1].message}`);
    assert.equal(got[0][5], plan.username);
    assert.deepEqual(got[1].slice(2, 4), ["plan, warned", `${warned.findings[0].policy} rule ${warned.findings[0].rule}`]);
    assert.deepEqual([got[2][2], got[2][3]], ["CI", "cmapi-check"]);
    assert.equal(got[2][4], ci.findings[0].message);
    const text = await polCard(page, "Refused by cmapi before Git · last 7 days").innerText();
    assert.doesNotMatch(text, /@|employee|justification/i, "no email, employee ID or justification");
    assert.ok(refusedCalls().every((c) => c.query.since === "7d"), "the mockup's window");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("407 Policies results keep both cursors off while a cluster loads", async () => {
    const { context, page } = await fresh({ policies: policyFleet(policyRowsFrom(61)) });
    await openPol(page);
    await openPolicies(page);
    await checkHeldPage(page, {
      label: "Failing resources", path: "/api/v1/policies/results",
      change: () => panel(page).getByRole("group", { name: "Cluster" }).getByRole("button", { name: "CRC", exact: true }).click(),
      match: (q) => q.clusterId === "CRC" && !q.cursor, after: /^1–25 of 61/
    });
    await context.close();
  });

  await check("407 Policies refusals keep both cursors off while another page loads", async () => {
    const { context, page } = await fresh({ rejections: heldPageRows().rejections });
    await openPol(page);
    await checkHeldPage(page, {
      label: "Refused by cmapi", path: "/api/v1/policies/rejections",
      change: (next) => next.click(), match: (q) => !!q.cursor, after: /^51–61 of 61/, lastPage: true
    });
    await context.close();
  });

  await check("21 Policies states: loading, empty, a 403, a 5xx with Try again, a stale cursor, the refusals' 403 in their panel only, and engine none", async () => {
    {
      const { context, page, errors } = await fresh();
      api.state.delayMs = 400;
      await page.goto(`${portal.page}#policies`);
      await page.getByRole("status").filter({ hasText: "Loading the policy results…" }).waitFor();
      await page.locator("table[aria-label=Clusters] tbody tr").first().waitFor();
      api.state.delayMs = 0;
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ mode: "empty" });
      await openPol(page);
      await panel(page).getByText("Nothing failing for this selection.").waitFor();
      await panel(page).getByText("Nothing refused in the last 7 days.").waitFor();
      await panel(page).getByText("0 results", { exact: true }).waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      expectedStatus = [403];
      const { context, page, errors } = await fresh();
      expectedStatus = [403];
      api.state.answers.push({ route: "GET /api/v1/policies/results", status: 403, body: { type: "https://cmapi.ephico2real.com/problems/forbidden", title: "forbidden", status: 403, code: "forbidden", detail: "Missing permission objects:read: no role in your token grants it (roles: ['cmapi-none'])" } });
      await open(page, "#policies");
      await panel(page).getByRole("heading", { name: "You do not have permission to see policy results." }).waitFor();
      assert.match(await panel(page).innerText(), /Missing permission objects:read/);
      assert.equal(await panel(page).getByRole("button", { name: "Try again" }).count(), 0, "a 403 offers no action");
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh();
      expectedStatus = [500];
      api.state.answers.push({ route: "GET /api/v1/policies/results", status: 500, body: { type: "https://cmapi.ephico2real.com/problems/internal-error", title: "internal-error", status: 500, code: "internal-error", detail: "The watch cache did not answer." } });
      await open(page, "#policies");
      const alert = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "The policy results did not load." });
      await alert.waitFor();
      assert.match(await alert.innerText(), /The watch cache did not answer\./);
      await alert.getByRole("button", { name: "Try again" }).click();
      await page.locator("table[aria-label=Clusters] tbody tr").first().waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh();
      await openPol(page);
      expectedStatus = [400];
      api.state.answers.push({ route: "GET /api/v1/policies/results", status: 400, body: { type: "https://cmapi.ephico2real.com/problems/invalid-cursor", title: "invalid-cursor", status: 400, code: "invalid-cursor", detail: "Filters or sort changed since this cursor was issued" } });
      await polCard(page, /^Failing, warning and erroring resources/).getByRole("button", { name: "Next ›" }).click();
      await panel(page).getByText("This page link is out of date").waitFor();
      await panel(page).getByRole("button", { name: "Back to the first page" }).click();
      await panel(page).getByText("1–25 of 30 · by namespace").waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // The refusals fail on their own: the results stay, and the 403 is in the refusals' panel only.
      const { context, page, errors } = await fresh();
      expectedStatus = [403];
      api.state.answers.push({ route: "GET /api/v1/policies/rejections", status: 403, body: { type: "https://cmapi.ephico2real.com/problems/forbidden", title: "forbidden", status: 403, code: "forbidden", detail: "Missing permission requests:read: no role in your token grants it (roles: ['cmapi-none'])" } });
      await openPol(page);
      await polCard(page, "Refused by cmapi before Git · last 7 days").getByRole("heading", { name: "You do not have permission to see the refusals." }).waitFor();
      assert.equal((await tableRows(page, "Failing resources")).length, 25);
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // policy.engine none: the tab says Kyverno is off and shows cmapi's refusals only.
      const off = policyFleet([]);
      off.policy = { ...off.policy, engine: "none", environments: { dev: "off", rnd: "off" } };
      off.clusters = off.clusters.slice(0, 1).map((c) => policyCluster(c, { clusterId: c.clusterId, state: "engine-off", mode: "off", stateDetail: "policy.engine is none on this instance: no Kyverno runs and no report is read" }));
      off.policies = [];
      const { context, page, errors } = await fresh({ policies: off });
      await open(page, "#policies");
      await panel(page).getByText("Kyverno is off on this instance").waitFor();
      await page.locator("table[aria-label='Refused by cmapi'] tbody tr").first().waitFor();
      assert.equal(await panel(page).locator("table[aria-label=Clusters], table[aria-label='Results by policy'], table[aria-label='Failing resources']").count(), 0, "no results panel with engine none");
      assert.match(await panel(page).locator("p").first().innerText(), /Pinned for this instance: no policy engine \(policy\.engine: none\)\.$/);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("22 Policies: no zero for what is not known: a policy on no cluster with counts, the head with no cluster counted, and CRC with Kyverno and none of cmapi's policies (OB3, #384)", async () => {
    // Kyverno not installed anywhere: no count is known, so no 0 is shown, in the head or in the policies.
    const none = policyFleet([]);
    none.clusters = none.clusters.filter((c) => c.state === "not-installed");
    none.perCluster = {};
    {
      const { context, page, errors } = await fresh({ policies: none });
      await openPol(page);
      await panel(page).getByText("— failing · 0 clusters off the bundle").waitFor();
      await openPolicies(page, 100);
      const rows = await tableRows(page, "Results by policy");
      assert.equal(rows.length, none.policies.length);
      assert.ok(rows.every((r) => r.slice(3, 7).every((v) => v === "—")), `a policy with no known count shows —, never 0: ${JSON.stringify(rows[0])}`);
      assert.equal(await panel(page).getByText(/results on namespaces that cmapi does not manage/).count(), 0, "no hidden counts are known");
      assert.deepEqual(errors, []);
      await context.close();
    }
    // CRC since 2026-11-17: Kyverno installed, the 31 policies of dev not delivered. The API names 20 of the missing and counts 31.
    const crc = policyFleet([]);
    const base = crc.clusters[0], names = crc.policies.map((p) => p.name);
    crc.clusters = [{ ...base, state: "drift", stateDetail: `${names.length} missing, 0 differ from the render, 0 without the actions Audit, Warn of mode audit`,
      liveActions: [], counts: { pass: 0, fail: 0, warn: 0, error: 0, skip: 0 }, hidden: { unmanaged: 0, otherPolicies: 0, stale: 0 },
      bundle: { ...base.bundle, expected: names.length, live: 0, current: 0, ready: 0, missing: names.slice(0, 20), differing: [], actionsDiffer: [], actionsDifferTotal: 0 } }];
    crc.perCluster = {};
    {
      const { context, page, errors } = await fresh({ policies: crc });
      await openPol(page);
      const [row] = await tableRows(page, "Clusters");
      assert.deepEqual(row, ["CRC", "dev", "audit", `${names.length} missing`, `0 / ${names.length}`, "0", "0", "0", "0", "off the bundle"]);
      await panel(page).getByText("0 failing · 1 cluster off the bundle").waitFor();
      await openPolicies(page, 100);
      assert.ok((await tableRows(page, "Results by policy")).every((r) => r.slice(3, 7).every((v) => v === "—")), "a policy not on the cluster has no count");
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("6 the Policies tab says what the mockup says, and adds only what is listed", async () => {
    const fleet = policyFleet();
    const { context, page, errors } = await fresh({ policies: fleet });
    const shown = [];
    await openPol(page);
    await page.locator("table[aria-label='Refused by cmapi'] tbody tr").first().waitFor();
    assert.deepEqual(await panel(page).getByRole("heading", { level: 1 }).allInnerTexts(), ["Policies"], "the mockup's heading");
    shown.push(...await shownText(page, null, "#pol-bundle"));
    await openPolicies(page);
    await polCard(page, "Results by policy").locator("tbody tr").first().getByRole("button", { name: "Show failures" }).click();
    await polCard(page, "Results by policy").getByRole("button", { name: "Showing" }).waitFor();
    shown.push(...await shownText(page, null, "#pol-bundle"));
    api.state.mode = "empty";
    await panel(page).getByRole("group", { name: "Cluster" }).getByRole("button", { name: "CRC", exact: true }).click();
    await panel(page).getByText("Nothing failing for this selection.").waitFor();
    shown.push(...await shownText(page, null, "#pol-bundle"));
    await context.close();
    // The mockup's clusters footnote names a bundle tag and an alert that cmapi has not: the page says what it reads (MOCKUP-CONTRACT.md).
    const MOCKUP_ONLY = ["Kyverno not installed, an unreachable cluster, and results dropped by the report size breaker show as states, never as zero. A cluster on another bundle tag than the pinned one raises CmapiPolicyBundleDrift after 30 minutes."];
    // The Bundle on each cluster card (#26) has its own comparison: tests/api/portal-admin.test.mjs, A-6.
    const fromMockup = mockupBlock("isPolicies", "isCapacity", ['<div class="card" data-component="row-list" data-dataset="policyBundle">', "<p class=\"foot\">{{pb.foot}}</p></sc-if>"]).filter((t) => !MOCKUP_ONLY.includes(t));
    const data = [...fleet.clusters.flatMap((c) => [c.clusterId, c.env, c.mode, c.stateDetail && `${c.clusterId}: ${c.stateDetail}.`]), ...fleet.policies.flatMap((p) => [p.name, p.kind]),
      ...fleet.items.flatMap((r) => [r.namespace, r.policy, r.message, r.result, `${r.resource.kind}/${r.resource.name}`]),
      ...api.state.rejections.flatMap((r) => [r.username, `${r.clusterId} · ${r.namespace}`, ...r.findings.flatMap((f) => [f.policy, f.message]),
        r.count > 1 && `${r.findings[0].message} (${r.count} times that day)`])].filter(Boolean);
    // The mockup's logic builds these (policiesView()).
    const FROM_LOGIC = [/^\d+$/, /^—$/, /^\d+ \/ \d+$/, /^\d+ failing · \d+ clusters? off the bundle$/, /^Failing, warning and erroring resources( · [\w-]+)?( · [A-Z0-9_]+)?$/, /^(plan \(422\)|plan, warned|CI)$/,
      /^([A-Z][a-z]{2} \d{1,2} )?\d{2}:\d{2}$/, "All clusters", "Show failures", "Showing", "ok", "Kyverno not installed", /^unreachable since \d{2}:\d{2}$/,
      /^\d+–\d+ of \d+$/, /^Page \d+$/];
    // The portal's own words, each in MOCKUP-CONTRACT.md.
    const ADDED = ["Mode", "By", "current", "off the bundle", "no access to the reports", "not imported", /^\d+ rows not listed$/, /^stale since \d{2}:\d{2}$/, /^\d+ missing(, \d+ differ)?$/, /^rule [\w-]+$/,
      /^(label|annotation|quota|limit) [\w./-]+: [\w-]+$/, /^(label|annotation) keys that no stanza declares: [\w-]+$/, /^\d+–\d+ of \d+ · (by namespace|newest first)$/, "0 results",
      /^What the Kyverno bundle decided on each cluster of the nonprod instance, read from the policy reports, beside cmapi's own refusals at plan time and in CI\. The same bundle runs in all three places\. Pinned for this instance: (Kyverno v[\d.]+|no Kyverno CLI pinned \(outside the image\)); audit in dev, rnd\.$/,
      "Kyverno not installed, an unreachable cluster, reports that cmapi-reader may not read, and rows past the cap show as states, never as zero. A cluster whose policies differ from what cmapi renders, by digest or by their actions, is off the bundle.",
      /^\d+ results on namespaces that cmapi does not manage, \d+ of other policies and \d+ of policies no longer on the cluster are counted and not shown\.$/,
      /^GET \/api\/v1\/policies\/results\?result=fail,warn,error(&clusterId=[A-Z0-9_]+)?(&policy=[\w-]+)? · filtered to the environments your roles cover · paged like every list\.$/,
      /^\(\d+ times that day\)$/, /^(warning|error): [\w-]+( [\w-]+)?: /, "Nothing refused in the last 7 days.", "Cluster", "Failing resources", "Refused by cmapi", "Results by policy", "Clusters",
      "nonprod", "dev", "rnd", "Action", "‹ Previous", "Next ›"];
    const strings = [...data, ...FROM_LOGIC, ...ADDED].filter((k) => typeof k === "string");
    const patterns = [...FROM_LOGIC, ...ADDED].filter((k) => k instanceof RegExp);
    const counted = compare("Policies", fromMockup, shown, [...strings, ...LIBRARY], patterns);
    console.log(`  strings of the mockup compared on the Policies tab: ${counted}`);
    assert.deepEqual(errors, []);
  });

  // Each view is its own check, with the same lines, so neither nears the 90 s limit (the precedent of #508 and #521; #537 measured
  // the one check at 47.1 s in npm test).
  {
    const VIEWS = [
      ["policies", async (page) => { await openPol(page); await page.locator("table[aria-label='Refused by cmapi'] tbody tr").first().waitFor(); }],
      ["policies-policy", async (page) => {
        await openPol(page, `#policies?cluster=CRC&policy=${policyFleet().items[0].policy}`);
        await openPolicies(page);
        await polCard(page, "Results by policy").getByRole("button", { name: "Showing" }).waitFor();
      }]
    ];
    for (const [view, reach] of VIEWS) {
      await check(`7 the Policies tab at 390, 820 and 1440 px in each theme, and axe at phone and desktop width: ${view}`, async () => {
        let scans = 0;
        for (const width of [390, 820, 1440]) {
          const { context, page, errors } = await fresh({ width });
          await reach(page);
          for (const theme of ["light", "dark"]) {
            await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
            await settle(page);
            assert.equal(await running(page), 0, `${view} ${width} ${theme}: no colour transition still runs when the page is read`);
            const layout = await page.evaluate(() => {
              const main = document.querySelector(".pf-v6-c-page__main-container") ?? document.documentElement;
              return { doc: document.documentElement.scrollWidth - document.documentElement.clientWidth, main: main.scrollWidth - main.clientWidth, text: document.body.innerText };
            });
            assert.ok(layout.doc <= 0 && layout.main <= 0, `${view} ${width} ${theme}: no sideways scroll (${layout.doc}, ${layout.main})`);
            assert.doesNotMatch(layout.text, /\{\{|undefined|NaN|\[object/, `${view} ${width} ${theme}: no leftover placeholder`);
            await page.screenshot({ path: join(out, `${view}-${width}-${theme}.png`), fullPage: true });
            if (width !== 820) {
              const scan = await axeAtRest(page);
              scans++;
              assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe on ${view} at ${width} ${theme}`);
            }
          }
          assert.deepEqual(errors, []);
          await context.close();
        }
        console.log(`  ${view}: 3 widths, 2 themes, ${scans} axe scans`);
      });
    }
  }

  // #537, the owner's layout: the header pill, then Clusters, the failing resources and the refusals, each open, and Results by
  // policy last and closed. Each section shows its count; Results by policy shows 25 rows a page with numbered pages, and 25, 50
  // or 100 a page. The fleet has 80 policies, as CRC had on 2026-11-21 (ob1-run31, l5a-policies-1440-light-chrome.png).
  const EIGHTY = () => policyFleetWith(80);
  const SECTIONS = ["Clusters", "Failing, warning and erroring resources", "Refused by cmapi before Git · last 7 days", "Results by policy"];
  const sectionsOf = (page) => panel(page).locator(".pf-v6-c-card").evaluateAll((cards) => cards.map((card) => ({
    title: card.querySelector("h2")?.innerText, count: card.querySelector(".pf-v6-c-card__header .pf-v6-c-badge")?.innerText,
    expanded: card.querySelector(".pf-v6-c-card__header-toggle button")?.getAttribute("aria-expanded") })));
  const policyNames = (page) => page.locator("table[aria-label='Results by policy'] tbody tr td:first-child").allInnerTexts();
  const policyPager = (page) => panel(page).getByRole("navigation", { name: "Results by policy pages" });
  /** The page buttons as they read: "‹", each page ("…" for a gap), "›"; the current page in brackets. */
  const pagesOf = (page) => policyPager(page).evaluate((nav) => [...nav.querySelectorAll("button, span[aria-hidden=true]")].map((el) => {
    const text = el.innerText.trim();
    return el.getAttribute("aria-current") === "page" ? `[${text}]` : text;
  }));
  const policyRange = (page) => polCard(page, "Results by policy").getByText(/^\d+–\d+ of \d+$/).innerText();
  const themes = async (page, each) => {
    for (const theme of ["light", "dark"]) {
      await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
      await each(theme);
    }
  };

  await check("537-O the Policies sections in the owner's order, each with its count, and Results by policy closed until opened, at 390, 820 and 1440 px in each theme", async () => {
    const fleet = EIGHTY();
    for (const width of [390, 820, 1440]) {
      const { context, page, errors } = await fresh({ width, policies: fleet });
      await openPol(page);
      await page.locator("table[aria-label='Refused by cmapi'] tbody tr").first().waitFor();
      await themes(page, async (theme) => {
        const where = `${width} ${theme}`;
        assert.deepEqual(await sectionsOf(page), [
          { title: "Clusters", count: String(fleet.clusters.length), expanded: "true" },
          // #26: Bundle on each cluster, after Clusters and closed, as the mockup puts it; its count is GET /api/v1/policies' clusters.
          { title: "Bundle on each cluster", count: String(api.state.admin.bundle.clusters.length), expanded: "false" },
          { title: SECTIONS[1], count: String(fleet.items.length), expanded: "true" },
          { title: SECTIONS[2], count: String(api.state.rejections.length), expanded: "true" },
          { title: SECTIONS[3], count: String(fleet.policies.length), expanded: "false" }], `${where}: the order, the counts and what is open`);
        // The header pill stays above the sections.
        const [pill, first] = await Promise.all([panel(page).getByText(/ failing · \d+ clusters? off the bundle$/).boundingBox(), polCard(page, "Clusters").boundingBox()]);
        assert.ok(pill.y < first.y, `${where}: the pill is above Clusters`);
        assert.equal(await page.locator("table[aria-label='Results by policy']").count(), 0, `${where}: Results by policy is closed`);
        assert.equal(await panel(page).getByRole("group", { name: "Cluster" }).count(), 0, `${where}: the cluster filter is with Results by policy`);
      });
      await openPolicies(page);
      assert.equal((await sectionsOf(page))[3].expanded, "true");
      assert.equal((await policyNames(page)).length, 25, `${width}: page 1 has 25 rows`);
      assert.equal(await panel(page).getByRole("group", { name: "Cluster" }).count(), 1, `${width}: the cluster filter shows with the list`);
      // Closing a section keeps its count in the header.
      await polToggle(page, "Clusters").click();
      await page.locator("table[aria-label=Clusters]").waitFor({ state: "detached" });
      assert.deepEqual((await sectionsOf(page))[0], { title: "Clusters", count: String(fleet.clusters.length), expanded: "false" });
      assert.equal(await page.locator("table[aria-label=Clusters]").count(), 0);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("537-P Results by policy pages: 25 rows, page 2 is rows 26–50, 50 and 100 a page, page 1 again after a new cluster or page size, and a gap past seven pages", async () => {
    const fleet = EIGHTY(), names = fleet.policies.map((p) => p.name);
    for (const width of [390, 820, 1440]) {
      const { context, page, errors } = await fresh({ width, policies: fleet });
      await openPol(page);
      await openPolicies(page);
      await themes(page, async (theme) => {
        const where = `${width} ${theme}`;
        await policyPager(page).getByRole("button", { name: "Page 1", exact: true }).click();
        await polCard(page, "Results by policy").getByText("1–25 of 80", { exact: true }).waitFor();
        assert.deepEqual(await policyNames(page), names.slice(0, 25), `${where}: page 1`);
        assert.equal(await policyRange(page), "1–25 of 80");
        assert.deepEqual(await pagesOf(page), ["‹", "[1]", "2", "3", "4", "›"]);
        assert.equal(await policyPager(page).getByRole("button", { name: "Previous page" }).getAttribute("aria-disabled"), "true", `${where}: no page before 1`);
        await policyPager(page).getByRole("button", { name: "Page 2", exact: true }).click();
        await polCard(page, "Results by policy").getByText("26–50 of 80", { exact: true }).waitFor();
        assert.deepEqual(await policyNames(page), names.slice(25, 50), `${where}: page 2 is rows 26–50`);
        assert.equal(await policyRange(page), "26–50 of 80");
        assert.deepEqual(await pagesOf(page), ["‹", "1", "[2]", "3", "4", "›"]);
        await policyPager(page).getByRole("button", { name: "Next page" }).click();
        assert.deepEqual(await policyNames(page), names.slice(50, 75), `${where}: Next is page 3`);
        await policyPager(page).getByRole("button", { name: "Page 4", exact: true }).click();
        await polCard(page, "Results by policy").getByText("76–80 of 80", { exact: true }).waitFor();
        assert.deepEqual(await policyNames(page), names.slice(75), `${where}: the last page`);
        assert.equal(await policyRange(page), "76–80 of 80");
        assert.equal(await policyPager(page).getByRole("button", { name: "Next page" }).getAttribute("aria-disabled"), "true", `${where}: no page after the last`);
      });
      // 50 a page starts at page 1, then 100 a page shows all 80 on one page.
      await panel(page).getByRole("group", { name: "Per page" }).getByRole("button", { name: "50", exact: true }).click();
      await polCard(page, "Results by policy").getByText("1–50 of 80", { exact: true }).waitFor();
      assert.equal(await policyRange(page), "1–50 of 80", `${width}: a new page size starts at page 1`);
      assert.deepEqual(await policyNames(page), names.slice(0, 50));
      assert.deepEqual(await pagesOf(page), ["‹", "[1]", "2", "›"]);
      await policyPager(page).getByRole("button", { name: "Page 2", exact: true }).click();
      assert.deepEqual(await policyNames(page), names.slice(50));
      await panel(page).getByRole("group", { name: "Per page" }).getByRole("button", { name: "100", exact: true }).click();
      await polCard(page, "Results by policy").getByText("1–80 of 80", { exact: true }).waitFor();
      assert.deepEqual(await policyNames(page), names, `${width}: 100 a page`);
      assert.deepEqual(await pagesOf(page), ["‹", "[1]", "›"]);
      // A new cluster, from its chip or from the address, starts at page 1.
      await panel(page).getByRole("group", { name: "Per page" }).getByRole("button", { name: "25", exact: true }).click();
      await policyPager(page).getByRole("button", { name: "Page 3", exact: true }).click();
      await panel(page).getByRole("group", { name: "Cluster" }).getByRole("button", { name: "CRC", exact: true }).click();
      await page.waitForFunction(() => location.hash === "#policies?cluster=CRC");
      assert.equal(await policyRange(page), "1–25 of 80", `${width}: a new cluster starts at page 1`);
      assert.deepEqual(await policyNames(page), names.slice(0, 25));
      await policyPager(page).getByRole("button", { name: "Page 2", exact: true }).click();
      await page.evaluate(() => { location.hash = "#policies"; });
      await panel(page).getByRole("group", { name: "Cluster" }).getByRole("button", { name: "All clusters", pressed: true }).waitFor();
      assert.equal(await policyRange(page), "1–25 of 80", `${width}: a cluster changed in the address starts at page 1`);
      assert.deepEqual(errors, []);
      await context.close();
    }
    // Past seven pages, the first and the last page stay, with the current page's neighbours and a gap.
    const { context, page, errors } = await fresh({ policies: policyFleetWith(250) });
    await openPol(page);
    await openPolicies(page);
    assert.deepEqual(await pagesOf(page), ["‹", "[1]", "2", "3", "4", "5", "…", "10", "›"]);
    await policyPager(page).getByRole("button", { name: "Page 5", exact: true }).click();
    await polCard(page, "Results by policy").getByText("101–125 of 250", { exact: true }).waitFor();
    assert.deepEqual(await pagesOf(page), ["‹", "1", "…", "4", "[5]", "6", "…", "10", "›"]);
    await policyPager(page).getByRole("button", { name: "Page 10", exact: true }).click();
    await polCard(page, "Results by policy").getByText("226–250 of 250", { exact: true }).waitFor();
    assert.deepEqual(await pagesOf(page), ["‹", "1", "…", "6", "7", "8", "9", "[10]", "›"]);
    assert.equal(await policyRange(page), "226–250 of 250");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("540-R switching clusters twice resets every time, including a smaller or empty policy list", async () => {
    const { context, page, errors } = await fresh({ policies: EIGHTY() });
    await openPol(page);
    await openPolicies(page);
    for (const via of ["chip", "address"]) {
      const clusterId = via === "chip" ? "CRC" : "OCP_GF6";
      await policyPager(page).getByRole("button", { name: "Page 4", exact: true }).click();
      api.state.policies = policyFleetWith(10);
      if (via === "chip") await panel(page).getByRole("group", { name: "Cluster" }).getByRole("button", { name: clusterId, exact: true }).click();
      else await page.evaluate((id) => { location.hash = `#policies?cluster=${id}`; }, clusterId);
      await polCard(page, "Results by policy").getByText("1–10 of 10", { exact: true }).waitFor();
      assert.equal((await policyNames(page)).length, 10, `${via}: fewer pages than page 4`);
      api.state.policies = EIGHTY();
      // Do not page in CRC: that would overwrite the old cluster and mask the regression.
      if (via === "chip") await panel(page).getByRole("group", { name: "Cluster" }).getByRole("button", { name: "All clusters", exact: true }).click();
      else await page.evaluate(() => { location.hash = "#policies"; });
      await polCard(page, "Results by policy").getByText("1–25 of 80", { exact: true }).waitFor();
      assert.equal(await policyRange(page), "1–25 of 80", `${via}: returning to All clusters also resets`);
    }
    api.state.policies = policyFleetWith(0);
    await page.evaluate(() => { location.hash = "#policies?cluster=OCP_GF10"; });
    await panel(page).getByText("No policy runs in the environments of these clusters.", { exact: true }).waitFor();
    assert.deepEqual(await policyNames(page), []);
    assert.equal(await policyPager(page).count(), 0, "zero policies has an empty state, no phantom page");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("540-S chip wrapping stays scoped to chip strips in Policies and other cards", async () => {
    const { context, page, errors } = await fresh({ policies: EIGHTY() });
    for (const hash of ["#policies", "#quotas"]) {
      await open(page, hash);
      if (hash === "#policies") {
        await page.locator("table[aria-label=Clusters]").waitFor();
        await openPolicies(page);
      }
      await panel(page).locator(".cp-wrap").first().waitFor();
      const wraps = await panel(page).locator(".cp-wrap, .cp-wrap .cp-scroll").evaluateAll((els) => els.map((el) => ({
        chips: el.classList.contains("cp-scroll"), wrap: getComputedStyle(el).overflowWrap
      })));
      assert.ok(wraps.some((w) => w.chips), `${hash}: exercise the shared Choices component`);
      for (const w of wraps) assert.equal(w.wrap, w.chips ? "normal" : "anywhere", `${hash}: text outside chip strips keeps its wrapping`);
    }
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("540-A every disclosure controls a persistent uniquely named region", async () => {
    const { context, page, errors } = await fresh({ policies: EIGHTY() });
    await openPol(page);
    for (const title of SECTIONS) {
      const toggle = polToggle(page, title);
      const targetId = await toggle.getAttribute("aria-controls");
      assert.ok(targetId, `${title}: aria-controls`);
      const target = page.locator(`[id=${JSON.stringify(targetId)}]`);
      assert.equal(await target.count(), 1, `${title}: one persistent target`);
      assert.equal(await target.getAttribute("aria-labelledby"), await toggle.getAttribute("id"));
      for (const key of ["Enter", "Space"]) {
        const wasExpanded = await toggle.getAttribute("aria-expanded") === "true";
        await toggle.focus();
        await page.keyboard.press(key);
        await toggle.and(page.locator(wasExpanded ? "[aria-expanded=false]" : "[aria-expanded=true]")).waitFor();
        const expanded = await toggle.getAttribute("aria-expanded") === "true";
        assert.equal(await target.isVisible(), expanded, `${title}: ${key} synchronizes visibility`);
        assert.equal(await target.count(), 1, `${title}: closing keeps the target`);
      }
    }
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("537-K the section toggles, the page buttons and the page sizes work from the keyboard, and focus stays on the button pressed, at 390, 820 and 1440 px in each theme", async () => {
    const fleet = EIGHTY(), names = fleet.policies.map((p) => p.name);
    for (const width of [390, 820, 1440]) {
      const { context, page, errors } = await fresh({ width, policies: fleet });
      await openPol(page);
      await themes(page, async (theme) => {
        const where = `${width} ${theme}`;
        const toggle = polToggle(page, "Results by policy");
        await toggle.focus();
        await page.keyboard.press("Enter");
        await page.locator("table[aria-label='Results by policy']").waitFor();
        assert.equal(await toggle.getAttribute("aria-expanded"), "true", `${where}: Enter opens`);
        await page.keyboard.press("Space");
        await page.locator("table[aria-label='Results by policy']").waitFor({ state: "detached" });
        assert.equal(await toggle.getAttribute("aria-expanded"), "false", `${where}: Space closes`);
        await page.keyboard.press("Space");
        await page.locator("table[aria-label='Results by policy']").waitFor();
        // Tab moves from the toggle into the list, to its first chip.
        await page.keyboard.press("Tab");
        assert.equal(await page.evaluate(() => document.activeElement?.innerText), "All clusters", `${where}: Tab reaches the cluster filter`);
        const two = policyPager(page).getByRole("button", { name: "Page 2", exact: true });
        await two.focus();
        await page.keyboard.press("Enter");
        await page.waitForFunction(() => document.querySelector("nav[aria-label='Results by policy pages'] [aria-current=page]")?.innerText === "2");
        assert.deepEqual(await policyNames(page), names.slice(25, 50), `${where}: Enter on page 2`);
        assert.equal(await page.evaluate(() => document.activeElement?.getAttribute("aria-label")), "Page 2", `${where}: focus stays on page 2`);
        await page.keyboard.press("Tab");
        await page.keyboard.press("Space");
        assert.deepEqual(await policyNames(page), names.slice(50, 75), `${where}: Tab, then Space on page 3`);
        assert.equal(await page.evaluate(() => document.activeElement?.getAttribute("aria-label")), "Page 3", `${where}: focus stays on page 3`);
        await policyPager(page).getByRole("button", { name: "Previous page" }).focus();
        await page.keyboard.press("Enter");
        await polCard(page, "Results by policy").getByText("26–50 of 80", { exact: true }).waitFor();
        assert.equal(await policyRange(page), "26–50 of 80", `${where}: Enter on Previous`);
        await panel(page).getByRole("group", { name: "Per page" }).getByRole("button", { name: "50", exact: true }).focus();
        await page.keyboard.press("Space");
        await polCard(page, "Results by policy").getByText("1–50 of 80", { exact: true }).waitFor();
        assert.equal(await policyRange(page), "1–50 of 80", `${where}: Space on 50`);
        await panel(page).getByRole("group", { name: "Per page" }).getByRole("button", { name: "25", exact: true }).focus();
        await page.keyboard.press("Enter");
        await polCard(page, "Results by policy").getByText("1–25 of 80", { exact: true }).waitFor();
        assert.equal(await policyRange(page), "1–25 of 80", `${where}: Enter on 25`);
        await toggle.focus();
        await page.keyboard.press("Enter");
        await page.locator("table[aria-label='Results by policy']").waitFor({ state: "detached" });
      });
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  // The committed screenshots are the pull request's evidence, captured once: a run writes them only when asked to (#530).
  const shots537 = process.env.UPDATE_COMMITTED_SCREENSHOTS === "1" ? join(app, "screenshots", "537-policies-paged", "after") : join(out, "537-policies-paged");
  mkdirSync(shots537, { recursive: true });
  // [state, how to reach it, the fleet's policies]: 250 policies are 10 pages; the last has the widest row of page buttons (‹ 1 … 6 7 8 9 10 ›).
  const LAYOUT_537 = [
    ["closed", async () => {}, 80],
    ["open-page-2", async (page) => { await openPolicies(page); await policyPager(page).getByRole("button", { name: "Page 2", exact: true }).click(); }, 80],
    ["open-100", async (page) => { await openPolicies(page, 100); }, 80],
    ["open-page-10-of-10", async (page) => { await openPolicies(page); await policyPager(page).getByRole("button", { name: "Page 10", exact: true }).click(); }, 250]
  ];
  /** The words of the chip labels that break over two lines (#538): each word's range has one line box. A chip may wrap between words. */
  const brokenChips = (page) => panel(page).locator(".pf-v6-c-toggle-group__text").evaluateAll((spans) => spans.flatMap((span) => {
    const walker = document.createTreeWalker(span, NodeFilter.SHOW_TEXT), broken = [];
    while (walker.nextNode()) {
      const node = walker.currentNode;
      for (const word of node.nodeValue.matchAll(/\S+/g)) {
        const range = document.createRange();
        range.setStart(node, word.index);
        range.setEnd(node, word.index + word[0].length);
        if (new Set([...range.getClientRects()].filter((r) => r.width > 0).map((r) => Math.round(r.top))).size > 1) broken.push(word[0]);
      }
    }
    return broken;
  }));
  const outsideCards = (page) => panel(page).locator(".pf-v6-c-card").evaluateAll((cards) => cards.flatMap((card) => {
    const box = card.getBoundingClientRect();
    return [...card.querySelectorAll("*")].filter((el) => !el.closest(".pf-v6-c-scroll-inner-wrapper, .cp-scroll") || el.matches(".pf-v6-c-scroll-inner-wrapper, .cp-scroll"))
      .filter((el) => { const r = el.getBoundingClientRect(); return r.width > 0 && (r.left < box.left - 1 || r.right > box.right + 1); })
      .map((el) => `${card.querySelector("h2")?.innerText}: ${el.localName}.${[...el.classList].join(".")} ${el.getAttribute("aria-label") ?? el.innerText?.slice(0, 20)}`);
  }));
  for (const [state, reach, count] of LAYOUT_537) {
    await check(`537-L the Policies tab at 390, 820 and 1440 px in each theme, and axe at phone and desktop width: ${state}`, async () => {
      let scans = 0;
      const heights = {};
      for (const width of [390, 820, 1440]) {
        const { context, page, errors } = await fresh({ width, policies: policyFleetWith(count) });
        await openPol(page);
        await page.locator("table[aria-label='Refused by cmapi'] tbody tr").first().waitFor();
        await reach(page);
        assert.deepEqual(await brokenChips(page), [], `${state} ${width}: no chip's label breaks inside a word`);
        // The page's main container scrolls, not the document: the window grows to the tallest element, as in 484-L.
        const height = await page.evaluate(() => Math.max(...[...document.querySelectorAll("*")].map((el) => el.scrollHeight)));
        heights[width] = height;
        await page.setViewportSize({ width, height: height + 200 });
        await themes(page, async (theme) => {
          await settle(page);
          assert.equal(await running(page), 0, `${state} ${width} ${theme}: no colour transition still runs when the page is read`);
          const layout = await page.evaluate(() => {
            const main = document.querySelector(".pf-v6-c-page__main-container") ?? document.documentElement;
            return { doc: document.documentElement.scrollWidth - document.documentElement.clientWidth, main: main.scrollWidth - main.clientWidth, text: document.body.innerText };
          });
          assert.ok(layout.doc <= 0 && layout.main <= 0, `${state} ${width} ${theme}: no sideways scroll (${layout.doc}, ${layout.main})`);
          assert.doesNotMatch(layout.text, /\{\{|undefined|NaN|\[object|null/, `${state} ${width} ${theme}: no leftover placeholder`);
          // A card can hide what sticks out of it, which the page's scroll width does not see: nothing in a section reaches past its
          // card, but in a table's or a chip strip's own scroll area.
          assert.deepEqual(await outsideCards(page), [], `${state} ${width} ${theme}: everything stays inside its card`);
          // As 484-L: 1440 and 390 are the evidence, 820 goes to test-output.
          await page.screenshot({ path: join(width === 820 ? out : shots537, width === 820 ? `537-${state}-${width}-${theme}.png` : `${state}-${width}-${theme}.png`), fullPage: true });
          if (width !== 820) {
            const scan = await axeAtRest(page);
            scans++;
            assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe on ${state} at ${width} ${theme}`);
          }
        });
        assert.deepEqual(errors, []);
        await context.close();
      }
      console.log(`  ${state}: 3 widths, 2 themes, ${scans} axe scans; the tab's height ${JSON.stringify(heights)} px`);
    });
  }

  // Portal slice 4, the Capacity part (#302). The fleet is CRC as the arbitration says it must show, a second dev cluster, and a
  // cluster in each other state of the API. Each expectation is written from the mockup's forms (CAPACITY, the capacity view of
  // renderVals) and the API's contract, not from the page's code.
  const GIB = 2 ** 30;
  const tenth = (x) => String(Math.round(x * 10) / 10);
  const coresOf = (m) => `${tenth(m / 1000)} ${tenth(m / 1000) === "1" ? "core" : "cores"}`;
  const giOf = (b) => `${tenth(b / GIB)} Gi`;
  const amountOf = (r, v) => (r === "cpu" ? coresOf(v) : giOf(v));
  const roomOf = (r, v) => (v === null ? "—" : v < 0 ? `over by ${amountOf(r, -v)}` : amountOf(r, v));
  const pctOf = (x) => `${Math.round(x * 100)}%`;
  const hhmm = (iso) => iso.slice(11, 16);
  const boundOf = (b) => (b === null ? "—" : b === "both" ? "cpu and memory" : b);
  const CAP_WORD = { ok: (c) => (c.status === "ok" ? "ok" : `${c.status} · ${c.boundBy}`), loading: () => "loading", "not-imported": () => "not imported", unreachable: (c) => `unreachable since ${hhmm(c.asOf)}`,
    forbidden: () => "no access to the quotas", "no-size": () => "no size", stale: (c) => `stale since ${hhmm(c.asOf)}` };
  const CAP_TONE = { ok: "success", warn: "warning", critical: "danger", over: "danger" };
  // The Snapshot column (#21): the newest complete snapshot's minute, or why placement cannot use it.
  const SNAP_WORD = { ok: (s) => hhmm(s.takenAt), stale: (s) => `stale ${hhmm(s.takenAt)}`, incomplete: () => "incomplete", none: () => "none yet" };
  const sizeOf = (r, f, basis) => {
    const simulated = f.simulated === null ? null : `simulated ${amountOf(r, f.simulated)}`, nodes = f.allocatable === null ? null : `nodes ${amountOf(r, f.allocatable)}`;
    return (basis === "allocatable" ? [nodes, simulated] : [simulated, nodes]).filter(Boolean).join(" · ");
  };
  const meterOf = (r, f, basis) => [f.commitment === null ? "—" : pctOf(f.commitment), sizeOf(r, f, basis)].filter(Boolean).join(" ");
  const expectedCap = (c) => [c.clusterId, c.env, c.zones?.length ? c.zones.join(" · ") : "—", meterOf("cpu", c.cpu, c.basis), meterOf("memory", c.memory, c.basis),
    c.cpu.headroom === null && c.memory.headroom === null ? "—" : `${roomOf("cpu", c.cpu.headroom)} · ${roomOf("memory", c.memory.headroom)}`,
    boundOf(c.boundBy), SNAP_WORD[c.snapshot.state](c.snapshot), CAP_WORD[c.state](c)];
  const LEFT_OUT = { stale: (e) => `stale since ${hhmm(e.asOf)}`, forbidden: () => "no access to the quotas", "no-size": () => "no size", "not-imported": () => "not imported" };
  const expectedGroup = (g) => {
    const coverage = Number.isInteger(g.coverage * 10) ? g.coverage.toFixed(1) : g.coverage.toFixed(2);
    const left = g.excluded.map((e) => (e.reason === "not-writable" ? `${e.clusterId} placement off` : `${e.clusterId} left out: ${(LEFT_OUT[e.reason] ?? (() => e.reason))(e)}`));
    const status = g.status === null ? "—" : g.status === "ok" ? "ok" : `${g.status} · ${g.statusCounts[g.status]} of ${g.included}`;
    const stat = (r) => (g[r] ? [pctOf(g[r].commitment), `quota headroom ${amountOf(r, g[r].headroom)}`] : ["—", "quota headroom —"]);
    const largest = g.cpu ? [`${coresOf(g.cpu.largestPlacement.value)} · ${giOf(g.memory.largestPlacement.value)}`, g.cpu.largestPlacement.clusterId === g.memory.largestPlacement.clusterId
      ? `on ${g.cpu.largestPlacement.clusterId}` : `cpu on ${g.cpu.largestPlacement.clusterId} · memory on ${g.memory.largestPlacement.clusterId}`] : ["—", ""];
    const why = g.cpu ? (g.boundBy === "memory" ? `memory ${pctOf(g.memory.commitment)} vs cpu ${pctOf(g.cpu.commitment)} committed` : `cpu ${pctOf(g.cpu.commitment)} vs memory ${pctOf(g.memory.commitment)} committed`) : "";
    return { name: g.name, status, meta: [`${g.included} of ${g.matching} cluster${g.matching === 1 ? "" : "s"}`, `coverage ${coverage}`, ...left].join(" · "),
      stats: [["CPU commitment", ...stat("cpu")], ["Memory commitment", ...stat("memory")], ["Largest placement", ...largest], ["Bound by", boundOf(g.boundBy), why]] };
  };
  const capCalls = () => calls("/api/v1/capacity");
  const openCap = async (page, hash = "#capacity") => {
    await open(page, hash);
    await page.locator("table[aria-label=Clusters] tbody tr").first().waitFor();
  };
  const capCard = (page, title) => panel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: title, exact: true }) });
  /** Each group card as the page shows it: its name, the pill, the meta line and the four stats, each [term, value, note]. */
  const groupCards = (page) => panel(page).locator(".pf-v6-l-gallery > .pf-v6-c-card").evaluateAll((cards) => cards.map((card) => {
    const text = (el) => (el?.innerText ?? "").replace(/\s+/g, " ").trim();
    return { name: text(card.querySelector(".pf-v6-c-card__title")), status: text(card.querySelector(".pf-v6-c-label")),
      meta: text(card.querySelector(".pf-v6-c-card__body small")),
      stats: [...card.querySelectorAll(".pf-v6-c-description-list__group")].map((g) => [text(g.querySelector("dt")), text(g.querySelector("dd b")), text(g.querySelector("dd small"))]) };
  }));
  /** Each cluster's two meters: null when it draws none, else what a screen reader gets and the bar's tone. */
  const meters = (page) => page.locator("table[aria-label=Clusters] tbody tr").evaluateAll((trs) => trs.map((tr) => [3, 4].map((i) => {
    const bar = tr.children[i].querySelector("[role=progressbar]");
    if (!bar) return null;
    return { now: bar.getAttribute("aria-valuenow"), text: bar.getAttribute("aria-valuetext"), tone: bar.closest(".pf-v6-c-progress").className.match(/pf-m-(danger|warning)/)?.[1] ?? "" };
  })));
  const expectedMeters = (c) => ["cpu", "memory"].map((r) => (c[r].commitment === null ? null
    : { now: String(Math.min(100, Math.round(c[r].commitment * 100))), text: pctOf(c[r].commitment), tone: { ok: "", warn: "warning", critical: "danger", over: "danger" }[c[r].status] }));
  const capFoot = (page) => `${page.targets.map((t) => `${t.env}: overcommit cpu ${t.overcommit.cpu.toFixed(2).replace(/0$/, "")}, memory ${t.overcommit.memory.toFixed(2).replace(/0$/, "")}${t.overcommitDefault ? " (not in capacity.yaml)" : ""}; commitment warns at ${Math.round(t.commitment.warn * 100)}%, critical at ${Math.round(t.commitment.critical * 100)}%`).join(" · ")}. Each resource is judged on its own; a cluster takes the worse status. Memory cannot be throttled, so its overcommit stays tighter.`;

  await check("23 Capacity: the group cards and the Clusters table of GET /api/v1/capacity cell by cell; unknown is —, never 0 or a bar; over 100 % fills the bar and says its figure; the footnote from the API's targets", async () => {
    const fleet = capacityFleet();
    const { context, page, errors } = await fresh({ capacity: fleet });
    await openCap(page);
    assert.deepEqual(await tableRows(page, "Clusters"), fleet.clusters.map(expectedCap));
    assert.deepEqual(await meters(page), fleet.clusters.map(expectedMeters), "a null draws no meter (no aria-valuenow); over 100 % is a full danger bar with its own figure");
    const tones = await page.locator("table[aria-label=Clusters] tbody tr").evaluateAll((trs) => trs.map((tr) => tr.lastElementChild.querySelector(".pf-v6-c-label").className.match(/pf-m-(success|warning|danger|info)/)?.[1] ?? "grey"));
    assert.deepEqual(tones, fleet.clusters.map((c) => (c.state === "ok" ? CAP_TONE[c.status] : { loading: "info", "no-size": "info", "not-imported": "info", stale: "danger", unreachable: "danger", forbidden: "danger" }[c.state])));
    // CRC as the arbitration says: 56 % of 128 cores and 45 % of 320 Gi against its simulated size, the nodes' 7.8 cores and 19.1 Gi beside them.
    assert.deepEqual((await tableRows(page, "Clusters"))[0].slice(2, 6), ["—", "56% simulated 64 cores · nodes 7.8 cores", "45% simulated 256 Gi · nodes 19.1 Gi", "56 cores · 176 Gi"]);
    assert.deepEqual(await groupCards(page), fleet.groups.map(expectedGroup));
    const dev = fleet.groups.find((g) => g.name === "us-central · dev");
    assert.deepEqual(expectedGroup(dev).stats[2], ["Largest placement", "56 cores · 380 Gi", "cpu on CRC · memory on OCP_GF15"], "each resource's own cluster");
    await panel(page).getByText(capFoot(fleet), { exact: true }).waitFor();
    assert.match(capFoot(fleet), /^dev: overcommit cpu 2\.0, memory 1\.25; .* · rnd: overcommit cpu 1\.5, memory 1\.1;/, "the API's targets, not the mockup's constants");
    for (const c of fleet.clusters.filter((x) => x.stateDetail)) await panel(page).getByText(`${c.clusterId}: ${c.stateDetail}.`, { exact: true }).waitFor();
    await panel(page).getByText("OCP_GF14: writes are off in clusters.yaml, so it takes no placement and is left out of its group.", { exact: true }).waitFor();
    await panel(page).getByText("2 clusters of environments where your roles do not read capacity are not shown.", { exact: true }).waitFor();
    await panel(page).getByText(`OCP_GF14 nodes: ${fleet.clusters.find((c) => c.clusterId === "OCP_GF14").nodesDetail}.`, { exact: true }).waitFor();
    // A cluster that is not connected has one detail for its quotas and its nodes (#404): said once, not twice.
    for (const id of ["OCP_GF9", "OCP_GF13"]) assert.equal(await panel(page).getByText(new RegExp(`^${id} nodes:`)).count(), 0, id);
    const text = await panel(page).innerText();
    assert.doesNotMatch(text, /\b0%|\d G\b|\bGB\b/, "no 0 % for what is not known, and memory in Gi only");
    assert.deepEqual(capCalls().map((c) => c.query), [{}], "one call, with the API's default groupBy");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("24 Capacity states: loading, empty, a 403 with no action, a 5xx with Try again, no tab without capacity:read, and a read again on focus that the browser's cache answers with the API's 304", async () => {
    {
      const { context, page, errors } = await fresh();
      api.state.delayMs = 400;
      await page.goto(`${portal.page}#capacity`);
      await page.getByRole("status").filter({ hasText: "Loading capacity…" }).waitFor();
      await page.locator("table[aria-label=Clusters] tbody tr").first().waitFor();
      api.state.delayMs = 0;
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh({ mode: "empty" });
      await open(page, "#capacity");
      await panel(page).getByText("No cluster of your environments is known to this instance.").waitFor();
      assert.equal(await panel(page).locator(".pf-v6-l-gallery").count(), 0, "no group card with no cluster");
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh();
      expectedStatus = [403];
      api.state.answers.push({ route: "GET /api/v1/capacity", status: 403, body: { type: "https://cmapi.ephico2real.com/problems/forbidden", title: "forbidden", status: 403, code: "forbidden", detail: "Missing permission capacity:read: no role in your token grants it (roles: ['cmapi-none'])" } });
      await open(page, "#capacity");
      await panel(page).getByRole("heading", { name: "You do not have permission to see capacity." }).waitFor();
      assert.match(await panel(page).innerText(), /Missing permission capacity:read/);
      assert.equal(await panel(page).getByRole("button", { name: "Try again" }).count(), 0, "a 403 offers no action");
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      const { context, page, errors } = await fresh();
      expectedStatus = [500];
      api.state.answers.push({ route: "GET /api/v1/capacity", status: 500, body: { type: "https://cmapi.ephico2real.com/problems/internal-error", title: "internal-error", status: 500, code: "internal-error", detail: "The watch cache did not answer." } });
      await open(page, "#capacity");
      const alert = panel(page).locator(".pf-v6-c-alert").filter({ hasText: "Capacity did not load." });
      await alert.waitFor();
      assert.match(await alert.innerText(), /The watch cache did not answer\./);
      await alert.getByRole("button", { name: "Try again" }).click();
      await page.locator("table[aria-label=Clusters] tbody tr").first().waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // The approval relay holds requests:read only: no Capacity tab, and its address shows the first tab it has.
      const { context, page, errors } = await fresh({ user: "relay" });
      await open(page, "#capacity");
      assert.deepEqual(await tabNames(page), ["Workflow", "Requests"]);
      assert.equal(await page.getByRole("tab", { selected: true }).innerText(), "Workflow");
      assert.equal(capCalls().length, 0, "no call that the person may not make");
      assert.deepEqual(errors, []);
      await context.close();
    }
    {
      // Read again on focus: the browser's cache sends If-None-Match with the API's strong ETag, the API answers 304, and the page
      // keeps its figures. A change on the API is a new tag and new figures.
      const fleet = capacityFleet();
      const { context, page, errors } = await fresh({ capacity: fleet });
      await openCap(page);
      const focus = () => page.evaluate(() => { window.dispatchEvent(new Event("visibilitychange")); window.dispatchEvent(new Event("focus")); });
      await focus();
      await page.waitForFunction(() => true);
      await new Promise((resolve) => { const t = setInterval(() => { if (capCalls().length >= 2) { clearInterval(t); resolve(); } }, 50); setTimeout(() => { clearInterval(t); resolve(); }, 5000); });
      const [first, second] = capCalls();
      assert.ok(second, `a read on focus: the calls were ${JSON.stringify(capCalls())}`);
      assert.equal(first.ifNoneMatch, null);
      assert.match(second.ifNoneMatch ?? "", /^"[0-9a-f]{32}"$/, "the browser revalidates with the API's tag");
      assert.equal(api.state.notModified, 1, "the API answered 304");
      assert.deepEqual(await tableRows(page, "Clusters"), fleet.clusters.map(expectedCap), "a 304 keeps the figures");
      api.state.capacity = { ...fleet, clusters: fleet.clusters.map((c) => (c.clusterId === "CRC" ? { ...c, state: "stale", stateDetail: "the ResourceQuota watch is stale: no good read for over 1800s" } : c)) };
      await focus();
      await panel(page).getByText("stale since 09:14", { exact: true }).waitFor();
      assert.equal(api.state.notModified, 1, "a changed answer is a 200");
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("6 the Capacity tab says what the mockup says, and adds only what is listed", async () => {
    const fleet = capacityFleet();
    const { context, page, errors } = await fresh({ capacity: fleet });
    await openCap(page);
    assert.deepEqual(await panel(page).getByRole("heading", { level: 1 }).allInnerTexts(), ["Capacity"], "the mockup's heading");
    const shown = await shownText(page, null, "#cx-history, #cx-check, #cx-reports, #cx-analysis");
    await context.close();
    // The mockup's lede says the figures are the snapshots'; the commitment is live from the watch, and the snapshot is beside
    // it (#21). Its pill's sample time is the API's newest snapshot.
    const MOCKUP_ONLY = ["Cluster capacity from the latest complete snapshots, grouped by clusters.yaml metadata. CPU and memory are measured, committed and checked separately; a cluster is as full as its fuller resource. Headroom never crosses cluster boundaries, so the largest single placement is shown beside the total.",
      "snapshot 17:00 · every 30 min"];
    const fromMockup = mockupBlock("isCapacity", "isKpis", CAPACITY_ROUND).filter((t) => !MOCKUP_ONLY.includes(t));
    const data = fleet.clusters.flatMap((c) => [c.clusterId, c.env, ...(c.zones ?? []), c.stateDetail && `${c.clusterId}: ${c.stateDetail}.`, c.nodesDetail && `${c.clusterId} nodes: ${c.nodesDetail}.`])
      .concat(fleet.groups.map((g) => g.name)).filter(Boolean);
    // The mockup's logic builds these (the capacity view of renderVals and CAPACITY).
    const FROM_LOGIC = [/^\d+%$/, /^—$/, "ok", "cpu", "memory", "cpu and memory", /^(warn|critical) · (cpu|memory|both)$/, /^\d+(\.\d)? cores? · \d+(\.\d)? Gi$/, /^\d{2}:\d{2}$/,
      /^(ok|warn|critical|over)( · \d+ of \d+)?$/, /^quota headroom \d+(\.\d)? (cores?|Gi)$/, /^on [A-Z0-9_]+$/, /^(cpu|memory) \d+% vs (cpu|memory) \d+% committed$/,
      /^\d+ of \d+ clusters?( · .*)?$/, /^[a-z]+ overcommit: CPU [\d.]+, memory [\d.]+\.( Sized by .*)?$/, capFoot(fleet)];
    // The portal's own words, each in MOCKUP-CONTRACT.md.
    const ADDED = [/^(snapshot \d{2}:\d{2}|no snapshot yet) · every \d+ min$/, "none yet", "incomplete", /^stale \d{2}:\d{2}$/,
      /^[A-Z][A-Z0-9_]+ snapshot: .+; placement leaves it out\.$/,
      "Cluster capacity from each cluster's watch of its quotas and nodes and its latest complete snapshot, grouped by clusters.yaml metadata. CPU and memory are committed and checked separately; a cluster is as full as its fuller resource. Headroom never crosses cluster boundaries, so the largest single placement is shown beside the total.",
      /^(simulated|nodes) \d+(\.\d)? (cores?|Gi)( · (simulated|nodes) \d+(\.\d)? (cores?|Gi))?$/, /^over by \d+(\.\d)? (cores?|Gi) · over by \d+(\.\d)? (cores?|Gi)$/, /^(over by )?\d+(\.\d)? cores? · (over by )?\d+(\.\d)? Gi$/,
      /^over · (cpu|memory|both)$/, /^(stale|unreachable) since \d{2}:\d{2}$/, "loading", "not imported", "no access to the quotas", "no size", "quota headroom —", /^cpu on [A-Z0-9_]+ · memory on [A-Z0-9_]+$/,
      "OCP_GF14: writes are off in clusters.yaml, so it takes no placement and is left out of its group.",
      /^\d+ clusters? of environments where your roles do not read capacity (is|are) not shown\.$/,
      /^Committed is the hard requests of the ResourceQuotas that cmapi manages on the nonprod instance, per namespace its smallest unscoped one, against the size × overcommit, live from each cluster's watch\. Pods of other namespaces are not subtracted\. The worker stores a snapshot of each cluster every \d+ minutes; placement leaves out a cluster whose newest complete one is over \d+ minutes old\. Not measured: [a-zA-Z, ]+\.$/,
      "Clusters", "nonprod", "dev", "rnd", "us-central", "eu-west",
      // Each meter's accessible name: the demo tab's, from the mockup's column headings.
      /^[A-Z][A-Z0-9_]+ (CPU|memory) commitment$/];
    const strings = [...data, ...FROM_LOGIC, ...ADDED].filter((k) => typeof k === "string");
    const patterns = [...FROM_LOGIC, ...ADDED].filter((k) => k instanceof RegExp);
    const counted = compare("Capacity", fromMockup, shown, [...strings, ...LIBRARY], patterns);
    console.log(`  strings of the mockup compared on the Capacity tab: ${counted}`);
    assert.deepEqual(errors, []);
  });

  await check("7 the Capacity tab at 390, 820 and 1440 px in each theme, and axe at phone and desktop width", async () => {
    // The fleet of every state, and CRC alone: what the arbitration says CRC must show.
    const crcOnly = () => {
      const fleet = capacityFleet(), clusters = fleet.clusters.filter((c) => c.clusterId === "CRC");
      return { ...fleet, targets: fleet.targets.filter((t) => t.env === "dev"), clusters, groups: capacityGroups(clusters) };
    };
    const VIEWS = [["capacity", capacityFleet], ["capacity-crc", crcOnly]];
    let scans = 0;
    for (const [view, fleetOf] of VIEWS) {
      for (const width of [390, 820, 1440]) {
        const { context, page, errors } = await fresh({ width, capacity: fleetOf() });
        await openCap(page);
        for (const theme of ["light", "dark"]) {
          await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
          await settle(page);
          assert.equal(await running(page), 0, `${view} ${width} ${theme}: no colour transition still runs when the page is read`);
          const layout = await page.evaluate(() => {
            const main = document.querySelector(".pf-v6-c-page__main-container") ?? document.documentElement;
            return { doc: document.documentElement.scrollWidth - document.documentElement.clientWidth, main: main.scrollWidth - main.clientWidth, text: document.body.innerText };
          });
          assert.ok(layout.doc <= 0 && layout.main <= 0, `${view} ${width} ${theme}: no sideways scroll (${layout.doc}, ${layout.main})`);
          assert.doesNotMatch(layout.text, /\{\{|undefined|NaN|\[object/, `${view} ${width} ${theme}: no leftover placeholder`);
          // The page scrolls an inner container, not the document: the viewport grows to the tallest scroller for the picture, then
          // goes back.
          const tall = await page.evaluate(() => Math.max(...[...document.querySelectorAll("html, body, .pf-v6-c-page, .pf-v6-c-page *")].map((el) => el.scrollHeight)));
          await page.setViewportSize({ width, height: Math.max(1000, tall + 140) });
          await page.screenshot({ path: join(out, `${view}-${width}-${theme}.png`), fullPage: true });
          await page.setViewportSize({ width, height: 1000 });
          if (width !== 820) {
            const scan = await axeAtRest(page);
            scans++;
            assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe on ${view} at ${width} ${theme}`);
          }
        }
        assert.deepEqual(errors, []);
        await context.close();
      }
    }
    console.log(`  ${VIEWS.length} views, 3 widths, 2 themes, ${scans} axe scans`);
  });

  // #484, the Namespaces tab (design of #481, section 6, T1 to T9; mockup docs/reviews/2026-11-20-epic-481-metadata-patch/
  // mockup-namespaces-tab.html). The instance has the keys of KEYS_479 and the mockup's namespaces (namespacesOfMockup), on
  // CRC (dev) and KIND_CMAPI_TEST (rnd). Each expectation is written from the design, the mockup and the API's answer.
  const NS_CLUSTERS = [SAMPLES.operations.core_clusters.response.body.items[0], RND_CLUSTER];
  const nsFresh = (options = {}) => fresh({ metadataKeys: KEYS_479, namespaces: namespacesOfMockup(), clusters: NS_CLUSTERS, ...options });
  const nsRecord = (name) => api.state.namespaces.find((r) => r.name === name);
  const clusterBox = (page) => page.getByLabel("Cluster", { exact: true });
  const lookupBox = (page) => page.getByRole("combobox", { name: "Namespace", exact: true });
  const nsOptions = (page) => page.locator("#nsx-list [role=option]:not(:disabled)");
  const nsTable = (page, ns) => panel(page).locator(`table[aria-label="Labels and annotations of ${ns}"]`);
  /** The row of one key, by the "label <key>" line under its title. */
  const keyRow = (page, ns, kind, key) => nsTable(page, ns).locator("tbody tr").filter({ has: page.getByText(`${kind} ${key}`, { exact: true }) });
  const cells = (row) => row.locator("td").evaluateAll((tds) => tds.map((td) => td.innerText.replace(/\s+/g, " ").trim()));
  const strip = (page) => panel(page).locator(".pf-v6-c-alert").first();
  const nsStatus = async (page) => (await page.locator("#nsx-status").innerText()).replace(/\s+/g, " ");
  const nsCheck = (page) => panel(page).getByRole("button", { name: "Check (dry run)" });
  const nsSubmit = (page) => panel(page).getByRole("button", { name: "Submit request" });
  // The tab's change is labels and annotations only, so it is the PATCH of the namespace's metadata (#930).
  const nsPatches = (ns = "abc-payments-dev") => api.state.seen.filter((c) => c.method === "PATCH" && c.path === `/api/v1/clusters/CRC/namespaces/${ns}/metadata`);
  const nsDryRuns = (ns) => nsPatches(ns).filter((c) => c.query.dryRun === "true");
  const detailReads = (ns = "abc-payments-dev") => api.state.seen.filter((c) => c.method === "GET" && c.path === `/api/v1/clusters/CRC/namespaces/${ns}`);
  /** Opens one namespace from the address, as a shared link does, and waits for its table. */
  async function openNamespace(page, ns = "abc-payments-dev", cluster = "CRC") {
    await open(page, `#namespaces?cluster=${cluster}&ns=${ns}`);
    await nsTable(page, ns).waitFor();
  }
  /** The change of the design's example (section 4.1): the critical level to 2, the cost code removed, a runbook added. */
  async function draftExample(page) {
    await page.getByLabel("Critical level (required)").selectOption("2");
    await panel(page).getByRole("button", { name: "Remove Cost center" }).click();
    const toggle = panel(page).getByRole("button", { name: /^Add labels and annotations \(optional\)/ });
    if (await toggle.getAttribute("aria-expanded") === "false") await toggle.click();
    await panel(page).getByRole("button", { name: "+ Add annotation" }).click();
    await page.getByLabel("Key of additional annotation 1").fill("runbook.company.net/url");
    await page.getByLabel("Value of additional annotation 1").fill("https://wiki.company.net/abc/runbook");
    await page.getByLabel("Justification (required)").fill("Raise the critical level, retire the cost code and add the on-call runbook.");
  }
  const nsPassed = (page) => panel(page).locator("#nsx-status .pf-v6-c-alert").filter({ hasText: "The check passed (dry run, 200)" });
  /** Runs one check at 390, 820 and 1440 px, in each theme, on a fresh profile. */
  async function atEachNsView(run, options = {}) {
    for (const width of [390, 820, 1440]) {
      for (const theme of ["light", "dark"]) {
        const { context, page, errors } = await nsFresh({ width, ...options });
        try {
          await page.addInitScript((dark) => { if (dark) addEventListener("DOMContentLoaded", () => document.documentElement.classList.add("pf-v6-theme-dark")); }, theme === "dark");
          await run(page, `${width} ${theme}`);
          assert.deepEqual(errors, [], `${width} ${theme}`);
        } catch (error) {
          throw Object.assign(new Error(`${width} ${theme}: ${error.message}`, { cause: error }), { stack: `${width} ${theme}: ${error.stack}` });
        } finally { await context.close(); }
      }
    }
  }

  await check("484-T1 cluster first: every cluster, its mnemonic chips with counts, and a lookup of 2+ letters 250 ms after the last key; a first word that is a mnemonic turns its chip on", async () => {
    await atEachNsView(async (page) => {
      await open(page, "#namespaces");
      assert.deepEqual(await clusterBox(page).locator("option").allInnerTexts(), ["Choose a cluster…", "CRC (dev)", "KIND_CMAPI_TEST (rnd)"], "every cluster that GET /api/v1/clusters lists");
      assert.equal(await lookupBox(page).isDisabled(), true, "the lookup waits for a cluster");
      await panel(page).getByText("Choose a cluster and a namespace to see it.").waitFor();
      await clusterBox(page).selectOption("CRC");
      await panel(page).getByText("7 managed namespaces in CRC. Type 2+ letters, or start with a mnemonic.").waitFor();
      assert.deepEqual(await chips(page, "Mnemonic"), ["All 7", "abc 4", "xyz 2", "lmn 1"], "the cluster's facets, most first");
      assert.deepEqual(api.state.seen.filter((c) => c.path === "/api/v1/clusters/CRC/namespaces").map((c) => c.query), [{ limit: "10" }]);
      const box = lookupBox(page);
      await box.pressSequentially("a");
      await page.waitForTimeout(400);
      assert.equal(api.state.seen.filter((c) => c.path === "/api/v1/clusters/CRC/namespaces").length, 1, "one letter asks nothing");
      await box.pressSequentially("bc pay");
      await page.waitForFunction(() => document.querySelectorAll("#nsx-list [role=option]:not(:disabled)").length === 2);
      assert.deepEqual(api.state.seen.filter((c) => c.path === "/api/v1/clusters/CRC/namespaces").slice(1).map((c) => c.query), [{ q: "pay", mnemonic: "abc", limit: "10" }],
        "one call for the text when the typing stopped: the first word is abc's chip, the rest is q");
      assert.deepEqual(await chips(page, "Mnemonic").then((c) => c.length), 4);
      // The Mnemonic chips' own group: a requester also sees the Managed | Adopt choice, a toggle group too (#739, self-service).
      assert.equal(await panel(page).getByRole("group", { name: "Mnemonic" }).locator(".pf-v6-c-toggle-group__button.pf-m-selected").innerText(), "abc 4", "abc's chip turned on by itself");
      assert.deepEqual((await nsOptions(page).allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim()),
        ["abc-paylater-dev team billing · pending req-20261120-0011", "abc-payments-dev team payments · unknown"], "team and state; the list reads no Git, so a state is pending or unknown");
      await page.getByText("2 of 2 in CRC · Mnemonic abc · ↑↓ Enter").waitFor();
      assert.deepEqual(await hiddenOptions(page, "#nsx-list"), [], "every option is on the screen, not clipped by the card (#535)");
      // Typed text is not a target: Enter with no option chosen opens nothing.
      await box.fill("abc-payments-dev");
      await page.waitForTimeout(400);
      await box.press("Enter");
      assert.equal(await nsTable(page, "abc-payments-dev").count(), 0);
      assert.equal(new URL(page.url()).hash, "#namespaces?cluster=CRC");
      // A chip filters the lookup; All takes it off.
      await box.fill("");
      await panel(page).getByRole("button", { name: "xyz 2" }).click();
      await box.fill("pa");
      await page.waitForFunction(() => document.querySelectorAll("#nsx-list [role=option]:not(:disabled)").length === 1);
      const asked = api.state.seen.filter((c) => c.path === "/api/v1/clusters/CRC/namespaces").map((c) => c.query);
      assert.deepEqual(asked.at(-1), { q: "pa", mnemonic: "xyz", limit: "10" }, JSON.stringify(asked));
      await nsOptions(page).first().click();
      await nsTable(page, "xyz-payments-dev").waitFor();
      assert.equal(new URL(page.url()).hash, "#namespaces?cluster=CRC&ns=xyz-payments-dev", "the address names the namespace");
      await panel(page).getByRole("button", { name: "xyz-payments-dev", exact: true }).waitFor();
      assert.match(await panel(page).getByText(/^Recent in CRC:/).innerText(), /^Recent in CRC:$/, "the recent list of this browser");
    });
  });

  await check("484-T1 the debounce starts again on the last letter and fires at 250 ms", async () => {
    await atEachNsView(async (page) => {
      await page.clock.install();
      await open(page, "#namespaces?cluster=CRC");
      await panel(page).getByText(/^7 managed namespaces in CRC/).waitFor();
      await page.clock.pauseAt(new Date(Date.now() + 60000));
      const searched = () => api.state.seen.filter((c) => c.query.q);
      await lookupBox(page).fill("le");
      await page.clock.runFor(200);
      await lookupBox(page).fill("led");
      await page.clock.runFor(249);
      assert.equal(searched().length, 0);
      const received = page.waitForRequest((r) => new URL(r.url()).searchParams.get("q") === "led");
      await page.clock.runFor(1);
      await received;
    });
  });

  await check("484-T1 only the latest answer is shown, and a new cluster starts a new lookup", async () => {
    await atEachNsView(async (page) => {
      await open(page, "#namespaces?cluster=CRC");
      await panel(page).getByText(/^7 managed namespaces in CRC/).waitFor();
      const held = Promise.withResolvers(), received = Promise.withResolvers();
      api.state.hold = { match: (c) => c.path === "/api/v1/clusters/CRC/namespaces" && c.query.q === "ledger" && (received.resolve(), true), until: held.promise };
      try {
        await lookupBox(page).fill("ledger");
        await received.promise;
        await lookupBox(page).fill("orders");
        await page.waitForFunction(() => document.querySelector("#nsx-list [role=option]:not(:disabled)")?.innerText.startsWith("xyz-orders-dev"));
      } finally {
        api.state.hold = null;
        held.resolve();
      }
      await page.waitForTimeout(300);
      assert.deepEqual((await nsOptions(page).allInnerTexts()).map((t) => t.split("\n")[0]), ["xyz-orders-dev"], "the late answer for ledger never shows");
      await clusterBox(page).selectOption("KIND_CMAPI_TEST");
      await panel(page).getByText(/^3 managed namespaces in KIND_CMAPI_TEST/).waitFor();
      assert.equal(await lookupBox(page).inputValue(), "");
      assert.deepEqual(await chips(page, "Mnemonic"), ["All 3", "abc 2", "qrs 1"]);
    });
  });

  await check("484-T2 loading a namespace reads its Git, live state and sync, and the rules' x-cmapi-edit: fixed keys locked with their reason, sensitive keys marked", async () => {
    await atEachNsView(async (page) => {
      await openNamespace(page);
      assert.equal(detailReads().length, 1, "GET .../namespaces/abc-payments-dev");
      assert.ok(api.state.seen.some((c) => c.path === "/api/v1/metadata-keys"), "GET /api/v1/metadata-keys");
      for (const [kind, key, title, git, reason] of [["label", "name", "Name", "abc-payments-dev", "Copied from the namespace name."],
        // A fixed key that the file does not declare and Git holds (a system key): locked, with the read's reason.
        ["label", "cmapi.net/managed", "cmapi.net/managed", "true", "Managed by cmapi."],
        ["label", "company.net/app-environment", "App environment", "dev", "Copied from the cluster's environment."],
        ["label", "company.net/mnemonic", "Mnemonic", "abc", "Part of the namespace's fixed name."],
        // This annotation has no title in the configuration: the key names it, as on the New namespace form.
        ["annotation", "company.net/app-environment", "company.net/app-environment", "dev", "Copied from the cluster's environment."],
        ["annotation", "cmapi.net/expires-at", "Expires", "2026-12-15", "Change it with Extend, Set expiry or Make permanent."]]) {
        const row = keyRow(page, "abc-payments-dev", kind, key);
        const [k, g, , change] = await cells(row);
        assert.equal(k, `${title} fixed ${kind} ${key}`, `${key}: locked, marked fixed`);
        assert.equal(g, git, `${key}: what Git holds`);
        assert.equal(change, reason, `${key}: the reason of x-cmapi-edit`);
        assert.equal(await row.locator("input, select").count(), 0, `${key}: nothing to type in`);
      }
      for (const [key, title] of [["company.net/cl", "Critical level (required)"], ["cmapi.net/team", "Team (required)"]]) {
        assert.equal((await cells(keyRow(page, "abc-payments-dev", "label", key)))[0], `${title} sensitive label ${key}`, `${key} is sensitive`);
      }
      assert.equal((await cells(keyRow(page, "abc-payments-dev", "label", "company.net/lob")))[0], "Line of business (required) label company.net/lob");
      assert.equal(await page.getByLabel("Critical level (required)").inputValue(), "1", "a changeable key starts from what Git holds");
      assert.deepEqual(await page.getByLabel("Critical level (required)").locator("option").allInnerTexts(), ["0", "1", "2", "3", "4", "5", "6"], "no empty choice: the key has a value");
    });
  });

  await check("484-T3 Git, Live and Your change side by side, and the status strip: Drift with each drifted key, In sync, Pending with its request, Unknown", async () => {
    await atEachNsView(async (page) => {
      nsRecord("abc-payments-dev").live.labels["team.company.net/owner"] = "old";
      nsRecord("abc-reports-dev").liveFresh = false;
      // A pending namespace whose watch went stale: the read lists no drift, and the last value seen is not Git's.
      const stale = nsRecord("abc-paylater-dev");
      stale.liveFresh = false;
      stale.live.labels["cmapi.net/team"] = "last-seen";
      await openNamespace(page);
      assert.deepEqual(await nsTable(page, "abc-payments-dev").locator("thead th").allTextContents(), ["Key", "Git (desired)", "Live (cluster)", "Your change"]);
      const titleOf = async () => (await strip(page).locator(".pf-v6-c-alert__title").innerText()).replace(/^\w+ alert:\s*/, "");
      const textOf = () => strip(page).locator(".pf-v6-c-alert__description").innerText();
      assert.equal(await titleOf(), "Drift");
      assert.equal(await textOf(), "2 keys on the cluster differ from Git · no open request. Your change applies to Git, which the cluster is brought back to.");
      assert.deepEqual((await cells(keyRow(page, "abc-payments-dev", "label", "team.company.net/owner"))).slice(1, 3), ["—", "drift old"]);
      assert.deepEqual((await cells(keyRow(page, "abc-payments-dev", "label", "company.net/lob"))).slice(1, 3), ["amgsst", "drift amgsst-old"], "the drifted key with both values");
      assert.deepEqual((await cells(keyRow(page, "abc-payments-dev", "label", "company.net/cl"))).slice(1, 3), ["1", "✓ 1"]);
      for (const [ns, title, text] of [["abc-ledger-dev", "In sync", "The cluster has what Git holds."],
        ["abc-paylater-dev", "Pending", "req-20261120-0011 (pending_approval) holds abc-paylater-dev."],
        ["abc-reports-dev", "Unknown", "cmapi cannot compare Git with the cluster now: the cluster's watch is not fresh."]]) {
        await open(page, `#namespaces?cluster=CRC&ns=${ns}`);
        await nsTable(page, ns).waitFor();
        await page.waitForFunction((t) => document.querySelector("[role=tabpanel] .pf-v6-c-alert__title")?.innerText.endsWith(t), title);
        assert.equal(await textOf(), text, ns);
        if (title === "Pending") assert.equal(await strip(page).getByRole("button", { name: "Open at current step" }).count(), 1, "the request's link");
        if (title === "Pending") assert.equal((await cells(keyRow(page, ns, "label", "cmapi.net/team")))[2], "last-seen", "a value that is not Git's has no tick");
        if (title === "Unknown") assert.equal((await cells(keyRow(page, ns, "label", "company.net/cl")))[2], "1", "nothing compared: no mark");
      }
    });
  });

  await check("484-T4 changeable fields reuse the New namespace form's inputs and checks as typed; removing an optional key stages null with Undo", async () => {
    await atEachNsView(async (page) => {
      await openNamespace(page);
      const lob = page.getByLabel("Line of business (required)");
      await lob.fill("amg sst");
      await waitError(lob, /^Not a valid label value/);
      assert.equal(await lob.getAttribute("aria-invalid"), "true");
      await lob.fill("");
      await waitError(lob, /^Required: /);
      await lob.fill("retail");
      await waitError(lob, null);
      assert.match((await cells(keyRow(page, "abc-payments-dev", "label", "company.net/lob")))[3], /^changed$/, "the row says it changed");
      const dl = page.getByLabel("Team DL (required)");
      await dl.fill("payments-team@other.example");
      await waitError(dl, /^Not valid: an address in/);
      await dl.fill("payments-team@company.net");
      await waitError(dl, null);
      await panel(page).getByRole("button", { name: "Remove Cost center" }).click();
      const cost = keyRow(page, "abc-payments-dev", "label", "cmapi.net/cost-center");
      assert.equal((await cells(cost))[3], "cc-4410 removed ↺ Undo", "a removal is staged, with Undo");
      assert.equal(await cost.locator("del").innerText(), "cc-4410");
      await panel(page).getByRole("button", { name: "Undo the removal of Cost center" }).click();
      await waitValue(page.getByLabel("Cost center (optional)"), "cc-4410");
      assert.equal(await keyRow(page, "abc-payments-dev", "label", "company.net/lob").getByRole("button").count(), 0, "a required key is never removed");
      assert.equal(nsPatches().length, 0, "nothing is sent while typing");
    });
  });

  await check("484-T5 existing additional keys can be edited and removed; new ones go in the closed, empty Add labels and annotations section", async () => {
    await atEachNsView(async (page) => {
      await openNamespace(page);
      const squad = keyRow(page, "abc-payments-dev", "label", "team.company.net/squad");
      assert.equal((await cells(squad))[0], "team.company.net/squad additional label team.company.net/squad");
      const value = page.getByLabel("Value of label team.company.net/squad");
      assert.equal(await value.inputValue(), "checkout");
      await value.fill("check out");
      await waitError(value, /^A label value: /);
      await value.fill("payments");
      await waitError(value, null);
      await panel(page).getByRole("button", { name: "Remove label team.company.net/squad" }).click();
      assert.equal((await cells(squad))[3], "checkout removed ↺ Undo");
      const toggle = panel(page).getByRole("button", { name: /^Add labels and annotations \(optional\)/ });
      assert.equal(await toggle.getAttribute("aria-expanded"), "false", "closed by default");
      assert.match(await toggle.innerText(), /none$/);
      assert.equal(await page.locator("[id^=ns-xl-], [id^=ns-xa-]").count(), 0, "empty by default");
      await toggle.click();
      await panel(page).getByRole("button", { name: "+ Add label" }).click();
      const key = page.getByLabel("Key of additional label 1");
      await key.fill("team.company.net/squad");
      await waitError(key, /^This key is already on the namespace: change it in the table\./);
      await key.fill("kubernetes.io/team");
      await waitError(key, /^The prefix must be \*\.company\.net\/ \(or none\)\./);
      await key.fill("team.company.net/oncall");
      await page.getByLabel("Value of additional label 1").fill("alice");
      await waitError(key, null);
      await toggle.click();
      assert.match(await toggle.innerText(), /1 label, 0 annotations$/, "closed, it counts what it holds");
    });
  });

  // #668: "+ Add" gave the new row's key the focus one frame later (requestAnimationFrame). On a busy CI runner that frame
  // came while the next fill was under way: Playwright's fill focuses the field, then types into whatever has the focus, so
  // the value went into the key and the byte summary never said 36. Here the page's frames are held back and released
  // between those two steps of a fill, so a focus put off to a frame lands exactly there.
  await check("668 + Add gives the new row's key the focus before the click returns: a late frame cannot move the focus under the typing (New namespace, Namespaces)", async () => {
    // Held frames get their own negative handles, so a cancel during the hold is honoured and never meets a native handle.
    const holdFrames = (page) => page.evaluate(() => {
      const request = window.requestAnimationFrame, cancel = window.cancelAnimationFrame;
      const held = new Map();
      let next = -1;
      window.requestAnimationFrame = (callback) => { const id = next--; held.set(id, callback); return id; };
      window.cancelAnimationFrame = (id) => { if (id < 0) held.delete(id); else cancel.call(window, id); };
      window.releaseFrames = () => {
        window.requestAnimationFrame = request;
        const now = performance.now();
        try {
          for (const [id, callback] of held) { held.delete(id); callback.call(window, now); }
        } finally {
          window.cancelAnimationFrame = cancel;
          delete window.releaseFrames;
        }
      };
    });
    /** A fill whose two steps have the held frames run between them. */
    const fillAcrossAFrame = async (page, input, text) => {
      await input.focus();
      await page.evaluate(() => window.releaseFrames());
      await page.keyboard.insertText(text);
    };
    const isFocused = (input) => input.evaluate((el) => el === document.activeElement);
    const url = "https://wiki.company.net/abc/runbook";
    for (const tab of ["New namespace", "Namespaces"]) {
      const { context, page, errors } = tab === "New namespace" ? await fresh({ width: 390, metadataKeys: KEYS_479 }) : await nsFresh({ width: 390 });
      try {
        if (tab === "New namespace") {
          await newTab(page);
          await extraToggle(page).click();
        } else {
          await openNamespace(page);
          await panel(page).getByRole("button", { name: /^Add labels and annotations \(optional\)/ }).click();
        }
        // The stub itself: a frame cancelled during the hold does not run when the frames are released.
        await holdFrames(page);
        assert.deepEqual(await page.evaluate(() => {
          const calls = [];
          cancelAnimationFrame(requestAnimationFrame(() => calls.push("cancelled")));
          requestAnimationFrame(() => calls.push("live"));
          window.releaseFrames();
          return calls;
        }), ["live"], `${tab}: the frame stub honours a cancel`);
        await holdFrames(page);
        await panel(page).getByRole("button", { name: "+ Add annotation" }).click();
        const key = page.getByLabel("Key of additional annotation 1"), value = page.getByLabel("Value of additional annotation 1");
        assert.equal(await isFocused(key), true, `${tab}: the new row's key has the focus when the click returns, with no frame run`);
        await key.fill("runbook.company.net/url");
        await fillAcrossAFrame(page, value, url);
        assert.equal(await isFocused(value), true, `${tab}: the focus stays where the typing is`);
        assert.deepEqual([await key.inputValue(), await value.inputValue()], ["runbook.company.net/url", url], `${tab}: each text is in its own field`);
        if (tab === "New namespace") await panel(page).getByText("1 of 50 · 36 of 65536 bytes").waitFor();
        assert.deepEqual(errors, [], tab);
      } finally { await context.close(); }
    }
  });

  await check("484-T6 the change box lists only effective changes, before and after, with the sensitive mark; Justification is required", async () => {
    await atEachNsView(async (page) => {
      await openNamespace(page);
      const box = panel(page).getByRole("list", { name: "The change", exact: true });
      assert.deepEqual(await box.locator("li").allInnerTexts(), ["No change yet."]);
      await draftExample(page);
      const lines = async () => (await box.locator("li").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim());
      assert.deepEqual(await lines(), ["label company.net/cl 1 → 2 +1 approval", "label cmapi.net/cost-center cc-4410 → (removed)",
        "annotation runbook.company.net/url (new) → https://wiki.company.net/abc/runbook"]);
      await page.getByLabel("Critical level (required)").selectOption("1");
      assert.deepEqual(await lines(), ["label cmapi.net/cost-center cc-4410 → (removed)", "annotation runbook.company.net/url (new) → https://wiki.company.net/abc/runbook"],
        "back to what Git holds: no change");
      await page.getByLabel("Justification (required)").fill("");
      await nsCheck(page).click();
      await panel(page).getByText("The check did not run. Fix these:").waitFor();
      assert.match(await nsStatus(page), /Justification: say why this change is needed\./);
      assert.equal(nsPatches().length, 0, "nothing is sent");
      await panel(page).getByRole("button", { name: "Justification: say why this change is needed." }).click();
      await page.waitForFunction(() => document.activeElement?.id === "nsx-why");
    });
  });

  await check("484-T7 Check sends the dry run with If-Match; the server's metadataDiff and approval replace the estimate; Submit is off until checked and after any change", async () => {
    await atEachNsView(async (page) => {
      await openNamespace(page);
      const etag = recordEtag(nsRecord("abc-payments-dev"));
      await draftExample(page);
      assert.equal(await nsSubmit(page).getAttribute("aria-disabled"), "true", "not checked: Submit is off");
      await nsCheck(page).click();
      await nsPassed(page).waitFor();
      const dry = nsDryRuns().at(-1);
      assert.equal(dry.ifMatch, `"${etag}"`, "If-Match: the etag that the namespace was read at, quoted");
      assert.equal(dry.key, null, "a dry run takes no Idempotency-Key");
      assert.deepEqual(dry.body, { labels: { "company.net/cl": "2", "cmapi.net/cost-center": null }, annotations: { "runbook.company.net/url": "https://wiki.company.net/abc/runbook" },
        justification: "Raise the critical level, retire the cost code and add the on-call runbook." }, "a merge patch: null removes the cost center");
      assert.match(await nsStatus(page), /1 approval in cmapi from approver-platform\. dev change: 0 from approver-platform; threshold sensitiveKeyChanged: \+1 approver-platform\./);
      assert.match(await nsStatus(page), new RegExp(`If-Match "${etag}"`));
      const fromPlan = panel(page).getByRole("list", { name: "The change, from the dry run" });
      assert.deepEqual((await fromPlan.locator("li").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim()), ["label cmapi.net/cost-center cc-4410 → (removed)",
        "label company.net/cl 1 → 2 +1 approval", "annotation runbook.company.net/url (new) → https://wiki.company.net/abc/runbook"], "the plan's metadataDiff");
      assert.equal(await nsSubmit(page).getAttribute("aria-disabled"), null, "checked: Submit is on");
      await page.getByLabel("Critical level (required)").selectOption("3");
      await panel(page).getByText("Changed since the last check. Press Check (dry run) again.").waitFor();
      assert.equal(await nsSubmit(page).getAttribute("aria-disabled"), "true", "a change turns Submit off");
      await nsCheck(page).click();
      await nsPassed(page).waitFor();
      // Reverting an unchecked edit cannot resurrect the previous pass.
      await page.getByLabel("Critical level (required)").selectOption("4");
      await page.getByLabel("Critical level (required)").selectOption("3");
      await panel(page).getByText("Changed since the last check. Press Check (dry run) again.").waitFor();
      assert.equal(await nsSubmit(page).getAttribute("aria-disabled"), "true");
      await nsCheck(page).click();
      await nsPassed(page).waitFor();
      api.state.delayMs = 600;
      await nsCheck(page).click();
      await panel(page).getByText("Checking with cmapi…").waitFor();
      assert.equal(await nsSubmit(page).getAttribute("aria-disabled"), "true");
      await nsPassed(page).waitFor();
      api.state.delayMs = 0;
      // #527: the first change again is asked again, not answered from the cache.
      await page.getByLabel("Critical level (required)").selectOption("2");
      const before = nsDryRuns().length;
      await nsCheck(page).click();
      await nsPassed(page).waitFor();
      for (let i = 0; i < 20 && nsDryRuns().length === before; i++) await page.waitForTimeout(100);
      assert.equal(nsDryRuns().length, before + 1, "Check asks cmapi again for a change that it checked before");
      assert.equal(nsPatches().filter((c) => c.query.dryRun !== "true").length, 0, "nothing was submitted");
    });
  });

  await check("1016-M a Check made again offline is no pass: Submit is off, its status says the check waits for a connection, and nothing is sent; online again the check is sent once and passes", async () => {
    const { context, page, errors } = await nsFresh();
    try {
      await openNamespace(page);
      await draftExample(page);
      await nsCheck(page).click();
      await nsPassed(page).waitFor();
      assert.equal(await nsSubmit(page).getAttribute("aria-disabled"), null);
      const status = async () => (await page.locator(`#${await nsSubmit(page).getAttribute("aria-describedby")}`).innerText()).replace(/\s+/g, " ").trim();
      await goOffline(page);
      await nsCheck(page).click();
      await panel(page).getByText(HELD_CHECK).waitFor();
      assert.equal(await status(), HELD_CHECK, "the status that Submit names says so");
      assert.equal(await nsPassed(page).count(), 0, "the pass before is not this check's");
      assert.equal(await nsSubmit(page).getAttribute("aria-disabled"), "true");
      await nsSubmit(page).click({ force: true });
      assert.equal(nsPatches().length, 1, "no dry run and no change is sent offline");
      await goOnline(page);
      await nsPassed(page).waitFor();
      assert.equal(nsDryRuns().length, 2, "online again, the check that waited is sent once");
      assert.equal(nsPatches().length, 2, "and nothing but dry runs");
      assert.equal(await nsSubmit(page).getAttribute("aria-disabled"), null);
      assert.equal(await panel(page).getByText(HELD_CHECK).count(), 0);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("1016-G Namespaces: a Check pressed again before the first answer is its own: offline it waits for a connection with Submit off, and the first answer is no pass for it (review 2 of PR #1032, H1)", async () => {
    const { context, page, errors } = await nsFresh();
    let release = () => {};
    try {
      await openNamespace(page);
      await draftExample(page);
      release = holdCalls((c) => c.method === "PATCH" && c.path === "/api/v1/clusters/CRC/namespaces/abc-payments-dev/metadata" && c.query.dryRun === "true");
      await nsCheck(page).click();
      await waitFor(page, () => nsDryRuns().length === 1, "the first dry run reaches cmapi");
      await goOffline(page);
      await nsCheck(page).click();
      await panel(page).getByText(HELD_CHECK).waitFor();
      release();
      await page.waitForTimeout(500);
      assert.equal(await nsPassed(page).count(), 0, "the first answer is not this Check's");
      assert.equal(await nsSubmit(page).getAttribute("aria-disabled"), "true");
      await goOnline(page);
      await nsPassed(page).waitFor();
      assert.equal(nsDryRuns().length, 2, "online again, the Check that waited is sent");
      assert.deepEqual(errors, []);
    } finally { release(); await context.close(); }
  });

  await check("484-T8 409: the holder is shown and Submit stays off until Reload, also when the holder has already finished", async () => {
    await atEachNsView(async (page) => {
      await openNamespace(page);
      await draftExample(page);
      await nsCheck(page).click();
      await nsPassed(page).waitFor();
      // Someone else's request takes the lock after the check: the dry run does not check it, the submit does (repo.py).
      nsRecord("abc-payments-dev").openRequest = { requestId: "req-20261121-0009", status: "pr_open" };
      expectedStatus = [409];
      await nsSubmit(page).click();
      await panel(page).getByText("409 change-pending. Not submitted.").waitFor();
      assert.match(await nsStatus(page), /req-20261121-0009 holds abc-payments-dev\. Submit stays off until it finishes: then Reload\./);
      await page.waitForFunction(() => document.querySelector("[role=tabpanel] .pf-v6-c-alert__title")?.innerText.endsWith("Pending"));
      assert.equal(await strip(page).locator(".pf-v6-c-alert__description").innerText(),
        "req-20261121-0009 (pr_open) holds abc-payments-dev. Submit stays off until it finishes and you reload.");
      assert.equal(await nsSubmit(page).getAttribute("aria-disabled"), "true");
      // The holder finishes before the next read: Submit stays off until the person reloads (design T8).
      nsRecord("abc-payments-dev").openRequest = null;
      await strip(page).getByRole("button", { name: "Reload" }).click();
      await page.waitForFunction(() => document.querySelector("[role=tabpanel] .pf-v6-c-alert__title")?.innerText.endsWith("Drift"));
      await draftExample(page);
      await nsCheck(page).click();
      await nsPassed(page).waitFor();
      // The next write meets a holder that ends before the namespace is read again.
      api.state.answers.push({ route: "PATCH /api/v1/clusters/CRC/namespaces/abc-payments-dev/metadata", status: 409,
        body: { type: "https://cmapi.ephico2real.com/problems/change-pending", title: "change-pending", status: 409, code: "change-pending", detail: "req-20261121-0010 holds abc-payments-dev", requestId: "req-20261121-0010" } });
      await nsSubmit(page).click();
      await panel(page).getByText("409 change-pending. Not submitted.").waitFor();
      await page.waitForFunction(() => document.querySelector("[role=tabpanel] .pf-v6-c-alert__title")?.innerText.endsWith("Drift"));
      assert.equal(await nsSubmit(page).getAttribute("aria-disabled"), "true", "no holder on the page now, and Submit is still off until Reload");
      await strip(page).getByRole("button", { name: "Reload" }).click();
      await panel(page).getByText("Make a change, then press Check (dry run).").waitFor();
      assert.deepEqual(await panel(page).getByRole("list", { name: "The change", exact: true }).locator("li").allInnerTexts(), ["No change yet."], "Reload starts from Git again");
    });
  });

  await check("484-T8 412: Git changed meanwhile; the namespace is read again, the other edits are kept, each key both sides changed is asked, and a new Check uses the new ETag", async () => {
    await atEachNsView(async (page) => {
      await openNamespace(page);
      const rec = nsRecord("abc-payments-dev"), first = recordEtag(rec);
      await page.getByLabel("Line of business (required)").fill("retail");
      await page.getByLabel("Critical level (required)").selectOption("2");
      await page.getByLabel("Cost center (optional)").fill("cc-9999");
      await page.getByLabel("Justification (required)").fill("Retail line, higher level, new cost code.");
      await panel(page).getByRole("button", { name: /^Add labels and annotations/ }).click();
      await panel(page).getByRole("button", { name: "+ Add annotation" }).click();
      await page.getByLabel("Key of additional annotation 1").fill("runbook.company.net/url");
      await page.getByLabel("Value of additional annotation 1").fill("my-runbook");
      for (const map of [rec.git, rec.live]) map.annotations["runbook.company.net/url"] = "their-runbook";
      // Someone's merged request added the same annotation and moved two of the same labels in Git (and on the cluster).
      for (const map of [rec.git, rec.live]) Object.assign(map.labels, { "company.net/cl": "3", "cmapi.net/cost-center": "cc-5000" });
      const second = recordEtag(rec);
      expectedStatus = [412];
      await nsCheck(page).click();
      await panel(page).getByText("412: the namespace changed in Git. Reloaded; your other changes are kept. Both sides changed these keys:").waitFor();
      assert.equal(nsDryRuns().at(-1).ifMatch, `"${first}"`);
      assert.match(await nsStatus(page), /company\.net\/cl: now 3, yours 2/);
      assert.match(await nsStatus(page), /cmapi\.net\/cost-center: now cc-5000, yours cc-9999/);
      assert.equal((await cells(keyRow(page, "abc-payments-dev", "label", "company.net/cl")))[1], "3", "the table shows the new Git");
      assert.equal(await page.getByLabel("Line of business (required)").inputValue(), "retail", "a key that only this person changed is kept");
      assert.equal(await nsSubmit(page).getAttribute("aria-disabled"), "true");
      const sent = nsDryRuns().length;
      await nsCheck(page).click();
      assert.equal(nsDryRuns().length, sent, "no Check until each key is chosen");
      await panel(page).getByRole("button", { name: "Use current for company.net/cl" }).click();
      await panel(page).getByRole("button", { name: "Keep my edit for cmapi.net/cost-center" }).click();
      await panel(page).getByText("412: the namespace changed in Git. Reloaded; your changes are kept. Press Check (dry run) again.").waitFor();
      await waitValue(page.getByLabel("Critical level (required)"), "3");
      // The annotation that both people added is a row of the table now: the new row cannot send it over the other value.
      await nsCheck(page).click();
      await panel(page).getByText("This key is already on the namespace: change it in the table.").first().waitFor();
      assert.equal(nsDryRuns().length, sent, "no Check while a new key is one that Git now holds");
      assert.equal((await cells(keyRow(page, "abc-payments-dev", "annotation", "runbook.company.net/url")))[1], "their-runbook");
      await page.getByLabel("Key of additional annotation 1").fill("runbook.company.net/mine");
      await nsCheck(page).click();
      await nsPassed(page).waitFor();
      const dry = nsDryRuns().at(-1);
      assert.equal(dry.ifMatch, `"${second}"`, "the new ETag");
      assert.deepEqual(dry.body.annotations, { "runbook.company.net/mine": "my-runbook" });
      assert.deepEqual(dry.body.labels, { "company.net/lob": "retail", "cmapi.net/cost-center": "cc-9999" }, "Use current dropped cl; Keep my edit kept the cost code");
      // A 412 of Submit: read again, Check again, and the stale ETag is never sent again.
      for (const map of [rec.git, rec.live]) map.labels["cmapi.net/app"] = "web";
      const third = recordEtag(rec);
      await nsSubmit(page).click();
      await panel(page).getByText("412: the namespace changed in Git. Reloaded; your changes are kept. Press Check (dry run) again.").waitFor();
      assert.equal(await nsSubmit(page).getAttribute("aria-disabled"), "true");
      await nsCheck(page).click();
      await nsPassed(page).waitFor();
      await nsSubmit(page).click();
      await panel(page).getByText(/Request req-\d{8}-6\d{3} submitted \(202\)\./).waitFor();
      const writes = nsPatches().filter((c) => c.query.dryRun !== "true");
      assert.deepEqual(writes.map((c) => c.ifMatch), [`"${second}"`, `"${third}"`], "one stale write refused, then the new ETag");
    });
  });

  await check("484-T9 after 202: the request with its link; the strip turns Pending, then In sync when the cluster has the change, on Reload (no polling)", async () => {
    await atEachNsView(async (page) => {
      await openNamespace(page);
      await draftExample(page);
      await nsCheck(page).click();
      await nsPassed(page).waitFor();
      await nsSubmit(page).click();
      const done = panel(page).locator("#nsx-status .pf-v6-c-alert").filter({ hasText: /submitted \(202\)/ });
      await done.waitFor();
      const write = nsPatches().filter((c) => c.query.dryRun !== "true").at(-1);
      assert.match(write.key ?? "", /^[0-9a-f-]{36}$/, "an Idempotency-Key");
      assert.equal(write.ifMatch, nsDryRuns().at(-1).ifMatch, "the If-Match that was checked");
      assert.deepEqual(write.body, nsDryRuns().at(-1).body, "Submit sends the checked body");
      const id = nsRecord("abc-payments-dev").openRequest.requestId;
      assert.match(await done.innerText(), new RegExp(`Request ${id} submitted \\(202\\)\\.\\s+The strip shows Pending until the cluster has the change\\.`));
      await page.waitForFunction(() => document.querySelector("[role=tabpanel] .pf-v6-c-alert__title")?.innerText.endsWith("Pending"));
      assert.equal(await strip(page).locator(".pf-v6-c-alert__description").innerText(), `${id} (pending_approval) holds abc-payments-dev.`);
      assert.deepEqual(await panel(page).getByRole("list", { name: "The change", exact: true }).locator("li").allInnerTexts(), ["No change yet."]);
      const reads = detailReads().length;
      await page.waitForTimeout(1500);
      assert.equal(detailReads().length, reads, "no polling loop");
      await done.getByRole("button", { name: "Open at current step" }).click();
      await page.waitForURL((url) => url.hash === `#workflow?request=${id}`);
      await openNamespace(page);
      // The request merges and the cluster syncs: Reload shows it.
      syncRecord(nsRecord("abc-payments-dev"));
      await strip(page).getByRole("button", { name: "Reload" }).click();
      await page.waitForFunction(() => document.querySelector("[role=tabpanel] .pf-v6-c-alert__title")?.innerText.endsWith("In sync"));
      assert.deepEqual((await cells(keyRow(page, "abc-payments-dev", "label", "company.net/cl"))).slice(1, 3), ["2", "✓ 2"]);
      assert.equal((await cells(keyRow(page, "abc-payments-dev", "annotation", "runbook.company.net/url")))[1], "https://wiki.company.net/abc/runbook", "the new key is in Git");
    });
  });

  // #930 (the owner's decision 24, answer 3, 2026-12-03): the tab's change is labels and annotations only, so it goes to
  // PATCH .../metadata, whose request names the metadata plugin that the reference rule team-metadata matches. A change with
  // any other field stays on the namespace PATCH: the Quotas tab's tier move ("An explicit named tier move ...") holds it.
  await check("930 a labels-only change is the PATCH of the namespace's metadata: If-Match on the check, If-Match and an Idempotency-Key on the write, and team-metadata approves a team key", async () => {
    const { context, page, errors } = await nsFresh();
    await openNamespace(page);
    const etag = recordEtag(nsRecord("abc-payments-dev"));
    await page.getByLabel("Value of label team.company.net/squad").fill("payments");
    await page.getByLabel("Justification (required)").fill("The squad moved to payments.");
    await nsCheck(page).click();
    await nsPassed(page).waitFor();
    const dry = nsDryRuns().at(-1);
    assert.ok(dry, `the dry run went to .../metadata; the PATCHes were ${JSON.stringify(api.state.seen.filter((c) => c.method === "PATCH").map((c) => c.path))}`);
    assert.deepEqual([dry.ifMatch, dry.key], [`"${etag}"`, null], "the dry run: If-Match, no Idempotency-Key");
    assert.deepEqual(dry.body, { labels: { "team.company.net/squad": "payments" }, annotations: {}, justification: "The squad moved to payments." }, "a merge patch of the two maps only");
    assert.match(await nsStatus(page), /Auto-approved by team-metadata\./, "the plan of the metadata route: team-metadata applies");
    await nsSubmit(page).click();
    const done = panel(page).locator("#nsx-status .pf-v6-c-alert").filter({ hasText: /submitted \(202\)/ });
    await done.waitFor();
    const write = nsPatches().filter((c) => c.query.dryRun !== "true").at(-1);
    assert.equal(write.ifMatch, dry.ifMatch, "the write: the If-Match that was checked");
    assert.match(write.key ?? "", /^[0-9a-f-]{36}$/, "the write: an Idempotency-Key");
    assert.deepEqual(write.body, dry.body, "Submit sends the checked body");
    const request = api.state.items.find((r) => r.requestId === nsRecord("abc-payments-dev").openRequest.requestId);
    assert.deepEqual([request.plugin, request.status, request.approval.auto], ["metadata", "approved", "auto:team-metadata"]);
    assert.equal(api.state.seen.filter((c) => c.method === "PATCH" && c.path === "/api/v1/clusters/CRC/namespaces/abc-payments-dev").length, 0, "nothing went to the namespace PATCH");
    assert.deepEqual(errors, []);
    await context.close();
  });

  // Review of #930. plugins.yaml can leave the metadata plugin out of `enabled` (no route) or stop its writes in an environment
  // (422 plugin-disabled), and the namespace PATCH still takes labels there (test_plugins_switch.py). The tab stays the labels
  // editor: it reads GET /api/v1/admin/plugins and sends the change to the namespace PATCH, as it did before #930.
  await check("930-P where plugins.yaml turns the metadata plugin off, the change goes to the namespace PATCH, checked and submitted, and nothing to .../metadata", async () => {
    const OFF = { "stopped in dev by an override": { disabledEnvironments: ["dev"] }, "not enabled": { enabled: false, version: null } };
    for (const [how, fields] of Object.entries(OFF)) {
      const { context, page, errors } = await nsFresh();
      api.state.plugins = { ...api.state.plugins, items: api.state.plugins.items.map((p) => (p.name === "metadata" ? { ...p, ...fields } : p)) };
      await openNamespace(page);
      await page.getByLabel("Value of label team.company.net/squad").fill("payments");
      await page.getByLabel("Justification (required)").fill("The squad moved to payments.");
      await nsCheck(page).click();
      await page.locator("#nsx-status").getByText(/The check (passed|failed)/).waitFor();
      const viaNamespace = () => api.state.seen.filter((c) => c.method === "PATCH" && c.path === "/api/v1/clusters/CRC/namespaces/abc-payments-dev");
      assert.match(await nsStatus(page), /The check passed \(dry run, 200\)/, `${how}: the check of the namespace PATCH passes`);
      assert.deepEqual(viaNamespace().map((c) => [c.query.dryRun, c.body]), [["true", { labels: { "team.company.net/squad": "payments" }, annotations: {}, justification: "The squad moved to payments." }]], how);
      assert.doesNotMatch(await nsStatus(page), /team-metadata/, `${how}: the namespaces plugin's request, which team-metadata does not match`);
      await nsSubmit(page).click();
      await panel(page).locator("#nsx-status .pf-v6-c-alert").filter({ hasText: /submitted \(202\)/ }).waitFor();
      const write = viaNamespace().at(-1);
      assert.deepEqual([write.query.dryRun, write.ifMatch, /^[0-9a-f-]{36}$/.test(write.key ?? "")], [undefined, viaNamespace()[0].ifMatch, true], `${how}: the write`);
      const request = api.state.items.find((r) => r.requestId === nsRecord("abc-payments-dev").openRequest.requestId);
      assert.equal(request.plugin, "namespaces", how);
      assert.deepEqual(nsPatches(), [], `${how}: nothing went to .../metadata`);
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  await check("484-O operator-only keys: changeable with namespaces:protect in the namespace's environment, locked with the API's reason for anyone else", async () => {
    const withProtection = () => { const r = nsRecord("abc-payments-dev"); for (const m of [r.git, r.live]) m.labels["do-not-delete"] = "true"; };
    const REASON = "Needs namespaces:protect in dev. Changing this key needs one more approval.";
    await atEachNsView(async (page) => {
      withProtection();
      await openNamespace(page);
      assert.deepEqual((await cells(keyRow(page, "abc-payments-dev", "label", "do-not-delete"))).slice(2), ["✓ true", REASON], "a requester: locked, with the API's reason");
      assert.equal(await keyRow(page, "abc-payments-dev", "label", "cmapi.net/protected").count(), 0, "a key that Git lacks is not offered to a requester");
      assert.equal(await page.getByLabel("Value of label do-not-delete").count(), 0);
    });
    await atEachNsView(async (page) => {
      withProtection();
      await openNamespace(page);
      assert.equal(await page.getByLabel("Value of label do-not-delete").inputValue(), "true", "an operator types in it");
      await page.getByLabel("Value of label cmapi.net/protected").fill("true");
      await panel(page).getByRole("button", { name: "Remove label do-not-delete" }).click();
      await page.getByLabel("Justification (required)").fill("Protect with the cmapi label instead.");
      await nsCheck(page).click();
      await nsPassed(page).waitFor();
      assert.deepEqual(nsDryRuns().at(-1).body.labels, { "do-not-delete": null, "cmapi.net/protected": "true" });
      assert.match(await nsStatus(page), /1 approval in cmapi from approver-platform/, "a sensitive key adds one approval");
    }, { user: "operator" });
  });

  await check("484-R a key that no rule admits: locked against typing, with Remove and Undo only; the removal sends null", async () => {
    await atEachNsView(async (page) => {
      const rec = nsRecord("abc-payments-dev");
      for (const m of [rec.git, rec.live]) m.labels["old.invalid/key"] = "legacy";
      await openNamespace(page);
      const row = keyRow(page, "abc-payments-dev", "label", "old.invalid/key");
      assert.deepEqual(await cells(row), ["old.invalid/key fixed label old.invalid/key", "legacy", "✓ legacy", "Not allowed by this instance's rules. Remove"]);
      assert.equal(await row.locator("input, select").count(), 0, "never set or changed");
      assert.equal(await keyRow(page, "abc-payments-dev", "label", "cmapi.net/managed").locator("input, button").count(), 0, "cmapi's own key is locked");
      await panel(page).getByRole("button", { name: "Remove label old.invalid/key" }).click();
      assert.equal((await cells(row))[3], "legacy removed ↺ Undo");
      await panel(page).getByRole("button", { name: "Undo the removal of label old.invalid/key" }).click();
      assert.equal((await cells(row))[3], "Not allowed by this instance's rules. Remove");
      await panel(page).getByRole("button", { name: "Remove label old.invalid/key" }).click();
      await page.getByLabel("Justification (required)").fill("Drop a key from before the rules.");
      await nsCheck(page).click();
      await nsPassed(page).waitFor();
      assert.deepEqual(nsDryRuns().at(-1).body.labels, { "old.invalid/key": null }, "a merge patch removal");
      assert.deepEqual((await panel(page).getByRole("list", { name: "The change, from the dry run" }).locator("li").allInnerTexts()).map((t) => t.replace(/\s+/g, " ").trim()),
        ["label old.invalid/key legacy → (removed)"]);
    });
  });

  await check("484-K keyboard: the cluster, then the lookup with arrow keys and Enter", async () => {
    await atEachNsView(async (page) => {
      await open(page, "#namespaces");
      await clusterBox(page).focus();
      // A closed select takes the first letter of an option (HTML's select type-ahead); the arrow keys open the native list on macOS.
      await page.keyboard.press("C");
      await panel(page).getByText(/^7 managed namespaces in CRC/).waitFor();
      assert.equal(await clusterBox(page).inputValue(), "CRC", "the key chose the cluster");
      for (let i = 0; i < 6 && await page.evaluate(() => document.activeElement?.id) !== "nsx-ns"; i++) await page.keyboard.press("Tab");
      assert.equal(await page.evaluate(() => document.activeElement?.id), "nsx-ns", "Tab reaches the lookup after the chips");
      await page.keyboard.type("abc pay");
      await page.waitForFunction(() => document.querySelectorAll("#nsx-list [role=option]:not(:disabled)").length === 2);
      const box = lookupBox(page);
      assert.deepEqual(await hiddenOptions(page, "#nsx-list"), [], "keyboard matches are on the screen before any arrow key can scroll them (#535)");
      await page.keyboard.press("ArrowDown");
      await box.and(page.locator('[aria-activedescendant="nsx-opt-0"]')).waitFor();
      assert.equal(await box.getAttribute("aria-activedescendant"), "nsx-opt-0");
      await page.keyboard.press("ArrowDown");
      await box.and(page.locator('[aria-activedescendant="nsx-opt-1"]')).waitFor();
      assert.equal(await box.getAttribute("aria-activedescendant"), "nsx-opt-1");
      assert.equal(await nsOptions(page).nth(1).getAttribute("aria-selected"), "true");
      // The ARIA APG combobox: DOM focus stays on the input while the list, in document.body (#535), shows the active option.
      assert.equal(await page.evaluate(() => document.activeElement?.id), "nsx-ns", "focus stays on the combobox");
      await page.keyboard.press("ArrowUp");
      await page.keyboard.press("ArrowDown");
      await page.keyboard.press("Enter");
      await nsTable(page, "abc-payments-dev").waitFor();
      assert.equal(await box.getAttribute("aria-expanded"), "false");
      await box.fill("xyz o");
      await page.waitForFunction(() => document.querySelectorAll("#nsx-list [role=option]:not(:disabled)").length === 1);
      await page.keyboard.press("Escape");
      await box.and(page.locator("[aria-expanded=false]")).waitFor();
      assert.equal(await box.getAttribute("aria-expanded"), "false", "Escape closes the list");
      await checkComboBoxLifecycle(page, box, "#nsx-list", "abc pay", "#requests");
    });
  });

  await check("484-6 the tab says the mockup's words: each static string of the mockup is on the page, or listed as a difference", async () => {
    const mockup = readFileSync(join(app, "..", "docs", "reviews", "2026-11-20-epic-481-metadata-patch", "mockup-namespaces-tab.html"), "utf8");
    // The page part of the mockup (from its heading to its script), without the Simulate buttons, which stand in for the API.
    const part = mockup.slice(mockup.indexOf("<h1>"), mockup.indexOf("<script>")).replace(/<div class="sim">[\s\S]*?<\/div>/, "");
    const texts = [...new Set(part.replace(/<[^>]+>/g, "\n").split("\n").map((t) => t.replace(/\s+/g, " ").trim()).filter(Boolean))];
    // MOCKUP-CONTRACT.md, "Where the portal's Namespaces tab differs": the required mark in words, the caret and the placeholder sentence of the closed section.
    const LISTED = ["Justification *", "▸", "Two empty key/value tables, as on the New namespace form (closed and empty by default; checked as you type)."];
    const fromMockup = texts.filter((t) => !LISTED.includes(t));
    assert.ok(fromMockup.length >= 20, `the mockup was read (${fromMockup.length} strings)`);
    const { context, page, errors } = await nsFresh();
    await open(page, "#namespaces");
    await panel(page).getByText("Choose a cluster and a namespace to see it.").waitFor();
    let shown = await panel(page).innerText();
    await openNamespace(page);
    shown += ` ${await panel(page).innerText()}`;
    const squeeze = (t) => t.replace(/\s+/g, "");
    assert.deepEqual(fromMockup.filter((t) => !squeeze(shown).includes(squeeze(t))), [], "each string of the mockup is on the page");
    assert.deepEqual(errors, []);
    await context.close();
    console.log(`  ${fromMockup.length} strings of the mockup compared, ${LISTED.length} listed`);
  });

  await check("484-V a viewer reads a namespace with no change box; a role limited to rnd has it on an rnd namespace only", async () => {
    for (const [user, ns, cluster, writes] of [["viewer", "abc-payments-dev", "CRC", false], ["rndRequester", "abc-payments-dev", "CRC", false], ["rndRequester", "abc-payments-rnd", "KIND_CMAPI_TEST", true]]) {
      const { context, page, errors } = await nsFresh({ user });
      await openNamespace(page, ns, cluster);
      assert.equal(await panel(page).getByRole("heading", { name: "Your change" }).count(), writes ? 1 : 0, `${user} on ${ns}`);
      assert.equal(await page.getByLabel("Line of business (required)").count(), writes ? 1 : 0, `${user} on ${ns}: inputs`);
      if (!writes) await panel(page).getByText(`Changing this namespace needs namespaces:write in ${cluster === "CRC" ? "dev" : "rnd"}.`).waitFor();
      assert.deepEqual(errors, []);
      await context.close();
    }
  });

  // The states of the Namespaces tab at 390, 820 and 1440 px in each theme, with axe at phone and desktop width; one check for each
  // state, so no check nears CHECK_TIMEOUT_MS (#508, #521). The screenshots at 390 and 1440 go to test-output/api/484-namespaces-tab (#530).
  const NS_LAYOUT_VIEWS = [
    ["empty", async (page) => { await open(page, "#namespaces"); await panel(page).getByText("Choose a cluster and a namespace to see it.").waitFor(); }],
    ["lookup", async (page) => {
      await open(page, "#namespaces?cluster=CRC");
      await lookupBox(page).fill("abc pay");
      await page.waitForFunction(() => document.querySelectorAll("#nsx-list [role=option]:not(:disabled)").length === 2);
    }],
    ["drift", (page) => openNamespace(page)],
    ["in-sync", (page) => openNamespace(page, "abc-ledger-dev")],
    ["pending", (page) => openNamespace(page, "abc-paylater-dev")],
    ["unknown", async (page) => { nsRecord("abc-reports-dev").liveFresh = false; await openNamespace(page, "abc-reports-dev"); }],
    ["problems", async (page) => {
      await openNamespace(page);
      await page.getByLabel("Line of business (required)").fill("amg sst");
      await panel(page).getByRole("button", { name: /^Add labels and annotations \(optional\)/ }).click();
      await panel(page).getByRole("button", { name: "+ Add label" }).click();
      await page.getByLabel("Key of additional label 1").fill("kubernetes.io/team");
      await nsCheck(page).click();
      await panel(page).getByText("The check did not run. Fix these:").waitFor();
    }],
    ["checked", async (page) => { await openNamespace(page); await draftExample(page); await nsCheck(page).click(); await nsPassed(page).waitFor(); }],
    ["conflict", async (page) => {
      await openNamespace(page);
      await page.getByLabel("Critical level (required)").selectOption("2");
      await page.getByLabel("Justification (required)").fill("Higher level.");
      const rec = nsRecord("abc-payments-dev");
      for (const map of [rec.git, rec.live]) map.labels["company.net/cl"] = "3";
      expectedStatus = [412];
      await nsCheck(page).click();
      await panel(page).getByText(/Both sides changed these keys:/).waitFor();
    }],
    ["held", async (page) => {
      await openNamespace(page);
      await draftExample(page);
      await nsCheck(page).click();
      await nsPassed(page).waitFor();
      nsRecord("abc-payments-dev").openRequest = { requestId: "req-20261121-0009", status: "pr_open" };
      expectedStatus = [409];
      await nsSubmit(page).click();
      await panel(page).getByText("409 change-pending. Not submitted.").waitFor();
      await page.waitForFunction(() => document.querySelector("[role=tabpanel] .pf-v6-c-alert__title")?.innerText.endsWith("Pending"));
    }],
    ["submitted", async (page) => {
      await openNamespace(page);
      await draftExample(page);
      await nsCheck(page).click();
      await nsPassed(page).waitFor();
      await nsSubmit(page).click();
      await panel(page).getByText(/submitted \(202\)/).waitFor();
      await page.waitForFunction(() => document.querySelector("[role=tabpanel] .pf-v6-c-alert__title")?.innerText.endsWith("Pending"));
    }]
  ];
  // The committed screenshots are the pull request's evidence, captured once: a run writes them only when asked to (#530).
  const shots = process.env.UPDATE_COMMITTED_SCREENSHOTS === "1" ? join(app, "screenshots", "484-namespaces-tab") : join(out, "484-namespaces-tab");
  mkdirSync(shots, { recursive: true });
  for (const [state, reach] of NS_LAYOUT_VIEWS) {
    await check(`484-L the Namespaces tab at 390, 820 and 1440 px in each theme, and axe at phone and desktop width: ${state}`, async () => {
      let scans = 0;
      for (const width of [390, 820, 1440]) {
        const { context, page, errors } = await nsFresh({ width });
        await reach(page);
        if (state !== "empty" && state !== "lookup") {
          const height = await page.evaluate(() => Math.max(...[...document.querySelectorAll("*")].map((el) => el.scrollHeight)));
          await page.setViewportSize({ width, height: height + 200 });
        }
        for (const theme of ["light", "dark"]) {
          await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
          await settle(page);
          assert.equal(await running(page), 0, `${state} ${width} ${theme}: no colour transition still runs when the page is read`);
          const layout = await page.evaluate(() => {
            const main = document.querySelector(".pf-v6-c-page__main-container") ?? document.documentElement;
            return { doc: document.documentElement.scrollWidth - document.documentElement.clientWidth, main: main.scrollWidth - main.clientWidth, text: document.body.innerText };
          });
          assert.ok(layout.doc <= 0 && layout.main <= 0, `${state} ${width} ${theme}: no sideways scroll (${layout.doc}, ${layout.main})`);
          assert.doesNotMatch(layout.text, /\{\{|undefined|NaN|\[object|null/, `${state} ${width} ${theme}: no leftover placeholder`);
          if (!["empty", "lookup"].includes(state)) {
            // The owner's choice: the change box sits beside the table from PatternFly's md (48rem, 768 px), below it on a phone.
            const [table, change] = await Promise.all([panel(page).locator("table[aria-label^='Labels and annotations of ']").boundingBox(),
              panel(page).getByRole("heading", { name: "Your change" }).boundingBox()]);
            assert.equal(change.x > table.x + table.width, width >= 768, `${state} ${width}: the change box is ${width >= 768 ? "beside" : "below"} the table`);
          }
          const shot = `${state}-${width}-${theme}.png`;
          await page.screenshot({ path: join(width === 820 ? out : shots, width === 820 ? `484-${shot}` : shot), fullPage: true });
          if (width !== 820) {
            const scan = await axeAtRest(page);
            scans++;
            assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe on ${state} at ${width} ${theme}`);
          }
        }
        assert.deepEqual(errors, []);
        await context.close();
      }
      console.log(`  ${state}: 3 widths, 2 themes, ${scans} axe scans`);
    });
  }

  // Story #26, the Adopt view of the Namespaces tab (mockup docs/reviews/2026-11-14-issue-26-adoption/mockup-adopt.html). The
  // stand-in answers from the recorded samples of the adoption plugin: abc-rnd is the one candidate, legacy-tools is skipped.
  const adoptPosts = (ns = "abc-rnd") => api.state.seen.filter((c) => c.method === "POST" && c.path === `/api/v1/clusters/CRC/namespaces/${ns}:adopt`);
  const adoptStatus = async (page) => (await page.locator("#adopt-status").innerText()).replace(/\s+/g, " ");
  const adoptCheck = (page) => panel(page).getByRole("button", { name: "Check (dry run)" });
  const adoptSubmit = (page) => panel(page).getByRole("button", { name: "Submit adoption request" });
  async function planAdoption(page) {
    await open(page, "#namespaces?view=adopt&cluster=CRC");
    await panel(page).getByRole("button", { name: "Adopt abc-rnd" }).click();
    await page.getByLabel("Justification (required)").fill("Bring abc-rnd under cmapi");
    await adoptCheck(page).click();
    await panel(page).locator("#adopt-status").getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
  }

  await check("26-A an operator adopts abc-rnd: the candidates and the skipped, Check (dry run) shows the plan, Submit opens one request", async () => {
    const { context, page, errors } = await fresh({ user: "operator", clusters: NS_CLUSTERS });
    await open(page, "#namespaces?view=adopt&cluster=CRC");
    const candidates = panel(page).locator("table[aria-label='Namespaces of CRC that can be adopted'] tbody tr");
    await candidates.first().waitFor();
    assert.deepEqual(await candidates.evaluateAll((trs) => trs.map((tr) => tr.innerText.replace(/\s+/g, " ").trim())),
      ["abc-rnd company.net/provisioner=cluster-configs Adopt abc-rnd"]);
    await panel(page).getByText("tracked-elsewhere: The Argo CD Application legacy-tools tracks legacy-tools").waitFor();
    await panel(page).getByRole("button", { name: "Adopt abc-rnd" }).click();
    assert.match(page.url(), /#namespaces\?view=adopt&cluster=CRC&adopt=abc-rnd$/);
    assert.equal(await adoptSubmit(page).getAttribute("aria-disabled"), "true", "no Submit before a passing check");
    // Check with no justification sends nothing
    await adoptCheck(page).click();
    await panel(page).getByText("Justification: say why this namespace is adopted.").waitFor();
    assert.equal(adoptPosts().length, 0);
    await page.getByLabel("Justification (required)").fill("Bring abc-rnd under cmapi");
    await adoptCheck(page).click();
    await panel(page).locator("#adopt-status").getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    // The approval is the recorded plan's (the stand-in answers from samples.json): its count, in the page's words.
    const need = SAMPLES.operations["adoption_adopt:dryRun"].response.body.approval.slots.reduce((n, s) => n + s.count, 0);
    assert.ok(need >= 1, "an adoption always needs an approver");
    assert.match(await adoptStatus(page), new RegExp(`${need} approvals? in cmapi from approver-platform`));
    const objects = panel(page).locator("table[aria-label='Objects read from the cluster'] tbody tr");
    assert.deepEqual(await objects.evaluateAll((trs) => trs.map((tr) => tr.innerText.replace(/\s+/g, " ").trim())),
      ["Namespace abc-rnd 100", "ResourceQuota abc-rnd-quota 101", "LimitRange abc-rnd-limits-cpu 102", "LimitRange abc-rnd-limits-memory 102"]);
    await panel(page).getByRole("list", { name: "Findings" }).getByText(/company\.net\/provisioner=cluster-configs marks a namespace/).waitFor();
    await panel(page).getByRole("button", { name: "clusters/CRC/namespaces/abc-rnd/namespace.yaml" }).click();
    await panel(page).getByText("cmapi.net/adopt: 'true'").first().waitFor();
    const [dry] = adoptPosts();
    assert.equal(dry.query.dryRun, "true");
    assert.deepEqual(dry.body, { justification: "Bring abc-rnd under cmapi" });
    assert.equal(dry.key, null, "a dry run takes no Idempotency-Key");
    await adoptSubmit(page).click();
    await panel(page).getByText(/Request req-\d{8}-8\d{3} submitted \(202\)\./).waitFor();
    const writes = adoptPosts().filter((c) => !c.query.dryRun);
    assert.equal(writes.length, 1);
    assert.match(writes[0].key, /^[0-9a-f-]{36}$/, "an Idempotency-Key from crypto.randomUUID");
    assert.equal(await adoptSubmit(page).getAttribute("aria-disabled"), "true", "Submit goes off once the request is made");
    await panel(page).getByRole("button", { name: "Open at current step" }).click();
    await page.waitForURL(/#workflow\?request=req-/);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("1016-A a Check of an adoption made again offline is no pass: Submit is off, its status says the check waits for a connection, and nothing is sent; online again the check is sent once and passes", async () => {
    const { context, page, errors } = await fresh({ user: "operator", clusters: NS_CLUSTERS });
    try {
      await planAdoption(page);
      const passed = panel(page).locator("#adopt-status").getByText("The check passed (dry run, 200). Nothing is written yet.");
      assert.equal(await adoptSubmit(page).getAttribute("aria-disabled"), null);
      const status = async () => (await page.locator(`#${await adoptSubmit(page).getAttribute("aria-describedby")}`).innerText()).replace(/\s+/g, " ").trim();
      await goOffline(page);
      await adoptCheck(page).click();
      await panel(page).getByText(HELD_CHECK).waitFor();
      assert.equal(await status(), HELD_CHECK, "the status that Submit names says so");
      assert.equal(await passed.count(), 0, "the pass before is not this check's");
      assert.equal(await adoptSubmit(page).getAttribute("aria-disabled"), "true");
      await adoptSubmit(page).click({ force: true });
      assert.equal(adoptPosts().length, 1, "no dry run and no adoption is sent offline");
      await goOnline(page);
      await passed.waitFor();
      assert.equal(adoptPosts().length, 2, "online again, the check that waited is sent once");
      assert.equal(adoptPosts().filter((c) => c.query.dryRun !== "true").length, 0, "and nothing but dry runs");
      assert.equal(await adoptSubmit(page).getAttribute("aria-disabled"), null);
      assert.equal(await panel(page).getByText(HELD_CHECK).count(), 0);
      assert.deepEqual(errors, []);
    } finally { await context.close(); }
  });

  await check("26-R a namespace that is not a candidate is refused by the API, and the page says so", async () => {
    const { context, page, errors } = await fresh({ user: "operator", clusters: NS_CLUSTERS });
    expectedStatus = [409];
    await open(page, "#namespaces?view=adopt&cluster=CRC&adopt=legacy-tools");
    await page.getByLabel("Justification (required)").fill("Try it");
    await adoptCheck(page).click();
    await panel(page).getByText("Not adoptable: namespace-not-adoptable").waitFor();
    assert.equal(await adoptSubmit(page).getAttribute("aria-disabled"), "true");
    assert.equal(adoptPosts("legacy-tools").filter((c) => !c.query.dryRun).length, 0, "no write is sent");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("26-P without namespaces:write there is no Adopt view (#739: a requester adopts), and its address shows the managed namespaces", async () => {
    const { context, page, errors } = await fresh({ user: "viewer", clusters: NS_CLUSTERS, metadataKeys: KEYS_479, namespaces: namespacesOfMockup() });
    await open(page, "#namespaces?view=adopt&cluster=CRC");
    await panel(page).getByLabel("Namespace", { exact: true }).waitFor();
    assert.equal(await panel(page).getByRole("button", { name: "Adopt" }).count(), 0);
    assert.equal(api.state.seen.filter((c) => c.path.includes("/adoption/")).length, 0, "no adoption call is made");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("26-6 the Adopt view says the mockup's words: each heading, label and button of the mockup is on the page", async () => {
    const mockup = readFileSync(join(app, "..", "docs", "reviews", "2026-11-14-issue-26-adoption", "mockup-adopt.html"), "utf8");
    // The structural words: the headings, the table headers, the labels and the buttons. The data of the mockup's sample stands
    // in for the API's answer, which the page shows as the API gives it (MOCKUP-CONTRACT.md, the Adopt view).
    const words = [...mockup.matchAll(/<(h2|h3|th|label|button)[^>]*>([^<]+)</g)].map((m) => m[2].trim())
      .filter((t) => t && !t.startsWith("clusters/") && !/^Adopt ab[cd]-rnd$/.test(t) && t !== "Open at current step");   // after a submit: 26-A
    assert.ok(words.length >= 15, `the mockup was read (${words.length} strings)`);
    const { context, page, errors } = await fresh({ user: "operator", clusters: NS_CLUSTERS });
    await planAdoption(page);
    let shown = await panel(page).innerText();
    shown += await page.locator("body").innerText();
    const squeeze = (t) => t.replace(/\s+/g, "");
    assert.deepEqual([...new Set(words)].filter((t) => !squeeze(shown).includes(squeeze(t))), [], "each word of the mockup is on the page");
    assert.deepEqual(errors, []);
    await context.close();
    console.log(`  ${new Set(words).size} strings of the mockup compared`);
  });

  // The Adopt view at 390, 820 and 1440 px in each theme, axe at phone and desktop width; the screenshots at 390 and 1440 are the
  // pull request's evidence (UPDATE_COMMITTED_SCREENSHOTS=1 writes them to screenshots/26-adopt).
  const adoptShots = process.env.UPDATE_COMMITTED_SCREENSHOTS === "1" ? join(app, "screenshots", "26-adopt") : join(out, "26-adopt");
  mkdirSync(adoptShots, { recursive: true });
  for (const [state, reach] of [["candidates", (page) => open(page, "#namespaces?view=adopt&cluster=CRC").then(() => panel(page).getByRole("button", { name: "Adopt abc-rnd" }).waitFor())],
    ["plan", planAdoption]]) {
    await check(`26-L the Adopt view at 390, 820 and 1440 px in each theme, and axe at phone and desktop width: ${state}`, async () => {
      let scans = 0;
      for (const width of [390, 820, 1440]) {
        const { context, page, errors } = await fresh({ user: "operator", clusters: NS_CLUSTERS, width });
        await reach(page);
        const height = await page.evaluate(() => Math.max(...[...document.querySelectorAll("*")].map((el) => el.scrollHeight)));
        await page.setViewportSize({ width, height: height + 200 });
        for (const theme of ["light", "dark"]) {
          await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
          await settle(page);
          const layout = await page.evaluate(() => {
            const main = document.querySelector(".pf-v6-c-page__main-container") ?? document.documentElement;
            return { doc: document.documentElement.scrollWidth - document.documentElement.clientWidth, main: main.scrollWidth - main.clientWidth, text: document.body.innerText };
          });
          assert.ok(layout.doc <= 0 && layout.main <= 0, `${state} ${width} ${theme}: no sideways scroll (${layout.doc}, ${layout.main})`);
          assert.doesNotMatch(layout.text, /\{\{|undefined|NaN|\[object|null/, `${state} ${width} ${theme}: no leftover placeholder`);
          if (state === "plan") {
            const [plan, mine] = await Promise.all([panel(page).getByRole("heading", { name: "Adopt abc-rnd" }).boundingBox(),
              panel(page).getByRole("heading", { name: "Your adoption" }).boundingBox()]);
            assert.equal(mine.x > plan.x, width >= 768, `${state} ${width}: the adoption box is ${width >= 768 ? "beside" : "below"} the plan`);
          }
          await page.screenshot({ path: join(width === 820 ? out : adoptShots, `26-${state}-${width}-${theme}.png`), fullPage: true });
          if (width !== 820) {
            const scan = await axeAtRest(page);
            scans++;
            assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe on ${state} at ${width} ${theme}`);
          }
        }
        assert.deepEqual(errors, []);
        await context.close();
      }
      console.log(`  ${state}: 3 widths, 2 themes, ${scans} axe scans`);
    });
  }

  // #749, seen on CRC in run 46: the candidate cmapi-adopt-demo, whose "Adopt cmapi-adopt-demo" ran past its button at 390 px,
  // and a reader that could not count ServiceAccounts or RoleBindings, whose "Not adopted" read "and An unknown number of".
  // The stand-in's own answers, with only the name and the two counts changed (routed in the browser, as the API would send them).
  const LONG = "cmapi-adopt-demo";
  // UPDATE_COMMITTED_SCREENSHOTS=1 writes the pull request's pictures to screenshots/749-adopt, as 26-L does to 26-adopt.
  const shots749 = process.env.UPDATE_COMMITTED_SCREENSHOTS === "1" ? join(app, "screenshots", "749-adopt") : out;
  mkdirSync(shots749, { recursive: true });
  async function adoptDemo(page) {
    await page.route((url) => url.href.startsWith(`${api.url}/api/v1/clusters/CRC/`) && /\/adoption\/candidates$|:adopt$/.test(url.pathname), async (route) => {
      const req = route.request();
      if (req.method() === "OPTIONS") return route.continue();
      const response = await route.fetch({ url: req.url().replace(`/namespaces/${LONG}:adopt`, "/namespaces/abc-rnd:adopt") });
      const body = await response.json();
      if (req.url().includes("/adoption/candidates")) body.items = body.items.map((i) => (i.name === "abc-rnd" ? { ...i, name: LONG } : i));
      else body.adoption = { ...body.adoption, notAdopted: { ServiceAccount: null, RoleBinding: null } };
      return route.fulfill({ response, json: body });
    });
    await open(page, "#namespaces?view=adopt&cluster=CRC");
    return panel(page).getByRole("button", { name: `Adopt ${LONG}`, exact: true });
  }
  await check("749 at 390 px a long candidate's Adopt button keeps its text inside its border, with the full name as its name and tooltip; Not adopted reads as one sentence", async () => {
    const { context, page, errors } = await fresh({ user: "requester", clusters: NS_CLUSTERS, width: 390 });
    const button = await adoptDemo(page);
    await button.waitFor();
    await settle(page);
    await page.screenshot({ path: join(shots749, "749-candidates-390-light.png"), fullPage: true });
    const fit = await button.evaluate((el) => {
      const box = el.getBoundingClientRect();
      const right = Math.max(...[...el.querySelectorAll("*")].map((n) => n.getBoundingClientRect().right));
      return { over: el.scrollWidth - el.clientWidth, past: right - box.right, page: box.right - document.documentElement.clientWidth,
        text: el.textContent };
    });
    assert.ok(fit.over <= 0, `the button's text overflows it by ${fit.over} px`);
    assert.ok(fit.past <= 0, `the button's text runs ${fit.past} px past its border`);
    assert.ok(fit.page <= 0, `the button runs ${fit.page} px past the page`);
    assert.equal(fit.text, `Adopt ${LONG}`, "the whole text is in the page, cut only by CSS");
    await button.hover();
    await page.getByRole("tooltip").getByText(`Adopt ${LONG}`, { exact: true }).waitFor();
    const scan = await axeAtRest(page);
    assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], "axe at 390");
    await button.click();
    await page.getByLabel("Justification (required)").fill("Bring cmapi-adopt-demo under cmapi");
    await adoptCheck(page).click();
    await panel(page).locator("#adopt-status").getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    await panel(page).getByText("An unknown number of ServiceAccounts and an unknown number of RoleBindings stay unmanaged: adoption takes the "
      + "Namespace, ResourceQuotas and LimitRanges only.", { exact: true }).waitFor();
    // The phone's view of the plan at its "Not adopted" heading.
    await panel(page).getByRole("heading", { name: "Not adopted" }).evaluate((el) => el.scrollIntoView({ block: "center" }));
    await settle(page);
    await page.screenshot({ path: join(shots749, "749-plan-390-light.png") });
    assert.deepEqual(errors, []);
    await context.close();
  });

  // #739: self-service adoption, and the missing metadata asked for in the Adopt form and later in the Namespaces tab. The
  // candidates sample names what abc-rnd lacks (missingKeys): Team and Team DL required, three optional keys behind "More".
  const TEAM_DL = "abc-team@ephico2real.com";
  async function adoptWithMetadata(page) {
    await open(page, "#namespaces?view=adopt&cluster=CRC");
    await panel(page).getByRole("button", { name: "Adopt abc-rnd" }).click();
    await panel(page).getByLabel("Team (required)", { exact: true }).fill("abc");
    await panel(page).getByLabel("Team DL (required)", { exact: true }).fill(TEAM_DL);
    await page.getByLabel("Justification (required)").fill("Bring abc-rnd under cmapi");
    await adoptCheck(page).click();
    await panel(page).locator("#adopt-status").getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
  }
  /** An adopted namespace whose Git and cluster lack the derived name, the mnemonic that starts it, and the line of business. */
  const adoptedRecord = () => {
    const rec = namespaceRecord({ name: "abc-legacy-dev", prefix: "abc", team: "legacy" });
    for (const key of ["name", "company.net/mnemonic", "company.net/lob"]) { delete rec.git.labels[key]; delete rec.live.labels[key]; }
    return rec;
  };
  async function openMissing(page) {
    await open(page, "#namespaces?cluster=CRC&ns=abc-legacy-dev");
    await panel(page).getByText("abc-legacy-dev lacks 3 required keys").waitFor();
    await panel(page).getByRole("button", { name: "Add missing metadata" }).click();
    await panel(page).getByRole("heading", { name: "Missing metadata" }).waitFor();
  }

  await check("739-A a requester adopts abc-rnd and adds its missing metadata in the same form: the fields, the dry run and the request carry it", async () => {
    const { context, page, errors } = await fresh({ user: "requester", clusters: NS_CLUSTERS });
    await open(page, "#namespaces?view=adopt&cluster=CRC");
    await panel(page).getByRole("button", { name: "Adopt abc-rnd" }).click();
    await panel(page).getByRole("heading", { name: "Missing metadata" }).waitFor();
    await panel(page).getByText("Still missing after this adoption: Team, Team DL.").waitFor();
    await panel(page).getByRole("button", { name: "More: 3 optional keys" }).waitFor();
    await adoptWithMetadata(page);
    const [dry] = adoptPosts();
    assert.deepEqual(dry.body, { justification: "Bring abc-rnd under cmapi", labels: { "cmapi.net/team": "abc" }, annotations: { "cmapi.net/team-dl": TEAM_DL } });
    assert.match(await adoptStatus(page), /2 keys added/);
    const added = panel(page).getByRole("list", { name: "Keys this adoption adds" });
    assert.deepEqual(await added.locator("li").allInnerTexts(), ["label cmapi.net/team: abc", `annotation cmapi.net/team-dl: ${TEAM_DL}`]);
    assert.equal(await panel(page).getByRole("list", { name: "Findings" }).getByText("missing-required-key").count(), 0, "a key added is no longer a finding");
    assert.equal(await panel(page).getByText(/Still missing after this adoption/).count(), 0);
    await adoptSubmit(page).click();
    await panel(page).getByText(/Request req-\d{8}-8\d{3} submitted \(202\)\./).waitFor();
    const writes = adoptPosts().filter((c) => !c.query.dryRun);
    assert.equal(writes.length, 1);
    assert.deepEqual(writes[0].body, dry.body, "Submit sends the body that was checked");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("739-B a value that breaks its rule stops Check under its field, and an empty field adds nothing", async () => {
    const { context, page, errors } = await fresh({ user: "requester", clusters: NS_CLUSTERS });
    await open(page, "#namespaces?view=adopt&cluster=CRC");
    await panel(page).getByRole("button", { name: "Adopt abc-rnd" }).click();
    await panel(page).getByLabel("Team (required)", { exact: true }).fill("Not A Team");
    await page.getByLabel("Justification (required)").fill("Bring abc-rnd under cmapi");
    await adoptCheck(page).click();
    await panel(page).getByText(/^Missing metadata: Team: /).waitFor();
    assert.equal(adoptPosts().length, 0, "nothing is sent while a field is refused");
    await panel(page).getByLabel("Team (required)", { exact: true }).fill("");
    await adoptCheck(page).click();
    await panel(page).locator("#adopt-status").getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    assert.deepEqual(adoptPosts()[0].body, { justification: "Bring abc-rnd under cmapi" }, "with no field filled, the adoption of #26 is sent");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("739-H the API's adoption-key-held refusal is shown, and nothing is submitted", async () => {
    const { context, page, errors } = await fresh({ user: "requester", clusters: NS_CLUSTERS });
    expectedStatus = [422];
    // The stand-in holds every key that the candidate does not lack; the portal offers only the keys it lacks, so this is
    // what a namespace that gained the key since the list was read answers.
    api.state.answers = [{ route: "POST /api/v1/clusters/CRC/namespaces/abc-rnd:adopt", status: 422, body: SAMPLES.problems["adoption-key-held"].response.body }];
    await open(page, "#namespaces?view=adopt&cluster=CRC&adopt=abc-rnd");
    await panel(page).getByLabel("Team (required)", { exact: true }).fill("abc");
    await page.getByLabel("Justification (required)").fill("Bring abc-rnd under cmapi");
    await adoptCheck(page).click();
    await panel(page).getByText("The check failed: adoption-key-held").waitFor();
    assert.equal(await adoptSubmit(page).getAttribute("aria-disabled"), "true");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("739-N Add missing metadata: an adopted namespace offers the same fields as a change, its derived and prefix keys with their one value", async () => {
    const { context, page, errors } = await fresh({ user: "requester", clusters: NS_CLUSTERS, metadataKeys: KEYS_479, namespaces: [adoptedRecord(), ...namespacesOfMockup()] });
    await openMissing(page);
    const name = panel(page).getByLabel("Name (required)", { exact: true });
    const mnemonic = panel(page).getByLabel("Mnemonic (required)", { exact: true });
    assert.equal(await name.inputValue(), "abc-legacy-dev");
    assert.equal(await mnemonic.inputValue(), "abc");
    assert.equal(await name.getAttribute("readonly"), "", "a derived key is read-only");
    assert.equal(await mnemonic.getAttribute("readonly"), "", "the key that starts the name is read-only");
    const lob = panel(page).getByLabel("Line of business (required)", { exact: true });
    await lob.waitFor();
    assert.equal(await page.evaluate(() => document.activeElement?.id), await lob.getAttribute("id"), "the first field to type has the focus");
    await lob.fill("amgsst");
    await page.locator("#nsx-why").fill("The metadata the adoption lacked");
    await panel(page).getByRole("button", { name: "Check (dry run)" }).click();
    await panel(page).locator("#nsx-status").getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    const patches = () => api.state.seen.filter((c) => c.method === "PATCH" && c.path === "/api/v1/clusters/CRC/namespaces/abc-legacy-dev/metadata");
    assert.deepEqual(patches()[0].body.labels, { name: "abc-legacy-dev", "company.net/mnemonic": "abc", "company.net/lob": "amgsst" });
    // The owner's decision 2 on #26: a key is added only when someone chooses to. Clearing Add leaves it out, and a finding.
    await panel(page).getByRole("checkbox", { name: "Add Mnemonic" }).uncheck();
    await panel(page).getByRole("button", { name: "Check (dry run)" }).click();
    await panel(page).locator("#nsx-status").getByText("The check passed (dry run, 200). Nothing is written yet.").waitFor();
    assert.deepEqual(patches()[1].body.labels, { name: "abc-legacy-dev", "company.net/lob": "amgsst" });
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("739-F a missing derived or prefix key is unlocked in the table too: Add gives its one value, Undo takes it back", async () => {
    const { context, page, errors } = await fresh({ user: "requester", clusters: NS_CLUSTERS, metadataKeys: KEYS_479, namespaces: [adoptedRecord(), ...namespacesOfMockup()] });
    await open(page, "#namespaces?cluster=CRC&ns=abc-legacy-dev");
    await panel(page).getByRole("button", { name: "Add Mnemonic as abc" }).click();
    await panel(page).getByText("company.net/mnemonic   (new) → abc").waitFor();
    await panel(page).getByRole("button", { name: "Do not add Mnemonic" }).click();
    await panel(page).getByRole("button", { name: "Add Mnemonic as abc" }).waitFor();
    assert.deepEqual(errors, []);
    await context.close();
    // A namespace that lacks nothing offers nothing.
    const other = await fresh({ user: "requester", clusters: NS_CLUSTERS, metadataKeys: KEYS_479, namespaces: namespacesOfMockup() });
    await open(other.page, "#namespaces?cluster=CRC&ns=abc-ledger-dev");
    await panel(other.page).locator("table[aria-label='Labels and annotations of abc-ledger-dev']").waitFor();
    assert.equal(await panel(other.page).getByText("Add missing metadata").count(), 0);
    assert.deepEqual(other.errors, []);
    await other.context.close();
  });

  // The two #739 screens at 390, 820 and 1440 px in each theme, axe at phone and desktop width; the screenshots at 390 and 1440
  // are the pull request's evidence (UPDATE_COMMITTED_SCREENSHOTS=1 writes them to screenshots/739-missing-metadata).
  const missingShots = process.env.UPDATE_COMMITTED_SCREENSHOTS === "1" ? join(app, "screenshots", "739-missing-metadata") : join(out, "739-missing-metadata");
  mkdirSync(missingShots, { recursive: true });
  for (const [state, options, reach] of [["adopt-metadata", {}, adoptWithMetadata],
    ["add-missing", { metadataKeys: KEYS_479, namespaces: [adoptedRecord()] }, openMissing]]) {
    await check(`739-L ${state} at 390, 820 and 1440 px in each theme, and axe at phone and desktop width`, async () => {
      let scans = 0;
      for (const width of [390, 820, 1440]) {
        const { context, page, errors } = await fresh({ user: "requester", clusters: NS_CLUSTERS, width, ...options });
        await reach(page);
        const height = await page.evaluate(() => Math.max(...[...document.querySelectorAll("*")].map((el) => el.scrollHeight)));
        await page.setViewportSize({ width, height: height + 200 });
        for (const theme of ["light", "dark"]) {
          await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
          await settle(page);
          const layout = await page.evaluate(() => {
            const main = document.querySelector(".pf-v6-c-page__main-container") ?? document.documentElement;
            return { doc: document.documentElement.scrollWidth - document.documentElement.clientWidth, main: main.scrollWidth - main.clientWidth, text: document.body.innerText };
          });
          assert.ok(layout.doc <= 0 && layout.main <= 0, `${state} ${width} ${theme}: no sideways scroll (${layout.doc}, ${layout.main})`);
          assert.doesNotMatch(layout.text, /\{\{|undefined|NaN|\[object|null/, `${state} ${width} ${theme}: no leftover placeholder`);
          await page.screenshot({ path: join(width === 820 ? out : missingShots, `739-${state}-${width}-${theme}.png`), fullPage: true });
          if (width !== 820) {
            const scan = await axeAtRest(page);
            scans++;
            assert.deepEqual(scan.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.html}`), [], `axe on ${state} at ${width} ${theme}`);
          }
        }
        assert.deepEqual(errors, []);
        await context.close();
      }
      console.log(`  ${state}: 3 widths, 2 themes, ${scans} axe scans`);
    });
  }

  await check("sign out ends the session at the issuer", async () => {
    const { context, page, errors } = await fresh();
    await open(page);
    await page.getByRole("button", { name: "Sign out" }).click();
    await page.waitForURL((url) => url.href.startsWith(AUTH));
    const logout = issuer.state.seen.find((s) => s.what === "logout");
    assert.ok(logout, "the browser went to the end-session endpoint");
    assert.equal(logout.query.post_logout_redirect_uri, portal.page);
    assert.equal(logout.method, "POST", "a form POST, as OpenID Connect RP-Initiated Logout 1.0 permits");
    assert.equal(logout.url, "/realms/cmapi/protocol/openid-connect/logout", "no query: no token is in the logout URL");
    assert.match(logout.query.id_token_hint, /^[\w-]+\.[\w-]+\.[\w-]+$/, "the ID token is the hint, in the body, so the issuer asks no question");
    assert.equal(logout.query.client_id, "cmapi-portal");
    assert.deepEqual(errors, []);
    await context.close();
  });

  console.log(`ok - portal on the API: ${done.length} checks, ${browser.browserType().name()} ${browser.version()}`);
} catch (error) {
  console.error(error);
  process.exitCode = 1;
} finally {
  // A check that timed out can still hold the browser: do not wait for it longer than this.
  await Promise.race([browser.close(), new Promise((resolve) => setTimeout(resolve, 5000))]);
  portal.close();
  api.close();
  issuer.close();
  // The servers keep their sockets open for a moment. The result is known, so end now.
  process.exit(process.exitCode ?? 0);
}
