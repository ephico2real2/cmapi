// The stand-in API's routes of the Admin tab, the KPIs tab's Reports card and the Policies tab's bundle card (stories #26 and
// #27), imported by tests/api/standin.mjs. Each answers as the service's route does, never looser: its permission (anywhere for
// the admin routes, per environment for the operations and the reports), its refusals and their words, and the recorded
// sample of cmapi/src/cmapi/contract/samples.json as its body. The routes it follows:
//   routers/admin.py (version: routers/health.py)   GET /version, /admin/integrations, /admin/auto-approval, /admin/git-log;
//                                                    POST /admin/reload, /admin/auto-approval:pause and :resume
//   routers/operations.py                            GET /operations, /operations/{id}; POST /operations, /operations/{id}:cancel
//   plugins/reports/router.py                        GET /reports/kpis, /namespaces, /quota-efficiency, /unmanaged-namespaces
//   plugins/policies/router.py                       GET /policies
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const repo = fileURLToPath(new URL("../../..", import.meta.url));
const SAMPLES = JSON.parse(readFileSync(join(repo, "cmapi", "src", "cmapi", "contract", "samples.json"), "utf8"));
const body = (key) => structuredClone(SAMPLES.operations[key].response.body);

/** core/reload.py: what a reload replaces, and what needs a restart. */
export const RELOADED = ["approval-rules.yaml", "tiers.yaml", "expiration.yaml", "authz-roles.yaml", "adoption.yaml"];
export const RESTART = ["instance.yaml", "metadata-keys.yaml", "plugins.yaml", "clusters.yaml", "integrations.yaml", "capacity.yaml", "analysis.yaml", "placement.yaml"];
/** ops/templates/*.yaml: each template's scope, parameters and the permissions its starter needs beside operations:run. */
export const OP_TEMPLATES = {
  "tiers-rerender": { scope: "environments", params: { tier: "string", environments: "list" }, required: ["tier", "environments"], defaults: { batchSize: 20, maxOpenPerCluster: 5 }, perms: [], first: "select-outdated" },
  "rebuild-verify": { scope: "cluster", params: { "cluster-id": "string" }, required: ["cluster-id"], defaults: { parallelism: 10 }, perms: [], first: "list-folders" },
  reconcile: { scope: "instance", params: {}, required: [], defaults: {}, perms: ["approvals:pause"], first: "pause-auto-approval" },
  "cluster-onboard": { scope: "new-cluster", params: { "cluster-id": "string" }, required: ["cluster-id"], defaults: {}, perms: [], first: "wait-import" }
};
const FINAL_RUN = ["Succeeded", "Failed", "Error", "Stopped"];
const LIMITS = [25, 50, 100];
const MONTH = /^([0-9]{4})-(0[1-9]|1[0-2])$/;

/** One run as GET /api/v1/operations/{id} gives it (routers/operations.py, view and _full). */
export function operationRow({ operationId, template, phase = "Running", parameters, environments, startedBy = "cmapi.operator", startedAt = "2026-12-04T09:00:00Z", finishedAt = null,
  cancelRequestedBy = null, cancelRequestedAt = null, steps, report = null }) {
  const phases = {};
  for (const s of steps) phases[s.phase] = (phases[s.phase] ?? 0) + 1;
  return { operationId, template, engine: "builtin", runName: operationId, phase, parameters, environments, startedBy, startedAt, finishedAt, cancelRequestedBy, cancelRequestedAt,
    progress: { total: steps.length, finished: steps.filter((s) => ["Succeeded", "Skipped", "Failed", "Error", "Stopped"].includes(s.phase)).length, phases },
    links: { self: `/api/v1/operations/${operationId}`, cancel: `/api/v1/operations/${operationId}:cancel` }, steps, report };
}

export const step = (name, phase, { clusterId = "", item = "", attempts = 0, outputs = null, lastError = null } = {}) =>
  ({ step: name, item, clusterId, phase, attempts, outputs, lastError, startedAt: phase === "Pending" ? null : "2026-12-04T09:00:01Z", finishedAt: FINAL_RUN.includes(phase) || phase === "Succeeded" ? "2026-12-04T09:00:05Z" : null });

