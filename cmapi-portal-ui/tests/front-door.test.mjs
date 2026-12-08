// The built portal, the API's HTML pages and the mockup in a browser, through the front door's nginx configuration
// (cmapi-portal-ui/nginx/), with its Content-Security-Policy and its one origin. Each page must work with no
// "securitypolicyviolation" event and no CSP message in the console.
//
// It needs nginx and the API's page bundles, so it is not part of `npm test`:
//   FRONT_DOOR_NGINX=/path/to/nginx     an nginx binary (1.30.6 is what the image runs), or
//   FRONT_DOOR_IMAGE=cmapi-portal:ci    the image, run by FRONT_DOOR_ENGINE (docker) on the host network (Linux)
//   FRONT_DOOR_PYTHON=python3           a Python with cmapi's dependencies (fastapi, uvicorn)
//   FRONT_DOOR_STATIC=<dir>             the bundles of `cmapi-tools docs-assets --static-dir <dir>`
// Run after `npm run build`. PW_CHANNEL=chrome runs it in the installed Chrome.
//
// The portal signs in at the stand-in issuer (tests/api/standin.mjs) and calls the stand-in API through nginx. The
// API's pages are cmapi's own route functions (deploy/tests/front-door-docs-standin.py). Not covered: Swagger UI's
// "Authorize" popup, which needs a client cmapi-docs at the issuer.
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { cpSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer, request as httpRequest } from "node:http";
import { connect } from "node:net";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { startApi, startIssuer, USERS } from "./api/standin.mjs";

const app = join(dirname(fileURLToPath(import.meta.url)), "..");
const repo = join(app, "..");
const PYTHON = process.env.FRONT_DOOR_PYTHON || "python3";
const STATIC = process.env.FRONT_DOOR_STATIC;
const nginxFlag = process.env.FRONT_DOOR_NGINX ? ["--nginx", process.env.FRONT_DOOR_NGINX]
  : process.env.FRONT_DOOR_IMAGE ? ["--image", process.env.FRONT_DOOR_IMAGE, "--engine", process.env.FRONT_DOOR_ENGINE || "docker"] : null;
assert.ok(nginxFlag, "set FRONT_DOOR_NGINX or FRONT_DOOR_IMAGE");
assert.ok(STATIC && existsSync(join(STATIC, "swagger-ui", "swagger-ui-bundle.js")), "set FRONT_DOOR_STATIC to the folder of cmapi-tools docs-assets");
assert.ok(existsSync(join(app, "dist", "index.html")), "run npm run build first");
const MOCKUP_HOST = "cmapi-mockup.test";
const CHECK_TIMEOUT_MS = 60_000;
// The limit of one tag of Swagger UI opened, checked and closed (#927). Swagger UI resolves each operation it opens against the
// whole contract: up to 4.9 s an operation on a loaded Mac (16 in 78.4 s) and 1.5 to 1.7 s in CI. So the limit follows the
// tag's operations, 3.4 times the slowest step measured.
const tagStepMs = (operations) => 30_000 + 15_000 * operations;

// A port that is free now. It is released before the program it is meant for binds it, so a bind in between can take it.
const freePort = () => new Promise((resolve) => { const s = createServer().listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => resolve(port)); }); });
async function waitPort(port, what, child) {
  for (let i = 0; i < 150; i++) {
    if (child?.exitCode != null) throw new Error(`${what} stopped with ${child.exitCode}`);
    const up = await new Promise((resolve) => { const c = connect(port, "127.0.0.1", () => { c.end(); resolve(true); }); c.on("error", () => resolve(false)); });
    if (up) return;
    await new Promise((r) => setTimeout(r, 100));
  }
  throw new Error(`${what} did not listen on ${port} within 15 s`);
}

/**
 * GET /healthz on the port: true when the front door answers it, with its own location (`location = /healthz`, `return 200
 * "ok\n"` in cmapi.conf.template) and nginx's Server header (server_tokens off), otherwise what answered instead.
 */
