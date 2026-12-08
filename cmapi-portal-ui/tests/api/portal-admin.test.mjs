#!/usr/bin/env node
// The Admin tab, the KPIs tab's Reports card and the Policies tab's bundle card on the API (stories #26 and #27), against the
// built portal (dist/), the stand-in issuer and the stand-in API (tests/api/standin.mjs, standin-admin.mjs). Stage: built-mocked.
// It proves what the browser does and what the stand-in holds to the service's source; it does not prove the real service or a
// cluster. PW_CHANNEL=chrome runs it in the installed Chrome, PW_HEADED=1 shows the window, CHECK=A-R,A-P runs some checks.
import assert from "node:assert/strict";
import { mkdirSync, readdirSync, readFileSync } from "node:fs";
import { Readable } from "node:stream";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { AxeBuilder } from "@axe-core/playwright";
import { chromium } from "playwright";
import { withoutProposed } from "../proposed.mjs";
import { adminState, OP_TEMPLATES, operationRow, RELOADED as STAND_IN_RELOADED, RESTART as STAND_IN_RESTART } from "./standin-admin.mjs";
import { apiHandler, SAMPLES, servePortal, startApi, startIssuer, USERS } from "./standin.mjs";

const app = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const repo = join(app, "..");
const out = join(app, "test-output", "api", "admin");
mkdirSync(out, { recursive: true });
const source = (path) => readFileSync(join(repo, path), "utf8");
const { RELOADED, RESTART, TEMPLATES, instanceForbiddenText } = await import("../../src/portal/admin.ts");
// What the stand-in answers from samples.json (standin-admin.mjs): the running operation it seeds from operations_start, the
// commit log of admin_git_log and the namespaces of reports_namespaces. Each regeneration of samples.json records a real run, with
// a new operation id, merge commit, request id and creation time, so these are read from the sample, never written here (#993).
const RUN_ID = SAMPLES.operations.operations_start.response.body.operationId;
const GIT_LOG = SAMPLES.operations.admin_git_log.response.body.log;
const CREATED = SAMPLES.operations.reports_namespaces.response.body.items;
// The day that the Namespaces created table shows for a creation time: its UTC date, as Dec 4.
const createdDay = (iso) => new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });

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

// ---------------------------------------------------------------------------------------------------- with no browser

/** The stand-in's handler with no listener, as tests/api/standin.test.mjs calls it: one call, its status and its body. */
function standIn() {
  const { handle, state } = apiHandler({ issuer: { whoHas: (token) => USERS[token] ?? null }, portalOrigin: () => "" });
  const call = async (method, path, user, { body, key } = {}) => {
    const req = Readable.from(body === undefined ? [] : [JSON.stringify(body)]);
    Object.assign(req, { method, url: path, headers: { authorization: `Bearer ${user}`, ...(key === undefined ? {} : { "idempotency-key": key }) } });
    let status, text = "";
    await handle(req, { writeHead: (s) => { status = s; }, end: (data = "") => { text = data; }, flushHeaders: () => undefined }).catch(() => undefined);
    return { status, body: text ? JSON.parse(text) : null };
  };
  return { call, state };
}

/** A Python tuple of texts in the service's source: NAME = ("a", "b", ...). */
function pyTuple(text, name) {
  const found = new RegExp(`^${name} = \\(([^)]*)\\)`, "m").exec(text);
  assert.ok(found, `${name} is in the source`);
  return [...found[1].matchAll(/"([^"]+)"/g)].map((m) => m[1]);
}

