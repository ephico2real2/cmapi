// The stand-in API's routes of the Quotas and Capacity rounds of PR #936 (#15, #22, #26, #27, #29, #481), imported by
// standin.mjs. Each route answers as the service's does: its permission and where it is checked (404 cluster-not-found where
// the route scopes the cluster, 403 where it requires the permission), its order of checks, its dry run, its Idempotency-Key
// and replay, its If-Match (428, 412), its refusals in the service's words, and its answer in the shape of the recorded sample
// (cmapi/src/cmapi/contract/samples.json). The routes it follows are named at each one: plugins/sync (drift), plugins/rbac_read,
// plugins/capacity/router.py (usage, analysis, recommendations, sweeps, check, history, forecast, reports), plugins/quotas
// (limitrange), plugins/metadata (GET), plugins/tiers and routers/operations.py. What it does not model is said where it matters.
import { createHash } from "node:crypto";

const GIB = 2 ** 30;
const QUANTITY = { "": 1, m: 1e-3, k: 1e3, M: 1e6, G: 1e9, Ki: 2 ** 10, Mi: 2 ** 20, Gi: 2 ** 30, Ti: 2 ** 40 };
const quantity = (text) => { const m = /^(\d+(?:\.\d+)?)(m|k|M|G|Ki|Mi|Gi|Ti)?$/.exec(String(text ?? "")); return m ? Number(m[1]) * QUANTITY[m[2] ?? ""] : null; };
const clone = (o) => JSON.parse(JSON.stringify(o));
/** The sample's names, payments-dev on CRC, replaced by the namespace's and the cluster's. */
const renamed = (o, ns, clusterId) => JSON.parse(JSON.stringify(o).replaceAll("payments-dev", ns).replaceAll('"CRC"', JSON.stringify(clusterId)).replaceAll("clusters/CRC/", `clusters/${clusterId}/`));
/** A recommendation's ID for a namespace: a UUID made from its name, so that each run of the stand-in names it the same. */
export const ridOf = (clusterId, ns) => {
  const h = createHash("sha256").update(`${clusterId}/${ns}`).digest("hex");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-4${h.slice(13, 16)}-8${h.slice(17, 20)}-${h.slice(20, 32)}`;
};
/** docs/03's kinds of each verdict (core/analysis.py): a risk, a waste, information, or right. */
export const KIND_OF = { "quota-tight": "risk", idle: "waste", "quota-oversized": "waste", "requests-oversized": "waste", "insufficient-data": "info", "right-sized": "ok" };
const KIND_RANK = { risk: 3, waste: 2, info: 1, ok: 0 };
/** analysis.yaml shadowDays and plugins/capacity/router.py MAX_DISMISS_DAYS. */
const MAX_DISMISS_DAYS = 180;
const today = () => new Date().toISOString().slice(0, 10);
const plusDays = (iso, n) => new Date(Date.parse(iso) + n * 864e5).toISOString().slice(0, 10);

/** What the round's routes keep between calls; a test sets what it needs (portal-quotas.test.mjs, freshRound). */
export function quotasRoundState() {
  return {
    /** "cluster/ns" → a GET .../drift answer, or a function of the namespace; the sample's renamed otherwise. */
    drift: new Map(),
    /** "cluster/ns" → the namespace's recommendation (made from the sample on the first read), its state moved by :apply and :dismiss. */
    recs: new Map(),
    /** "cluster/ns" → its analysis' state when it is not `ok`: { state, reason }. */
    analysisState: new Map(),
    /** "cluster/ns" → the usage window's state when it is not `ok`: { state, reason }. */
    usageState: new Map(),
    /** "cluster/ns" → a function of the namespace's GET .../metadata answer, which returns the answer to give. */
    metadata: new Map(),
    /** "cluster/ns" → the namespace's LimitRange view overrides: { limitRange, live, overrides }. */
    limits: new Map(),
    /** The operations engine: "up", or "down" (503 operations-engine-unavailable). */
    engine: "up",
    /** Each operation started, by the caller's sub and Idempotency-Key. */
    operations: new Map(),
    /** The clusters whose sweep is queued and not run yet: a second :run queues nothing (JobRepo.enqueue's dedupe). */
    sweeps: new Set(),
    /** GET /api/v1/capacity/reports: the stored reports of each kind, newest first. */
    reports: null,
    /** POST /api/v1/capacity:check: the answer's status and commitment for a cluster, else the sample's. */
    check: null
  };
}

/** The recommendation of a namespace whose verdict is a waste: the recorded one, renamed, with its own ID. */
function recommendationOf(row) {
  const base = clone(SAMPLES_REF.operations.capacity_namespace_analysis.response.body.recommendation);
  return { ...renamed(base, row.name, row.clusterId), id: ridOf(row.clusterId, row.name), environment: row.env, namespace: row.name, clusterId: row.clusterId };
}

let SAMPLES_REF = null;

/**
 * The handler of the round's routes. `x` is the stand-in's context of one call (standin.mjs apiHandler): the request, the
 * caller and their permissions, the state, and the answer helpers. It answers and returns true, or returns false for a route
 * that is not the round's.
 */
export function quotasRoundRoute(x) {
  const { req, url, body, call, user, permissions, scope, state, SAMPLES, ok, problem, refuse, preconditionMissing, replayRefused, replayed, fingerprint, requestWith } = x;
  SAMPLES_REF = SAMPLES;
  const r = state.round;
  const path = url.pathname, method = req.method;
  const answer = (value, status = 200) => { ok(value, status); return true; };
  const refused = (b) => { problem(b); return true; };
  // authz.py RolePolicy: whether a role grants the permission in the environment (docs/14, "environments").
  const holds = (permission, env) => permissions.includes(permission) && (!scope || scope.includes(env));
  // core/authz require(): 403 forbidden when no role grants it, environment-forbidden when one grants it elsewhere.
  const required = (permission, env) => {
    if (holds(permission, env)) return null;
    if (permissions.includes(permission)) return refuse(403, "environment-forbidden", `Your roles grant ${permission} only in [${scope.map((e) => `'${e}'`).join(", ")}], not ${env}`);
    return refuse(403, "forbidden", `Missing permission ${permission}: no role in your token grants it (roles: ['${user.role}'])`);
  };
  const notFoundCluster = (id) => refuse(404, "cluster-not-found", `Unknown cluster ${id}`);
  const rowOf = (clusterId, ns) => state.quotas.find((q) => q.clusterId === clusterId && q.name === ns);
  const etagOf = (clusterId, ns) => {
    const key = `${clusterId}/${ns}`;
    const etag = state.etags.get(key) ?? createHash("sha256").update(key).digest("hex").slice(0, 16);
    state.etags.set(key, etag);
    return etag;
  };
  const capCluster = (id) => state.capacity.clusters.find((c) => c.clusterId === id);
  const recOf = (row) => {
    const key = `${row.clusterId}/${row.name}`;
    if (!r.recs.has(key) && ["quota-oversized", "requests-oversized", "idle"].includes(row.verdict)) r.recs.set(key, recommendationOf(row));
    return r.recs.get(key) ?? null;
  };

  // ---- one namespace (the Quotas detail)
  const nsRoute = /^\/api\/v1\/clusters\/([^/]+)\/namespaces\/([^/:]+)\/(drift|roles|rolebindings|usage|analysis|limitrange|metadata)$/.exec(path);
  const recRoute = /^\/api\/v1\/clusters\/([^/]+)\/namespaces\/([^/:]+)\/recommendations\/([^/:]+):(apply|dismiss)$/.exec(path);
  if (nsRoute) {
    const [, clusterId, ns, what] = nsRoute;
    const row = rowOf(clusterId, ns);
    if (what === "usage" || what === "analysis") {
      if (method !== "GET") return false;
      // plugins/capacity/router.py _scoped_cluster: capacity:read in the cluster's environment, else 404 cluster-not-found;
      // then a namespace that the watch does not hold as managed is 404 object-not-found.
      if (!row || !holds("capacity:read", row.env)) return refused(row ? notFoundCluster(clusterId) : refuse(404, "object-not-found", `${ns} is not a managed namespace on ${clusterId}`));
      const key = `${clusterId}/${ns}`;
      if (what === "usage") {
        const base = renamed(SAMPLES.operations.capacity_namespace_usage.response.body, ns, clusterId);
        const cpuHard = quantity(row.cpu[1]), memHard = quantity(row.memory[1]), cpuUsed = quantity(row.cpu[0]), memUsed = quantity(row.memory[0]);
        const off = r.usageState.get(key);
        const figures = (f, quota, used, scale) => ({ ...(off ? { now: null, mean: null, p95: null, peak: null, requested: null, limits: null } : f),
          quota: quota === null ? null : Math.round(quota * scale), quotaUsed: used === null ? null : Math.round(used * scale) });
        return answer({ ...base, environment: row.env, state: off?.state ?? "ok", reason: off?.reason ?? null, coverage: off ? null : base.coverage,
          cpu: figures(base.cpu, cpuHard, cpuUsed, 1000), memory: figures(base.memory, memHard, memUsed, 1) });
      }
      const base = renamed(SAMPLES.operations.capacity_namespace_analysis.response.body, ns, clusterId);
      const off = r.analysisState.get(key);
      if (off) return answer({ ...base, environment: row.env, team: row.team, state: off.state, reason: off.reason, day: off.state === "not-swept" ? null : base.day,
        sweepStatus: off.state === "not-swept" ? null : base.sweepStatus, headline: null, verdicts: [], recommendation: null });
      const kind = KIND_OF[row.verdict] ?? "info";
      const verdicts = (row.verdictResources?.length ? row.verdictResources : ["cpu", "memory"]).map((resource) => ({ ...base.verdicts.find((v) => v.resource === resource) ?? base.verdicts[0],
        resource, verdict: row.verdict, kind, reason: row.verdictReason ?? base.verdicts[0].reason }));
      return answer({ ...base, environment: row.env, team: row.team, verdicts,
        headline: { kind, verdict: row.verdict, resources: verdicts.map((v) => v.resource), reason: row.verdictReason ?? base.headline.reason }, recommendation: recOf(row) });
    }
    // The reads of plugins/sync, rbac_read, quotas and metadata: objects:read in the environment (core/live_read.py scoped:
    // 403, environment-forbidden for a role limited to others), then the namespace.
    if (method === "GET") {
      const env = row?.env ?? state.clusters.find((c) => c.clusterId === clusterId)?.environment ?? "dev";
      const denied = required("objects:read", env);
      if (denied) return refused(denied);
      if (what === "roles") return answer(renamed(SAMPLES.operations.rbac_read_list_roles.response.body, ns, clusterId));
      if (what === "rolebindings") return answer(renamed(SAMPLES.operations.rbac_read_list_rolebindings.response.body, ns, clusterId));
      if (!row) return refused(refuse(404, "object-not-found", `No managed namespace ${ns} on ${clusterId}`));
      const etag = etagOf(clusterId, ns);
      if (what === "drift") {
        const set = r.drift.get(`${clusterId}/${ns}`);
        // The recorded answer is in sync; the stand-in's drift is of an object that cmapi owns, its ResourceQuota, as the read
        // reports differences only in what cmapi owns (the owner's decision 28, 2026-12-04; #973).
        const base = { ...renamed(SAMPLES.operations.sync_namespace_drift.response.body, ns, clusterId), readAt: new Date().toISOString(), state: "drift",
          differences: [{ object: `ResourceQuota/${ns}-quota`, field: "spec.hard.requests.cpu", git: row.cpu[1], live: "10", removal: false }] };
        const drift = typeof set === "function" ? set(base, row) : set ?? base;
        // A request that holds the namespace makes it pending: its difference may be the change on its way (plugins/sync).
        return answer(row.openRequest ? { ...drift, state: "pending", openRequest: { requestId: row.openRequest, status: "pending_approval" } } : drift);
      }
      if (what === "metadata") {
        const base = renamed(SAMPLES.operations.metadata_get_metadata.response.body, ns, clusterId);
        const labels = { ...base.labels, "cmapi.net/team": { git: row.team, owner: "governed", value: row.team }, "cmapi.net/tier": { git: row.tier, owner: "system", value: row.tier },
          "cmapi.net/env": { git: row.env, owner: "system", value: row.env }, "kubernetes.io/metadata.name": { git: null, owner: "unmanaged", value: ns } };
        const view = { ...base, etag, openRequest: row.openRequest ?? null, labels: Object.fromEntries(Object.entries(labels).sort(([a], [b]) => (a < b ? -1 : 1))) };
        const change = r.metadata.get(`${clusterId}/${ns}`);
        return answer(change ? change(view) : view);
      }
      // limitrange: the tier's values from the catalog of the namespace's environment, Git's and the cluster's.
      return answer(limitView(row, etag));
    }
    if (what === "limitrange" && (method === "PATCH" || method === "PUT")) return limitsWrite(row, clusterId, ns, method === "PUT");
    return false;
  }
  if (recRoute && method === "POST") {
    const [, clusterId, ns, rid, action] = recRoute;
    const row = rowOf(clusterId, ns);
    // require("quotas:write") first: 403 forbidden when no role grants it anywhere. Then _scoped_cluster(..., "quotas:write"):
    // 404 cluster-not-found outside the environments of the caller's quotas:write.
    if (!permissions.includes("quotas:write")) return refused(required("quotas:write", row?.env ?? ""));
    if (!row || !holds("quotas:write", row.env)) return refused(notFoundCluster(clusterId));
    const rec = recOf(row);
    const notFound = refuse(404, "recommendation-not-found", `No recommendation ${rid} for ${ns} on ${clusterId}`);
    if (action === "dismiss") {
      // dismiss_recommendation: the body (FastAPI 422), the end date, then the recommendation and its state.
      if (!body || typeof body.reason !== "string" || typeof body.until !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(body.until)) {
        return refused({ ...SAMPLES.problems["validation-failed"].response.body, detail: "The request is not valid: body.reason and body.until are required" });
      }
      const now = today();
      if (!(body.until > now && body.until <= plusDays(now, MAX_DISMISS_DAYS))) {
        return refused(refuse(422, "validation-failed", `until is after ${now} and at most ${MAX_DISMISS_DAYS} days away, not ${body.until}`));
      }
      if (!rec || rec.id !== rid) return refused(notFound);
      if (rec.state !== "open") return refused(refuse(409, "recommendation-not-open", `Recommendation ${rid} is ${rec.state}, not open`));
      Object.assign(rec, { state: "dismissed", dismissedReason: body.reason, dismissedUntil: body.until, stateBy: user.username, stateAt: new Date().toISOString() });
      return answer(rec);
    }
    // apply_recommendation: namespaces:write too (403), the key on a write, the recommendation, its replay, its state, then
    // If-Match against the folder (428, 412), the plan; the lock only at the submit (409 change-pending).
    const denied = required("namespaces:write", row.env);
    if (denied) return refused(denied);
    const dry = url.searchParams.get("dryRun") === "true";
    if (!dry && !call.key) return refused(SAMPLES.problems["idempotency-key-required"].response.body);
    if (!rec || rec.id !== rid) return refused(notFound);
    const print = fingerprint({ recommendationId: rid, clusterId, namespace: ns, ...(body?.justification ? { justification: body.justification } : {}) });
    const held = dry ? null : state.keys.get(`${user.sub} ${call.key}`);
    if (held) {
      if (held.fingerprint !== print) return refused(replayRefused(held));
      if (preconditionMissing(call.ifMatch)) return refused(SAMPLES.problems["precondition-required"].response.body);
      replayed(held);
      return true;
    }
    if (rec.state !== "open") return refused(refuse(409, "recommendation-not-open", `Recommendation ${rid} is ${rec.state}, not open`));
    const etag = etagOf(clusterId, ns);
    if (preconditionMissing(call.ifMatch)) return refused(SAMPLES.problems["precondition-required"].response.body);
    if (call.ifMatch.replace(/^"|"$/g, "") !== etag) return refused({ ...SAMPLES.problems["precondition-failed"].response.body, etag });
    const plan = { ...renamed(SAMPLES.operations["capacity_apply_recommendation:dryRun"].response.body, ns, clusterId), etag };
    if (dry) return answer(plan);
    if (row.openRequest) return refused({ ...refuse(409, "change-pending", `${row.openRequest} holds ${ns}`), requestId: row.openRequest });
    const request = opened(SAMPLES.operations.capacity_apply_recommendation.response.body, row, plan.approval, body?.justification ?? null, "7");
    Object.assign(rec, { state: "applied", requestId: request.requestId, stateBy: user.username, stateAt: new Date().toISOString() });
    state.keys.set(`${user.sub} ${call.key}`, { fingerprint: print, request });
    return answer(request, 202);
  }

  /** A request that a write opened: the recorded 202, for this namespace, holding it. */
  function opened(sample, row, approval, justification, series) {
    const now = new Date().toISOString();
    const requestId = `req-${now.slice(0, 10).replaceAll("-", "")}-${series}${String(++state.created).padStart(3, "0")}`;
    const pending = approval.slots.length > 0;
    const request = requestWith(renamed(sample, row.name, row.clusterId), { requestId, namespace: row.name, status: pending ? "pending_approval" : "approved", pr: null, mergeSha: null,
      events: [{ at: now, by: user.username, event: pending ? "plan_needs_approval" : "plan_auto_approved", note: "", status: pending ? "pending_approval" : "approved" }] });
    Object.assign(request, { clusterId: row.clusterId, env: row.env, approval, justification });
    state.items = [request, ...state.items];
    state.quotas = state.quotas.map((q) => (q === row ? { ...q, openRequest: requestId } : q));
    return request;
  }

  function tierOf(env, name) {
    return (state.tiers.environments[env]?.tiers ?? []).find((t) => t.name === name) ?? null;
  }

  function limitView(row, etag) {
    const tier = tierOf(row.env, row.tier);
    const set = r.limits.get(`${row.clusterId}/${row.name}`) ?? {};
    const own = set.limitRange ?? clone(tier?.limitRange ?? {});
    const base = renamed(SAMPLES.operations.quotas_get_limitrange.response.body, row.name, row.clusterId);
    return { ...base, env: row.env, tier: row.tier, custom: tier?.custom === true, etag, limitRange: own, tierLimitRange: tier ? clone(tier.limitRange) : null,
      live: set.live === undefined ? { fresh: true, limitRange: clone(own) } : set.live, overrides: set.overrides ?? [], openRequest: row.openRequest ?? null,
      storageLimitRange: state.tiers.environments[row.env]?.storageLimitRange?.enabled === true };
  }

  // PUT and PATCH .../limitrange (plugins/quotas, change_write): quotas:write (403), the key on a write and its replay, If-Match,
  // then the plan's rules in pipeline.py and tiers.py: a named tier takes no limits (422 policy-violation limits-with-named-tier,
  // an empty PUT too), each value a quantity, a container max within the requests quota (limit-exceeds-quota), and a value
  // beyond the tier adds one approval. Not modelled: the overridable keys, the environment's bounds and the storage switch.
  function limitsWrite(row, clusterId, ns, put) {
    if (!row) return refused(refuse(404, "object-not-found", `No managed namespace ${ns} on ${clusterId}`));
    const denied = required("quotas:write", row.env);
    if (denied) return refused(denied);
    const dry = url.searchParams.get("dryRun") === "true";
    if (!dry && !call.key) return refused(SAMPLES.problems["idempotency-key-required"].response.body);
    if (!body || typeof body.limitRange !== "object" || body.limitRange === null) {
      return refused({ ...SAMPLES.problems["validation-failed"].response.body, detail: "The request is not valid: body.limitRange: Field required" });
    }
    const print = fingerprint({ limitRange: body.limitRange, justification: body.justification ?? null, clusterId, namespace: ns, route: put ? "limitrange:put" : "limitrange:patch" });
    const held = dry ? null : state.keys.get(`${user.sub} ${call.key}`);
    if (held) {
      if (held.fingerprint !== print) return refused(replayRefused(held));
      if (preconditionMissing(call.ifMatch)) return refused(SAMPLES.problems["precondition-required"].response.body);
      replayed(held);
      return true;
    }
    const etag = etagOf(clusterId, ns);
    if (preconditionMissing(call.ifMatch)) return refused(SAMPLES.problems["precondition-required"].response.body);
    if (call.ifMatch.replace(/^"|"$/g, "") !== etag) return refused({ ...SAMPLES.problems["precondition-failed"].response.body, etag });
    const tier = tierOf(row.env, row.tier);
    const violation = (detail, errors) => refused({ ...SAMPLES.problems["policy-violation"].response.body, detail, errors, findings: [] });
    if (!tier?.custom) return violation(`Tier ${row.tier} fixes its container limits`, [{ code: "limits-with-named-tier", tier: row.tier }]);
    const asked = Object.entries(body.limitRange.container?.max ?? {}).filter(([, v]) => v !== null);
    for (const [res, v] of asked) {
      const n = quantity(v);
      if (n === null) return refused(refuse(422, "validation-failed", `limitRange.container.max.${res}: '${v}' is not a quantity`));
      const hard = quantity(res === "cpu" ? row.cpu[1] : row.memory[1]);
      if (hard !== null && n > hard) return violation("Limits refused", [{ code: "limit-exceeds-quota", key: `limitRange.container.max.${res}`, detail: `max ${v} is above requests.${res} ${res === "cpu" ? row.cpu[1] : row.memory[1]}` }]);
    }
    const beyond = asked.filter(([res, v]) => quantity(v) > quantity(tier.limitRange?.container?.max?.[res])).map(([res, v]) => ({ key: `limitRange.container.max.${res}`, requested: v, tier: tier.limitRange.container.max[res] }));
    const sample = SAMPLES.operations[put ? "quotas_put_limitrange:dryRun" : "quotas_patch_limitrange:dryRun"].response.body;
    const none = SAMPLES.operations["capacity_apply_recommendation:dryRun"].response.body.approval;
    const plan = { ...renamed(sample, ns, clusterId), etag, approval: beyond.length ? sample.approval : none,
      beyondTier: beyond.length ? { approvals: sample.beyondTier.approvals, keys: beyond } : null };
    if (dry) return answer(plan);
    if (row.openRequest) return refused({ ...refuse(409, "change-pending", `${row.openRequest} holds ${ns}`), requestId: row.openRequest });
    const request = opened(SAMPLES.operations.quotas_patch_limitrange.response.body, row, plan.approval, body.justification ?? null, "5");
    state.keys.set(`${user.sub} ${call.key}`, { fingerprint: print, request });
    return answer(request, 202);
  }

  // ---- the tier catalog (plugins/tiers): objects:read; a tier the catalog does not have is 404 tier-not-found.
  const tierRoute = /^\/api\/v1\/tiers\/([^/]+)(\/namespaces)?$/.exec(path);
  if (tierRoute && method === "GET") {
    const [, name, list] = tierRoute;
    const denied = permissions.includes("objects:read") ? null : refuse(403, "forbidden", `Missing permission objects:read: no role in your token grants it (roles: ['${user.role}'])`);
    if (denied) return refused(denied);
    const envs = Object.keys(state.tiers.environments).filter((e) => !scope || scope.includes(e));
    const offered = Object.fromEntries(envs.map((e) => [e, tierOf(e, name)]).filter(([, t]) => t));
    if (!Object.keys(offered).length) return refused(refuse(404, "tier-not-found", `No tier ${name} in the catalog`));
    if (!list) return answer({ name, catalogHash: state.tiers.catalogHash, environments: Object.fromEntries(Object.entries(offered).map(([e, t]) => [e, clone(t)])) });
    const wanted = url.searchParams.get("state");
    if (wanted !== null && !["current", "outdated"].includes(wanted)) return refused(refuse(422, "validation-failed", `state is one of ['current', 'outdated'], not '${wanted}'`));
    const limit = Number(url.searchParams.get("limit") ?? 50);
    const rows = state.quotas.filter((q) => q.tier === name && envs.includes(q.env)).map((q) => ({ name: q.name, clusterId: q.clusterId, env: q.env, team: q.team ?? null,
      renderedHash: q.tierHash ?? null, currentHash: offered[q.env]?.hash ?? null, state: q.tierHash === undefined ? null : q.tierOutdated ? "outdated" : "current", openRequest: q.openRequest ?? null }))
      .sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : a.clusterId < b.clusterId ? -1 : 1));
    const facets = { current: rows.filter((x) => x.state === "current").length, outdated: rows.filter((x) => x.state === "outdated").length };
    const shown = rows.filter((x) => !wanted || x.state === wanted);
    const items = shown.slice(0, limit);
    return answer({ items, facets, letters: {}, page: { limit, total: shown.length, from: items.length ? 1 : 0, to: items.length, nextCursor: shown.length > limit ? "not-modelled" : null, prevCursor: null } });
  }

  // ---- operations (routers/operations.py start): the engine, the key and its replay, the template and its parameters, then
  // operations:run in each environment of the run.
  if (path === "/api/v1/operations" && method === "POST") {
    if (!permissions.includes("operations:run")) return refused(refuse(403, "forbidden", `Missing permission operations:run: no role in your token grants it (roles: ['${user.role}'])`));
    if (!call.key) return refused(SAMPLES.problems["idempotency-key-required"].response.body);
    if (r.engine !== "up") return refused({ ...refuse(503, "operations-engine-unavailable", "The operations engine of this instance is unreachable"), retryAfter: 30 });
    const sent = fingerprint({ template: body?.template, parameters: body?.parameters ?? {} });
    const held = r.operations.get(`${user.sub} ${call.key}`);
    if (held) {
      if (held.fingerprint !== sent) return refused({ ...refuse(409, "idempotency-replay", "Idempotency-Key was used for a different operation"), operationId: held.op.operationId });
      return answer(held.op, 202);
    }
    if (body?.template !== "tiers-rerender") return refused(SAMPLES.problems["operation-template-unknown"].response.body);
    const p = body.parameters ?? {};
    if (typeof p.tier !== "string" || !Array.isArray(p.environments) || !p.environments.length) return refused(refuse(422, "validation-failed", "tiers-rerender needs tier and environments"));
    for (const env of p.environments) {
      const denied = required("operations:run", env);
      if (denied) return refused(denied);
    }
    const sample = SAMPLES.operations.operations_start.response.body;
    const operationId = `op-${today().replaceAll("-", "")}-${createHash("sha256").update(call.key).digest("hex").slice(0, 8)}`;
    const op = { ...clone(sample), operationId, runName: operationId, startedBy: user.username, startedAt: new Date().toISOString(), environments: [...p.environments].sort(),
      parameters: { ...sample.parameters, tier: p.tier, environments: p.environments }, links: { self: `/api/v1/operations/${operationId}`, cancel: `/api/v1/operations/${operationId}:cancel` } };
    r.operations.set(`${user.sub} ${call.key}`, { fingerprint: sent, op });
    return answer(op, 202);
  }

  // ---- the Capacity tab's reads (plugins/capacity/router.py)
  if (path === "/api/v1/capacity/history" && method === "GET") {
    if (!permissions.includes("capacity:read")) return refused(required("capacity:read", ""));
    return answer(fleetHistory());
  }
  if (path === "/api/v1/capacity/forecast" && method === "GET") {
    if (!permissions.includes("capacity:read")) return refused(required("capacity:read", ""));
    return answer(forecast());
  }
  if (path === "/api/v1/capacity:check" && method === "POST") {
    if (!permissions.includes("capacity:read")) return refused(required("capacity:read", ""));
    const c = capCluster(body?.clusterId);
    if (!c || !holds("capacity:read", c.env)) return refused(notFoundCluster(body?.clusterId));
    const tierName = body.tier ?? "small";
    if (!tierOf(c.env, tierName)) return refused(refuse(422, "validation-failed", `No tier ${tierName} in environment ${c.env}`));
    const base = { ...SAMPLES.operations.capacity_capacity_check.response.body, clusterId: c.clusterId, environment: c.env };
    const t = tierOf(c.env, tierName);
    const asked = { cpu: Math.round(quantity(t.quota["requests.cpu"]) * 1000), memory: quantity(t.quota["requests.memory"]) };
    return answer({ ...base, asked, ...(typeof r.check === "function" ? r.check(c, tierName) : {}) });
  }
  if (path === "/api/v1/capacity/reports" && method === "GET") {
    if (!permissions.includes("reports:read")) return refused(refuse(403, "forbidden", `Missing permission reports:read: no role in your token grants it (roles: ['${user.role}'])`));
    const kind = url.searchParams.get("kind");
    if (!["rebalance", "placement-backtest"].includes(kind)) return refused({ ...SAMPLES.problems["validation-failed"].response.body, detail: `The request is not valid: query.kind: Input should be 'rebalance' or 'placement-backtest'` });
    const stored = r.reports?.[kind] ?? (kind === "placement-backtest" ? SAMPLES.operations.capacity_capacity_reports.response.body.items : []);
    return answer({ kind, items: stored });
  }
  const analysisRoute = /^\/api\/v1\/clusters\/([^/]+)\/analysis\/(namespaces|recommendations|sweeps:run)$/.exec(path);
  if (analysisRoute) {
    const [, clusterId, what] = analysisRoute;
    const c = capCluster(clusterId);
    if (what === "sweeps:run") {
      if (method !== "POST") return false;
      // run_sweep_now: require("operations:run") first (403 forbidden when no role grants it anywhere), then operations:run in
      // the cluster's environment (_scoped_cluster: else 404), then plugins.yaml (422 plugin-disabled).
      if (!permissions.includes("operations:run")) return refused(required("operations:run", c?.env ?? ""));
      if (!c || !holds("operations:run", c.env)) return refused(notFoundCluster(clusterId));
      const capacity = state.plugins.items.find((p) => p.name === "capacity");
      if (capacity && (!capacity.enabled || capacity.disabledEnvironments.includes(c.env))) {
        return refused({ ...refuse(422, "plugin-disabled", `The capacity plugin takes no writes in ${c.env} on the nonprod instance: plugins.yaml disables it there`), plugin: "capacity", environment: c.env });
      }
      const queued = !r.sweeps.has(clusterId);
      r.sweeps.add(clusterId);
      return answer({ clusterId, queued }, 202);
    }
    if (method !== "GET") return false;
    if (!c || !holds("capacity:read", c.env)) return refused(notFoundCluster(clusterId));
    const rows = state.quotas.filter((q) => q.clusterId === clusterId);
    if (what === "recommendations") {
      const wanted = url.searchParams.get("state") ?? "open";
      const items = rows.map(recOf).filter((x) => x && x.state === wanted);
      return answer({ clusterId, shadowUntil: null, items });
    }
    // analysis_namespaces: kind and verdict are filters; `counts` is counted over the filtered rows (core/listquery.py, filtered).
    const kind = url.searchParams.get("kind");
    if (kind !== null && !(kind in KIND_RANK)) return refused({ ...SAMPLES.problems["validation-failed"].response.body, detail: `The request is not valid: query.kind: Input should be 'risk', 'waste', 'info' or 'ok'` });
    const limit = Number(url.searchParams.get("limit") ?? 50);
    const judged = rows.filter((q) => q.verdict).map((q) => {
      const rec = recOf(q);
      return { name: q.name, clusterId, team: q.team ?? null, verdict: q.verdict, kind: KIND_OF[q.verdict] ?? "info", resources: q.verdictResources ?? [], reason: q.verdictReason ?? "",
        verdicts: [q.verdict], recommendationId: rec && rec.state === "open" ? rec.id : null, freedCpu: rec && rec.state === "open" ? rec.freed.cpu.quota : null };
    });
    const filtered = judged.filter((x) => !kind || x.kind === kind).sort((a, b) => KIND_RANK[b.kind] - KIND_RANK[a.kind] || (a.name < b.name ? -1 : 1));
    const counts = Object.fromEntries(Object.keys(KIND_RANK).map((k) => [k, filtered.filter((x) => x.kind === k).length]));
    const items = filtered.slice(0, limit);
    const base = SAMPLES.operations.capacity_analysis_namespaces.response.body;
    return answer({ clusterId, day: base.day, sweepStatus: base.sweepStatus, shadowUntil: null, reason: null, state: "ok", counts, items,
      page: { limit, total: filtered.length, from: items.length ? 1 : 0, to: items.length, nextCursor: filtered.length > limit ? "not-modelled" : null, prevCursor: null } });
  }
  return false;

  /** One group per environment of the fleet, with a point for each of the last 7 days: the recorded point, its commitment moved. */
  function fleetHistory() {
    const base = SAMPLES.operations.capacity_fleet_capacity_history.response.body;
    const point = base.groups[0].points[0];
    const envs = [...new Set(state.capacity.clusters.map((c) => c.env))].filter((e) => !scope || scope.includes(e)).sort();
    const days = [6, 5, 4, 3, 2, 1, 0].map((d) => plusDays(today(), -d));
    return { ...base, from: `${days[0]}T00:00:00Z`, to: new Date().toISOString(), groups: envs.map((env, g) => ({
      key: { environment: env }, name: env, clusterIds: state.capacity.clusters.filter((c) => c.env === env).map((c) => c.clusterId).sort(),
      // A day with no complete snapshot has no point: the bucket is left out (capacity/history.py, group_series).
      points: days.filter((_, i) => !(g === 1 && i === 2)).map((day, i) => ({ ...clone(point), at: `${day}T00:00:00Z`,
        cpu: { ...point.cpu, commitment: Math.round((0.3 + g * 0.25 + i * 0.01) * 10000) / 10000 } }))
    })) };
  }

  /** dev with the recorded insufficient history; every other environment with 44 days and a rising trend. */
  function forecast() {
    const base = SAMPLES.operations.capacity_capacity_forecast.response.body;
    const envs = [...new Set(state.capacity.clusters.map((c) => c.env))].filter((e) => !scope || scope.includes(e)).sort();
    return { ...base, asOf: today(), groups: envs.map((env) => {
      const ids = state.capacity.clusters.filter((c) => c.env === env).map((c) => c.clusterId).sort();
      if (env === "dev") return { ...clone(base.groups[0]), clusterIds: ids, key: { environment: env }, name: env };
      const target = { warn: 0.85, critical: 0.95 };
      return { key: { environment: env }, name: env, clusterIds: ids, historyDays: 44, state: "ok",
        cpu: { commitmentNow: 0.88, commitmentSlopePerDay: 0.0021, daysToWarn: 0, daysToCritical: 33, requestRatioNow: null, requestRatioSlopePerDay: null, target },
        memory: { commitmentNow: 0.9, commitmentSlopePerDay: 0.0018, daysToWarn: 0, daysToCritical: 28, requestRatioNow: null, requestRatioSlopePerDay: null, target } };
    }) };
  }
}

export { GIB };