const frontDoorHealth = (port) => new Promise((resolve) => {
  const req = httpRequest({ host: "127.0.0.1", port, path: "/healthz", agent: false, timeout: 2000 }, (r) => {
    let body = "";
    r.setEncoding("utf8");
    r.on("data", (chunk) => { body += chunk; });
    r.on("error", (e) => resolve(e.code ?? e.message));
    r.on("end", () => resolve((r.statusCode === 200 && body === "ok\n" && r.headers.server === "nginx")
      || `${r.statusCode} ${JSON.stringify(body.slice(0, 80))} from the server "${r.headers.server ?? ""}"`));
  });
  req.on("timeout", () => req.destroy(new Error("no answer within 2 s")));
  req.on("error", (e) => resolve(e.code ?? e.message));
  req.end();
});

const children = [];
const closers = [];

/**
 * nginx on the front door's configuration (deploy/tests/front-door-test.py's render mode), with the built portal and the
 * mockup. Returns its port and origin once nginx answers there (#1021).
 *
 * nginx takes no port 0 ("invalid port", src/core/ngx_inet.c), so it is given one that freePort found free. Whatever binds
 * that port first keeps nginx from starting: nginx tries five times, 500 ms apart, then stops with "still could not bind()"
 * (src/core/ngx_connection.c). In main's run 47963823230 a listener that this test started after choosing the front door's
 * port was given that port (it answered as FastAPI does: the docs stand-in, or the proxy in front of it), and a wait that
 * only connected took it for nginx: the portal and the mockup showed {"detail":"Not Found"}. So the caller starts every
 * other listener first; the wait is for the front door's own /healthz answer; and when nginx gives up on a port that
 * something else took, another port is tried, three in all.
 */
async function startFrontDoor({ work, issuer, upstreamPort }) {
  const taken = [];
  for (let attempt = 1; attempt <= 3; attempt++) {
    const listen = await freePort();
    const origin = `http://localhost:${listen}`;
    const rendered = spawnSync(PYTHON, [join(repo, "deploy/tests/front-door-test.py"), ...nginxFlag, "render", "--out", join(work, `conf-${listen}`),
      "--listen", String(listen), "--upstream", `127.0.0.1:${upstreamPort}`, "--oidc-origin", new URL(issuer.url).origin,
      "--portal-host", "localhost", "--mockup-host", MOCKUP_HOST], { encoding: "utf8", timeout: 120_000 });
    assert.equal(rendered.status, 0, `render failed: ${rendered.stderr}`);
    const { command, html } = JSON.parse(rendered.stdout);
    cpSync(join(app, "dist"), join(html, "portal"), { recursive: true });
    cpSync(join(repo, "mockups/portal/dist/portal.html"), join(html, "mockup", "portal.html"));
    writeFileSync(join(html, "portal", "config.json"), JSON.stringify({ apiUrl: origin, issuer: issuer.url, clientId: "cmapi-portal",
      audience: "cmapi-nonprod", instance: "nonprod", displayName: "Non-production", environments: ["rnd", "dev"], otherInstances: [] }));

    // nginx's messages still reach this test's stderr; they are also kept, to tell a port that was taken from another stop.
    const nginx = spawn(command[0], command.slice(1), { stdio: ["ignore", "ignore", "pipe"] });
    children.push(nginx);
    let stderr = "";
    nginx.stderr.on("data", (chunk) => { process.stderr.write(chunk); stderr += chunk; });
    let stopped;
    nginx.on("close", (code, signal) => { stopped = code ?? signal; });
    const deadline = Date.now() + 15_000;
    let answer = await frontDoorHealth(listen);
    while (answer !== true && stopped === undefined && Date.now() < deadline) {
      await sleep(100);
      answer = await frontDoorHealth(listen);
    }
    if (answer === true) return { listen, origin };
    if (stopped === undefined) throw new Error(`nginx did not answer GET /healthz on 127.0.0.1:${listen} within 15 s; the last answer: ${answer}`);
    if (!stderr.includes("still could not bind()")) throw new Error(`nginx stopped (${stopped}) before it answered on 127.0.0.1:${listen}; its messages are above`);
    taken.push(listen);
    console.log(`  note port ${listen} was taken before nginx could bind it (it answers ${answer}); trying another port`);
  }
  throw new Error(`nginx could bind none of the ports ${taken.join(", ")}: each was taken before nginx bound it`);
}

