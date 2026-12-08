// The stand-in API's routes of the Clusters and Access tabs (#15, #21, #26), each answered as the service answers it, from its
// recorded samples (cmapi/src/cmapi/contract/samples.json) and the rules of its code:
//   GET /api/v1/clusters/{id}, .../health, POST /api/v1/clusters/{id}:probe          routers/me.py
//   GET .../sync                                                                      plugins/sync/__init__.py cluster_sync
//   GET .../capacity, .../capacity/history, POST .../capacity/snapshots:run           plugins/capacity/router.py
//   POST .../adoption:scan                                                            plugins/adoption/router.py scan
//   GET .../clusterroles, /clusterrolebindings, /sccs                                 plugins/rbac_read
//   GET .../users, /groups, /users/{name}, /groups/{name}, and their /bindings        plugins/identity_read
//   GET /api/v1/directory/users?q=, /api/v1/directory/users/{username}                plugins/directory
// standin.mjs calls clustersRoutes() for each request after its own checks of the token, and spreads clustersState() into its
// state, so a test sets the fleet and the answers through api.state as it does for every other route.
import { readFileSync } from "node:fs";

const SAMPLES = JSON.parse(readFileSync(new URL("../../../cmapi/src/cmapi/contract/samples.json", import.meta.url), "utf8"));

const op = (name) => structuredClone(SAMPLES.operations[name].response.body);
const LIMIT_MAX = 500;
const HOUR = 3600e3;
/** capacity/history.py MAX_SPAN: the longest span one history call may ask for, in days, per resolution. */
const MAX_SPAN_DAYS = { interval: 31, "1h": 93, "1d": 395 };

/**
 * A connected cluster of the fleet, from the recorded GET /api/v1/clusters item. `mode` is its delivery mode, as routers/me.py
 * _with_delivery and plugins/sync both read it (DeliveryConfig.mode_for): the samples' instance delivers by `apply`.
 */
export function clusterOf(clusterId, { environment = "dev", status = "connected", writes = true, findings = [], statusSince = "2026-12-04T20:45:59Z", serverVersion = "v1.35.6-fake",
  tokenExpiresAt = "2026-12-10T17:05:00Z", labels = { region: "us-central" }, mode = "apply" } = {}) {
  const base = op("core_clusters").items[0];
  return { ...base, clusterId, environment, status, writes, findings, findingDetails: findings.map((finding) => ({ finding, fix: "Fix the import Secret." })), statusSince, serverVersion,
    tokenExpiresAt, labels, gitopsPath: `clusters/${clusterId}`, secretName: `cmapi-cluster-${clusterId.toLowerCase().replaceAll("_", "-")}`, delivery: { mode } };
}

/** Three clusters: CRC (dev, apply, the samples' cluster), OCP_RND (rnd, argocd, one Application out of sync) and OCP_DOWN (dev, argocd, unreachable). */
export function clusterFleet() {
  return [clusterOf("CRC"), clusterOf("OCP_RND", { environment: "rnd", serverVersion: "v1.31.4", mode: "argocd" }),
    clusterOf("OCP_DOWN", { status: "unreachable", statusSince: "2026-12-04T15:30:12Z", findings: ["GET /version: no answer within 10 s"], writes: false, mode: "argocd" })];
}

/** The people of the directory: the recorded one and three more, each with an employee ID that only an operator reads. */
export const DIRECTORY = [
  { username: "ola", name: "Ola Adeyemi", email: "ola@ephico2real.com", employeeId: "1001" },
  { username: "pdoe", name: "Pat Doe", email: "pdoe@ephico2real.com", employeeId: "1047" },
  { username: "orders-lead", name: "Orders Lead", email: "orders-lead@ephico2real.com", employeeId: "1188" },
  { username: "platform-operator", name: "Platform Operator", email: "platform-operator@ephico2real.com", employeeId: "1002" }
];