/** The recorded run (operations_start), running, and a reconcile of the whole instance that ended. Newest first. */
export function seedOperations() {
  const started = body("operations_start");
  return [
    operationRow({ ...started, steps: started.steps }),
    operationRow({ operationId: "op-20261203-a1b2c3d4", template: "reconcile", phase: "Succeeded", parameters: {}, environments: null, startedBy: "cmapi.admin",
      startedAt: "2026-12-03T16:20:00Z", finishedAt: "2026-12-03T16:21:40Z",
      steps: [step("pause-auto-approval", "Succeeded", { outputs: { note: "paused" } }), step("find-unrecorded", "Succeeded", { outputs: { note: "0 bot branches the database lacks", items: [] } })] })
  ];
}

/** The KPI export of one month (core/kpi_export.py), from the recorded one, with each value measured or null. */
export function kpiExportOf(month, values = {}) {
  const sample = body("reports_kpi_export");
  return sample.items.map((k) => ({ ...k, value: k.kpiId in values ? values[k.kpiId] : k.value, samples: k.kpiId in values && values[k.kpiId] !== null ? 4 : k.samples }));
}

/** Everything the routes of this module answer from. A check replaces what it needs. */
export function adminState() {
  return {
    version: body("core_version"),
    integrations: body("admin_integrations"),
    switch: body("admin_switch_state"),
    /** POST /admin/reload: "ok" answers `outcome`; "restart" is 409 reload-needs-restart naming `restartFiles`; "invalid" is 422. */
    reloadMode: "ok", outcome: "reloaded", changed: ["approval-rules.yaml"], hashes: body("admin_reload").hashes, restartFiles: ["metadata-keys.yaml"], reloads: 0,
    gitLog: body("admin_git_log").log, gitMode: "ok",
    /** "down": the engine that integrations.yaml names is not available (core/operations.py, check_available). */
    engine: "ok",
    operations: seedOperations(), opKeys: new Map(), started: 0,
    /** month → its items; the newest month first, as the route orders them. */
    exports: new Map([["2026-11", kpiExportOf("2026-11", { "lead-time-auto-p90": 252, "auto-approval-rate": 0.84, "quota-efficiency": 0.3 })], ["2026-10", kpiExportOf("2026-10")]]),
    created: body("reports_namespaces").items,
    efficiency: body("reports_quota_efficiency_report").items,
    unmanaged: body("reports_unmanaged").clusters,
    bundle: body("policies_bundle"),
    /** Each cluster's environment (clusters.yaml): the reports and the bundle list the caller's environments only. */
    envOf: { CRC: "dev", "OCP-RND": "rnd" }
  };
}

const b64 = (o) => Buffer.from(JSON.stringify(o)).toString("base64url");
const unb64 = (s) => { try { return JSON.parse(Buffer.from(s, "base64url").toString()); } catch { return null; } };

/** core/listquery.py: one page and its cursors. A cursor holds its offset and the hash of the filters it was made for. */
function pageOf(rows, { limit, cursor, context }, refuse) {
  if (!LIMITS.includes(limit) && !(limit > 0 && limit <= 200)) return { problem: refuse(400, "invalid-limit", `limit is one of (25, 50, 100), at most 200`) };
  const hash = createHash("sha256").update(JSON.stringify(context)).digest("hex").slice(0, 16);
  let from = 0;
  if (cursor) {
    const c = unb64(cursor);
    if (!c || c.h !== hash || !Number.isInteger(c.o)) return { problem: refuse(400, "invalid-cursor", "The cursor is not one of this list's, or its filters changed") };
    from = c.o;
  }
  const items = rows.slice(from, from + limit);
  const to = from + items.length;
  return { items, page: { limit, total: rows.length, from: rows.length ? from + 1 : 0, to,
    nextCursor: to < rows.length ? b64({ o: to, h: hash }) : null, prevCursor: from > 0 ? b64({ o: Math.max(0, from - limit), h: hash }) : null } };
}

const summary = ({ steps, report, ...row }) => row;

/**
 * Answers one call of these routes, or returns false for a call of another route. `ctx` is standin.mjs's: the call, the
 * caller's permissions and environments, and its `ok`, `fail`, `refuse` and `lacks`.
 */