let failed = 0;
try {
  // The stand-ins: the issuer, the API (JSON), and cmapi's HTML pages, behind one upstream address as nginx sees the API.
  // Each binds its port before the front door's is chosen, so none can take the port that nginx is given (#1021). The
  // issuer and the API read the front door's origin when a request comes, after nginx answers.
  let listen, origin;
  const issuer = await startIssuer({ redirectUris: () => [`${origin}/`, `${origin}/index.html`] });
  const api = await startApi({ issuer, portalOrigin: () => origin });
  closers.push(() => issuer.close?.(), () => api.close());
  const docsPort = await freePort();
  const docs = spawn(PYTHON, [join(repo, "deploy/tests/front-door-docs-standin.py"), String(docsPort), STATIC],
    { env: { ...process.env, PYTHONPATH: join(repo, "cmapi/src") }, stdio: ["ignore", "inherit", "inherit"] });
  children.push(docs);
  await waitPort(docsPort, "the docs stand-in", docs);
  const apiPort = Number(new URL(api.url).port);
  const upstream = createServer((req, res) => {
    const port = req.url.startsWith("/api/") ? apiPort : docsPort;
    const out = httpRequest({ host: "127.0.0.1", port, method: req.method, path: req.url, headers: req.headers }, (r) => { res.writeHead(r.statusCode, r.headers); r.pipe(res); });
    out.on("error", () => { res.writeHead(502); res.end(); });
    req.pipe(out);
  });
  const upstreamPort = await new Promise((resolve) => upstream.listen(0, "127.0.0.1", () => resolve(upstream.address().port)));
  closers.push(() => upstream.close());

  // nginx with the front door's configuration, started last.
  const work = mkdtempSync(join(tmpdir(), "front-door-browser-"));
  closers.push(() => rmSync(work, { recursive: true, force: true }));
  ({ listen, origin } = await startFrontDoor({ work, issuer, upstreamPort }));

  const browser = await chromium.launch({ channel: process.env.PW_CHANNEL, headless: !process.env.PW_HEADED,
    args: [`--host-resolver-rules=MAP ${MOCKUP_HOST} 127.0.0.1`] });
  closers.unshift(() => browser.close());

  /** A new profile that records each CSP violation and each CSP message of the console. */
  async function page(options = {}) {
    const context = await browser.newContext(options);
    await context.addInitScript(() => {
      window.__csp = [];
      document.addEventListener("securitypolicyviolation", (e) => window.__csp.push(`${e.violatedDirective} ${e.blockedURI}`));
    });
    const p = await context.newPage();
    p.setDefaultTimeout(15_000);
    const csp = [];
    p.on("console", (m) => { if (/Content Security Policy|Refused to/i.test(m.text())) csp.push(m.text()); });
    p.on("pageerror", (e) => csp.push(`page error: ${e.message}`));
    return { context, p, violations: async () => [...csp, ...(await p.evaluate(() => window.__csp).catch(() => []))] };
  }

  /** Waits for the selector; a failure says what the page shows and which CSP violations it had. */
  async function shows(p, selector, violations) {
    try {
      await p.locator(selector).first().waitFor();
    } catch {
      const text = (await p.locator("body").innerText().catch(() => "")).slice(0, 300).replace(/\s+/g, " ");
      throw new Error(`no ${selector}; the page shows "${text}"; violations ${JSON.stringify(await violations())}`);
    }
  }

  /**
   * Polls `fn` in the page until it returns true, or fails at `deadline` with the last thing it returned. Each poll is a
   * page.evaluate, not page.waitForFunction (#561): Playwright 1.64.1 runs a string predicate with eval() on each poll; the
   * first poll runs inside the DevTools call, which CSP exempts, but the later ones run from a timer in the page, and the
   * docs' CSP (no 'unsafe-eval') refuses them. Each page.evaluate is a DevTools call.
   */
  async function until(p, what, fn, arg, deadline) {
    let state;
    while ((state = await p.evaluate(fn, arg)) !== true) {
      if (Date.now() > deadline) throw new Error(`${what}: ${state}`);
      await sleep(100);
    }
  }

  /**
   * Closes every tag of Swagger UI and returns the tags it lists. The list is then the tags alone, which Swagger UI renders whole:
   * it renders only the rows near the window once its tags and open tags' operations reach 150 rows (#927, #940;
   * VIRTUALIZE_OPERATIONS_THRESHOLD in src/core/utils/virtualization.ts). A list past 150 renders more of its tags as it
   * shortens, so each poll clicks the open tags it finds; a click before React has rendered the last one sets the same state.
   * Its wait ends at half a check's limit, so its error, not the limit's, is shown.
   */
  async function closeEveryTag(p) {
    await until(p, "every tag closed", () => {
      const open = [...document.querySelectorAll("h3.opblock-tag[data-is-open=true]")];
      open.forEach((h) => h.click());
      const listed = document.querySelectorAll(".opblock").length;
      return (open.length + listed === 0 && !document.querySelector(".operations-virtual")) || `${open.length} tags open, ${listed} operations listed`;
    }, null, Date.now() + CHECK_TIMEOUT_MS / 2);
    return p.evaluate(() => [...document.querySelectorAll("h3.opblock-tag")].map((h) => h.dataset.tag));
  }

  /** Runs one check under its time limit; `fn` may return a note for the ok line, which also gives the time taken. */
  async function check(name, fn, timeoutMs = CHECK_TIMEOUT_MS) {
    let timeout;
    const timer = new Promise((_, reject) => { timeout = setTimeout(() => reject(new Error(`timed out after ${timeoutMs / 1000} s`)), timeoutMs); });
    const started = Date.now();
    try {
      const note = await Promise.race([fn(), timer]);
      console.log(`  ok   ${name} (${((Date.now() - started) / 1000).toFixed(1)} s of ${timeoutMs / 1000} s${note ? `; ${note}` : ""})`);
    } catch (e) {
      failed++;
      console.log(`  FAIL ${name}: ${e.message}`);
    } finally {
      clearTimeout(timeout);
    }
  }

  await check("the portal signs in and lists requests on one origin, with no CSP violation", async () => {
    issuer.state.user = USERS.requester;
    api.state.seen.length = 0;
    const { context, p, violations } = await page();
    await p.goto(`${origin}/#requests`);
    await shows(p, "table[aria-label=Requests] tbody tr", violations);
    const calls = api.state.seen.filter((c) => c.path === "/api/v1/requests");
    assert.ok(calls.length > 0, "the portal called /api/v1/requests through the front door");
    assert.deepEqual(calls.map((c) => c.origin), calls.map(() => null), "same origin: the browser sent no Origin header, so no CORS was needed");
    assert.deepEqual(await violations(), []);
    await p.getByRole("button", { name: "Sign out" }).click();
    await p.waitForURL(`${origin}/`);
    assert.ok(issuer.state.seen.some((s) => s.what === "logout" && s.method === "POST"), "the sign-out form was posted to the issuer (form-action)");
    assert.deepEqual(await violations(), []);
    await context.close();
  });

  const contract = JSON.parse(readFileSync(join(repo, "cmapi/contract/openapi.json"), "utf8"));
  // Swagger UI's groups (operationsWithTags, src/core/plugins/spec/selectors.js): each tag the contract declares, then each tag
  // of each operation, and "default" for an operation with none. An operation is listed under each of its tags.
  const tagged = new Map((contract.tags ?? []).map((t) => [t.name, []]));
  for (const item of Object.values(contract.paths)) {
    for (const op of ["get", "put", "post", "delete", "options", "head", "patch", "trace"].flatMap((m) => item[m] ?? [])) {
      for (const tag of new Set(op.tags?.length ? op.tags : ["default"])) tagged.set(tag, [...(tagged.get(tag) ?? []), op]);
    }
  }
  await check("Swagger UI renders the operations, with no CSP violation", async () => {
    const { context, p, violations } = await page();
    await p.goto(`${origin}/docs`);
    await shows(p, ".opblock", violations);
    // Each tag of the contract, read with the tags closed: past 150 rows Swagger UI renders only the operations in view (#940).
    assert.deepEqual((await closeEveryTag(p)).sort(), [...tagged.keys()].sort(), "Swagger UI lists each tag of the contract");
    assert.deepEqual(await violations(), []);
    await context.close();
  });

  // #556: Swagger UI 5.34.1 shows each x- field of an operation in its Extensions table as one JSON string, and without
  // cmapi's stylesheet (/docs/swagger.css) the x-codeSamples value made the table wider than a 390 px page, which then
  // scrolled sideways; so did the Responses table of two operations (#558). With each operation open, the page must be no
  // wider than the window; whatever passes its right edge must be in a box that scrolls sideways, with no box between that
  // cuts it off, and that box must end inside the window; and each x- value of the contract must be on the page whole,
  // wrapped inside the page's width.
  //
  // #927: the operations are opened one tag at a time, and each tag is checked and closed before the next, each step under a
  // limit that follows its operations. With every operation open at once, one fixed limit was passed as the contract grew (108
  // operations: past 300 s in CI): Swagger UI resolves each opened operation against the whole OpenAPI 3.1 document
  // (swagger-client's resolveSubtree), so the time grows with the operations and with the document. Swagger UI also renders
  // only the rows near the window once its list of tags and open tags' operations reaches 150 (VIRTUALIZE_OPERATIONS_THRESHOLD,
  // src/core/utils/virtualization.ts); with the other tags closed, the list holds the tags and one tag's operations. An open
  // operation is a block in the page's flow, so its width does not depend on which others are open, and the page stays
  // taller than the window, so the window keeps its width. Each part of the page with every operation open is checked in a step.
  const xRows = (op) => Object.entries(op).filter(([k]) => k.startsWith("x-")).map(([k, v]) => `${k} ${JSON.stringify(v)}`);
  const contractRows = [...tagged.values()].flat().flatMap(xRows).sort();
  for (const width of [390, 1440]) {
    await check(`Swagger UI at ${width} px, each operation open, a tag at a time: no sideways scroll, each x- value shown whole`, async () => {
      const { context, p, violations } = await page({ viewport: { width, height: 900 } });
      try {
        await p.goto(`${origin}/docs`);
        await shows(p, ".opblock", violations);
        const tags = await closeEveryTag(p);
        assert.deepEqual([...tags].sort(), [...tagged.keys()].sort(), "Swagger UI lists each tag of the contract");
        const rows = [];
        let slowest = { tag: "", ms: 0, limit: 0 };
        for (const tag of tags) {
          const where = `${width} px, tag ${tag}`;
          const operations = tagged.get(tag).length;
          const extensions = tagged.get(tag).filter((op) => xRows(op).length).length;
          const started = Date.now();
          const limit = tagStepMs(operations);
          const deadline = started + limit;
          await until(p, `${where} not open`, ([t, n]) => {
            const h = document.querySelector(`h3.opblock-tag[data-tag="${CSS.escape(t)}"]`);
            if (!h) return "its heading is not on the page";
            if (h.dataset.isOpen !== "true") h.click();
            const shown = h.closest(".opblock-tag-section")?.querySelectorAll(".opblock").length ?? 0;
            return shown === n || `${shown} of ${n} operations listed`;
          }, [tag, operations], deadline);
          // Each operation's toggle clicked in one step in the page: Playwright's own click waits on each element in turn.
          await p.evaluate((t) => document.querySelector(`h3.opblock-tag[data-tag="${CSS.escape(t)}"]`).closest(".opblock-tag-section")
            .querySelectorAll(".opblock-summary-control").forEach((b) => b.click()), tag);
          // Each operation resolved, not only those with x- fields: until then Swagger UI shows an open operation as a loading
          // mark with no parameters or responses (operation.jsx: .opblock-loading-animation while the resolved operation is empty).
          await until(p, `${where} not rendered`, ([t, n, x]) => {
            const blocks = [...document.querySelector(`h3.opblock-tag[data-tag="${CSS.escape(t)}"]`).closest(".opblock-tag-section").querySelectorAll(".opblock")];
            const resolved = blocks.filter((b) => b.querySelector(".opblock-body") && !b.querySelector(".opblock-loading-animation")).length;
            const shown = [...document.querySelectorAll(".opblock-section-header h4")].filter((h) => h.textContent === "Extensions").length;
            return (resolved === n && shown === x) || `${resolved} of ${n} operations resolved, ${shown} of ${x} Extensions tables shown`;
          }, [tag, operations, extensions], deadline);
          const seen = await p.evaluate(() => {
            const page = document.documentElement;
            // The nearest ancestor that does not let overflow show decides: it must scroll, and it must end inside the window.
            const scrolls = (e) => {
              for (let a = e.parentElement; a && a !== document.body; a = a.parentElement) {
                const o = getComputedStyle(a).overflowX;
                if (o !== "visible") return (o === "auto" || o === "scroll") && a.getBoundingClientRect().right <= page.clientWidth;
              }
              return false;
            };
            const sections = [...document.querySelectorAll(".opblock-section")].filter((s) => s.querySelector(":scope > .opblock-section-header h4")?.textContent === "Extensions");
            const cells = sections.flatMap((s) => [...s.querySelectorAll("tbody tr")].map((tr) => [...tr.cells]));
            return {
              scrollWidth: page.scrollWidth, clientWidth: page.clientWidth, scrollHeight: page.scrollHeight, clientHeight: page.clientHeight,
              sections: sections.length,
              beyond: [...document.querySelectorAll("#swagger-ui *")].filter((e) => e.getBoundingClientRect().right > page.clientWidth && !scrolls(e))
                .map((e) => `${e.tagName.toLowerCase()}.${[...e.classList].join(".")} "${e.textContent.slice(0, 40)}"`).slice(0, 10),
              rows: cells.map(([field, value]) => `${field.textContent} ${value.textContent}`),
              // A cell that is hidden, whose text is cut off sideways or below, or that runs past the page's right edge.
              unseen: cells.flat().filter((td) => !td.checkVisibility({ opacityProperty: true, visibilityProperty: true })
                || td.scrollWidth > td.clientWidth || td.scrollHeight > td.clientHeight || td.getBoundingClientRect().right > page.clientWidth).map((td) => td.textContent.slice(0, 60)),
            };
          });
          assert.ok(seen.scrollHeight > seen.clientHeight, `${where}: the page is no taller than the window, so the window may be wider than with every operation open`);
          assert.ok(seen.scrollWidth <= seen.clientWidth, `${where}: the page is ${seen.scrollWidth} px wide in a ${seen.clientWidth} px window`);
          assert.deepEqual(seen.beyond, [], `${where}: these pass the page's right edge, and no box that ends inside the window scrolls to them: ${JSON.stringify(seen.beyond)}`);
          assert.equal(seen.sections, extensions, `${where}: each operation shows its Extensions table`);
          assert.deepEqual(seen.unseen, [], `${where}: an Extensions cell is hidden, cut off, or runs past the page: ${JSON.stringify(seen.unseen)}`);
          rows.push(...seen.rows);
          await until(p, `${where} not closed`, (t) => {
            const h = document.querySelector(`h3.opblock-tag[data-tag="${CSS.escape(t)}"]`);
            if (!h) return "its heading is not on the page";
            if (h.dataset.isOpen === "true") h.click();
            return !h.closest(".opblock-tag-section")?.querySelector(".opblock") || "its operations are still shown";
          }, tag, deadline);
          if (Date.now() - started > slowest.ms) slowest = { tag, ms: Date.now() - started, limit };
        }
        const missing = contractRows.filter((r) => !rows.includes(r));
        const extra = rows.filter((r) => !contractRows.includes(r));
        assert.deepEqual(rows.sort(), contractRows, `the Extensions tables show each x- field of the contract, whole; not shown: ${JSON.stringify(missing.slice(0, 5))}; not in the contract: ${JSON.stringify(extra.slice(0, 5))}`);
        assert.deepEqual(await violations(), []);
        return `${tags.length} tags, ${contractRows.length} x- rows; the slowest tag ${slowest.tag}, ${(slowest.ms / 1000).toFixed(1)} s of ${slowest.limit / 1000} s`;
      } finally {
        await context.close();
      }
    }, CHECK_TIMEOUT_MS + [...tagged.values()].reduce((ms, ops) => ms + tagStepMs(ops.length), 0));
  }

  // ReDoc 3 loads its "API docs by Redocly" logo from cdn.redoc.ly, and no option removes it (docs/reviews/2026-11-14-issue-229/).
  // The policy refuses it, and the bundle hides the image. Any other refused request fails the check.
  const REDOC_LOGO = /^(img-src https:\/\/cdn\.redoc\.ly\/redoc\/logo-mini(-full)?\.svg|.*Loading the image 'https:\/\/cdn\.redoc\.ly\/redoc\/logo-mini(-full)?\.svg'.*)$/;
  await check("ReDoc renders the reference and searches it, with only its logo refused", async () => {
    const { context, p, violations } = await page();
    await p.goto(`${origin}/redoc`);
    await shows(p, ".api-content", violations);
    await p.waitForTimeout(2000);
    assert.ok(p.workers().length > 0, "ReDoc's search workers run ('unsafe-eval' and blob: workers in the policy)");
    await p.keyboard.press("Control+k");
    await p.locator('input[placeholder="Search docs..."]').fill("namespace");
    await p.getByText("request fields", { exact: false }).first().waitFor();
    assert.deepEqual((await violations()).filter((v) => !REDOC_LOGO.test(v)), []);
    await context.close();
  });

  await check("the problem pages render, with no CSP violation", async () => {
    const { context, p, violations } = await page();
    const r = await p.goto(`${origin}/problems`);
    assert.equal(r.status(), 200);
    assert.match(await p.locator("body").innerText(), /policy-violation/);
    assert.deepEqual(await violations(), []);
    await context.close();
  });

  await check("the mockup renders on its own host, with no CSP violation", async () => {
    const { context, p, violations } = await page();
    await p.goto(`http://${MOCKUP_HOST}:${listen}/#nonprod/workflow`);
    await shows(p, "nav.tabs", violations);
    assert.deepEqual(await violations(), []);
    await context.close();
  });
} finally {
  for (const c of children) c.kill("SIGTERM");
  for (const close of closers) { try { await close(); } catch { /* the next one still runs */ } }
}
console.log(`front door browser checks failed: ${failed}`);
process.exit(failed ? 1 : 0);