let portal, issuer, api, browser;
try {
  await check("A-F the files of a reload are the service's (core/reload.py), in the portal and the stand-in", async () => {
    const reload = source("cmapi/src/cmapi/core/reload.py");
    assert.deepEqual(RELOADED, pyTuple(reload, "RELOADED"));
    assert.deepEqual(RESTART, pyTuple(reload, "RESTART"));
    assert.deepEqual(STAND_IN_RELOADED, RELOADED);
    assert.deepEqual(STAND_IN_RESTART, RESTART);
  });

  await check("A-T the templates the tab offers are the service's: required parameters, permissions and scope (ops/templates/*.yaml)", async () => {
    const dir = join(repo, "cmapi/src/cmapi/ops/templates");
    const yaml = Object.fromEntries(readdirSync(dir).filter((f) => f.endsWith(".yaml")).map((f) => [f.replace(/\.yaml$/, ""), readFileSync(join(dir, f), "utf8")]));
    for (const [name, def] of Object.entries(TEMPLATES)) {
      const text = yaml[name];
      assert.ok(text, `${name} is a template of the service`);
      const required = [...text.matchAll(/\{name: ([\w-]+), type: \w+, required: true/g)].map((m) => m[1]);
      const perms = (/^permissions: \[([^\]]*)\]/m.exec(text)?.[1] ?? "").split(",").map((p) => p.trim()).filter(Boolean);
      const scope = /^scope: ([\w-]+)/m.exec(text)[1];
      assert.deepEqual(def.params, required, `${name}: its required parameters`);
      assert.deepEqual(def.perms, perms, `${name}: what its starter needs beside operations:run`);
      assert.equal(def.instance, scope === "instance", `${name}: a run of the whole instance`);
      assert.deepEqual(OP_TEMPLATES[name].required, required, `the stand-in's ${name}`);
      assert.deepEqual(OP_TEMPLATES[name].perms, perms, `the stand-in's ${name}`);
      assert.equal(OP_TEMPLATES[name].scope, scope, `the stand-in's ${name}`);
    }
    // The mockup offers these three; the fourth, rebuild-verify, has no screen in the approved round.
    assert.deepEqual(Object.keys(TEMPLATES).sort(), ["cluster-onboard", "reconcile", "tiers-rerender"]);
  });

  await check("A-W each refusal the tab words is the service's", async () => {
    // Python joins string literals that stand next to each other; so does this read of the source.
    const operations = source("cmapi/src/cmapi/routers/operations.py").replace(/"\s*\n\s*"/g, "");
    assert.ok(operations.includes(`"in every environment: this operation acts on the whole instance or on a cluster with no environment"`), "the 403 of a run of the whole instance");
    assert.ok(operations.includes(`f"{operation_id} ended {row.phase}", state=row.phase`), "the 409 of a cancel of a run that ended");
    const me = { access: { permissions: ["operations:run"] } };
    assert.equal(instanceForbiddenText(me, "approvals:pause"), `403 forbidden: "Missing permission approvals:pause in every environment: this operation acts on the whole instance or on a cluster with no environment"`);
    assert.equal(instanceForbiddenText(me, "operations:run").slice(0, 26), "403 environment-forbidden:");
    const authz = source("cmapi/src/cmapi/core/authz.py").replace(/"\s*\n\s*f?"/g, "");
    assert.ok(authz.includes(`f"Missing permission {permission}: no role in your token grants it (roles: {sorted(who.roles) or 'none'})"`), "the 403 of a permission held nowhere");
    const admin = source("cmapi/src/cmapi/routers/admin.py");
    assert.ok(admin.includes(`"reload-needs-restart", f"{', '.join(exc.restart)} changed: a reload replaces only "`) && admin.includes("files=exc.restart"), "409 reload-needs-restart names its files");
  });

  await check("A-S the stand-in refuses what the service refuses", async () => {
    const s = standIn();
    // The admin routes: their permission held anywhere (routers/__init__.py require), no dry run (docs.py refuse_dry_run).
    assert.equal((await s.call("POST", "/api/v1/admin/reload", "operator")).body.detail, "Missing permission admin:reload: no role in your token grants it (roles: ['cmapi-operator'])");
    assert.equal((await s.call("POST", "/api/v1/admin/reload?dryRun=true", "admin")).body.code, "dry-run-not-supported");
    assert.equal((await s.call("POST", "/api/v1/admin/reload", "admin")).status, 200);
    assert.equal((await s.call("POST", "/api/v1/admin/auto-approval:pause", "operator", { body: { reason: "x" } })).status, 403);
    assert.equal((await s.call("POST", "/api/v1/admin/auto-approval:pause", "admin", { body: {} })).body.code, "validation-failed");
    assert.equal((await s.call("POST", "/api/v1/admin/auto-approval:pause", "admin", { body: { reason: "x", by: "y" } })).body.code, "validation-failed");
    assert.equal((await s.call("GET", "/api/v1/admin/auto-approval", "relay")).status, 200, "requests:read is enough to read the switch");
    assert.equal((await s.call("GET", "/api/v1/admin/integrations", "relay")).status, 403, "the relay has no clusters:read");
    assert.equal((await s.call("GET", "/api/v1/admin/git-log", "viewer")).status, 403);
    // The start: the key first, then the template, its parameters, where it acts and its permissions (routers/operations.py start).
    const tier = { template: "tiers-rerender", parameters: { tier: "small", environments: ["dev"] } };
    assert.equal((await s.call("POST", "/api/v1/operations", "operator", { body: tier })).body.code, "idempotency-key-required");
    assert.equal((await s.call("POST", "/api/v1/operations", "viewer", { body: tier, key: "k" })).status, 403);
    assert.equal((await s.call("POST", "/api/v1/operations", "operator", { body: { template: "nope" }, key: "k0" })).body.code, "operation-template-unknown");
    assert.deepEqual((await s.call("POST", "/api/v1/operations", "operator", { body: { template: "tiers-rerender", parameters: { tier: "small" } }, key: "k1" })).body.errors.map((e) => e.field), ["parameters.environments"]);
    const first = await s.call("POST", "/api/v1/operations", "operator", { body: tier, key: "k2" });
    assert.equal(first.status, 202);
    assert.equal(first.body.parameters.batchSize, 20, "the defaults are the template's");
    const again = await s.call("POST", "/api/v1/operations", "operator", { body: tier, key: "k2" });
    assert.equal(again.body.operationId, first.body.operationId, "the same key and body: the run that the key started");
    assert.equal((await s.call("POST", "/api/v1/operations", "operator", { body: { ...tier, parameters: { tier: "large", environments: ["dev"] } }, key: "k2" })).body.code, "idempotency-replay");
    assert.equal((await s.call("POST", "/api/v1/operations", "rndOperator", { body: tier, key: "k3" })).body.code, "environment-forbidden");
    const reconcile = await s.call("POST", "/api/v1/operations", "operator", { body: { template: "reconcile", parameters: {} }, key: "k4" });
    assert.equal(reconcile.body.detail, "Missing permission approvals:pause in every environment: this operation acts on the whole instance or on a cluster with no environment");
    assert.equal((await s.call("POST", "/api/v1/operations", "admin", { body: { template: "reconcile", parameters: {} }, key: "k5" })).status, 202);
    // A replay is checked as the start was (start, `held`): the template's permissions too, for a grant narrower now.
    USERS.admin.role = "cmapi-operator";
    try {
      const replay = await s.call("POST", "/api/v1/operations", "admin", { body: { template: "reconcile", parameters: {} }, key: "k5" });
      assert.deepEqual([replay.status, replay.body.detail], [403, "Missing permission approvals:pause in every environment: this operation acts on the whole instance or on a cluster with no environment"]);
    } finally {
      USERS.admin.role = "cmapi-admin";
    }
    // cluster-onboard's start check (ops/__init__.py, _check_cluster_id): its cluster-id is a cluster ID, the service's pattern (#891).
    const pattern = /^CLUSTER_ID_PATTERN = r"([^"]+)"/m.exec(source("cmapi/src/cmapi/core/models.py"))?.[1];
    assert.ok(pattern && source("cmapi-portal-ui/tests/api/standin-admin.mjs").includes(`/${pattern}/`), "the stand-in's pattern of a cluster ID is core/models.py's CLUSTER_ID_PATTERN (#891)");
    const badId = await s.call("POST", "/api/v1/operations", "admin", { body: { template: "cluster-onboard", parameters: { "cluster-id": "not a cluster!" } }, key: "k7" });
    assert.deepEqual([badId.status, badId.body.code, badId.body.errors.map((e) => e.field)], [422, "validation-failed", ["parameters.cluster-id"]]);
    // #1030: no Kubernetes label value ends in `_`, so neither does a cluster ID.
    const trailing = await s.call("POST", "/api/v1/operations", "admin", { body: { template: "cluster-onboard", parameters: { "cluster-id": "QA_" } }, key: "k10" });
    assert.deepEqual([trailing.status, trailing.body.code, trailing.body.errors.map((e) => e.field)], [422, "validation-failed", ["parameters.cluster-id"]]);
    // OperationStart forbids a field it does not name (core/models.py, Api: extra="forbid").
    assert.equal((await s.call("POST", "/api/v1/operations", "operator", { body: { ...tier, force: true }, key: "k8" })).body.code, "validation-failed");
    assert.equal((await s.call("POST", "/api/v1/operations", "operator", { body: { template: "tiers-rerender", parameters: "small" }, key: "k9" })).body.code, "validation-failed");
    s.state.admin.engine = "down";
    assert.equal((await s.call("POST", "/api/v1/operations", "admin", { body: tier, key: "k6" })).body.code, "operations-engine-unavailable");
    // The list and one run: where the caller acts only.
    assert.equal((await s.call("GET", "/api/v1/operations", "rndOperator")).body.items.length, 0, "a run in dev, and a run of the whole instance, are not an rnd operator's");
    assert.equal((await s.call("GET", "/api/v1/operations?limit=7", "admin")).status, 200, "a limit up to 200");
    assert.equal((await s.call("GET", "/api/v1/operations?limit=500", "admin")).body.code, "invalid-limit");
    assert.equal((await s.call("GET", "/api/v1/operations?cursor=nope", "admin")).body.code, "invalid-cursor");
    const ended = await s.call("POST", "/api/v1/operations/op-20261203-a1b2c3d4:cancel", "admin");
    assert.deepEqual([ended.status, ended.body.code, ended.body.state], [409, "invalid-transition", "Succeeded"]);
    const cancelled = await s.call("POST", `/api/v1/operations/${first.body.operationId}:cancel`, "operator");
    assert.equal(cancelled.status, 200);
    assert.equal(cancelled.body.cancelRequestedBy, "cmapi.operator");
    assert.equal((await s.call("GET", "/api/v1/operations/op-none", "admin")).body.code, "object-not-found");
    // The reports: reports:read; a month is YYYY-MM, and one with no export is 404.
    assert.equal((await s.call("GET", "/api/v1/reports/kpis", "viewer")).status, 403);
    assert.equal((await s.call("GET", "/api/v1/reports/kpis?month=2026-13", "operator")).body.code, "validation-failed");
    assert.equal((await s.call("GET", "/api/v1/reports/kpis?month=2020-01", "operator")).body.code, "object-not-found");
    assert.equal((await s.call("GET", "/api/v1/reports/kpis", "operator")).body.month, "2026-11", "the newest month without one");
    assert.equal((await s.call("GET", "/api/v1/reports/quota-efficiency?sort=size", "operator")).body.code, "invalid-sort");
    assert.equal((await s.call("GET", "/api/v1/policies", "relay")).status, 403, "the bundle needs objects:read");
  });

  // ---------------------------------------------------------------------------------------------------- in the browser
  // No browser for a run of the checks above alone (CHECK=A-F,A-T,A-W,A-S).
  const BROWSER_CHECKS = ["A-L", "A-I", "A-R", "A-P", "A-O", "A-D", "A-N", "A-C", "A-G", "A-E", "R-K", "B-1", "A-6", "A-V1440", "A-V820", "A-V390"];
  if (!process.env.CHECK || BROWSER_CHECKS.some((name) => process.env.CHECK.split(",").some((prefix) => name.startsWith(prefix) || prefix.startsWith(name)))) {
    issuer = await startIssuer({ redirectUris: () => [portal.page] });
    api = await startApi({ issuer, portalOrigin: () => portal.origin });
    const CONFIG = { apiUrl: api.url, issuer: issuer.url, clientId: "cmapi-portal", audience: "cmapi-nonprod", instance: "nonprod", displayName: "Non-production", environments: ["rnd", "dev"], otherInstances: {} };
    portal = await servePortal(join(app, "dist"), () => CONFIG);
    browser = await chromium.launch({ channel: process.env.PW_CHANNEL, headless: !process.env.PW_HEADED });
  }
  let expected = [];

  /** A new browser profile signed in as `user`, the stand-in's admin answers fresh, and `admin` merged over them. */
  async function fresh({ user = "admin", width = 1440, admin = {}, plugins = SAMPLES.operations.admin_plugins.response.body } = {}) {
    issuer.state.user = USERS[user];
    issuer.state.sessions = true;
    issuer.state.lifetime = 300;
    Object.assign(api.state, { mode: "ok", delayMs: 0, hold: null, seen: [], answers: [], lose: new Set(), cut: new Set(), plugins, admin: { ...adminState(), ...admin } });
    expected = [];
    const context = await browser.newContext({ viewport: { width, height: 1000 } });
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    const errors = [];
    page.on("console", (m) => {
      if (m.type() !== "error") return;
      const status = /status of (\d{3})/.exec(m.text())?.[1];
      if (!status || !expected.includes(Number(status))) errors.push(`${m.text()} (${m.location().url})`);
    });
    page.on("pageerror", (e) => errors.push(e.message));
    return { context, page, errors };
  }
  const open = async (page, hash = "#admin") => {
    await page.goto(portal.page + hash);
    await page.locator("[role=tablist]").waitFor();
  };
  const tabpanel = (page) => page.getByRole("tabpanel");
  const card = (page, title) => tabpanel(page).locator(".pf-v6-c-card").filter({ has: page.getByRole("heading", { name: title, exact: true }) }).first();
  const confirmation = (page, title) => page.getByRole("group", { name: title });
  const calls = (method, path) => api.state.seen.filter((c) => c.method === method && c.path === path);
  const rowsOf = (locator) => locator.locator("tbody tr").evaluateAll((trs) => trs.map((tr) => [...tr.children].map((td) => td.innerText.replace(/\s+/g, " ").trim())));
  const focused = (page) => page.evaluate(() => ({ id: document.activeElement?.id ?? "", role: document.activeElement?.getAttribute("role") ?? "", text: document.activeElement?.textContent ?? "" }));

  await check("A-L the Admin tab shows to everyone with clusters:read, and each card and action to its own permission", async () => {
    {
      const { context, page, errors } = await fresh({ user: "relay" });
      await open(page, "#requests");
      assert.ok(!(await page.getByRole("tab").allInnerTexts()).includes("Admin"), "no Admin tab without clusters:read");
      await context.close();
      assert.deepEqual(errors, []);
    }
    {
      // A site's own role with clusters:read alone: the tab shows, and no card that needs another permission is read.
      const { context, page, errors } = await fresh({ user: "inventory" });
      await open(page);
      await card(page, "Plugins").locator("tbody tr").first().waitFor();
      const sw = card(page, "Auto-approval");
      await sw.getByText("Not shown: requests:read is not granted").waitFor();
      assert.match(await sw.innerText(), /The switch needs requests:read, which site\.inventory's roles do not grant \(site-inventory\)\./);
      assert.equal(await page.locator("#ad-sw").count(), 0, "no switch to press without its state");
      await card(page, "Operations").getByText("Not shown: operations:run is not granted").waitFor();
      assert.deepEqual(["/api/v1/admin/auto-approval", "/api/v1/tiers", "/api/v1/operations", "/api/v1/admin/git-log"].filter((path) => calls("GET", path).length), [],
        "a card the person may not read sends no call");
      assert.deepEqual(errors, []);
      await context.close();
    }
    const { context, page, errors } = await fresh({ user: "viewer" });
    await open(page);
    assert.ok((await page.getByRole("tab").allInnerTexts()).includes("Admin"), "the viewer holds clusters:read");
    await card(page, "Plugins").locator("tbody tr").first().waitFor();
    // Operations and the commit log: not shown, and not read.
    await card(page, "Operations").getByText("Not shown: operations:run is not granted").waitFor();
    assert.match(await card(page, "Operations").innerText(), /Operations need operations:run, which cmapi\.viewer's roles do not grant \(cmapi-viewer\)\. cmapi-operator and cmapi-admin hold it\./);
    await card(page, "Recent commits · cluster-configs").getByText("Not shown: the commit log needs reports:read (cmapi-operator, cmapi-admin).").waitFor();
    assert.equal(calls("GET", "/api/v1/operations").length + calls("GET", "/api/v1/admin/git-log").length, 0, "a card the person may not read sends no call");
    // Reload and Pause: kept, off, with the API's 403 in text that the button names.
    for (const [id, label, permission] of [["ad-reload", "Reload rules", "admin:reload"], ["ad-sw", "Pause auto-approval", "approvals:pause"]]) {
      const button = page.locator(`#${id}`);
      assert.equal(await button.getAttribute("aria-disabled"), "true", label);
      assert.equal(await button.getAttribute("aria-describedby"), `${id}-why`);
      assert.equal(await page.locator(`#${id}-why`).innerText(), `${label.split(" ")[0]} needs ${permission}. The API answers 403 forbidden: "Missing permission ${permission}: no role in your token grants it (roles: ['cmapi-viewer'])".`);
      await button.click({ force: true });
    }
    assert.equal(await page.getByRole("group").count(), 0, "an action that is off opens nothing");
    assert.equal(calls("POST", "/api/v1/admin/reload").length, 0);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("A-I This instance and Plugins are the API's: the version, the integrations and the 21 plugins of GET /api/v1/admin/plugins", async () => {
    const plugins = structuredClone(SAMPLES.operations.admin_plugins.response.body);
    plugins.items.find((p) => p.name === "sa-tokens").disabledEnvironments = ["rnd"];
    plugins.items.find((p) => p.name === "directory").enabled = false;
    plugins.items.find((p) => p.name === "directory").version = null;
    const { context, page, errors } = await fresh({ user: "viewer", plugins });
    await open(page);
    const instance = card(page, "This instance");
    await instance.getByText("0.2.0 · commit unknown · component api").waitFor();
    const kv = await instance.locator(".pf-v6-c-description-list__group").evaluateAll((gs) => gs.map((g) => g.innerText.replace(/\s+/g, " ").trim()));
    assert.deepEqual(kv, ["API 0.2.0 · commit unknown · component api", "Instance nonprod · serves dev, rnd", "Delivery apply by default · syncSignal poll every 1s",
      "Operations engine builtin", "Events publisher none", "Policy engine kyverno · dev: audit, rnd: audit", "Clusters CRC connected"]);
    const rows = await rowsOf(card(page, "Plugins"));
    assert.equal(rows.length, 21, "every plugin the API lists, the core parts first");
    assert.deepEqual(rows.map((r) => r[0]), SAMPLES.operations.admin_plugins.response.body.items.map((p) => p.name));
    assert.deepEqual(rows[0], ["admin", "0.2.0", "core", "on"]);
    assert.deepEqual(rows.find((r) => r[0] === "sa-tokens"), ["sa-tokens", "0.2.0", "plugin", "off in rnd"]);
    assert.deepEqual(rows.find((r) => r[0] === "directory"), ["directory", "—", "plugin", "off"]);
    assert.equal(await card(page, "Plugins").locator("tbody tr", { hasText: "sa-tokens" }).locator(".pf-v6-c-label.pf-m-warning").count(), 1, "off is a warning");
    assert.equal(await card(page, "Plugins").locator("tbody tr", { hasText: "admin" }).first().locator(".pf-v6-c-label.pf-m-success").count(), 1, "on is a success");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("A-R Reload rules: a confirmation, one POST, the API's answer with each file's hash, the 409 with its files, and the focus", async () => {
    const { context, page, errors } = await fresh();
    await open(page);
    const reload = card(page, "Reload the rules");
    const files = await rowsOf(reload.locator("table[aria-label='Config files']"));
    assert.deepEqual(files.map((r) => r.slice(0, 2)), [...RELOADED.map((f) => [f, "reloads"]), ...RESTART.map((f) => [f, "needs a restart"])]);
    assert.ok(files.every((r) => r[2] === "—"), "no hash before a reload");
    await page.locator("#ad-reload").click();
    const panel = confirmation(page, "Reload the nonprod instance's rules?");
    await panel.waitFor();
    assert.equal((await focused(page)).id, "ad-reload-h-panel", "the focus moves into the confirmation");
    assert.match(await panel.innerText(), /Needs a restart\s*instance\.yaml, metadata-keys\.yaml/);
    assert.equal(calls("POST", "/api/v1/admin/reload").length, 0, "nothing is sent before the confirm");
    await panel.getByRole("button", { name: "Reload rules" }).click();
    await panel.getByText("200 OK · reloaded").waitFor();
    assert.equal(calls("POST", "/api/v1/admin/reload").length, 1);
    assert.deepEqual(calls("POST", "/api/v1/admin/reload")[0].query, {}, "no dry run: the route has none");
    assert.match(await panel.innerText(), /approval-rules\.yaml changed and is in place; the other files were unchanged\. The other processes follow within 30 s\./);
    assert.equal((await focused(page)).role, "status", "the answer takes the focus, in the region that was there before it");
    const hashes = Object.fromEntries((await rowsOf(reload.locator("table[aria-label='Config files']"))).map((r) => [r[0], r[2]]));
    // The recorded answer's hash, as the stand-in serves it: a change to the rules regenerates it (#1000; as #993 for the ids).
    assert.equal(hashes["approval-rules.yaml"], SAMPLES.operations.admin_reload.response.body.hashes["approval-rules.yaml"]);
    assert.equal(hashes["plugins.yaml"], "absent", "a file that is not there");
    await panel.getByRole("button", { name: "Close" }).click();
    assert.equal((await focused(page)).id, "ad-reload", "Close gives the focus back to Reload rules");
    // A file that needs a restart: 409, the files it names, nothing changed.
    api.state.admin.reloadMode = "restart";
    expected = [409];
    await page.locator("#ad-reload").click();
    await panel.getByRole("button", { name: "Reload rules" }).click();
    await panel.getByText("409 reload-needs-restart · not sent").waitFor();
    assert.match(await panel.innerText(), /Nothing changed: the running rules stay\. Restart the pods to take metadata-keys\.yaml\./);
    assert.match(await panel.innerText(), /"files": \[\s*"metadata-keys\.yaml"\s*\]/, "the problem as the API sent it");
    await panel.getByRole("button", { name: "Close" }).click();
    // Not now sends nothing.
    const before = calls("POST", "/api/v1/admin/reload").length;
    await page.locator("#ad-reload").click();
    await panel.getByRole("button", { name: "Not now" }).click();
    assert.equal(calls("POST", "/api/v1/admin/reload").length, before);
    assert.equal((await focused(page)).id, "ad-reload");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("A-P Pause and Resume auto-approval: a reason first, one POST with it, the switch as the API stores it", async () => {
    const { context, page, errors } = await fresh();
    await open(page);
    const sw = card(page, "Auto-approval");
    await sw.getByText("Running: approval-rules.yaml's auto-approval policies apply.").waitFor();
    assert.equal(await sw.locator(".pf-v6-c-label.pf-m-success").innerText(), "running");
    await page.locator("#ad-sw").click();
    const panel = confirmation(page, "Pause auto-approval on nonprod?");
    assert.equal((await focused(page)).id, "ad-sw-reason", "the focus moves to the reason");
    const confirm = panel.getByRole("button", { name: "Pause auto-approval" });
    assert.equal(await confirm.getAttribute("aria-disabled"), "true", "no reason, no pause");
    assert.equal(await page.locator("#ad-sw-status").innerText(), "Before Pause auto-approval: Reason: say why.");
    await confirm.click({ force: true });
    await page.locator("#ad-sw-reason").fill("   ");
    assert.equal(await confirm.getAttribute("aria-disabled"), "true", "spaces are not a reason");
    await page.locator("#ad-sw-reason").fill("incident 1234");
    assert.notEqual(await confirm.getAttribute("aria-disabled"), "true", "a reason, so the confirm is on");
    assert.equal(calls("POST", "/api/v1/admin/auto-approval:pause").length, 0, "the locked confirm sent nothing");
    await confirm.click();
    await panel.getByText("200 OK · paused").waitFor();
    assert.deepEqual(calls("POST", "/api/v1/admin/auto-approval:pause").map((c) => c.body), [{ reason: "incident 1234" }]);
    assert.match(await panel.innerText(), /Auto-approval is paused\. Every new request waits for its approvers\./);
    await panel.getByRole("button", { name: "Close" }).click();
    assert.equal(await sw.locator(".pf-v6-c-label.pf-m-warning").innerText(), "paused");
    assert.match(await sw.innerText(), /Paused by cmapi\.admin at [A-Z][a-z]{2} \d{1,2} \d{2}:\d{2}: incident 1234\. Every request waits for a person\./);
    assert.equal((await focused(page)).id, "ad-sw", "the focus is back on the switch's button");
    assert.equal(await page.locator("#ad-sw").innerText(), "Resume auto-approval");
    await page.locator("#ad-sw").click();
    const resume = confirmation(page, "Resume auto-approval on nonprod?");
    await page.locator("#ad-sw-reason").fill("incident 1234 closed");
    await resume.getByRole("button", { name: "Resume auto-approval" }).click();
    await resume.getByText("200 OK · running").waitFor();
    assert.deepEqual(calls("POST", "/api/v1/admin/auto-approval:resume").map((c) => c.body), [{ reason: "incident 1234 closed" }]);
    await resume.getByRole("button", { name: "Close" }).click();
    assert.match(await sw.innerText(), /Resumed by cmapi\.admin at [A-Z][a-z]{2} \d{1,2} \d{2}:\d{2}: incident 1234 closed\./);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("A-O Operations: the runs, one run's steps, a start with its Idempotency-Key kept across a lost answer, and reconcile's permission", async () => {
    const { context, page, errors } = await fresh({ user: "operator" });
    await open(page);
    const ops = card(page, "Operations");
    const table = ops.locator("table[aria-label='Operations']");
    await table.locator("tbody tr").first().waitFor();
    // The parameters in the order of the API's answer (the recorded sample's).
    assert.deepEqual((await rowsOf(table)).map((r) => r.slice(0, 4).concat(r[5], r[6])), [
      [RUN_ID, "tiers-rerender", "Running", "opal", "batchSize: 20 · environments: dev · maxOpenPerCluster: 5 · tier: small", "Selected"],
      ["op-20261203-a1b2c3d4", "reconcile", "Succeeded", "cmapi.admin", "none", "Open"]]);
    await ops.getByText(`${RUN_ID} · tiers-rerender · steps`).waitFor();
    assert.deepEqual(await rowsOf(ops.locator("table[aria-label='Steps']")), [["select-outdated", "—", "—", "Running", "0", "—", "—"]]);
    await ops.getByRole("button", { name: "Open op-20261203-a1b2c3d4" }).click();
    await ops.getByText("op-20261203-a1b2c3d4 · reconcile · steps").waitFor();
    assert.equal(calls("GET", "/api/v1/operations/op-20261203-a1b2c3d4").length, 1);
    assert.deepEqual((await rowsOf(ops.locator("table[aria-label='Steps']"))).map((r) => [r[0], r[3], r[6]]), [["pause-auto-approval", "Succeeded", "paused"], ["find-unrecorded", "Succeeded", "0 bot branches the database lacks"]]);
    assert.equal(await ops.getByRole("button", { name: "Cancel operation" }).count(), 0, "a run that ended is not cancelled");
    // reconcile: kept, off, with the API's 403 of a run of the whole instance.
    const reconcile = page.locator("#ad-start-reconcile");
    assert.equal(await reconcile.getAttribute("aria-disabled"), "true");
    assert.equal(await page.locator("#ad-start-reconcile-why").innerText(),
      `reconcile also needs approvals:pause. The API answers 403 forbidden: "Missing permission approvals:pause in every environment: this operation acts on the whole instance or on a cluster with no environment".`);
    // A start: its fields first, then one POST with the key; the new run is selected.
    await page.locator("#ad-start-tiers-rerender").click();
    const panel = confirmation(page, "Start tiers-rerender");
    assert.equal((await focused(page)).id, "ad-start-tier");
    assert.equal(await page.locator("#ad-start-status").innerText(), "Before Start the operation: tier: required. environments: required.");
    assert.match(await page.locator("#ad-start-tier-hint").innerText(), /^small, medium or large$/);
    await page.locator("#ad-start-tier").fill("medium");
    await page.locator("#ad-start-environments").fill("dev, rnd");
    // The answer is lost after the API started the run: the same start is sent again with its key, and starts nothing new.
    api.state.lose.add("POST /api/v1/operations");
    await panel.getByRole("button", { name: "Start the operation" }).click();
    await panel.getByText("No answer").waitFor();
    api.state.lose.clear();
    await panel.getByRole("button", { name: "Start the operation" }).click();
    await panel.getByText(/202 Accepted · op-20261204-00000001 · Running$/).waitFor();
    const starts = calls("POST", "/api/v1/operations");
    assert.ok(starts.length >= 2);
    assert.equal(new Set(starts.map((c) => c.key)).size, 1, "one Idempotency-Key for the one start");
    assert.match(starts[0].key, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
    assert.deepEqual(starts[0].body, { template: "tiers-rerender", parameters: { tier: "medium", environments: ["dev", "rnd"] } });
    assert.equal(api.state.admin.operations.length, 3, "the API started one run");
    await panel.getByRole("button", { name: "Close" }).click();
    assert.equal((await focused(page)).id, "ad-start-tiers-rerender");
    await table.getByRole("button", { name: "Selected: op-20261204-00000001" }).waitFor();
    // A changed start is another start, with another key.
    await page.locator("#ad-start-tiers-rerender").click();
    await page.locator("#ad-start-tier").fill("small");
    await page.locator("#ad-start-environments").fill("dev");
    await panel.getByRole("button", { name: "Start the operation" }).click();
    await panel.getByText(/202 Accepted · op-20261204-00000002/).waitFor();
    assert.equal(new Set(calls("POST", "/api/v1/operations").map((c) => c.key)).size, 2);
    await panel.getByRole("button", { name: "Close" }).click();
    // The same start confirmed again after the API answered it is a new run with a new key, never a replay of the one before.
    await page.locator("#ad-start-tiers-rerender").click();
    await page.locator("#ad-start-tier").fill("small");
    await page.locator("#ad-start-environments").fill("dev");
    await panel.getByRole("button", { name: "Start the operation" }).click();
    await panel.getByText(/202 Accepted · op-20261204-00000003/).waitFor();
    assert.equal(new Set(calls("POST", "/api/v1/operations").map((c) => c.key)).size, 3, "an answered start used its key up");
    assert.deepEqual(calls("POST", "/api/v1/operations").at(-1).body, calls("POST", "/api/v1/operations").at(-2).body, "the same template and parameters");
    assert.equal(api.state.admin.operations.length, 5, "the API started a third run");
    await panel.getByRole("button", { name: "Close" }).click();
    // A refusal is the API's problem, as it sent it.
    api.state.admin.engine = "down";
    expected = [503];
    await page.locator("#ad-start-cluster-onboard").click();
    const onboard = confirmation(page, "Start cluster-onboard");
    await page.locator("#ad-start-cluster-id").fill("OCP_NEW");
    await onboard.getByRole("button", { name: "Start the operation" }).click();
    await onboard.getByText("503 operations-engine-unavailable · not sent").waitFor();
    assert.match(await onboard.innerText(), /Nothing was started\. Requests are not affected\./);
    // The lost answer is the one error Chrome reports: the stand-in closed the socket on purpose.
    assert.deepEqual(errors.filter((e) => !/ERR_EMPTY_RESPONSE \(http:\/\/127\.0\.0\.1:\d+\/api\/v1\/operations\)/.test(e)), []);
    await context.close();
  });

  await check("A-D a double click sends one call, and a field keeps what was sent while its call is in flight: pause, reload, start, cancel", async () => {
    const { context, page, errors } = await fresh();
    await open(page);
    await card(page, "Operations").getByText(`${RUN_ID} · tiers-rerender · steps`).waitFor();
    // The API holds its answer to one route, so the second click and the typing come while the call is in flight. Meanwhile the
    // page's zero-delay timers run a second late, as on a loaded runner (#995, CI run 47588587391): TanStack Query tells React
    // that a call is in flight on such a timer (notifyManager, setTimeout 0), so a field must lock from the click that sends.
    const inFlight = async (path, press, during = async () => undefined) => {
      let answer;
      api.state.hold = { match: (c) => c.method === "POST" && c.path === path, until: new Promise((resolve) => { answer = resolve; }) };
      await page.evaluate(() => {
        const set = window.setTimeout;
        window.cmapiOnTime = () => { window.setTimeout = set; };
        window.setTimeout = (run, ms, ...args) => set(run, ms || 1000, ...args);
      });
      await press.dblclick();
      for (let i = 0; i < 40 && !calls("POST", path).length; i++) await page.waitForTimeout(50);
      await during();
      await page.evaluate(() => window.cmapiOnTime());
      await press.click();
      await page.waitForTimeout(300);
      api.state.hold = null;
      answer();
    };
    const sent = (path) => calls("POST", path).map((c) => c.body);

    await page.locator("#ad-sw").click();
    const pause = confirmation(page, "Pause auto-approval on nonprod?");
    await page.locator("#ad-sw-reason").fill("incident 4711");
    await inFlight("/api/v1/admin/auto-approval:pause", pause.getByRole("button", { name: "Pause auto-approval" }), async () => {
      await page.locator("#ad-sw-reason").pressSequentially(" and more");
      assert.equal(await page.locator("#ad-sw-reason").inputValue(), "incident 4711", "the reason that was sent stays");
    });
    await pause.getByText("200 OK · paused").waitFor();
    assert.deepEqual(sent("/api/v1/admin/auto-approval:pause"), [{ reason: "incident 4711" }], "one pause, with the reason that the field shows");
    await pause.getByRole("button", { name: "Close" }).click();

    await page.locator("#ad-reload").click();
    const reload = confirmation(page, "Reload the nonprod instance's rules?");
    await inFlight("/api/v1/admin/reload", reload.getByRole("button", { name: "Reload rules" }));
    await reload.getByText("200 OK · reloaded").waitFor();
    assert.equal(calls("POST", "/api/v1/admin/reload").length, 1, "one reload");
    await reload.getByRole("button", { name: "Close" }).click();

    await page.locator("#ad-start-tiers-rerender").click();
    const start = confirmation(page, "Start tiers-rerender");
    await page.locator("#ad-start-tier").fill("small");
    await page.locator("#ad-start-environments").fill("dev");
    await inFlight("/api/v1/operations", start.getByRole("button", { name: "Start the operation" }), async () => {
      await page.locator("#ad-start-tier").pressSequentially("er");
      assert.equal(await page.locator("#ad-start-tier").inputValue(), "small", "the tier that was sent stays");
    });
    await start.getByText(/202 Accepted · op-20261204-00000001/).waitFor();
    assert.deepEqual(sent("/api/v1/operations"), [{ template: "tiers-rerender", parameters: { tier: "small", environments: ["dev"] } }], "one start");
    assert.equal(api.state.admin.operations.length, 3, "the API started one run");
    await start.getByRole("button", { name: "Close" }).click();

    await page.locator("#ad-cancel").click();
    const cancel = confirmation(page, "Cancel op-20261204-00000001?");
    await inFlight("/api/v1/operations/op-20261204-00000001:cancel", cancel.getByRole("button", { name: "Cancel operation" }));
    await cancel.getByText("200 OK · cancel asked").waitFor();
    assert.equal(calls("POST", "/api/v1/operations/op-20261204-00000001:cancel").length, 1, "one cancel");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("A-N a run that has not ended is read again until it ends: its phase and its steps follow the API with nothing pressed", async () => {
    const { context, page, errors } = await fresh({ user: "operator" });
    await open(page);
    const ops = card(page, "Operations");
    const run = ops.locator("table[aria-label='Operations'] tbody tr", { hasText: RUN_ID });
    await ops.getByText(`${RUN_ID} · tiers-rerender · steps`).waitFor();
    await run.getByText("Running", { exact: true }).waitFor();
    // The worker ends the run. The page reads a run that has not ended at 5-second intervals (src/api/hooks/admin.ts, FOLLOW_MS).
    api.state.admin.operations = api.state.admin.operations.map((r) => (r.operationId === RUN_ID
      ? operationRow({ ...r, phase: "Succeeded", finishedAt: "2026-12-04T09:00:09Z", steps: r.steps.map((s) => ({ ...s, phase: "Succeeded", finishedAt: "2026-12-04T09:00:09Z" })) }) : r));
    await run.getByText("Succeeded", { exact: true }).waitFor({ timeout: 12_000 });
    await ops.locator("table[aria-label='Steps'] tbody tr").getByText("Succeeded", { exact: true }).waitFor({ timeout: 12_000 });
    await page.locator("#ad-cancel").waitFor({ state: "detached" });
    // Every run on the page has ended: neither the list nor the run is read again.
    const reads = () => [calls("GET", "/api/v1/operations").length, calls("GET", `/api/v1/operations/${RUN_ID}`).length];
    const before = reads();
    await page.waitForTimeout(6000);
    assert.deepEqual(reads(), before, "a run that ended is read no more");
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("A-C Cancel operation: a confirmation, one POST, cancel asked; 409 invalid-transition for a run that ended; the admin's reconcile", async () => {
    const { context, page, errors } = await fresh();
    await open(page);
    const ops = card(page, "Operations");
    await ops.getByText(`${RUN_ID} · tiers-rerender · steps`).waitFor();
    await page.locator("#ad-cancel").click();
    const panel = confirmation(page, `Cancel ${RUN_ID}?`);
    assert.equal((await focused(page)).id, "ad-cancel-h-panel");
    await panel.getByRole("button", { name: "Cancel operation" }).click();
    await panel.getByText("200 OK · cancel asked").waitFor();
    assert.equal(calls("POST", `/api/v1/operations/${RUN_ID}:cancel`).length, 1);
    await ops.locator("table[aria-label='Operations'] tbody tr", { hasText: "Running · cancel asked" }).waitFor();
    assert.equal(await page.locator("#ad-cancel").count(), 0, "cancel is asked once");
    await panel.getByRole("button", { name: "Close" }).click();
    assert.equal((await focused(page)).id, "ad-ops", "Cancel operation is gone: the card takes the focus");
    // A page read before the run ended offers Cancel; the API refuses by state, and the panel says so.
    api.state.admin.operations = api.state.admin.operations.map((r) => (r.operationId === RUN_ID ? { ...r, cancelRequestedAt: null } : r));
    await page.reload();
    await page.locator("#ad-cancel").waitFor();
    api.state.answers.push({ route: `POST /api/v1/operations/${RUN_ID}:cancel`, status: 409, body: { type: "https://cmapi.ephico2real.com/problems/invalid-transition", title: "invalid transition", status: 409, code: "invalid-transition", detail: `${RUN_ID} ended Succeeded`, state: "Succeeded" } });
    expected = [409];
    await page.locator("#ad-cancel").click();
    await panel.getByRole("button", { name: "Cancel operation" }).click();
    await panel.getByText("409 invalid-transition · not sent").waitFor();
    assert.match(await panel.innerText(), /It finished before the call: there is nothing to cancel\./);
    await panel.getByRole("button", { name: "Keep it running" }).count().then((n) => assert.equal(n, 0, "the question is answered"));
    await panel.getByRole("button", { name: "Close" }).click();
    // The admin holds approvals:pause in every environment: reconcile takes no parameter.
    await page.locator("#ad-start-reconcile").click();
    const reconcile = confirmation(page, "Start reconcile");
    assert.equal(await reconcile.locator("input").count(), 0, "reconcile takes no parameter");
    assert.match(await reconcile.innerText(), /operations:run and approvals:pause \(cmapi-admin\)/);
    await reconcile.getByRole("button", { name: "Start the operation" }).click();
    await reconcile.getByText(/202 Accepted · op-/).waitFor();
    assert.deepEqual(calls("POST", "/api/v1/operations").at(-1).body, { template: "reconcile", parameters: {} });
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("A-G Recent commits: the API's log; a Git host that fails is an error with Try again", async () => {
    const { context, page, errors } = await fresh({ user: "operator", admin: { gitMode: "down" } });
    expected = [502];
    await open(page);
    const log = card(page, "Recent commits · cluster-configs");
    await log.getByText("The commit log did not load.").waitFor();
    assert.match(await log.innerText(), /The Git host did not answer: connection refused/);
    api.state.admin.gitMode = "ok";
    await log.getByRole("button", { name: "Try again" }).click();
    await log.getByText(GIT_LOG[0]).waitFor();
    assert.equal(await log.locator("pre, code").first().innerText().then((t) => t.trim()), GIT_LOG.join("\n"));
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("A-E an rnd operator sees no run that is not theirs, and the API's 403 of a start in another environment", async () => {
    const { context, page, errors } = await fresh({ user: "rndOperator" });
    await open(page);
    const ops = card(page, "Operations");
    await ops.getByText("No operation has run on this instance.").waitFor();
    assert.equal(await page.locator("#ad-start-reconcile").getAttribute("aria-disabled"), "true");
    assert.match(await page.locator("#ad-start-reconcile-why").innerText(), /^reconcile also needs operations:run in every environment, approvals:pause\. The API answers 403 environment-forbidden: "Missing permission operations:run in every environment/);
    expected = [403];
    await page.locator("#ad-start-tiers-rerender").click();
    await page.locator("#ad-start-tier").fill("small");
    await page.locator("#ad-start-environments").fill("dev");
    const panel = confirmation(page, "Start tiers-rerender");
    await panel.getByRole("button", { name: "Start the operation" }).click();
    await panel.getByText("403 environment-forbidden · not sent").waitFor();
    assert.match(await panel.innerText(), /Your roles grant operations:run only in \['rnd'\], not dev/);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("R-K the KPIs tab's Reports: the monthly export by month, the namespaces created, the quota efficiency and the unmanaged namespaces", async () => {
    const { context, page, errors } = await fresh({ user: "operator" });
    await open(page, "#kpis");
    const reports = card(page, "Reports");
    const exp = reports.locator("table[aria-label='Monthly KPI export']");
    await exp.locator("tbody tr").first().waitFor();
    assert.deepEqual(await reports.getByRole("group", { name: "Month" }).getByRole("button").allInnerTexts(), ["2026-11", "2026-10"]);
    assert.equal(await reports.getByRole("group", { name: "Month" }).getByRole("button", { pressed: true }).innerText(), "2026-11");
    const sources = Object.fromEntries(SAMPLES.operations.admin_kpi.response.body.kpis.map((k) => [k.name, k.source]));
    const rows = await rowsOf(exp);
    assert.deepEqual(rows.find((r) => r[0] === "Lead time, auto-approved (p90)"), ["Lead time, auto-approved (p90)", "instance", "4.2 min", sources["Lead time, auto-approved (p90)"]]);
    assert.deepEqual(rows.find((r) => r[0] === "Auto-approval rate").slice(2, 3), ["84%"]);
    assert.deepEqual(rows.find((r) => r[0] === "Change failure rate").slice(2, 3), ["null: not measured"], "null, never 0");
    assert.match(await reports.innerText(), /GET \/api\/v1\/reports\/kpis\?month=2026-11 · written once for each complete month \(UTC\)/);
    await reports.getByRole("group", { name: "Month" }).getByRole("button", { name: "2026-10" }).click();
    await reports.getByText(/kpis\?month=2026-10 ·/).waitFor();
    assert.deepEqual(calls("GET", "/api/v1/reports/kpis").at(-1).query, { month: "2026-10" });
    await reports.getByText("2 in 30 days · dev 2 · auto:baseline-rnd-namespace 2").waitFor();
    assert.deepEqual((await rowsOf(reports.locator("table[aria-label='Namespaces created']")))[0], ["notes-dev", "CRC", "dev", "payments", "small", "auto:baseline-rnd-namespace", "0 min", createdDay(CREATED[0].createdAt)]);
    assert.deepEqual(calls("GET", "/api/v1/reports/namespaces")[0].query, { createdSince: "30d", limit: "25" });
    await reports.getByText("median 30% · target over 40% · 1 measured · lowest first").waitFor();
    assert.deepEqual(await rowsOf(reports.locator("table[aria-label='Quota efficiency']")), [
      ["payments-dev", "CRC", "dev", "30%", "0.6 of 2 cores (30%)", "1 of 4 Gi (25%)"], ["notes-dev", "CRC", "dev", "—", "—", "—"]]);
    assert.deepEqual(calls("GET", "/api/v1/reports/quota-efficiency")[0].query, { sort: "efficiency", limit: "10" });
    assert.deepEqual(await rowsOf(reports.locator("table[aria-label='Unmanaged namespaces']")), [["CRC", "dev", "4", "0", "0", "1", "measured"]]);
    // A cluster that is not read: "not measured" with why, never empty.
    api.state.admin.unmanaged = [{ clusterId: "CRC", environment: "dev", measured: false, reason: "CRC is unreachable", counts: null, recognised: null, namespaces: [] }];
    await page.reload();
    await card(page, "Reports").locator("table[aria-label='Unmanaged namespaces'] tbody tr").first().waitFor();
    assert.deepEqual(await rowsOf(card(page, "Reports").locator("table[aria-label='Unmanaged namespaces']")), [["CRC", "dev", "—", "—", "—", "—", "not measured: CRC is unreachable"]]);
    assert.deepEqual(errors, []);
    await context.close();
  });

  await check("B-1 the Policies tab's bundle card: closed at first with its count, then each cluster against the render", async () => {
    const { context, page, errors } = await fresh({ user: "viewer" });
    await open(page, "#policies");
    const toggle = tabpanel(page).getByRole("button", { name: /^Bundle on each cluster/ });
    await toggle.waitFor();
    await page.waitForFunction(() => [...document.querySelectorAll("[role=tabpanel] .pf-v6-c-badge")].some((b) => b.closest(".pf-v6-c-card")?.textContent.includes("Bundle on each cluster") && b.textContent === "1"));
    assert.equal(await toggle.getAttribute("aria-expanded"), "false");
    await toggle.click();
    const table = tabpanel(page).locator("table[aria-label='Bundle on each cluster']");
    await table.waitFor();
    assert.deepEqual(await rowsOf(table), [["CRC", "dev", "audit", "current", "31 / 31", "31", "none", "none", "ok"]]);
    assert.equal(await table.locator(".pf-v6-c-label.pf-m-success").innerText(), "current", "a bundle that is the render's is a success");
    assert.match(await tabpanel(page).innerText(), /Engine: Kyverno · dev: audit, rnd: audit\. Each cluster's policies against this instance's render, by each policy's digest\./);
    assert.deepEqual(calls("GET", "/api/v1/policies").length, 1);
    assert.deepEqual(errors, []);
    await context.close();
  });

  // The text of one block of the mockup: each tag out, each {{hole}} a break, its aria-labels; data-proposed left out (#879).
  const mockupBlock = (from, to) => {
    const mockup = withoutProposed(source("mockups/portal/Main.dc.html"));
    const block = mockup.slice(mockup.indexOf(from), mockup.indexOf(to, mockup.indexOf(from)));
    const attrs = [...block.matchAll(/aria-label="([^"{]+)"/g)].map((m) => m[1]);
    const decode = (t) => t.replaceAll("&#39;", "'").replaceAll("&amp;", "&");
    return [...new Set([...block.replace(/<[^>]+>/g, "\n").split(/\n|\{\{[^}]+\}\}/).map((t) => decode(t.replace(/\s+/g, " ").trim())).filter(Boolean), ...attrs])];
  };
  // The text literals of the mockup's view function: what its logic writes (adminView(), reportsView(), bundleView()).
  const logicWords = (fn) => {
    const mockup = source("mockups/portal/Main.dc.html");
    const start = mockup.indexOf(`  ${fn}(`);
    const body = mockup.slice(start, mockup.indexOf("\n  }\n", start));
    return [...body.matchAll(/"((?:[^"\\]|\\.)*)"/g)].map((m) => m[1]).filter((t) => t.trim().length > 1);
  };
  const shownText = (page) => tabpanel(page).evaluate((tab) => {
    const found = [];
    const walker = document.createTreeWalker(tab, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) if (walker.currentNode.nodeValue.trim()) found.push(walker.currentNode.nodeValue.replace(/\s+/g, " ").trim());
    tab.querySelectorAll("[aria-label]").forEach((el) => found.push(el.getAttribute("aria-label")));
    tab.querySelectorAll("input").forEach((el) => el.value && found.push(el.value));
    return found;
  });
  /** Both directions: each string of the mockup's block is shown, but those listed; each string shown is the mockup's, its logic's, the API's or listed. */
  function compare(name, fromMockup, shown, known) {
    const squeeze = (t) => t.replace(/\s+/g, "");
    const all = squeeze(shown.join(" "));
    assert.deepEqual(fromMockup.filter((t) => !all.includes(squeeze(t))), [], `${name}: each string of the mockup is on the page`);
    const sorted = [...fromMockup, ...known].sort((x, y) => y.length - x.length);
    // An ISO time in an answer's excerpt is data, as the API wrote it.
    const invented = [...new Set(shown.filter((t) => sorted.reduce((rest, k) => rest.split(k).join(""), t.replace(/\d{4}-\d{2}-\d{2}T[\d:.]+(Z|\+00:00)/g, "")).replace(/[\s·→:;,.()"'[\]{}\-/0-9%—?]/g, "") !== ""))];
    assert.deepEqual(invented, [], `${name}: no string that the mockup does not have`);
    return fromMockup.length;
  }
  const LIBRARY = ["Info alert:", "Success alert:", "Danger alert:", "Warning alert:", "Loading...", "Action", "Close"];

  await check("A-6 the Admin tab, the Reports card and the bundle card say what the mockup says, and add only what is listed", async () => {
    const shown = [];
    for (const user of ["viewer", "rndOperator"]) {
      const { context, page } = await fresh({ user });
      await open(page);
      await card(page, "Plugins").locator("tbody tr").first().waitFor();
      await card(page, "Operations").locator("table, .pf-v6-c-alert, .pf-v6-c-empty-state").first().waitFor();
      shown.push(...await shownText(page));
      await context.close();
    }
    const { context, page, errors } = await fresh();
    await open(page);
    await card(page, "Operations").getByText(`${RUN_ID} · tiers-rerender · steps`).waitFor();
    await card(page, "Recent commits · cluster-configs").getByText(/initial/).waitFor();
    shown.push(...await shownText(page));
    for (const [opener, title, confirm] of [["#ad-reload", "Reload the nonprod instance's rules?", "Reload rules"], ["#ad-cancel", `Cancel ${RUN_ID}?`, "Cancel operation"], ["#ad-start-reconcile", "Start reconcile", "Start the operation"]]) {
      await page.locator(opener).click();
      shown.push(...await shownText(page));
      await confirmation(page, title).getByRole("button", { name: confirm, exact: true }).click();
      await confirmation(page, title).locator(".pf-v6-c-alert").first().waitFor();
      shown.push(...await shownText(page));
      await confirmation(page, title).getByRole("button", { name: "Close" }).click();
    }
    for (const opener of ["#ad-sw", "#ad-start-tiers-rerender", "#ad-start-cluster-onboard"]) {
      await page.locator(opener).click();
      shown.push(...await shownText(page));
      await page.getByRole("group").getByRole("button", { name: /^(Not now|Cancel)$/ }).click();
    }
    const fromMockup = mockupBlock('<sc-if value="{{isAdmin}}"', '<p class="foot">Mockup with example data');
    // The mockup's dry run and the "Not shown" of a card whose read the portal shows by the API's 403 (MOCKUP-CONTRACT.md).
    const MOCKUP_ONLY = ["Check (dry run)"];
    const data = [
      ...SAMPLES.operations.admin_plugins.response.body.items.flatMap((p) => [p.name, p.version]), "unknown", "api", "builtin", "none", "kyverno", "CRC", "connected", "apply", "poll", "1s", "dev", "rnd", "nonprod", "opal",
      "cmapi.admin", "cmapi.viewer", "cmapi.operator", "rnd.operator", "cmapi-viewer", "cmapi-operator-rnd", ...GIT_LOG,
      ...Object.values(SAMPLES.operations.admin_reload.response.body.hashes).filter(Boolean), RUN_ID, "op-20261203-a1b2c3d4", "select-outdated", "pause-auto-approval", "find-unrecorded",
      "0 bot branches the database lacks", "paused", "tiers-rerender", "reconcile", "cluster-onboard", "batchSize", "maxOpenPerCluster", "small", "medium", "large", "Running", "Succeeded", "Stopped",
      "outcome", "changed", "reloadedFiles", "othersWithinSeconds", "operationId", "template", "phase", "engine", "parameters", "cancelRequestedAt", "cancelRequestedBy", "reloaded",
      "HTTP", "OK", "Accepted", "application/json", "excerpt", "true", "false", "null", ...RELOADED, ...RESTART];
    // What the mockup's adminView() writes, and the portal's own words, each in MOCKUP-CONTRACT.md.
    const LOGIC = logicWords("adminView");
    const ADDED = ["absent", "off", "No answer", "Selected", "Open", "No file changed: the files are the running ones.", "an imported cluster: the ID that its import Secret's cmapi.net/cluster-id names",
      "Missing permission", "no role in your token grants it (roles:", "in every environment: this operation acts on the whole instance or on a cluster with no environment",
      "also needs", "The API answers 403 forbidden", "The API answers 403 environment-forbidden", "operations:run in every environment", "comma-separated, of", "Your roles grant operations:run only in",
      "Accepted", "Paused by", "Resumed by", "Before Start the operation", "required.", "Before Pause auto-approval", "Reason: say why.",
      // The words of the mockup's offer() and of its version rows, which adminView() writes with the sample's values.
      "needs", "The API answers", "Reload", "Pause", "forbidden", "commit", "component", "by default", "syncSignal", "every", "tier", "environments", "op-",
      "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    const counted = compare("Admin", fromMockup.filter((t) => !MOCKUP_ONLY.includes(t)), shown, [...LIBRARY, ...data, ...LOGIC, ...ADDED]);
    assert.deepEqual(errors, []);
    await context.close();
    // The Reports card and the bundle card, each in its tab.
    {
      const { context, page } = await fresh({ user: "operator" });
      await open(page, "#kpis");
      await card(page, "Reports").locator("table[aria-label='Unmanaged namespaces'] tbody tr").first().waitFor();
      await card(page, "Reports").getByText(/^median /).waitFor();
      const reportText = await card(page, "Reports").evaluate((el) => {
        const found = [];
        const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        while (w.nextNode()) if (w.currentNode.nodeValue.trim()) found.push(w.currentNode.nodeValue.replace(/\s+/g, " ").trim());
        el.querySelectorAll("[aria-label]").forEach((x) => found.push(x.getAttribute("aria-label")));
        return found;
      });
      const fromReports = mockupBlock('<div class="card" data-component="row-list" data-dataset="kpiExport">', "\n    </sc-if>").filter((t) => !["Not shown: reports:read is not granted"].includes(t));
      const kpis = SAMPLES.operations.admin_kpi.response.body.kpis;
      const reportData = [...kpis.flatMap((k) => [k.name, k.source]), "instance", "2026-11", "2026-10", "notes-dev", "search-dev", "payments-dev", "CRC", "dev", "payments", "small", "auto:baseline-rnd-namespace",
        ...CREATED.map((r) => createdDay(r.createdAt)), "over 40%", "measured", "null: not measured", "4.2 min", "84%", "30%", "25%"];
      const REPORT_LOGIC = logicWords("reportsView");
      const REPORT_ADDED = ["cores", "Gi", "of", "in 30 days", "min", "lowest first", "target", "median"];
      compare("Reports", fromReports, reportText, [...LIBRARY, ...reportData, ...REPORT_LOGIC, ...REPORT_ADDED]);
      await context.close();
    }
    {
      const { context, page } = await fresh({ user: "viewer" });
      await open(page, "#policies");
      await tabpanel(page).getByRole("button", { name: /^Bundle on each cluster/ }).click();
      const section = tabpanel(page).locator(".pf-v6-c-card").filter({ hasText: "Bundle on each cluster" }).last();
      await section.locator("table tbody tr").first().waitFor();
      const bundleText = (await section.innerText()).split("\n").map((t) => t.trim()).filter(Boolean);
      const fromBundle = mockupBlock('<div class="card" data-component="row-list" data-dataset="policyBundle">', '<div class="card">');
      compare("Bundle", fromBundle, bundleText, [...LIBRARY, ...logicWords("bundleView"), "Kyverno", "CRC", "dev", "rnd", "audit", "current", "none", "ok", "1"]);
      await context.close();
    }
    console.log(`  strings of the mockup's Admin tab compared: ${counted}`);
  });

  // One check for each width: the twelve views with their axe scans took 63 s of the 90 s limit as one check.
  for (const width of [1440, 820, 390]) await check(`A-V${width} layout and accessibility at ${width} px, light and dark: the Admin tab with a confirmation answered, the Reports card, the bundle card`, async () => {
    const findings = [];
    {
      for (const [name, hash, user, act] of [
        ["admin", "#admin", "admin", async (page) => {
          await card(page, "Operations").getByText(/· steps$/).waitFor();
          await page.locator("#ad-reload").click();
          await confirmation(page, "Reload the nonprod instance's rules?").getByRole("button", { name: "Reload rules" }).click();
          await page.getByText("200 OK · reloaded").waitFor();
          await page.locator("#ad-sw").click();
        }],
        ["admin-viewer", "#admin", "viewer", (page) => card(page, "Plugins").locator("tbody tr").first().waitFor()],
        ["kpis-reports", "#kpis", "operator", (page) => card(page, "Reports").locator("table[aria-label='Unmanaged namespaces'] tbody tr").first().waitFor()],
        ["policies-bundle", "#policies", "viewer", async (page) => {
          await tabpanel(page).getByRole("button", { name: /^Bundle on each cluster/ }).click();
          await tabpanel(page).locator("table[aria-label='Bundle on each cluster'] tbody tr").first().waitFor();
        }]]) {
        const { context, page, errors } = await fresh({ user, width });
        await open(page, hash);
        await act(page);
        for (const theme of ["light", "dark"]) {
          await page.evaluate((dark) => document.documentElement.classList.toggle("pf-v6-theme-dark", dark), theme === "dark");
          const layout = await page.evaluate(() => {
            const main = document.querySelector("main")?.parentElement ?? document.documentElement;
            return { doc: document.documentElement.scrollWidth - document.documentElement.clientWidth, main: main.scrollWidth - main.clientWidth,
              leftover: /\{\{|undefined|NaN|\[object Object\]/.test(document.getElementById("root").textContent) };
          });
          if (layout.doc > 0 || layout.main > 0) findings.push(`${name} at ${width} (${theme}): scrolls sideways by ${Math.max(layout.doc, layout.main)}px`);
          if (layout.leftover) findings.push(`${name} at ${width}: a leftover placeholder`);
          // PatternFly's page scrolls inside its main element, so a full-page screenshot is one viewport: the viewport takes the
          // main element's whole height for the picture, then goes back.
          const tall = await page.evaluate(() => { const m = document.querySelector("main"); return m ? Math.ceil(m.getBoundingClientRect().top + m.scrollHeight) : document.documentElement.scrollHeight; });
          await page.setViewportSize({ width, height: Math.max(1000, tall) });
          await page.screenshot({ path: join(out, `${name}-${width}-${theme}.png`) });
          await page.setViewportSize({ width, height: 1000 });
          if (width !== 820) {
            const scan = await new AxeBuilder({ page }).analyze();
            for (const v of scan.violations) if (v.impact === "serious" || v.impact === "critical") findings.push(`${name} at ${width} (${theme}): axe ${v.impact} ${v.id}: ${v.nodes[0].target}`);
          }
        }
        if (errors.length) findings.push(`${name} at ${width}: console ${errors.join(" | ")}`);
        await context.close();
      }
    }
    assert.deepEqual([...new Set(findings)], []);
  });

  console.log(`ok - the Admin tab, the Reports card and the bundle card on the API: ${done.length} checks${browser ? `, ${browser.browserType().name()} ${browser.version()}` : ""}`);
} catch (error) {
  console.error(error);
  process.exitCode = 1;
} finally {
  await Promise.race([browser?.close(), new Promise((resolve) => setTimeout(resolve, 5000))]);
  portal?.close();
  api?.close();
  issuer?.close();
  process.exit(process.exitCode ?? 0);
}