/** The fields that standin.mjs adds to its state for these routes. */
export function clustersState() {
  return {
    /** clusterId → the Argo CD Applications of GET .../sync; a cluster not named has one, Synced and Healthy. */
    syncApps: {},
    /** clusterId → its ClusterSnapshot's `snapshot` state; a cluster not named has the recorded one, complete. */
    snapshotState: {},
    /**
     * The capacity routes' clock, in ms since the epoch, or null for the wall clock. A check that fixes the page's clock
     * (page.clock.setFixedTime) fixes this one at the same time, so both agree on today and its current hour (#1020).
     */
    now: null,
    /** Clusters whose snapshot run waits for the worker: a second run is answered queued: false (JobRepo.enqueue dedupes). */
    snapshotQueued: new Set(),
    /** "plugin:environment" turned off in plugins.yaml: its writes are 422 plugin-disabled. */
    pluginsOff: new Set(),
    /** clusterId → the names of its adoption candidates; CRC's are the recorded ones. */
    adoptCandidates: {},
    /** namespace → the problem of its plan ({ status, code, detail }): the scan lists it refused. */
    scanRefused: {},
    /** "caller key" → { fingerprint, items }: a scan sent again with its key answers the same requests. */
    scanKeys: new Map(),
    scanRequests: 0,
    /** clusterId → { clusterroles, clusterrolebindings, sccs, users, groups }: the items of each list; a cluster not named has the samples'. */
    access: {},
    /** "clusterId/User|Group/name" → its grants; a subject not named has none, except the samples' pdoe and payments-admins on every cluster. */
    grants: {},
    directory: DIRECTORY
  };
}

const LIST_OPS = { clusterroles: "rbac_read_list_clusterroles", clusterrolebindings: "rbac_read_list_clusterrolebindings", sccs: "rbac_read_list_sccs", users: "identity_read_list_users", groups: "identity_read_list_groups" };
const KIND_OF = { clusterroles: "ClusterRole", clusterrolebindings: "ClusterRoleBinding", sccs: "SecurityContextConstraints", users: "User", groups: "Group" };
const GRANT_KINDS = ["RoleBinding", "ClusterRoleBinding", "Role", "ClusterRole", "SecurityContextConstraints"];

/** The items of one list of a cluster: the test's, else the recorded sample's. */
const itemsOf = (state, clusterId, list) => (state.access[clusterId]?.[list] ?? op(LIST_OPS[list]).items).map((i) => ({ ...i, clusterId }));

/** The coverage of a read of these kinds (core/clients/access.py KindRead.coverage): each ok and fresh. */
const coverageOf = (kinds) => kinds.map((kind) => ({ asOf: new Date().toISOString(), cacheAgeSeconds: 0.2, detail: null, kind, state: "ok" }));

/**
 * One page by name, as core/listquery.py Lister pages: the text matched in the name (case does not matter), a cursor bound to
 * the cluster, the text and the list, and the letters of the names.
 */
function pageOf(rows, { q, limit, cursor, context }) {
  const text = q.toLowerCase();
  const matched = rows.filter((r) => !text || r.name.toLowerCase().includes(text)).sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
  const f = JSON.stringify([text, limit, context]);
  let start = 0;
  if (cursor) {
    let parsed = null;
    try { parsed = JSON.parse(Buffer.from(cursor, "base64url").toString()); } catch { /* refused below */ }
    if (!parsed || parsed.f !== f) return { problem: [400, "invalid-cursor", "The cursor does not belong to this list and its filters."] };
    start = parsed.at;
  }
  const items = matched.slice(start, start + limit);
  const at = (n) => Buffer.from(JSON.stringify({ at: n, f })).toString("base64url");
  const letters = {};
  for (const r of matched) letters[r.name[0].toUpperCase()] = (letters[r.name[0].toUpperCase()] ?? 0) + 1;
  return { items, letters, page: { limit, total: matched.length, from: items.length ? start + 1 : 0, to: start + items.length,
    nextCursor: start + limit < matched.length ? at(start + limit) : null, prevCursor: start > 0 ? at(Math.max(0, start - limit)) : null } };
}

/**
 * Answers a route of these tabs, or returns false for any other. `ctx` is standin.mjs's: the call, the state, its answer
 * helpers (ok, problem, refuse), and the caller's permissions (lacks, envDenied, permissions).
 */