export async function adminRoute(ctx) {
  const { url, req, user, payload, call, state, ok, fail, refuse, lacks, permissions, environments } = ctx;
  const a = state.admin;
  const path = url.pathname;
  const route = `${req.method} ${path}`;
  // authz.py RolePolicy.allowed: the permission in the environment; "" is an unrestricted grant (a role of every environment).
  const allowed = (permission, env) => permissions.includes(permission) && (!environments || (env !== "" && environments.includes(env)));
  const envsOf = (permission) => (permissions.includes(permission) ? environments ?? Object.values(a.envOf) : []);
  const noDryRun = () => (url.searchParams.has("dryRun") ? fail(refuse(400, "dry-run-not-supported", "This call has no dry run, and nothing was done")) : null);
  const denied = (permission) => { const p = lacks(permission); return p ? fail(p) : null; };

  if (route === "GET /api/v1/version") return ok(a.version);
  if (route === "GET /api/v1/admin/integrations") return denied("clusters:read") ?? ok(a.integrations);
  if (route === "GET /api/v1/admin/auto-approval") return denied("requests:read") ?? ok(a.switch);
  if (route === "GET /api/v1/admin/git-log") {
    if (denied("reports:read")) return true;
    if (a.gitMode === "down") return fail(refuse(502, "git-unavailable", "The Git host did not answer: connection refused"));
    return ok({ log: a.gitLog });
  }
  if (route === "POST /api/v1/admin/reload") {
    if (noDryRun() || denied("admin:reload")) return true;
    a.reloads++;
    if (a.reloadMode === "restart") {
      return fail({ ...refuse(409, "reload-needs-restart", `${a.restartFiles.join(", ")} changed: a reload replaces only ${RELOADED.join(", ")}. Nothing was reloaded; start the pods again`), files: a.restartFiles });
    }
    if (a.reloadMode === "invalid") {
      const problems = ["tiers.yaml: tiers.small.quota.requests.cpu: not a quantity"];
      return fail({ ...refuse(422, "config-invalid", `The configuration files are not valid, and the running configuration stays: ${problems.join("; ")}`), problems });
    }
    return ok({ outcome: a.outcome, changed: a.outcome === "reloaded" ? a.changed : [], hashes: a.hashes, reloadedFiles: RELOADED, othersWithinSeconds: 30 });
  }
  if (route === "POST /api/v1/admin/auto-approval:pause" || route === "POST /api/v1/admin/auto-approval:resume") {
    if (noDryRun() || denied("approvals:pause")) return true;
    // SwitchBody (routers/admin.py): `reason`, a text, and nothing else (Api forbids other fields).
    if (!payload || typeof payload !== "object" || typeof payload.reason !== "string" || Object.keys(payload).some((k) => k !== "reason")) {
      return fail({ ...refuse(422, "validation-failed", "The request body is not valid"), errors: [{ field: "reason", code: "missing", message: "Field required" }] });
    }
    a.switch = { paused: path.endsWith(":pause"), reason: payload.reason, setBy: user.username, setAt: new Date().toISOString().replace("Z", "+00:00") };
    return ok(a.switch);
  }

  if (path === "/api/v1/operations" || path.startsWith("/api/v1/operations/")) {
    if (denied("operations:run")) return true;
    // routers/operations.py _require: the permission in each environment where the run acts; none named is every environment.
    const require = (permission, envs) => {
      for (const env of envs ?? [""]) {
        if (allowed(permission, env)) continue;
        if (env && permissions.includes(permission)) {
          return refuse(403, "environment-forbidden", `Your roles grant ${permission} only in [${(environments ?? []).map((e) => `'${e}'`).join(", ")}], not ${env}`);
        }
        return refuse(403, permissions.includes(permission) ? "environment-forbidden" : "forbidden", `Missing permission ${permission} `
          + (env ? `in ${env}` : "in every environment: this operation acts on the whole instance or on a cluster with no environment"));
      }
      return null;
    };
    const one = /^\/api\/v1\/operations\/([^/:]+)(:cancel)?$/.exec(path);
    if (route === "GET /api/v1/operations") {
      const limit = Number(url.searchParams.get("limit") ?? 50), template = url.searchParams.get("template"), phase = url.searchParams.get("phase");
      const rows = a.operations.filter((r) => (!template || r.template === template) && (!phase || r.phase === phase) && (r.environments ?? [""]).every((e) => allowed("operations:run", e)));
      const page = pageOf(rows, { limit, cursor: url.searchParams.get("cursor"), context: { template: template ?? "", phase: phase ?? "" } }, refuse);
      if (page.problem) return fail(page.problem);
      const letters = {};
      for (const r of rows) letters[r.template[0].toUpperCase()] = (letters[r.template[0].toUpperCase()] ?? 0) + 1;
      return ok({ items: page.items.map(summary), page: page.page, letters });
    }
    if (route === "POST /api/v1/operations") {
      if (noDryRun()) return true;
      if (a.engine === "down") return fail({ ...refuse(503, "operations-engine-unavailable", "The argo engine that integrations.yaml operations.engine names has no adapter in this build; the built-in engine runs the operations"), retryAfter: 30 });
      const key = call.key;
      if (!key || key.length > 100) return fail(refuse(400, "idempotency-key-required", key ? "Idempotency-Key is at most 100 characters" : "Idempotency-Key header is required on writes"));
      // OperationStart (routers/operations.py): `template`, a text, `parameters`, an object, and nothing else (Api forbids
      // other fields). FastAPI refuses the body before the route looks at the key's run.
      const shape = !payload || typeof payload !== "object" || Array.isArray(payload) ? "body" : typeof payload.template !== "string" ? "template"
        : payload.parameters !== undefined && (payload.parameters === null || typeof payload.parameters !== "object" || Array.isArray(payload.parameters)) ? "parameters"
          : Object.keys(payload).find((k) => k !== "template" && k !== "parameters") ?? null;
      if (shape) return fail({ ...refuse(422, "validation-failed", "The request body is not valid"), errors: [{ field: shape, code: "invalid", message: "not a field of an operation's start, or not its type" }] });
      const sent = JSON.stringify({ template: payload.template, parameters: payload.parameters ?? {} });
      const held = a.opKeys.get(`${user.sub} ${key}`);
      if (held) {
        const row = a.operations.find((r) => r.operationId === held.operationId);
        const replayDenied = require("operations:run", row.environments);
        if (replayDenied) return fail(replayDenied);
        if (held.sent !== sent) return fail({ ...refuse(409, "idempotency-replay", "Idempotency-Key was used for a different operation"), operationId: held.operationId });
        // The replay is checked as the start was: each permission of the run's template where the run acts (start, `held`).
        for (const permission of OP_TEMPLATES[row.template].perms) {
          const refused = require(permission, row.environments);
          if (refused) return fail(refused);
        }
        return ok(row, 202);
      }
      const t = OP_TEMPLATES[payload?.template];
      if (!t) return fail({ ...refuse(422, "operation-template-unknown", `No operation template '${payload?.template}'; this build has ${JSON.stringify(Object.keys(OP_TEMPLATES).sort()).replaceAll("\"", "'").replaceAll(",", ", ")}`), templates: Object.keys(OP_TEMPLATES).sort() });
      // core/operations.py OperationTemplate.validate: unknown and missing parameters, then each one's type.
      const raw = payload.parameters ?? {}, errors = [], params = {};
      for (const name of Object.keys(raw).filter((n) => !(n in t.params) && !(n in t.defaults)).sort()) errors.push({ field: `parameters.${name}`, code: "unknown_parameter", message: `${payload.template} takes no parameter ${name}` });
      for (const [name, type] of Object.entries(t.params)) {
        const v = raw[name];
        if (v === undefined || v === null) { if (t.required.includes(name)) errors.push({ field: `parameters.${name}`, code: "missing", message: "required" }); continue; }
        const good = type === "string" ? typeof v === "string" && v.trim() !== "" && v.length <= 253
          : Array.isArray(v) && v.length > 0 && v.every((x) => typeof x === "string" && x) && new Set(v).size === v.length;
        if (!good) errors.push({ field: `parameters.${name}`, code: "invalid_value", message: type === "string" ? "a text of 1 to 253 characters" : "a list of distinct texts, not empty" });
        else params[name] = v;
      }
      if (errors.length) return fail({ ...refuse(422, "validation-failed", `The parameters of ${payload.template} are not valid`), errors });
      Object.assign(params, { ...t.defaults, ...Object.fromEntries(Object.entries(raw).filter(([n]) => n in t.defaults)) });
      // _environments: the environments a tiers-rerender names, each served; the cluster's for a cluster; none for the instance.
      let envs = null;
      if (t.scope === "environments") {
        const served = Object.keys(a.integrations.policy.environments);
        const out = params.environments.find((e) => !served.includes(e));
        if (out) return fail(refuse(422, "environment-not-served", `This instance serves ${served.join(", ")}, not ${out}`));
        envs = [...params.environments].sort();
      } else if (t.scope === "cluster" || t.scope === "new-cluster") {
        const env = a.envOf[params["cluster-id"]];
        if (!env && t.scope === "cluster") return fail(refuse(404, "cluster-not-found", `Unknown cluster ${params["cluster-id"]}`));
        envs = env ? [env] : null;
      }
      for (const permission of ["operations:run", ...t.perms]) {
        const refused = require(permission, envs);
        if (refused) return fail(refused);
      }
      // ops/__init__.py START_CHECKS, after the permissions: cluster-onboard's cluster-id is a cluster ID (core/models.py, CLUSTER_ID_PATTERN; #891, #1030).
      if (payload.template === "cluster-onboard" && !/^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$/.test(params["cluster-id"])) {
        return fail({ ...refuse(422, "validation-failed", "cluster-id is not a cluster ID"),
          errors: [{ field: "parameters.cluster-id", code: "invalid_value", message: "a cluster ID is 2 to 63 upper-case letters, digits or underscores, starting with a letter and ending with a letter or digit (^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$), such as OCP_GF1" }] });
      }
      if (payload.template === "tiers-rerender" && !["small", "medium", "large"].includes(params.tier)) return fail(refuse(422, "tier-unknown", `No tier ${params.tier} in ${envs[0]}`));
      const operationId = `op-20261204-${String(++a.started).padStart(8, "0")}`;
      const row = operationRow({ operationId, template: payload.template, phase: "Running", parameters: params, environments: envs, startedBy: user.username,
        startedAt: new Date().toISOString(), steps: [step(t.first, "Running")] });
      a.operations = [row, ...a.operations];
      a.opKeys.set(`${user.sub} ${key}`, { operationId, sent });
      return ok(row, 202);
    }
    if (one && req.method === "GET" && !one[2]) {
      const row = a.operations.find((r) => r.operationId === one[1]);
      if (!row) return fail(refuse(404, "object-not-found", `No operation ${one[1]}`));
      const refused = require("operations:run", row.environments);
      return refused ? fail(refused) : ok(row);
    }
    if (one && req.method === "POST" && one[2]) {
      if (noDryRun()) return true;
      const row = a.operations.find((r) => r.operationId === one[1]);
      if (!row) return fail(refuse(404, "object-not-found", `No operation ${one[1]}`));
      const refused = require("operations:run", row.environments);
      if (refused) return fail(refused);
      if (FINAL_RUN.includes(row.phase)) return fail({ ...refuse(409, "invalid-transition", `${row.operationId} ended ${row.phase}`), state: row.phase });
      if (!row.cancelRequestedAt) {
        // The engine stops what has not started and what waits (routers/operations.py, cancel); the step that runs ends first.
        const steps = row.steps.map((s) => (s.phase === "Pending" || s.phase === "Waiting" ? { ...s, phase: "Stopped" } : s));
        const next = operationRow({ ...row, steps, cancelRequestedBy: user.username, cancelRequestedAt: new Date().toISOString() });
        a.operations = a.operations.map((r) => (r === row ? next : r));
        return ok(next);
      }
      return ok(row);
    }
    return false;
  }

  if (path.startsWith("/api/v1/reports/")) {
    if (denied("reports:read")) return true;
    const mine = new Set(envsOf("reports:read"));
    if (route === "GET /api/v1/reports/kpis") {
      const month = url.searchParams.get("month");
      if (month !== null && !MONTH.test(month)) return fail(refuse(422, "validation-failed", `month is YYYY-MM, not '${month}'`));
      const months = [...a.exports.keys()].sort().reverse();
      const wanted = month ?? months[0] ?? null;
      if (wanted !== null && !a.exports.has(wanted)) return fail(refuse(404, "object-not-found", `No KPI export for ${month}: the worker exports a month after it ends`));
      if (wanted === null) return ok({ month: null, from: null, to: null, exportedAt: null, months: [], items: [] });
      const [y, m] = wanted.split("-").map(Number);
      return ok({ month: wanted, from: new Date(Date.UTC(y, m - 1, 1)).toISOString().replace(".000Z", "Z"), to: new Date(Date.UTC(y, m, 1)).toISOString().replace(".000Z", "Z"),
        exportedAt: new Date(Date.UTC(y, m, 1, 0, 4)).toISOString(), months, items: a.exports.get(wanted) });
    }
    if (route === "GET /api/v1/reports/namespaces") {
      const since = url.searchParams.get("createdSince") ?? "30d";
      if (!/^\d+d$/.test(since) || Number(since.slice(0, -1)) < 1 || Number(since.slice(0, -1)) > 395) return fail(refuse(422, "validation-failed", `createdSince is 1d to 395d, not '${since}'`));
      const rows = a.created.filter((r) => mine.has(r.environment));
      const page = pageOf(rows, { limit: Number(url.searchParams.get("limit") ?? 50), cursor: url.searchParams.get("cursor"), context: { createdSince: since, clusterId: "" } }, refuse);
      if (page.problem) return fail(page.problem);
      const by = (k) => { const o = {}; for (const r of rows) o[r[k] ?? ""] = (o[r[k] ?? ""] ?? 0) + 1; return o; };
      const now = new Date();
      return ok({ createdSince: since, from: new Date(now - Number(since.slice(0, -1)) * 864e5).toISOString(), to: now.toISOString(), total: rows.length,
        byCluster: by("clusterId"), byEnvironment: by("environment"), byTeam: by("team"), byApproval: by("approval"), items: page.items, page: page.page });
    }
    if (route === "GET /api/v1/reports/quota-efficiency") {
      const sort = url.searchParams.get("sort") ?? "efficiency";
      if (!["efficiency", "name"].includes(sort)) return fail(refuse(400, "invalid-sort", `Unknown sort ${sort}`));
      const rows = a.efficiency.filter((r) => mine.has(r.environment)).sort(sort === "name" ? (x, y) => x.namespace.localeCompare(y.namespace)
        : (x, y) => (x.efficiency ?? Infinity) - (y.efficiency ?? Infinity) || x.namespace.localeCompare(y.namespace));
      const page = pageOf(rows, { limit: Number(url.searchParams.get("limit") ?? 50), cursor: url.searchParams.get("cursor"), context: { clusterId: "", sort } }, refuse);
      if (page.problem) return fail(page.problem);
      const measured = rows.filter((r) => r.efficiency !== null).map((r) => r.efficiency).sort((x, y) => x - y);
      const median = (list) => (list.length ? (list.length % 2 ? list[(list.length - 1) / 2] : (list[list.length / 2 - 1] + list[list.length / 2]) / 2) : null);
      const mediansBy = (k) => Object.fromEntries([...new Set(rows.map((r) => r[k]))].map((v) => [v, median(rows.filter((r) => r[k] === v && r.efficiency !== null).map((r) => r.efficiency).sort((x, y) => x - y))]).filter(([, m]) => m !== null));
      return ok({ median: median(measured), target: "over 40%", measured: measured.length, notMeasured: rows.length - measured.length,
        byEnvironment: mediansBy("environment"), byCluster: mediansBy("clusterId"), items: page.items, page: page.page });
    }
    if (route === "GET /api/v1/reports/unmanaged-namespaces") return ok({ clusters: a.unmanaged.filter((c) => mine.has(c.environment)) });
    return false;
  }

  if (route === "GET /api/v1/policies") {
    if (denied("objects:read")) return true;
    const mine = new Set(envsOf("objects:read"));
    return ok({ ...a.bundle, clusters: a.bundle.clusters.filter((c) => mine.has(c.env)) });
  }
  return false;
}