export function clustersRoutes({ url, req, res, call, body, state, ok, problem, refuse, lacks, envDenied, permissions, user, cors }) {
  const send = (p) => (Array.isArray(p) ? problem(res, refuse(...p), cors) : problem(res, p, cors));
  const cluster = (id) => state.clusters.find((c) => c.clusterId === id);
  const unknown = (id) => [404, "cluster-not-found", `Unknown cluster ${id}`];
  /** core/authz.py require, then the environment (live_read.scoped, adoption _authorized_environment): 403 environment-forbidden outside it. */
  const scoped = (id, permission) => lacks(permission) ?? (cluster(id) ? envDenied(permission, cluster(id).environment) : refuse(...unknown(id)));
  /** capacity/router.py _scoped_cluster and me.py probe: a cluster outside the caller's environments is 404, as an unknown one. */
  // A cluster with no clusters.yaml entry has no environment (registry.py view(): ""), and _scoped_cluster hides it from every caller.
  const hidden = (id, permission, named = false) => lacks(permission)
    ?? (cluster(id) && (!named || cluster(id).environment) && !envDenied(permission, cluster(id).environment) ? null : refuse(...unknown(id)));
  const unreachable = (id, what) => ({ ...refuse(503, "cluster-unreachable", `${id} is ${cluster(id).status}: ${what}`), retryAfter: 30 });

  // ---------- routers/me.py: one cluster, its health, :probe
  const one = /^\/api\/v1\/clusters\/([^/:]+)(\/health)?$/.exec(url.pathname);
  if (one && req.method === "GET") {
    const denied = lacks("clusters:read");
    if (denied) return send(denied);
    const c = cluster(one[1]);
    if (!c) return send(unknown(one[1]));
    if (!one[2]) return ok(c);
    // cluster_health: a cluster that is not connected has no watch, so `watches` is empty and `healthy` false.
    const up = c.status === "connected";
    const sample = op("core_cluster_health");
    return ok({ ...sample, clusterId: c.clusterId, status: c.status, statusSince: c.statusSince, serverVersion: c.serverVersion, findings: c.findingDetails,
      healthy: up && !c.findings.length && sample.healthy, watches: up ? sample.watches : [],
      nodes: up ? sample.nodes : { state: "not-watched", detail: "this process keeps no node watch for the cluster", asOf: null, total: null, notReady: null, cordoned: null, tainted: null } });
  }
  const probe = /^\/api\/v1\/clusters\/([^/:]+):probe$/.exec(url.pathname);
  if (probe && req.method === "POST") {
    const denied = hidden(probe[1], "operations:run");
    if (denied) return send(denied);
    const c = cluster(probe[1]);
    const now = new Date().toISOString();
    Object.assign(c, { lastProbeAt: now, checkedAt: now });
    return ok(c);
  }

  // ---------- plugins/sync: GET .../sync
  const sync = /^\/api\/v1\/clusters\/([^/:]+)\/sync$/.exec(url.pathname);
  if (sync && req.method === "GET") {
    const id = sync[1];
    const denied = scoped(id, "objects:read");
    if (denied) return send(denied);
    const mode = cluster(id).delivery.mode;
    const out = { clusterId: id, mode, state: "read", detail: null, applications: [], readAt: new Date().toISOString() };
    if (mode === "apply") return ok({ ...out, state: "not-applicable", detail: `delivery mode apply: the worker applies ${id}'s folders, and no Argo CD Application does` });
    if (cluster(id).status !== "connected") return send(unreachable(id, "its Argo CD Applications cannot be read"));
    const app = { name: `cluster-configs-${id}`, namespace: "openshift-gitops", state: "found", sync: "Synced", health: "Healthy", revision: "e90b3d4", operationPhase: "Succeeded",
      operationMessage: "successfully synced (all tasks run)", outOfSync: [], conditions: [], detail: null, reconciledAt: out.readAt, resources: 12 };
    return ok({ ...out, applications: state.syncApps[id] ?? [app] });
  }

  // ---------- plugins/capacity: the snapshot, its history and a run now
  const capacity = /^\/api\/v1\/clusters\/([^/:]+)\/capacity(\/history)?$/.exec(url.pathname);
  if (capacity && req.method === "GET") {
    const id = capacity[1];
    const denied = hidden(id, "capacity:read", true);
    if (denied) return send(denied);
    const c = cluster(id);
    const now = state.now ?? Date.now();
    if (!capacity[2]) {
      const sample = op("capacity_cluster_capacity");
      const at = new Date(Math.floor(now / 1800e3) * 1800e3).toISOString().replace(".000Z", "Z");
      return ok({ ...sample, clusterId: id, env: c.environment, snapshot: state.snapshotState[id] ?? { ...sample.snapshot, takenAt: at } });
    }
    const scope = url.searchParams.get("scope") ?? "cluster", resolution = url.searchParams.get("resolution") ?? "1h";
    if (!/^(cluster|zone:[^,]+|role:(worker|infra|master))$/.test(scope)) return send([422, "validation-failed", `scope is cluster, zone:<name> or role:<worker|infra|master>, not '${scope}'`]);
    const to = url.searchParams.get("to") ? Date.parse(url.searchParams.get("to")) : now;
    const from = url.searchParams.get("from") ? Date.parse(url.searchParams.get("from")) : to - 7 * 864e5;
    if (Number.isNaN(from) || Number.isNaN(to)) return send([422, "validation-failed", "from and to are ISO 8601 times"]);
    if (from >= to) return send([422, "validation-failed", `from (${new Date(from).toISOString()}) must be before to (${new Date(to).toISOString()})`]);
    // plugins/capacity/router.py _span: a span longer than the resolution's MAX_SPAN is refused; exactly that long is not.
    const days = MAX_SPAN_DAYS[resolution];
    if (to - from > days * 864e5) return send([422, "validation-failed", `At resolution ${resolution} the span is at most ${days} days`]);
    const sample = op("capacity_cluster_capacity_history");
    // One point for each whole hour of the span, the last one with one snapshot of two, as the recorded bucket.
    const points = [];
    for (let at = Math.ceil(from / HOUR) * HOUR; at <= to; at += HOUR) {
      const last = at + HOUR > to;
      points.push({ ...sample.points[0], at: new Date(at).toISOString().replace(".000Z", "Z"), complete: !last, samples: last ? 1 : 2, detail: last ? "1 of 2 snapshots in this bucket" : null });
    }
    return ok({ ...sample, clusterId: id, env: c.environment, scope, resolution, from: new Date(from).toISOString(), to: new Date(to).toISOString(), points });
  }
  const run = /^\/api\/v1\/clusters\/([^/:]+)\/capacity\/snapshots:run$/.exec(url.pathname);
  if (run && req.method === "POST") {
    const id = run[1];
    const denied = hidden(id, "operations:run", true);
    if (denied) return send(denied);
    if (state.pluginsOff.has(`capacity:${cluster(id).environment}`)) {
      return send({ ...refuse(422, "plugin-disabled", `plugins.yaml disables capacity in ${cluster(id).environment} on this instance`), plugin: "capacity", environment: cluster(id).environment });
    }
    const queued = !state.snapshotQueued.has(id);
    state.snapshotQueued.add(id);
    return ok({ clusterId: id, queued }, 202);
  }

  // ---------- plugins/adoption: POST .../adoption:scan
  const scan = /^\/api\/v1\/clusters\/([^/:]+)\/adoption:scan$/.exec(url.pathname);
  if (scan && req.method === "POST") {
    const id = scan[1];
    const dryValues = url.searchParams.getAll("dryRun");
    if (dryValues.length > 1) return send([422, "validation-failed", "dryRun is given more than once"]);
    const dryRun = dryValues[0] !== "false";
    const key = call.key;
    // _idem runs before the permission check of the environment: a write without a key is refused first.
    if (!dryRun && !key) return send(SAMPLES.operationProblems["adoption_scan:idempotency-key-required"].response.body);
    const denied = adoptionDenied({ id, permission: "adoption:write", cluster: cluster(id), lacks, envDenied, refuse });
    if (denied) return send(denied);
    const names = Array.isArray(body?.namespaces) ? body.namespaces : null;
    const justification = body?.justification ?? null;
    const fingerprint = JSON.stringify([id, names, justification]);
    const held = key ? state.scanKeys.get(`${user.sub} ${key}`) : null;
    if (held && held.fingerprint !== fingerprint) return send([409, "idempotency-replay", "This key already identifies a different adoption scan"]);
    if (cluster(id).status !== "connected") return send(unreachable(id, "the scan could not read it"));
    const candidates = held?.candidates ?? (names ? [...new Set(names)].sort() : [...(state.adoptCandidates[id] ?? op("adoption_candidates").items.map((i) => i.name))].sort());
    const planned = op("adoption_scan:dryRun").items[0];
    const items = candidates.slice(0, 25).map((ns) => {
      if (held?.items[ns]) return held.items[ns];
      const r = state.scanRefused[ns];
      if (r) return { namespace: ns, outcome: "refused", requestId: null, status: null, planHash: null, findings: null, approval: null, problem: { code: r.code, detail: r.detail } };
      if (dryRun) return { ...planned, namespace: ns };
      const requestId = `req-20261204-a${String(++state.scanRequests).padStart(3, "0")}`;
      return { ...planned, namespace: ns, outcome: "requested", requestId, status: "pending_approval" };
    });
    if (key && !dryRun) state.scanKeys.set(`${user.sub} ${key}`, { fingerprint, candidates, items: Object.fromEntries(items.map((i) => [i.namespace, i])) });
    return ok({ clusterId: id, dryRun, candidates: candidates.length, items, notScanned: candidates.slice(25) }, dryRun ? 200 : 202);
  }

  // ---------- plugins/rbac_read and plugins/identity_read: the lists, one subject, and its grants
  const access = /^\/api\/v1\/clusters\/([^/:]+)\/(clusterroles|clusterrolebindings|sccs|users|groups)(?:\/([^/]+)(\/bindings)?)?$/.exec(url.pathname);
  if (access && req.method === "GET") {
    const [, id, list, rawName, bindings] = access;
    const denied = scoped(id, "objects:read");
    if (denied) return send(denied);
    const name = rawName === undefined ? null : decodeURIComponent(rawName);
    if (name !== null && !["users", "groups"].includes(list)) return false;
    const q = url.searchParams.get("q") ?? "";
    const limitText = url.searchParams.get("limit") ?? "50";
    const limit = Number(limitText);
    if (!/^\d+$/.test(limitText) || limit < 1 || limit > LIMIT_MAX) return send([400, "invalid-limit", `limit is 1 to ${LIMIT_MAX}, not ${limitText}`]);
    if (q.length > 253) return send([422, "validation-failed", "q is at most 253 characters"]);
    // read_kinds: the access cache of a cluster that is not connected cannot be read.
    if (cluster(id).status !== "connected") return send(unreachable(id, "its access cache cannot be read"));
    const kind = list === "users" ? "User" : "Group";
    if (name !== null && !bindings) {
      const found = itemsOf(state, id, list).find((x) => x.name === name);
      if (!found) return send([404, "object-not-found", `${id} has no ${list === "users" ? "user" : "group"} ${name}`]);
      return ok(list === "users" ? { user: found, coverage: coverageOf(["User", "Group"]) } : { group: found, coverage: coverageOf(["Group"]) });
    }
    const context = name === null ? { kind: KIND_OF[list] } : { [kind.toLowerCase()]: name };
    const sampleGrants = (kind === "User" && name === "pdoe" ? op("identity_read_user_bindings").items : kind === "Group" && name === "payments-admins" ? op("identity_read_group_bindings").items : []);
    const rows = name === null ? itemsOf(state, id, list) : (state.grants[`${id}/${kind}/${name}`] ?? sampleGrants).map((g) => ({ ...g, clusterId: id }));
    const out = pageOf(rows, { q, limit, cursor: url.searchParams.get("cursor"), context: JSON.stringify([id, context]) });
    if (out.problem) return send(out.problem);
    const kinds = name !== null ? (kind === "User" ? [...GRANT_KINDS, "Group"] : GRANT_KINDS) : list === "users" ? ["User", "Group"] : [KIND_OF[list]];
    return ok({ clusterId: id, ...out, coverage: coverageOf(kinds), ...(name !== null ? { subject: name } : {}) });
  }

  // ---------- plugins/directory
  if (url.pathname === "/api/v1/directory/users" && req.method === "GET") {
    const denied = lacks("objects:read");
    if (denied) return send(denied);
    const q = url.searchParams.get("q");
    if (q === null || q.length < 2) return send([422, "validation-failed", "q: String should have at least 2 characters"]);
    const text = q.toLowerCase();
    const operator = permissions.includes("namespaces:protect");
    const items = state.directory.filter((p) => [p.username, p.name, p.email].some((x) => x.toLowerCase().includes(text))).slice(0, 10);
    return ok({ items: items.map((p) => publicOf(p, operator)) });
  }
  const person = /^\/api\/v1\/directory\/users\/([^/]+)$/.exec(url.pathname);
  if (person && req.method === "GET") {
    const denied = lacks("objects:read");
    if (denied) return send(denied);
    const name = decodeURIComponent(person[1]);
    const p = state.directory.find((x) => x.username === name);
    if (!p) return send([404, "object-not-found", `No user ${name}`]);
    return ok(publicOf(p, permissions.includes("namespaces:protect")));
  }
  return false;
}

/**
 * adoption/router.py _authorized_environment, after the route's permission: 404 for an unknown cluster, 403 environment-forbidden
 * for one with no clusters.yaml entry (whatever the role) and for a role limited to other environments. standin.mjs uses it for
 * the candidates and the skipped namespaces too.
 */
export function adoptionDenied({ id, permission, cluster, lacks, envDenied, refuse }) {
  return lacks(permission) ?? (!cluster ? refuse(404, "cluster-not-found", `Unknown cluster ${id}`)
    : !cluster.environment ? refuse(403, "environment-forbidden", `${id} has no clusters.yaml entry, so no environment`) : envDenied(permission, cluster.environment));
}

/** core/identity/claims.py Person.public: the employee ID to an operator only; for anyone else the field is not in the answer. */
function publicOf(p, operator) {
  const out = { username: p.username, email: p.email, name: p.name };
  if (operator) out.employeeId = p.employeeId;
  return out;
}
