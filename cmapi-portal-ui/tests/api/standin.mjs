// Stand-ins for the two services that the portal talks to: the OIDC issuer (Keycloak) and the cmapi API.
// Each keeps the rules of the real service that the portal must follow, and records each request it gets.
// The issuer follows deploy/tests/oidc-login-test.py: the verifier must hash to the challenge (RFC 7636, S256), the
// state comes back unchanged, and the token endpoint takes a code once, from a public client, with no secret.
// The API answers from the recorded samples of the service (cmapi/src/cmapi/contract/samples.json).
// Loopback HTTP only, with no container and no Keycloak. A sign-in on a real Keycloak is not proven here.
import { createHash, createSign, generateKeyPairSync, randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import { createServer } from "node:http";
import { extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";
import { quotasRoundRoute, quotasRoundState } from "./standin-quotas.mjs";
import { adoptionDenied, clustersRoutes, clustersState } from "./standin-clusters.mjs";
import { adminRoute, adminState } from "./standin-admin.mjs";

const repo = fileURLToPath(new URL("../../..", import.meta.url));
export const SAMPLES = JSON.parse(readFileSync(join(repo, "cmapi", "src", "cmapi", "contract", "samples.json"), "utf8"));
// GET /api/v1/metadata-keys (#336): the recorded answer of the reference file, and the company file's answer, which
// cmapi/tests/core/test_metadata_form_336.py holds equal to what the service serves for that file.
export const REFERENCE_KEYS = SAMPLES.operations.core_metadata_keys.response.body;
export const COMPANY_KEYS = JSON.parse(readFileSync(new URL("metadata-keys.company.json", import.meta.url), "utf8"));
// The configuration of #479 (design section 3.1): the name's two ends, the team's default and the titles. The same test holds
// it equal to the service's answer for examples/cluster-configs/policies/metadata-keys.company-479.yaml.
export const KEYS_479 = JSON.parse(readFileSync(new URL("metadata-keys.company-479.json", import.meta.url), "utf8"));

const b64url = (data) => Buffer.from(data).toString("base64url");
const token = (kind) => `${kind}-${randomBytes(24).toString("base64url")}`;
const listen = (server) => new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve(server.address().port)));
const formOf = (req) => new Promise((resolve) => {
  let body = "";
  req.on("data", (chunk) => { body += chunk; });
  req.on("end", () => resolve(new URLSearchParams(body)));
});

// The permissions of each role, from the table of docs/14-authorization.md ("Roles").
const READ = ["capacity:read", "clusters:read", "objects:read", "requests:read"];
const ROLE_PERMISSIONS = {
  "cmapi-viewer": READ,
  "cmapi-approver": [...READ, "requests:approve", "requests:reject"],
  "cmapi-requester": SAMPLES.operations.core_me.response.body.access.permissions,
  "cmapi-operator": [...READ, "namespaces:create", "requests:cancel", "namespaces:write", "quotas:write", "serviceaccounts:write", "grants:write", "requests:retry",
    "adoption:write", "reports:read", "operations:run", "namespaces:protect"],
  // A requester limited to rnd (docs/14, "environments"): the API answers 403 environment-forbidden for its writes elsewhere.
  "cmapi-requester-rnd": SAMPLES.operations.core_me.response.body.access.permissions
};
// An operator limited to rnd (#366): /me says operator, with operatorEnvironments ["rnd"].
ROLE_PERMISSIONS["cmapi-operator-rnd"] = ROLE_PERMISSIONS["cmapi-operator"];
// cmapi-admin (authz.py): the operator's permissions, and admin:reload and approvals:pause, which no other role holds (#26).
ROLE_PERMISSIONS["cmapi-admin"] = [...ROLE_PERMISSIONS["cmapi-operator"], "config:write", "clusters:onboard", "admin:reload", "approvals:pause"];
// A site's own role of authz-roles.yaml that reads the clusters and nothing else: the Admin tab's permission with none of
// its cards' own (requests:read, objects:read, reports:read, operations:run).
ROLE_PERMISSIONS["site-inventory"] = ["clusters:read"];
// The approval relay (docs/14): requests:read and approvals:relay, and no capacity:read, so no Capacity tab (#302).
ROLE_PERMISSIONS["cmapi-approval-relay"] = ["requests:read", "approvals:relay"];
// #366: the operator's permission, and the labels of approval-rules.yaml protected.labels (operator-only on every instance).
const PROTECT_PERMISSION = "namespaces:protect";
const PROTECT_KEY = "cmapi.net/protected";
const PROTECTION_LABELS = [PROTECT_KEY, "do-not-delete"];
/** The approval of a removal of the protection label, as the service plans it (cmapi.net/protected is a sensitiveKeys entry). */
const UNPROTECT_APPROVAL = { ...SAMPLES.operations["namespaces_update_namespace:dryRun"].response.body.approval, auto: null,
  reasons: ["dev change: 0 from approver-platform", "threshold sensitiveKeyChanged: +1 approver-platform"],
  slots: [{ count: 1, group: "approver-platform", reason: "Sensitive key changed" }], remaining: [{ group: "approver-platform", needed: 1 }] };
/** The approval of a metadata write that only team keys change: the recorded dry run of PATCH .../metadata (auto:team-metadata). */
const TEAM_METADATA_APPROVAL = SAMPLES.operations["metadata_patch_metadata:dryRun"].response.body.approval;
/** The fields of MetadataPatch (models.py): the body of PATCH .../metadata takes no other. */
const METADATA_PATCH_FIELDS = ["labels", "annotations", "justification", "onBehalfOf"];
/** The environments of a role that is limited to some; every other role covers all. */
const ROLE_ENVIRONMENTS = { "cmapi-requester-rnd": ["rnd"], "cmapi-operator-rnd": ["rnd"] };
// The groups follow docs/14 ("The groups"): the default path template /cmapi/app-cmapi-rbac-<name>.
export const USERS = {
  viewer: { sub: "sub-viewer", username: "cmapi.viewer", role: "cmapi-viewer", groups: ["/cmapi/app-cmapi-rbac-viewer"] },
  approver: { sub: "sub-approver", username: "cmapi.approver", role: "cmapi-approver", groups: ["/cmapi/app-cmapi-rbac-approver-platform"], email: "cmapi.approver@ephico2real.com" },
  requester: { sub: "sub-ola", username: "ola", role: "cmapi-requester", groups: ["/cmapi/app-cmapi-rbac-requester"], email: "ola@ephico2real.com" },
  operator: { sub: "sub-operator", username: "cmapi.operator", role: "cmapi-operator", groups: ["/cmapi/app-cmapi-rbac-operator"], email: "cmapi.operator@ephico2real.com" },
  rndRequester: { sub: "sub-rnd", username: "rnd.requester", role: "cmapi-requester-rnd", groups: ["/cmapi/app-cmapi-rbac-requester-rnd"], email: "rnd.requester@ephico2real.com" },
  rndOperator: { sub: "sub-rnd-operator", username: "rnd.operator", role: "cmapi-operator-rnd", groups: ["/cmapi/app-cmapi-rbac-operator-rnd"], email: "rnd.operator@ephico2real.com" },
  relay: { sub: "sub-relay", username: "cmapi.relay", role: "cmapi-approval-relay", groups: [] },
  admin: { sub: "sub-admin", username: "cmapi.admin", role: "cmapi-admin", groups: ["/cmapi/app-cmapi-rbac-admin"], email: "cmapi.admin@ephico2real.com" },
  inventory: { sub: "sub-inventory", username: "site.inventory", role: "site-inventory", groups: [], email: "site.inventory@ephico2real.com" }
};

/** One realm, `cmapi`, with one public client that must use PKCE with S256. */
export async function startIssuer({ clientId = "cmapi-portal", redirectUris }) {
  const { publicKey, privateKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
  const jwk = { ...publicKey.export({ format: "jwk" }), kid: "standin", alg: "RS256", use: "sig" };
  const state = {
    /** The person that the next authorization request signs in. With none, the issuer shows its login page. */
    user: null,
    /** Seconds that an access token lives. */
    lifetime: 300,
    /** When false, the token endpoint refuses each refresh token, as after the session ended. */
    sessions: true,
    seen: [],
    codes: new Map(),
    refresh: new Map(),
    access: new Map()
  };
  let base = "";

  const idToken = (user) => {
    const now = Math.floor(Date.now() / 1000);
    const head = b64url(JSON.stringify({ alg: "RS256", typ: "JWT", kid: jwk.kid }));
    const body = b64url(JSON.stringify({ iss: base, aud: clientId, sub: user.sub, iat: now, exp: now + state.lifetime, preferred_username: user.username }));
    return `${head}.${body}.${createSign("RSA-SHA256").update(`${head}.${body}`).sign(privateKey).toString("base64url")}`;
  };
  const issue = (user) => {
    const access = token("at"), refresh = token("rt");
    state.access.set(access, { user, expires: Date.now() + state.lifetime * 1000 });
    state.refresh.set(refresh, user);
    return { access_token: access, refresh_token: refresh, id_token: idToken(user), token_type: "Bearer", expires_in: state.lifetime, scope: "openid" };
  };

  const server = createServer(async (req, res) => {
    const url = new URL(req.url, base);
    const path = url.pathname.replace("/realms/cmapi", "");
    const send = (status, body, headers = {}) => {
      // The discovery document, the keys and the token endpoint answer a browser on another origin, as Keycloak does.
      res.writeHead(status, { "access-control-allow-origin": "*", "cache-control": "no-store", ...headers });
      res.end(typeof body === "string" ? body : JSON.stringify(body));
    };
    const json = { "content-type": "application/json" };

    if (path === "/.well-known/openid-configuration") {
      state.seen.push({ what: "discovery", url: req.url });
      return send(200, {
        issuer: base, authorization_endpoint: `${base}/protocol/openid-connect/auth`, token_endpoint: `${base}/protocol/openid-connect/token`,
        jwks_uri: `${base}/protocol/openid-connect/certs`, end_session_endpoint: `${base}/protocol/openid-connect/logout`,
        response_types_supported: ["code"], grant_types_supported: ["authorization_code", "refresh_token"],
        code_challenge_methods_supported: ["S256"], subject_types_supported: ["public"], id_token_signing_alg_values_supported: ["RS256"]
      }, json);
    }
    if (path === "/protocol/openid-connect/certs") return send(200, { keys: [jwk] }, json);

    if (path === "/protocol/openid-connect/auth") {
      const q = Object.fromEntries(url.searchParams);
      state.seen.push({ what: "auth", url: req.url, query: q });
      // An exact match, and no redirect to an address that is not on the list (RFC 10017, section 6.3.3.2.1).
      if (q.client_id !== clientId || !redirectUris().includes(q.redirect_uri)) return send(400, "invalid client or redirect_uri", { "content-type": "text/plain" });
      const refuse = (why) => send(302, "", { location: `${q.redirect_uri}?${new URLSearchParams({ error: "invalid_request", error_description: why, state: q.state ?? "" })}` });
      if (q.response_type !== "code") return refuse("response_type must be code");
      if (!q.state) return refuse("Missing parameter: state");
      if (!q.code_challenge || q.code_challenge_method !== "S256") return refuse("Missing parameter: code_challenge_method");
      if (!state.user) return send(200, '<!doctype html><title>Sign in to cmapi</title><link rel="icon" href="data:,"><h1>Sign in to cmapi</h1>', { "content-type": "text/html" });
      const code = token("code");
      state.codes.set(code, { challenge: q.code_challenge, redirectUri: q.redirect_uri, user: state.user });
      return send(302, "", { location: `${q.redirect_uri}?${new URLSearchParams({ code, state: q.state, iss: base })}` });
    }

    if (path === "/protocol/openid-connect/token" && req.method === "POST") {
      const form = await formOf(req);
      state.seen.push({ what: "token", grant: form.get("grant_type") });
      const refuse = (error, why) => send(400, { error, error_description: why }, json);
      if (form.get("client_id") !== clientId) return refuse("invalid_client", "unknown client");
      if (form.has("client_secret") || form.has("password")) return refuse("invalid_request", "a public client sends no secret and no password");
      if (form.get("grant_type") === "authorization_code") {
        const grant = state.codes.get(form.get("code"));
        state.codes.delete(form.get("code"));
        if (!grant) return refuse("invalid_grant", "Code not valid");
        if (grant.redirectUri !== form.get("redirect_uri")) return refuse("invalid_grant", "Incorrect redirect_uri");
        const verifier = form.get("code_verifier") ?? "";
        if (createHash("sha256").update(verifier).digest("base64url") !== grant.challenge) return refuse("invalid_grant", "PKCE verification failed");
        return send(200, issue(grant.user), json);
      }
      if (form.get("grant_type") === "refresh_token") {
        const user = state.refresh.get(form.get("refresh_token"));
        // Rotation with no reuse, as the realm sets it: each refresh token works one time.
        state.refresh.delete(form.get("refresh_token"));
        if (!user || !state.sessions) return refuse("invalid_grant", "Session not active");
        return send(200, issue(user), json);
      }
      return refuse("unsupported_grant_type", "only authorization_code and refresh_token");
    }

    if (path === "/protocol/openid-connect/logout") {
      // GET with a query, or POST with a form: OpenID Connect RP-Initiated Logout 1.0 requires both of the issuer.
      const q = req.method === "POST" ? Object.fromEntries(await formOf(req)) : Object.fromEntries(url.searchParams);
      state.seen.push({ what: "logout", method: req.method, url: req.url, query: q });
      state.user = null;
      state.sessions = false;
      return redirectUris().includes(q.post_logout_redirect_uri) ? send(302, "", { location: q.post_logout_redirect_uri }) : send(200, "signed out", { "content-type": "text/plain" });
    }
    return send(404, "");
  });
  const port = await listen(server);
  base = `http://127.0.0.1:${port}/realms/cmapi`;
  return {
    url: base, state, close: () => server.close(),
    /** The person behind an access token that is still valid. */
    whoHas(accessToken) {
      const held = state.access.get(accessToken);
      return held && held.expires > Date.now() ? held.user : null;
    },
    /** Each token that the issuer gave out, to prove that none is in a URL or in storage. */
    tokens: () => [...state.access.keys(), ...state.refresh.keys()]
  };
}

// The list contract's state=open (cmapi/contract/openapi.json, GET /api/v1/requests, `state`).
const OPEN = new Set(["pending_approval", "approved", "pr_open", "applied", "merge_failed", "merged", "awaiting_prune", "sync_failed"]);
const STATUSES = ["pending_approval", "approved", "pr_open", "merged", "awaiting_prune", "synced", "rejected", "failed", "sync_failed", "cancelled"];
const pad = (n) => String(n).padStart(4, "0");

/** `count` requests, each a copy of the recorded request with its own ID, namespace, status and time. Newest first. */
export function requestsFrom(sample, count, now = Date.now()) {
  return Array.from({ length: count }, (_, i) => {
    const n = count - i;
    const at = new Date(now - i * 60_000).toISOString();
    return { ...sample, requestId: `req-20261113-${pad(n)}`, namespace: `${i % 2 ? "ledger" : "payments"}-${pad(n)}-dev`, status: STATUSES[i % STATUSES.length], updatedAt: at, createdAt: at };
  });
}

/** A copy of a recorded request with its own ID, namespace, status and events: what the Workflow tab is shown. */
export function requestWith(sample, { requestId, namespace = sample.namespace, status, events, pr = sample.pr, mergeSha = sample.mergeSha }) {
  const at = events.at(-1)?.at ?? sample.updatedAt;
  return { ...sample, requestId, namespace, status, events, pr, mergeSha, createdAt: events[0]?.at ?? sample.createdAt, updatedAt: at,
    links: { self: `/api/v1/requests/${requestId}`, events: `/api/v1/requests/${requestId}/events` } };
}

// The quota list of the API (cmapi/src/cmapi/plugins/quotas and cmapi/src/cmapi/core/listquery.py): the same filters, sorts,
// keyset cursor bound to the filters, startsWith, letters and attention counts, so that the portal is held to its rules.
const QUOTA_SAMPLE = SAMPLES.operations.quotas_quotas.response.body.items[0];
const TEAMS = ["accounts", "billing", "catalog", "checkout", "data", "fraud", "gateway", "identity", "ledger", "orders", "payments", "search", "shipping", "tax", "vendor"];
const APPS = ["api", "worker", "batch", "web", "events"];
const SHARES = [0.1, 0.45, 0.82, 0.97, 0.3, 0.6, 0.05, 0.88];
const HARD = { small: [8, 16, 50], medium: [16, 32, 100], large: [32, 64, 200] };

/**
 * The usage verdicts of the rows (#310): a cycle over the API's verdicts, each with its resources and its sentence, as
 * cmapi/src/cmapi/capacity/verdicts.py writes them. `verdicts: false` keeps the recorded row's (insufficient data, no source).
 */
export const VERDICT_CYCLE = [
  ["quota-tight", "risk", ["cpu"], "Over 14 days requests were at 95% or more of the CPU quota in 31% of hours; dev's ceiling is 95% for 10% of hours."],
  ["right-sized", "ok", ["cpu", "memory"], "Quota, requests and real usage agree within the dev thresholds."],
  ["idle", "waste", ["cpu", "memory"], "CPU p95 0.020 cores and memory p95 70 MiB over dev's idle period of 7 days, under 0.05 cores and 128 MiB."],
  ["quota-oversized", "waste", ["cpu", "memory"], "Requests use 12% of the CPU quota at their p95 over 14 days, below dev's floor of 30%."],
  ["right-sized", "ok", ["cpu", "memory"], "Quota, requests and real usage agree within the dev thresholds."],
  ["requests-oversized", "waste", ["cpu"], "Pods request 4.80 cores of CPU and use 0.30 cores at p95 over 14 days: 6%, below dev's floor of 20%."],
  ["insufficient-data", "info", ["cpu", "memory"], "Pods were seen in 30% of the 14-day window's 4,032 five-minute steps; 80% are needed."],
  ["quota-tight", "risk", ["memory"], "Over 14 days the memory quota was exhausted; dev's ceiling is 95% for 10% of hours."],
  ["right-sized", "ok", ["cpu", "memory"], "Quota, requests and real usage agree within the dev thresholds."]
];

/** `count` quota rows, each a copy of the recorded row with its own name, cluster, environment, tier and use. In name order of creation, not sorted. */
export function quotasFrom(count, { clusters = ["CRC"], envs = ["dev", "rnd"], verdicts = true } = {}) {
  return Array.from({ length: count }, (_, i) => {
    const team = TEAMS[i % TEAMS.length], app = APPS[Math.floor(i / TEAMS.length) % APPS.length], env = envs[i % envs.length];
    const tier = ["small", "medium", "large"][i % 3], [cpu, mem, pods] = HARD[tier], share = SHARES[i % SHARES.length];
    const memShare = SHARES[(i + 3) % SHARES.length] * 0.9;
    const used = { cpu: cpu * share, mem: mem * memShare, pods: Math.round(pods * 0.3) };
    return { ...QUOTA_SAMPLE, name: `${team}-${app}-${env}`, team, app, env, tier, clusterId: clusters[i % clusters.length],
      cpu: [`${Math.round(used.cpu * 1000)}m`, String(cpu)], memory: [`${Math.round(used.mem * 1024)}Mi`, `${mem}Gi`], pods: [String(used.pods), String(pods)],
      used: Math.max(Math.round(used.cpu * 1000) / 1000 / cpu, Math.round(used.mem * 1024) / 1024 / mem, used.pods / pods),
      tierOutdated: i % 7 === 3, openRequest: i % 11 === 5 ? `req-20261115-${String(5000 + i)}` : null, expiresAt: null,
      ...(verdicts ? verdictOf(i) : {}) };
  });
}
function verdictOf(i) {
  const [verdict, verdictKind, verdictResources, verdictReason] = VERDICT_CYCLE[i % VERDICT_CYCLE.length];
  return { verdict, verdictKind, verdictResources, verdictReason, verdictDay: "2026-11-25" };
}

// cmapi/src/cmapi/core/listquery.py severity: quota-tight or 95% used 3, 80% used 2, idle or oversized 1.
const severityOf = (r) => (r.used >= 0.95 || r.verdict === "quota-tight" ? 3 : r.used >= 0.8 ? 2 : ["idle", "quota-oversized", "requests-oversized"].includes(r.verdict) ? 1 : 0);
const QUOTA_FACETS = { "quota-tight": (r) => r.verdict === "quota-tight", "near-limit": (r) => r.used >= 0.8,
  oversized: (r) => r.verdict === "quota-oversized" || r.verdict === "requests-oversized", idle: (r) => r.verdict === "idle",
  "tier-outdated": (r) => r.tierOutdated, "open-request": (r) => Boolean(r.openRequest), "needs-attention": (r) => severityOf(r) > 0 };
const QUOTA_VERDICTS = ["quota-tight", "idle", "quota-oversized", "requests-oversized", "right-sized", "insufficient-data"];
const QUOTA_SORTS = { name: (r) => ["", r.name, r.clusterId], used: (r) => [-r.used, r.name, r.clusterId], severity: (r) => [-severityOf(r), r.name, r.clusterId] };
const compareKeys = (a, b) => { for (let i = 0; i < a.length; i++) { if (a[i] < b[i]) return -1; if (a[i] > b[i]) return 1; } return 0; };
function matchRank(r, text) {
  const t = text.toLowerCase(), name = r.name.toLowerCase();
  if (name.startsWith(t)) return [0, "name starts with"];
  if (name.includes(t)) return [1, "name contains"];
  for (const label of ["team", "app"]) {
    const v = String(r[label] ?? "").toLowerCase();
    if (v && v.includes(t)) return [2, `${label} ${r[label]}`];
  }
  return null;
}
/** The rows of the filters and the search, in the order of the sort; `null` when the sort is not one of the API's. */
function quotaOrder(rows, q) {
  const key = QUOTA_SORTS[q.sort];
  if (!key) return null;
  const filters = [["env", q.env], ["clusterId", q.clusterId], ["team", q.team], ["tier", q.tier], ["verdict", q.verdict]].filter(([, v]) => v);
  return rows.filter((r) => filters.every(([k, v]) => String(r[k]) === v) && (!q.q || matchRank(r, q.q))).sort((a, b) => compareKeys(key(a), key(b)));
}
export function quotaQueryOf(params) {
  const get = (k) => params.get(k) || "";
  return { q: get("q"), env: get("env"), clusterId: get("clusterId"), team: get("team"), tier: get("tier"), state: get("state"), verdict: get("verdict"), sort: get("sort") || "name",
    limit: Number(params.get("limit") ?? 50), cursor: params.get("cursor"), startsWith: params.get("startsWith") };
}
const quotaHash = (q) => JSON.stringify([q.q.toLowerCase(), q.env, q.clusterId, q.team, q.tier, q.verdict, q.state, q.sort]);
/** GET /api/v1/quotas: a page, or a problem as [status, code, detail]. */
export function quotaPage(rows, q) {
  if (q.state && !QUOTA_FACETS[q.state]) return [422, "validation-failed", `state is one of ${Object.keys(QUOTA_FACETS).sort()}, not ${q.state}`];
  if (q.verdict && !QUOTA_VERDICTS.includes(q.verdict)) return [422, "validation-failed", `verdict is one of ${QUOTA_VERDICTS}, not ${q.verdict}`];
  if (![25, 50, 100].includes(q.limit) && !(q.limit > 0 && q.limit <= 200)) return [400, "invalid-limit", "limit is one of (25, 50, 100), at most 200"];
  const others = quotaOrder(rows, q);
  if (!others) return [400, "invalid-sort", `Unknown sort ${q.sort}`];
  const ordered = q.state ? others.filter(QUOTA_FACETS[q.state]) : others;
  const keys = ordered.map(QUOTA_SORTS[q.sort]), total = ordered.length;
  let start = 0, end = Math.min(total, q.limit);
  if (q.cursor) {
    let c = null;
    try { c = JSON.parse(Buffer.from(q.cursor, "base64url").toString()); } catch { /* refused below */ }
    if (!c || c.h !== quotaHash(q)) return [400, "invalid-cursor", "Filters or sort changed since this cursor was issued"];
    if (c.d === "next") { start = keys.findIndex((k) => compareKeys(k, c.k) > 0); if (start < 0) start = total; end = Math.min(total, start + q.limit); }
    else { end = keys.findIndex((k) => compareKeys(k, c.k) >= 0); if (end < 0) end = total; start = Math.max(0, end - q.limit); }
  } else if (q.startsWith && q.sort === "name") {
    start = ordered.findIndex((r) => r.name.toLowerCase() >= q.startsWith.toLowerCase());
    if (start < 0) start = total;
    end = Math.min(total, start + q.limit);
  }
  const items = ordered.slice(start, end);
  const sign = (k, d) => Buffer.from(JSON.stringify({ k, d, h: quotaHash(q) })).toString("base64url");
  const letters = {};
  for (const r of ordered) letters[r.name[0].toUpperCase()] = (letters[r.name[0].toUpperCase()] ?? 0) + 1;
  // The attention counts are over the other filters, not over the chosen state: each chip keeps its number.
  const facets = Object.fromEntries(Object.entries(QUOTA_FACETS).map(([name, test]) => [name, others.filter(test).length]));
  return { items, letters, facets, page: { limit: q.limit, total, from: items.length ? start + 1 : 0, to: end,
    nextCursor: items.length && end < total ? sign(keys[end - 1], "next") : null, prevCursor: items.length && start > 0 ? sign(keys[start], "prev") : null } };
}
export function quotaSuggest(rows, text) {
  if (text.trim().length < 2) return [];
  return rows.flatMap((r) => { const m = matchRank(r, text.trim()); return m ? [[m[0], r.name, r.clusterId, m[1]]] : []; })
    .sort((a, b) => compareKeys(a, b)).slice(0, 10).map(([, name, clusterId, why]) => ({ name, clusterId, why }));
}
const QUOTA_COLUMNS = ["name", "clusterId", "env", "team", "tier", "cpuUsed", "cpuHard", "memoryUsed", "memoryHard", "podsUsed", "podsHard", "used", "expiresAt", "tierOutdated", "verdict"];
/** GET /api/v1/quotas:export: the CSV of Python's csv module, with its \r\n and its True and False. */
export function quotaCsv(rows, q) {
  const others = quotaOrder(rows, q) ?? [];
  const ordered = q.state ? others.filter(QUOTA_FACETS[q.state] ?? (() => true)) : others;
  const cell = (v) => (v === null || v === undefined ? "" : v === true ? "True" : v === false ? "False" : typeof v === "number" && Number.isInteger(v) ? `${v}.0` : String(v));
  const line = (r) => QUOTA_COLUMNS.map((c) => cell({ ...r, cpuUsed: r.cpu[0], cpuHard: r.cpu[1], memoryUsed: r.memory[0], memoryHard: r.memory[1], podsUsed: r.pods[0], podsHard: r.pods[1] }[c])).join(",");
  return [QUOTA_COLUMNS.join(","), ...ordered.slice(0, 10_000).map(line)].map((l) => `${l}\r\n`).join("");
}


// The expiration list of the API (cmapi/src/cmapi/plugins/expiration/router.py): the same states, filters, sorts, counts and
// keyset cursor bound to the filters and the state, counted from one fixed day, so that the portal is held to its rules.
const EXP_SAMPLE = SAMPLES.operations.expiration_expirations.response.body;
export const EXP_RULES = EXP_SAMPLE.rules;
const URGENCY = { grace: 0, expiring: 1, pending_delete: 2, active: 3, permanent: 4 };
const EXP_STATES = { attention: (r) => ["expiring", "grace", "pending_delete"].includes(r.state), expiring: (r) => r.state === "expiring", grace: (r) => r.state === "grace",
  pending_delete: (r) => r.state === "pending_delete", active: (r) => r.state === "active", permanent: (r) => r.state === "permanent" };
const EXP_SORTS = { urgency: (r) => [URGENCY[r.state] * 1_000_000 + (r.daysLeft ?? 99_999), r.name, r.clusterId], name: (r) => ["", r.name, r.clusterId] };
const isoPlus = (iso, days) => new Date(Date.parse(iso) + days * 864e5).toISOString().slice(0, 10);
/** The state of a date counted from `today`, as rules.py decides it (notices at 14 days, grace of 7). */
export function expiryState(expiresAt, today, rules = EXP_RULES.dev) {
  if (!expiresAt) return "permanent";
  const left = Math.round((Date.parse(expiresAt) - Date.parse(today)) / 864e5);
  return left > Math.max(...rules.notifyDaysBefore) ? "active" : left > 0 ? "expiring" : -left < rules.graceDays ? "grace" : "pending_delete";
}
/** One row of the list for a namespace, its date and its creation day, counted from `today`. */
export function expiryRow({ name, clusterId = "CRC", env = "dev", team = "payments", created, expiresAt = null, today, noticesSent = 0, openRequest = null }) {
  const rules = EXP_RULES.dev, daysLeft = expiresAt ? Math.round((Date.parse(expiresAt) - Date.parse(today)) / 864e5) : null;
  return { ...EXP_SAMPLE.items[0], name, clusterId, env, team, app: null, created, expiresAt, daysLeft, state: expiryState(expiresAt, today),
    graceEnds: expiresAt ? isoPlus(expiresAt, rules.graceDays) : null, lifetimeDays: expiresAt && created ? Math.round((Date.parse(expiresAt) - Date.parse(created)) / 864e5) : null,
    noticesSent, openRequest, actions: expiresAt ? ["extend", "makePermanent"] : ["set"] };
}
/** `count` rows over every state: permanent, active, expiring, in grace and past grace. Not sorted. */
export function expirationsFrom(count, today, { envs = ["dev", "rnd"] } = {}) {
  const offsets = [null, 40, 9, 1, 0, -3, -6, -9, 20, null, 14, 15];
  return Array.from({ length: count }, (_, i) => {
    const team = TEAMS[i % TEAMS.length], env = envs[i % envs.length], offset = offsets[i % offsets.length];
    return expiryRow({ name: `${team}-${APPS[Math.floor(i / TEAMS.length) % APPS.length]}-${env}`, env, team, created: isoPlus(today, -30 - (i % 50)),
      expiresAt: offset === null ? null : isoPlus(today, offset), today, noticesSent: offset !== null && offset <= 7 ? 2 : 0 });
  });
}
export function expiryQueryOf(params) {
  const get = (k) => params.get(k) || "";
  return { q: get("q"), env: get("env"), clusterId: get("clusterId"), team: get("team"), state: get("state"), sort: get("sort") || "urgency",
    limit: Number(params.get("limit") ?? 50), cursor: params.get("cursor") };
}
const expiryHash = (q) => JSON.stringify([q.q.toLowerCase(), q.env, q.clusterId, q.team, q.state, q.sort]);
/** GET /api/v1/expirations: a page, or a problem as [status, code, detail]. */
export function expirationPage(rows, q, today) {
  if (q.state && !EXP_STATES[q.state]) return [422, "validation-failed", `state is one of ${Object.keys(EXP_STATES).sort()}, not ${q.state}`];
  if (![25, 50, 100].includes(q.limit) && !(q.limit > 0 && q.limit <= 200)) return [400, "invalid-limit", "limit is one of (25, 50, 100), at most 200"];
  const key = EXP_SORTS[q.sort];
  if (!key) return [400, "invalid-sort", `Unknown sort ${q.sort}`];
  const filters = [["env", q.env], ["clusterId", q.clusterId], ["team", q.team]].filter(([, v]) => v);
  const others = rows.filter((r) => filters.every(([k, v]) => String(r[k]) === v) && (!q.q || matchRank(r, q.q))).sort((a, b) => compareKeys(key(a), key(b)));
  const ordered = q.state ? others.filter(EXP_STATES[q.state]) : others;
  const keys = ordered.map(key), total = ordered.length;
  let start = 0, end = Math.min(total, q.limit);
  if (q.cursor) {
    let c = null;
    try { c = JSON.parse(Buffer.from(q.cursor, "base64url").toString()); } catch { /* refused below */ }
    if (!c || c.h !== expiryHash(q)) return [400, "invalid-cursor", "Filters or sort changed since this cursor was issued"];
    if (c.d === "next") { start = keys.findIndex((k) => compareKeys(k, c.k) > 0); if (start < 0) start = total; end = Math.min(total, start + q.limit); }
    else { end = keys.findIndex((k) => compareKeys(k, c.k) >= 0); if (end < 0) end = total; start = Math.max(0, end - q.limit); }
  }
  const items = ordered.slice(start, end);
  const sign = (k, d) => Buffer.from(JSON.stringify({ k, d, h: expiryHash(q) })).toString("base64url");
  const letters = {};
  for (const r of ordered) letters[r.name[0].toUpperCase()] = (letters[r.name[0].toUpperCase()] ?? 0) + 1;
  const facets = Object.fromEntries(Object.entries(EXP_STATES).map(([name, test]) => [name, others.filter(test).length]));
  const envs = [...new Set(rows.map((r) => r.env))].sort();
  return { items, letters, facets, rules: rows.length ? Object.fromEntries(envs.map((e) => [e, EXP_RULES.dev])) : {}, today,
    page: { limit: q.limit, total, from: items.length ? start + 1 : 0, to: end,
      nextCursor: items.length && end < total ? sign(keys[end - 1], "next") : null, prevCursor: items.length && start > 0 ? sign(keys[start], "prev") : null } };
}

// The Policies tab's API (cmapi/src/cmapi/plugins/policies/router.py): the recorded answers of GET /api/v1/policies/results and
// /rejections, and a fleet built from them with each state of a cluster, for the states and the paging. The keyset cursor is bound
// to the filters, as the API's; the counts of `policies` follow clusterId, as the API's.
export const POLICY_SAMPLE = SAMPLES.operations.policies_results.response.body;
export const REJECTION_SAMPLE = SAMPLES.operations.policies_rejections.response.body;
const VERDICTS = ["pass", "fail", "warn", "error", "skip"];
const zero = () => Object.fromEntries(VERDICTS.map((v) => [v, 0]));
/** A cluster of the recorded answer, in another state: the API's null counts, never zeros, for what is not known. */
export function policyCluster(base, { clusterId, env = base.env, state = "ok", stateDetail = null, counts = base.counts, asOf = base.asOf, bundle = base.bundle, dropped = 0,
  hidden = base.hidden, liveActions = base.liveActions, mode = base.mode }) {
  const unknown = ["loading", "not-installed", "forbidden", "not-imported", "unreachable", "mode-off", "engine-off"].includes(state);
  return { ...base, clusterId, env, mode, state, stateDetail, asOf, liveActions: unknown ? [] : liveActions, bundle: unknown ? null : bundle,
    counts: unknown ? null : counts, hidden: unknown ? null : hidden, dropped: unknown ? null : dropped };
}
/** `count` failing rows over the recorded row's policy and a second one, on CRC, each namespace its own. */
export function policyRowsFrom(count, { clusterId = "CRC" } = {}) {
  const row = POLICY_SAMPLE.items[0];
  const second = POLICY_SAMPLE.policies.find((p) => p.name !== row.policy && p.check?.rule === "pattern") ?? POLICY_SAMPLE.policies[1];
  return Array.from({ length: count }, (_, i) => {
    const ns = `${TEAMS[i % TEAMS.length]}-${APPS[Math.floor(i / TEAMS.length) % APPS.length]}-dev`;
    const odd = i % 3 === 2;
    return { ...row, clusterId, namespace: ns, resource: { ...row.resource, name: ns }, policy: odd ? second.name : row.policy, rule: odd ? second.check.rule : row.rule,
      result: ["fail", "fail", "warn", "error"][i % 4], message: `${row.message} (${ns})` };
  });
}
/** The fleet of the Policies checks: CRC with rows, and a cluster in each other state of the API. */
export function policyFleet(rows = policyRowsFrom(30)) {
  const base = POLICY_SAMPLE.clusters[0];
  const fails = (cid, v) => rows.filter((r) => r.clusterId === cid && r.result === v).length;
  const crc = { ...base, counts: { ...base.counts, fail: fails("CRC", "fail"), warn: fails("CRC", "warn"), error: fails("CRC", "error") }, hidden: { unmanaged: 1840, otherPolicies: 41, stale: 2 } };
  const clusters = [crc,
    policyCluster(base, { clusterId: "OCP_GF6", env: "rnd", state: "drift", stateDetail: "1 missing, 3 differ from the render, 0 without the actions Audit, Warn of mode audit",
      bundle: { ...base.bundle, live: 30, current: 27, missing: [POLICY_SAMPLE.policies[0].name], differing: POLICY_SAMPLE.policies.slice(1, 4).map((p) => p.name) }, counts: zero() }),
    policyCluster(base, { clusterId: "OCP_GF7", env: "rnd", state: "unreachable", stateDetail: "the cluster is unreachable: fake cluster down", asOf: "2026-11-17T15:30:00Z" }),
    policyCluster(base, { clusterId: "OCP_GF9", env: "rnd", state: "not-installed", stateDetail: "wgpolicyk8s.io/v1alpha2 is not served: Kyverno is not installed on the cluster", asOf: null }),
    policyCluster(base, { clusterId: "OCP_GF8", env: "rnd", state: "forbidden", stateDetail: "cmapi-reader may not list clusterpolicyreports: the reader's ClusterRole needs get, list and watch on them", asOf: null }),
    policyCluster(base, { clusterId: "OCP_GF10", env: "rnd", state: "capped", stateDetail: "140 rows past policy.reports.maxResultsPerCluster (20000) are counted and not listed", dropped: 140, counts: zero() }),
    policyCluster(base, { clusterId: "OCP_GF11", env: "rnd", mode: "enforce", liveActions: ["Deny"], state: "stale", stateDetail: "no good read of the reports for 30 minutes: the counts are the last ones read", counts: zero() }),
    policyCluster(base, { clusterId: "OCP_GF13", env: "rnd", state: "not-imported", stateDetail: "the cluster is not-imported: no import Secret", asOf: null })];
  const perCluster = { CRC: Object.fromEntries(POLICY_SAMPLE.policies.map((p) => [p.name, { ...zero(), pass: p.counts.pass + 3,
    fail: rows.filter((r) => r.policy === p.name && r.result === "fail").length, warn: rows.filter((r) => r.policy === p.name && r.result === "warn").length,
    error: rows.filter((r) => r.policy === p.name && r.result === "error").length }])) };
  return { policy: POLICY_SAMPLE.policy, clusters, policies: POLICY_SAMPLE.policies, perCluster, items: rows };
}
/**
 * The fleet with `count` policies, as a bundle of many stanzas renders (#537: 80 on CRC): the recorded ones, then copies
 * whose names end in a number, each with the counts of the policy it copies.
 */
export function policyFleetWith(count, rows = policyRowsFrom(30)) {
  const fleet = policyFleet(rows), recorded = fleet.policies;
  const policies = Array.from({ length: count }, (_, i) => {
    const p = recorded[i % recorded.length];
    return i < recorded.length ? p : { ...p, name: `${p.name}-${Math.floor(i / recorded.length) + 1}` };
  });
  const crc = Object.fromEntries(policies.map((p, i) => [p.name, fleet.perCluster.CRC[recorded[i % recorded.length].name]]));
  return { ...fleet, policies, perCluster: { CRC: crc } };
}
const policyKey = (r) => [r.namespace, r.resource.kind, r.resource.name, r.policy, r.kyvernoRule ?? ""].join("/");
/** GET /api/v1/policies/results: a page, or a problem as [status, code, detail]. */
export function policyResultsPage(fleet, params) {
  const result = (params.get("result") || "fail,warn,error").split(",").map((v) => v.trim()).filter(Boolean);
  if (!result.length || result.some((v) => !["fail", "warn", "error"].includes(v))) return [422, "validation-failed", `result is a comma-separated list of ['fail', 'warn', 'error'], not '${params.get("result")}'`];
  const clusterId = params.get("clusterId") || "", policy = params.get("policy") || "", limit = Number(params.get("limit") ?? 50), cursor = params.get("cursor");
  const hash = JSON.stringify([clusterId, policy, [...result].sort().join(",")]);
  const ordered = fleet.items.filter((r) => (!clusterId || r.clusterId === clusterId) && (!policy || r.policy === policy) && result.includes(r.result))
    .sort((a, b) => compareKeys([policyKey(a), a.clusterId], [policyKey(b), b.clusterId]));
  const keys = ordered.map((r) => [policyKey(r), r.clusterId]), total = ordered.length;
  let start = 0, end = Math.min(total, limit);
  if (cursor) {
    let c = null;
    try { c = JSON.parse(Buffer.from(cursor, "base64url").toString()); } catch { /* refused below */ }
    if (!c || c.h !== hash) return [400, "invalid-cursor", "Filters or sort changed since this cursor was issued"];
    if (c.d === "next") { start = keys.findIndex((k) => compareKeys(k, c.k) > 0); if (start < 0) start = total; end = Math.min(total, start + limit); }
    else { end = keys.findIndex((k) => compareKeys(k, c.k) >= 0); if (end < 0) end = total; start = Math.max(0, end - limit); }
  }
  const items = ordered.slice(start, end);
  const sign = (k, d) => Buffer.from(JSON.stringify({ k, d, h: hash })).toString("base64url");
  const letters = {};
  for (const r of ordered) letters[r.namespace[0].toUpperCase()] = (letters[r.namespace[0].toUpperCase()] ?? 0) + 1;
  const scoped = fleet.clusters.filter((c) => c.counts !== null && (!clusterId || c.clusterId === clusterId)).map((c) => c.clusterId);
  // As the API's: a policy's counts sum the scoped clusters that run it with known counts, and are null, never zero, with none.
  const policies = fleet.policies.map((p) => {
    const runs = scoped.filter((cid) => fleet.perCluster[cid]?.[p.name]);
    return { ...p, counts: runs.length ? VERDICTS.reduce((acc, v) => ({ ...acc, [v]: runs.reduce((n, cid) => n + fleet.perCluster[cid][p.name][v], 0) }), {}) : null };
  });
  return { policy: fleet.policy, clusters: fleet.clusters, policies: clusterId && !scoped.length ? [] : policies, items, letters,
    page: { limit, total, from: items.length ? start + 1 : 0, to: end, nextCursor: items.length && end < total ? sign(keys[end - 1], "next") : null,
      prevCursor: items.length && start > 0 ? sign(keys[start], "prev") : null } };
}
/** `count` refusals, newest first: the recorded plan refusal, a warned plan with its request and a CI refusal, in turn. */
export function rejectionsFrom(count, now = Date.parse(REJECTION_SAMPLE.from) + 7 * 864e5) {
  const [plan, ci] = [REJECTION_SAMPLE.items.find((r) => r.stage === "plan") ?? REJECTION_SAMPLE.items[0], REJECTION_SAMPLE.items.find((r) => r.stage === "ci") ?? REJECTION_SAMPLE.items[0]];
  const kyverno = { source: "kyverno", policy: POLICY_SAMPLE.items[0].policy, rule: POLICY_SAMPLE.items[0].rule, kyvernoRule: "validation", path: "clusters/CRC/namespaces/checkout-dev/namespace.yaml",
    severity: "warning", message: "the label keys kubernetes.io/team are not declared in metadata-keys.yaml" };
  return Array.from({ length: count }, (_, i) => {
    const at = new Date(now - (i + 1) * 3_600_000).toISOString();
    const kind = i % 3, namespace = `${TEAMS[i % TEAMS.length]}-dev`;
    const common = { id: `rej-${1000 - i}`, firstAt: at, lastAt: at, count: i === 0 ? 2 : 1, namespace, username: i % 2 ? "cmapi.requester" : "ola" };
    if (kind === 0) return { ...plan, ...common, problem: "policy-violation", findings: [{ source: "cmapi", policy: "metadata-keys", rule: "reserved_key", kyvernoRule: null,
      path: "labels/kubernetes.io/team", severity: "error", message: "kubernetes.io/team is reserved; use cmapi.net/team" }, kyverno] };
    if (kind === 1) return { ...plan, ...common, outcome: "warned", problem: null, requestId: `req-20261117-${String(100 + i).padStart(4, "0")}`, findings: [kyverno] };
    return { ...ci, ...common };
  });
}
export function heldPageRows(now = Date.now()) {
  // Past dates keep their full label if UTC midnight falls between the two reads of the same rows.
  const yesterday = now - 86_400_000;
  return {
    items: requestsFrom(SAMPLES.operations.requests_list_requests.response.body.items[0], 61, yesterday),
    rejections: rejectionsFrom(61, yesterday)
  };
}

/** GET /api/v1/policies/rejections: a page, or a problem. */
export function rejectionsPage(rows, params) {
  const since = params.get("since") || "7d", limit = Number(params.get("limit") ?? 50), cursor = params.get("cursor");
  const days = /^(\d{1,4})d$/.exec(since)?.[1];
  if (!days || Number(days) < 1 || Number(days) > 90) return [422, "validation-failed", `since is 1d to 90d, not '${since}'`];
  const ordered = [...rows].sort((a, b) => compareKeys([-Date.parse(a.firstAt), a.namespace, a.id], [-Date.parse(b.firstAt), b.namespace, b.id]));
  let start = 0;
  if (cursor) {
    let c = null;
    try { c = JSON.parse(Buffer.from(cursor, "base64url").toString()); } catch { /* refused below */ }
    if (!c || c.since !== since) return [400, "invalid-cursor", "Filters or sort changed since this cursor was issued"];
    start = c.at;
  }
  const items = ordered.slice(start, start + limit);
  const at = (n) => Buffer.from(JSON.stringify({ at: n, since })).toString("base64url");
  const letters = {};
  for (const r of ordered) letters[r.namespace[0].toUpperCase()] = (letters[r.namespace[0].toUpperCase()] ?? 0) + 1;
  return { since, from: new Date(Date.now() - Number(days) * 864e5).toISOString(), truncated: false, items, letters,
    page: { limit, total: ordered.length, from: items.length ? start + 1 : 0, to: start + items.length, nextCursor: start + limit < ordered.length ? at(start + limit) : null,
      prevCursor: start > 0 ? at(Math.max(0, start - limit)) : null } };
}

// The Capacity tab's API (cmapi/src/cmapi/plugins/capacity/router.py, #302): the recorded answer of GET /api/v1/capacity, and a
// fleet built from it with a cluster in each state. capacityGroups is a test fixture of the API's group rules (core/capacity.py,
// group_figures): the page sums nothing, so the fixture gives it the figures the API would.
export const CAPACITY_SAMPLE = SAMPLES.operations.capacity_capacity.response.body;
const GIB = 2 ** 30;
const STATUS_ORDER = ["ok", "warn", "critical", "over"];
const levelOf = (r, warn = 0.85, critical = 0.95) => (r > 1 ? "over" : r >= critical ? "critical" : r >= warn ? "warn" : "ok");
const boundOf = (c, m) => (c === null || m === null ? null : Math.round(c * 1000) === Math.round(m * 1000) ? "both" : c > m ? "cpu" : "memory");
const worstOf = (statuses) => statuses.filter(Boolean).sort((a, b) => STATUS_ORDER.indexOf(b) - STATUS_ORDER.indexOf(a))[0] ?? null;
/** One resource as the API gives it: unit, size, limit = basis × overcommit, and the figures that follow, null when unknown. */
function capResource(base, { committed, simulated, allocatable, basis, overcommit }) {
  const size = basis === "simulated" ? simulated : basis === "allocatable" ? allocatable : null;
  const limit = size === null ? null : Math.floor(size * overcommit);
  const known = committed !== null && limit !== null;
  const commitment = known ? Math.round((committed / limit) * 1e4) / 1e4 : null;
  return { ...base, simulated, allocatable, overcommit, limit, committed, quotaUsed: committed === null ? null : 0, quotaUsedMissing: committed === null ? null : 0,
    headroom: known ? limit - committed : null, commitment, status: commitment === null ? null : levelOf(commitment), requested: null, usedAvg: null, usedPeak: null };
}
/** A cluster of the recorded answer in another state, with its figures: millicores and bytes, null when the API does not know them. */
const SNAPSHOT_OK = { state: "ok", takenAt: "2026-11-18T09:00:00Z", source: "api", detail: null };
export function capacityCluster(base, { clusterId, env = "rnd", region = "us-central", writes = true, state = "ok", stateDetail = null, asOf = "2026-11-18T09:14:00Z", snapshot = SNAPSHOT_OK,
  basis = "allocatable", nodesState = "ok", nodesDetail = null, zones = ["us-central-1a", "us-central-1b", "us-central-1c"], cpu = 0, memory = 0,
  simulated = null, allocatable = { cpu: 96000, memory: 384 * GIB }, overcommit = { cpu: 2, memory: 1.25 } }) {
  const committedKnown = ["ok", "stale", "no-size"].includes(state);
  const nodesKnown = ["ok", "stale"].includes(nodesState);
  const resource = (r) => capResource(base[r], { committed: committedKnown ? (r === "cpu" ? cpu : memory) : null, simulated: simulated ? simulated[r] : null,
    allocatable: nodesKnown ? allocatable[r] : null, basis: state === "no-size" ? null : basis, overcommit: overcommit[r] });
  const c = resource("cpu"), m = resource("memory");
  return { ...base, clusterId, env, region, writes, state, stateDetail, asOf: state === "loading" || state === "forbidden" ? null : asOf,
    basis: state === "no-size" ? null : basis, nodesState, nodesDetail, nodes: nodesKnown ? { total: 3, counted: 3, notReady: 0, cordoned: 0, tainted: 0 } : null,
    zones: nodesKnown ? zones : null, managedNamespaces: committedKnown ? 12 : null, scopedQuotas: committedKnown ? 0 : null,
    status: worstOf([c.status, m.status]), boundBy: boundOf(c.commitment, m.commitment), cpu: c, memory: m, history: null, snapshot };
}
/** The groups of a set of clusters by region and environment, by the API's rules: included when ok and writable; the ratio from the
 * summed figures; headroom floored at 0 per cluster; the largest placement per resource with its cluster; the worst status. */
export function capacityGroups(clusters) {
  const keyOf = (c) => `${c.region ?? "—"} · ${c.env}`;
  const names = [...new Set(clusters.map(keyOf))].sort();
  return names.map((name) => {
    const members = clusters.filter((c) => keyOf(c) === name);
    const included = members.filter((c) => c.state === "ok" && c.writes);
    const excluded = members.filter((c) => !included.includes(c)).map((c) => ({ clusterId: c.clusterId, reason: c.state !== "ok" ? c.state : "not-writable", asOf: c.asOf }));
    const sum = (r) => {
      if (!included.length) return null;
      const committed = included.reduce((n, c) => n + c[r].committed, 0), limit = included.reduce((n, c) => n + c[r].limit, 0);
      const floored = included.map((c) => [Math.max(c[r].headroom, 0), c.clusterId]).sort((a, b) => b[0] - a[0] || (a[1] < b[1] ? -1 : 1));
      return { unit: r === "cpu" ? "millicores" : "bytes", committed, limit, commitment: Math.round((committed / limit) * 1e4) / 1e4,
        headroom: floored.reduce((n, [h]) => n + h, 0), largestPlacement: { value: floored[0][0], clusterId: floored[0][1] } };
    };
    const cpu = sum("cpu"), memory = sum("memory"), status = worstOf(included.map((c) => c.status));
    return { key: { region: members[0].region, environment: members[0].env }, name, clusterIds: members.map((c) => c.clusterId), matching: members.length,
      included: included.length, coverage: Math.round((included.length / members.length) * 1e4) / 1e4, excluded, status,
      statusCounts: Object.fromEntries(STATUS_ORDER.map((s) => [s, included.filter((c) => c.status === s).length])),
      boundBy: cpu && memory ? boundOf(cpu.commitment, memory.commitment) : null, cpu, memory };
  });
}
/** The fleet of the Capacity checks: CRC as the arbitration says it must show, a second dev cluster whose memory has the most room, and a
 * cluster in each other state of the API. rnd's overcommit is 1.5 and 1.1, so the footnote cannot come from one constant. */
export function capacityFleet() {
  const base = CAPACITY_SAMPLE.clusters[0];
  const rnd = { cpu: 1.5, memory: 1.1 };
  const forbiddenNodes = { nodesState: "forbidden", nodesDetail: "cmapi-reader may not list nodes (403): its ClusterRole needs get, list and watch on nodes" };
  const clusters = [
    capacityCluster(base, { clusterId: "CRC", env: "dev", basis: "simulated", zones: [], cpu: 72000, memory: 144 * GIB, simulated: { cpu: 64000, memory: 256 * GIB },
      allocatable: { cpu: 7800, memory: 20013044 * 1024 } }),
    capacityCluster(base, { clusterId: "OCP_GF15", env: "dev", zones: ["us-central-1a", "us-central-1b"], cpu: 170000, memory: 100 * GIB }),
    capacityCluster(base, { clusterId: "OCP_GF6", overcommit: rnd, cpu: 126000, memory: 300 * GIB }),
    capacityCluster(base, { clusterId: "OCP_GF7", overcommit: rnd, state: "stale", stateDetail: "the ResourceQuota watch is stale: no good read for over 1800s",
      asOf: "2026-11-18T07:30:00Z", cpu: 90000, memory: 300 * GIB,
      snapshot: { state: "stale", takenAt: "2026-11-18T07:30:00Z", source: "api", detail: "newest complete snapshot 104 min old, limit 60 min" } }),
    capacityCluster(base, { clusterId: "OCP_GF8", overcommit: rnd, cpu: 886200, memory: 1600 * GIB }),
    capacityCluster(base, { clusterId: "OCP_GF9", overcommit: rnd, state: "unreachable", stateDetail: "the cluster is unreachable: OCP_GF9: ConnectError",
      nodesState: "unreachable", nodesDetail: "the cluster is unreachable: OCP_GF9: ConnectError", asOf: "2026-11-18T06:02:00Z",
      snapshot: { state: "incomplete", takenAt: "2026-11-18T06:00:00Z", source: "api", detail: "the nodes could not be listed: OCP_GF9: ConnectError" } }),
    // In clusters.yaml with no import Secret, never checked (#404): the API's one detail for its quotas and its nodes, and no time.
    capacityCluster(base, { clusterId: "OCP_GF13", overcommit: rnd, state: "not-imported", stateDetail: "the cluster is not-imported: no import Secret",
      nodesState: "not-imported", nodesDetail: "the cluster is not-imported: no import Secret", asOf: null,
      snapshot: { state: "none", takenAt: null, source: null, detail: "no snapshot yet" } }),
    capacityCluster(base, { clusterId: "OCP_GF10", region: "eu-west", overcommit: rnd, state: "loading", stateDetail: "the cluster's ResourceQuotas have not listed yet",
      nodesState: "loading", nodesDetail: "the nodes are being listed" }),
    capacityCluster(base, { clusterId: "OCP_GF11", region: "eu-west", overcommit: rnd, state: "forbidden",
      stateDetail: "the API server refuses the reader's ResourceQuota reads (403): 403 on /api/v1/resourcequotas: forbidden" }),
    capacityCluster(base, { clusterId: "OCP_GF12", region: "eu-west", overcommit: rnd, state: "no-size", ...forbiddenNodes,
      stateDetail: `no simulatedCapacity in clusters.yaml, and the nodes' allocatable is not known: ${forbiddenNodes.nodesDetail}`, cpu: 12000, memory: 24 * GIB }),
    capacityCluster(base, { clusterId: "OCP_GF14", region: "eu-west", overcommit: rnd, writes: false, basis: "simulated", simulated: { cpu: 32000, memory: 128 * GIB },
      ...forbiddenNodes, cpu: 8000, memory: 16 * GIB })
  ].sort((a, b) => (a.clusterId < b.clusterId ? -1 : 1));
  const targets = CAPACITY_SAMPLE.targets.map((t) => (t.env === "rnd" ? { ...t, overcommit: rnd } : t));
  // Two clusters of an environment that the caller cannot read: the API counts them and names none.
  return { ...CAPACITY_SAMPLE, hiddenClusters: 2, targets, clusters, groups: capacityGroups(clusters) };
}

const QUANTITY = { "": 1, m: 1e-3, k: 1e3, M: 1e6, G: 1e9, Ki: 2 ** 10, Mi: 2 ** 20, Gi: 2 ** 30, Ti: 2 ** 40 };
/** A Kubernetes quantity as a number ("500m" is 0.5), or null. */
const quantity = (text) => { const m = /^(\d+(?:\.\d+)?)(m|k|M|G|Ki|Mi|Gi|Ti)?$/.exec(String(text ?? "")); return m ? Number(m[1]) * QUANTITY[m[2] ?? ""] : null; };
// core/naming.py: a DNS-1123 label of 2 to 63 characters, not a built-in reserved name nor one of the reference instance's
// reservedPatterns (ocp-*, kubernetes-*, tools/reference_instance/instance.yaml).
const NAME = /^[a-z0-9][-a-z0-9]{0,61}[a-z0-9]$/;
const RESERVED = /^(default|openshift(-.*)?|kube-.*|cmapi-system|cmapi-imports|ocp-.*|kubernetes-.*)$/;
// The body's fingerprint, with the keys of each object in order, as the API compares two bodies of one key.
const sorted = (v) => (Array.isArray(v) ? v.map(sorted) : v && typeof v === "object" ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, sorted(v[k])])) : v);
const fingerprint = (value) => JSON.stringify(sorted(value));

/**
 * The create's metadata as cmapi/src/cmapi/core/metadata.py builds it (#479): steps 1 and 2 fill each key that cmapi sets
 * (x-cmapi-derived-from) and each default (x-cmapi-default-from) that the request leaves out (filled), then the name's two
 * ends are checked on their keys (_check_prefix, _check_suffix, _check_desired_name): <prefix>-<suffix> is allowed, but a
 * desired middle must start and end with a letter or digit. The dry run gives each value its
 * source (value_sources, A7). The stand-in runs no configured pattern: an operator's pattern can backtrack, and cmapi
 * matches with RE2.
 */
export function createMetadata(keys, body, sources) {
  const kinds = [["label", "labels"], ["annotation", "annotations"]];
  const filled = {}, origin = {};
  for (const [kind, map] of kinds) {
    const sent = body[map] ?? {}, props = keys[map].properties;
    filled[kind] = { ...sent };
    origin[kind] = Object.fromEntries(Object.keys(sent).map((k) => [k, "request"]));
    for (const [key, prop] of Object.entries(props)) {
      const from = prop["x-cmapi-derived-from"];
      if (from && !(key in filled[kind]) && sources[from]) { filled[kind][key] = sources[from]; origin[kind][key] = from; }
    }
    for (const [key, prop] of Object.entries(props)) {
      const from = prop["x-cmapi-default-from"];
      if (from && !(key in filled[kind]) && filled[kind][from]) { filled[kind][key] = filled[kind][from]; origin[kind][key] = `default:${from}`; }
    }
  }
  const errors = [];
  const marked = (mark) => kinds.flatMap(([kind, map]) => Object.keys(keys[map].properties).filter((k) => keys[map].properties[k][mark]).map((k) => [kind, k]))[0];
  const [startKind, startKey] = marked("x-cmapi-namespace-prefix") ?? [];
  const [endKind, endKey] = marked("x-cmapi-namespace-suffix") ?? [];
  const ns = sources.namespace, start = startKey && filled[startKind][startKey], end = endKey && filled[endKind][endKey];
  if (start && !ns.startsWith(`${start}-`)) errors.push({ code: "invalid_value", key: startKey, kind: startKind, detail: `${ns} does not start with ${start}-` });
  if (end && !ns.endsWith(`-${end}`)) errors.push({ code: "invalid_value", key: endKey, kind: endKind, detail: `${ns} does not end with -${end}` });
  if (start && end && !errors.length && ns !== `${start}-${end}` &&
      (ns.length <= start.length + end.length + 2 || !/^[a-z0-9]([-a-z0-9]*[a-z0-9])?$/.test(ns.slice(start.length + 1, -(end.length + 1))))) {
    errors.push({ code: "invalid_value", key: endKey, kind: endKind, detail: `the desired name between ${start}- and -${end} must start and end with a letter or digit` });
  }
  const view = (kind) => Object.fromEntries(Object.entries(filled[kind]).filter(([, v]) => v !== null).map(([k, v]) => [k, { value: v, source: origin[kind][k] }]));
  return { filled, errors, metadata: { namespace: ns, labels: view("label"), annotations: view("annotation") } };
}

/** The plan's namespace.yaml of a create, in the form of the recorded one: the system keys, then the request's maps. */
export function namespaceYaml(clusterId, namespace, env, tier, user, filled, expiresAt) {
  // Plain where YAML reads the text as text; quoted where it would read a boolean, a number or a date.
  const plain = (v) => /^[\w.@/-]+$/.test(v) && !/^(true|false|\d+|\d{4}-\d{2}-\d{2})$/.test(v);
  const line = (k, v) => `    ${k}: ${plain(v) ? v : `'${String(v).replaceAll("'", "''")}'`}`;
  const labels = { "cmapi.net/cluster-id": clusterId, "cmapi.net/env": env, "cmapi.net/managed": "true", "cmapi.net/requested-by-user": user.username,
    "cmapi.net/tier": tier, ...(expiresAt ? { "cmapi.net/expiry": "managed" } : {}), ...filled.label };
  const annotations = { "argocd.argoproj.io/sync-options": "Prune=confirm,ServerSideApply=true", "cmapi.net/instance": "nonprod", "cmapi.net/request-id": "(planned)",
    "cmapi.net/requested-by": user.email ?? user.username, ...(expiresAt ? { "cmapi.net/expires-at": expiresAt } : {}), ...filled.annotation };
  return ["apiVersion: v1", "kind: Namespace", "metadata:", `  name: ${namespace}`, "  labels:",
    ...Object.entries(labels).map(([k, v]) => line(k, v)), "  annotations:", ...Object.entries(annotations).map(([k, v]) => line(k, v)), ""].join("\n");
}

/**
 * The expiry check of a create (plugins/expiration/rules.py, plan_create): where x-cmapi-expiration says the environment is
 * off, or takes no date at create, a date is refused; so is one not after today (UTC, as cmapi's date.today on CRC).
 */
export function expiryRefusal(keys, env, expiresAt) {
  if (expiresAt === undefined || expiresAt === null) return null;
  const rules = keys["x-cmapi-expiration"]?.environments?.[env];
  if (!rules?.enabled) return [422, "expiration-not-allowed", `Namespaces in ${env} cannot carry expiration metadata`];
  if (!rules.allowedAtCreate) return [422, "expiration-not-allowed", `${env} does not take an expiry at create`];
  if (expiresAt <= new Date().toISOString().slice(0, 10)) return [422, "expiration-in-past", "The expiry must be after today"];
  return null;
}
// The Namespaces tab's API (#484): GET /api/v1/clusters/{id}/namespaces with the lookup, GET and PATCH of one namespace with
// its Git, its sync state, If-Match and the dry run's metadataDiff (cmapi/src/cmapi/plugins/namespaces/router.py,
// core/pipeline.py _plan_namespace, core/metadata.py, plugins/namespaces/state.py). Each record holds the namespace's
// labels and annotations in Git and on the cluster; its etag is a hash of what Git holds, as folder_etag hashes the folder.
const D479 = "company.net";
/** One namespace of the Namespaces checks, with the keys of KEYS_479 (the mockup's values). `live` changes what the cluster has. */
export function namespaceRecord({ clusterId = "CRC", env = "dev", name, prefix, team, extraLabels = {}, liveLabels = {}, expiresAt = null, openRequest = null, onCluster = true, liveFresh = true }) {
  const labels = { "cmapi.net/cluster-id": clusterId, "cmapi.net/env": env, "cmapi.net/managed": "true", "cmapi.net/requested-by-user": "ola", "cmapi.net/tier": "small",
    name, [`${D479}/app-environment`]: env, [`${D479}/mnemonic`]: prefix, [`${D479}/lob`]: "amgsst", [`${D479}/cl`]: "1", "cmapi.net/team": team, "cmapi.net/cost-center": "cc-4410",
    ...(expiresAt ? { "cmapi.net/expiry": "managed" } : {}), ...extraLabels };
  const annotations = { "argocd.argoproj.io/sync-options": "Prune=confirm,ServerSideApply=true", "cmapi.net/instance": "nonprod", "cmapi.net/request-id": "req-20261120-0001",
    "cmapi.net/requested-by": "ola@company.net", [`${D479}/app-environment`]: env, "cmapi.net/team-dl": `${team}-team@company.net`, ...(expiresAt ? { "cmapi.net/expires-at": expiresAt } : {}) };
  const git = { labels, annotations };
  // The cluster adds its own key (liveOnlyKeys); a hand change on the cluster (kubectl label) is `liveLabels`.
  const live = onCluster ? { labels: { ...labels, "kubernetes.io/metadata.name": name, ...liveLabels }, annotations: { ...annotations } } : null;
  return { clusterId, env, name, git, live, openRequest, liveFresh, pending: null };
}
/** The mockup's namespaces (mockup-namespaces-tab.html, NAMESPACES): seven on CRC, three on KIND_CMAPI_TEST. */
export function namespacesOfMockup() {
  return [
    namespaceRecord({ name: "abc-payments-dev", prefix: "abc", team: "payments", extraLabels: { "team.company.net/squad": "checkout" }, liveLabels: { [`${D479}/lob`]: "amgsst-old" }, expiresAt: "2026-12-15" }),
    namespaceRecord({ name: "abc-paylater-dev", prefix: "abc", team: "billing", openRequest: { requestId: "req-20261120-0011", status: "pending_approval" } }),
    namespaceRecord({ name: "abc-ledger-dev", prefix: "abc", team: "ledger" }),
    namespaceRecord({ name: "abc-reports-dev", prefix: "abc", team: "reports" }),
    namespaceRecord({ name: "xyz-orders-dev", prefix: "xyz", team: "orders" }),
    namespaceRecord({ name: "xyz-payments-dev", prefix: "xyz", team: "payments" }),
    namespaceRecord({ name: "lmn-search-dev", prefix: "lmn", team: "search" }),
    namespaceRecord({ clusterId: "KIND_CMAPI_TEST", env: "rnd", name: "abc-payments-rnd", prefix: "abc", team: "payments" }),
    namespaceRecord({ clusterId: "KIND_CMAPI_TEST", env: "rnd", name: "abc-sandbox-rnd", prefix: "abc", team: "payments" }),
    namespaceRecord({ clusterId: "KIND_CMAPI_TEST", env: "rnd", name: "qrs-lab-rnd", prefix: "qrs", team: "lab" })
  ];
}
/** folder_etag: a hash of what Git holds, so a change in Git is a new etag. */
export function recordEtag(rec) {
  const files = { ...rec.otherFiles, "namespace.yaml": yamlOf(rec.name, rec.git) };
  const hash = createHash("sha256");
  for (const path of Object.keys(files).sort()) {
    hash.update(`clusters/${rec.clusterId}/namespaces/${rec.name}/${path}\0${files[path]}\0`);
  }
  return createHash("sha256").update(hash.digest("hex")).digest("hex").slice(0, 16);
}
const MAPS = [["label", "labels"], ["annotation", "annotations"]];
// The same template as core/metadata.py; metadata-keys has no cluster and keeps the generic environment.
const operatorOnlyReason = (environment, sensitive = false) => `Needs namespaces:protect in ${environment || "the namespace's environment"}.${sensitive ? " Changing this key needs one more approval." : ""}`;
/** core/metadata.py classify(): governed (declared), operatorOnly, team (allowOther's prefixes), or neither (system, reserved, disallowed). */
function keyClass(keys, kind, key) {
  const map = keys[`${kind}s`], prop = map.properties[key];
  if (prop) return prop["x-cmapi-operator-only"] ? "operatorOnly" : "governed";
  const other = (map.propertyNames?.anyOf ?? []).find((b) => b.pattern);
  const refused = (other?.not?.anyOf ?? []).flatMap((n) => n.enum ?? []);
  return other && new RegExp(other.pattern).test(key) && !refused.includes(key) ? "team" : "other";
}
const LIVE_ONLY = [/^kubernetes\.io\/metadata\.name$/, /^openshift\.io\//, /^argocd\.argoproj\.io\//, /^app\.kubernetes\.io\/instance$/];
/** state.py sync_view and metadata.py drifted_keys: pending, drift, in-sync or unknown, and each named key that differs. */
function syncOf(keys, rec, withGit) {
  const compared = withGit && rec.liveFresh;
  const driftedKeys = [];
  if (compared) {
    const live = rec.live ?? { labels: {}, annotations: {} };
    for (const [kind, map] of MAPS) {
      for (const key of [...new Set([...Object.keys(rec.git[map]), ...Object.keys(live[map])])].sort()) {
        if (keyClass(keys, kind, key) === "other" || LIVE_ONLY.some((re) => re.test(key))) continue;
        const g = rec.git[map][key] ?? null, l = live[map][key] ?? null;
        if (g !== l) driftedKeys.push({ kind, key, git: g, live: l });
      }
    }
  }
  const state = rec.openRequest ? "pending" : compared && (driftedKeys.length || !rec.live) ? "drift" : compared ? "in-sync" : "unknown";
  return { state, openRequest: rec.openRequest, driftedKeys };
}
// The stanzas of examples/cluster-configs/policies/metadata-keys.company-479.yaml that GET /api/v1/metadata-keys does not
// publish: the system keys, the reserved prefixes and the adoption labels. The read's git.edits classifies with them (#528).
const SYSTEM_479 = ["cmapi.net/cluster-id", "cmapi.net/managed", "cmapi.net/request-id", "cmapi.net/requested-by", "cmapi.net/requested-by-user", "cmapi.net/tier",
  "cmapi.net/instance", "cmapi.net/env", "cmapi.net/tier-hash", "cmapi.net/beyond-tier", "cmapi.net/expiry", "cmapi.net/expires-at"];
const RESERVED_479 = ["kubernetes.io", "*.kubernetes.io", "k8s.io", "openshift.io", "*.openshift.io", "argocd.argoproj.io", "*.kyverno.io", "redhatcop.redhat.io",
  "olm.operatorgroup.uid", "openshift-pipelines.tekton.dev"];
const ADOPTION_479 = ["company.net/provisioner"];
const globRe = (glob) => new RegExp(`^${glob.replace(/[.+?^${}()|[\]\\]/g, "\\$&").replaceAll("*", ".*")}$`);
/**
 * metadata.py edit_rule() and undeclared_edits() (#528): x-cmapi-edit of each key that Git holds and the file does not
 * declare, including operator-only keys with the cluster's environment in their reason (#532).
 */
function undeclaredRule(keys, kind, key, environment) {
  const prefix = key.includes("/") ? key.split("/")[0] : "";
  const fixed = (reason) => ({ mode: "fixed", reason, sensitive: false, removable: false });
  if (SYSTEM_479.includes(key)) return fixed(["cmapi.net/expiry", "cmapi.net/expires-at"].includes(key) ? "Change it with Extend, Set expiry or Make permanent." : "Managed by cmapi.");
  if (prefix && RESERVED_479.some((g) => globRe(g).test(prefix))) return fixed("Reserved for the platform.");
  if (kind === "label" && ADOPTION_479.includes(key)) return fixed("Marks how the namespace was first made.");
  const prop = keys[`${kind}s`].properties[key];
  if (prop?.["x-cmapi-operator-only"]) {
    const rule = prop["x-cmapi-edit"];
    return { ...rule, reason: operatorOnlyReason(environment, rule.sensitive), removable: false };
  }
  if (keyClass(keys, kind, key) === "team") {
    const sensitive = keys[`${kind}s`]["x-cmapi-other-keys"]?.sensitiveKeys?.includes(key) ?? false;
    return { mode: "optional", reason: sensitive ? "Changing this key needs one more approval." : null, sensitive, removable: false };
  }
  return { mode: "fixed", reason: "Not allowed by this instance's rules.", sensitive: false, removable: true };
}
const gitEditsOf = (keys, git, environment) => Object.fromEntries(MAPS.map(([kind, map]) => [map, Object.fromEntries(Object.keys(git[map]).sort()
  .filter((key) => !keys[map].properties[key] || keys[map].properties[key]["x-cmapi-operator-only"])
  .map((key) => [key, undeclaredRule(keys, kind, key, environment)]))]));
/** The value of the key with x-cmapi-namespace-prefix on the live namespace (metadata.py mnemonic()). */
function prefixOf(keys, maps) {
  for (const [, map] of MAPS) for (const [key, prop] of Object.entries(keys[map].properties)) if (prop["x-cmapi-namespace-prefix"]) return maps?.[map][key] ?? null;
  return null;
}
/**
 * metadata.py missing_keys (#739): each declared key that the maps lack and a request may add, required ones first, with the
 * one value of a key that cmapi fills in or that starts the name. The shortest start of the name stands for the prefix key's
 * value: no configured pattern runs here (changeRefusal says why), and the stand-in's mnemonics have no "-".
 */
export function missingKeysOf(keys, maps, sources) {
  const out = [];
  for (const [kind, map] of MAPS) {
    for (const [key, prop] of Object.entries(keys[map].properties)) {
      if (key in maps[map] || prop["x-cmapi-operator-only"] || prop["x-cmapi-namespace-suffix"]) continue;
      const from = prop["x-cmapi-derived-from"];
      let value = null;
      if (from) value = sources[from] || null;
      else if (prop["x-cmapi-namespace-prefix"]) value = sources.namespace.includes("-") ? sources.namespace.slice(0, sources.namespace.indexOf("-")) : null;
      if ((from || prop["x-cmapi-namespace-prefix"]) && value === null) continue;
      out.push({ kind, key, required: keys[map].required?.includes(key) ?? false, value });
    }
  }
  return [...out.filter((m) => m.required), ...out.filter((m) => !m.required)];
}
/** NamespaceView of a record: the list's (no Git, no etag) or the detail's (router.py _namespace_view and get_namespace). */
export function namespaceViewOf(keys, rec, withGit, environment = rec.env) {
  const live = rec.live ?? { labels: {}, annotations: {} };
  return { clusterId: rec.clusterId, name: rec.name, env: live.labels["cmapi.net/env"] ?? null, team: live.labels[keys.labels["x-cmapi-team-key"] ?? "cmapi.net/team"] ?? null, tier: live.labels["cmapi.net/tier"] ?? null,
    labels: live.labels, annotations: live.annotations, managed: live.labels["cmapi.net/managed"] === "true", expiresAt: live.annotations["cmapi.net/expires-at"] ?? null,
    etag: withGit ? recordEtag(rec) : null, openRequest: rec.openRequest?.requestId ?? null, mnemonic: prefixOf(keys, rec.live),
    git: withGit ? { ...rec.git, edits: gitEditsOf(keys, rec.git, environment),
      missingKeys: missingKeysOf(keys, rec.git, { namespace: rec.name, environment, cluster: rec.clusterId, instance: "nonprod" }) } : null,
    sync: syncOf(keys, rec, withGit), protected: withGit ? false : null, protectedBy: withGit ? [] : null };
}
/** GET /api/v1/clusters/{id}/namespaces (router.py _namespace_page): a page that names its cluster even when it is empty
 * (#1037), or a problem as [status, code, detail]. */
export function namespacePage(keys, clusterId, records, params) {
  const q = params.get("q"), chip = params.get("mnemonic"), limitText = params.get("limit");
  if (q !== null && q.length > 63) return [422, "validation-failed", "q: at most 63 characters"];
  const limit = limitText === null ? null : Number(limitText);
  if (limit !== null && !(Number.isInteger(limit) && limit >= 1 && limit <= 50)) return [422, "validation-failed", "limit: from 1 to 50"];
  const rows = records.filter((r) => r.live?.labels["cmapi.net/managed"] === "true").map((r) => namespaceViewOf(keys, r, false)).sort((a, b) => (a.name < b.name ? -1 : 1));
  const searching = q !== null || chip !== null || limit !== null;
  // Lister.ranked: the rows that q matches (match_rank), best rank first, by name within a rank.
  const rank = (v) => matchRank({ name: v.name, team: v.team, app: v.labels["cmapi.net/app"] }, q)?.[0];
  let matched = q ? rows.filter((v) => rank(v) !== undefined).sort((a, b) => rank(a) - rank(b)) : rows;
  const counts = {};
  for (const v of matched) if (v.mnemonic) counts[v.mnemonic] = (counts[v.mnemonic] ?? 0) + 1;
  if (chip !== null) matched = matched.filter((v) => v.mnemonic === chip);
  return { clusterId, items: searching ? matched.slice(0, limit ?? 10) : matched, total: matched.length, facets: { mnemonics: Object.fromEntries(Object.entries(counts).sort()) } };
}
/**
 * The metadata refusal of a change (metadata.py validate() on an existing namespace, _fixed_key_error, _check_required): a
 * held name key accepts an echo, and a missing automatic or prefix key accepts its create value (#732), as createMetadata
 * checks it. A required key is never removed; a key that no rule admits may only be removed (#492 M2). Each error names its
 * key and kind. No configured pattern runs here: an operator's pattern can backtrack, and cmapi matches with RE2.
 */
function changeRefusal(keys, rec, sent, environment) {
  const sources = { namespace: rec.name, cluster: rec.clusterId, environment, instance: "nonprod" };
  const errors = [];
  for (const [kind, map] of MAPS) {
    for (const [key, value] of Object.entries(sent[map] ?? {})) {
      const prop = keys[map].properties[key], held = rec.git[map][key] ?? null;
      const fixedName = prop?.["x-cmapi-derived-from"] || prop?.["x-cmapi-namespace-prefix"] || prop?.["x-cmapi-namespace-suffix"];
      if (fixedName && value !== null && value === held) continue;
      const from = prop?.["x-cmapi-derived-from"];
      const prefix = prop?.["x-cmapi-namespace-prefix"];
      if (held === null && from && sources[from] && value === sources[from]) continue;
      if (held === null && prefix && typeof value === "string" && rec.name.startsWith(`${value}-`)) continue;
      let keeps = "a change cannot add it: it is part of the namespace's fixed name";
      if (held !== null) keeps = `a change keeps '${held}'`;
      else if (from) keeps = `a request can add it with the value cmapi derives from the ${from} (${sources[from]})`;
      else if (prefix) keeps = "a request can add it with the start of the namespace name";
      if (prop?.["x-cmapi-derived-from"]) errors.push({ code: "derived_key", key, kind, detail: `cmapi sets ${key}: ${keeps}` });
      else if (prop && value === null && keys[map].required?.includes(key)) errors.push({ code: "missing_required_key", key, kind, detail: prop["x-cmapi-rule"] ?? "required" });
      else if (prop?.["x-cmapi-namespace-prefix"] || prop?.["x-cmapi-namespace-suffix"]) errors.push({ code: "invalid_value", key, kind, detail: `part of the namespace's fixed name: ${keeps}` });
      else if (!prop) {
        // An undeclared key: cmapi's own or the platform's is kept as Git holds it; one that no rule admits may only be removed.
        const rule = undeclaredRule(keys, kind, key);
        if (rule.mode === "fixed" && !rule.removable) errors.push({ code: "reserved_key", key, kind });
        else if (rule.removable && (value !== null || held === null)) errors.push({ code: "invalid_key", key, kind, detail: "prefix not allowed" });
      }
    }
  }
  return errors;
}
/**
 * The recorded plan of an adoption with the keys that a request adds (#739, pipeline.py _plan_adoption): their
 * missing-required-key findings go, metadataDiff and adoption.supplied list them, and adoption.missingKeys loses them.
 */
function adoptionPlanWith(plan, supplied) {
  const adds = MAPS.flatMap(([kind, map]) => Object.keys(supplied[map]).map((key) => `${kind} ${key}`));
  if (!adds.length) return plan;
  const metadataDiff = metadataDiffOf({ labels: {}, annotations: {} }, supplied);
  return { ...plan, metadataDiff, findings: plan.findings.filter((f) => !(f.rule === "missing-required-key" && adds.some((a) => f.message.startsWith(`${a}:`)))),
    adoption: { ...plan.adoption, supplied, missingKeys: (plan.adoption.missingKeys ?? []).filter((m) => !adds.includes(`${m.kind} ${m.key}`)) } };
}
const mergePatch = (current, patch) => {
  const out = { ...current };
  for (const [k, v] of Object.entries(patch ?? {})) { if (v === null) delete out[k]; else out[k] = v; }
  return out;
};
/** metadata.py metadata_diff: each key whose value moves, before and after, with its source. */
function metadataDiffOf(before, after) {
  const out = { labels: {}, annotations: {} };
  for (const [, map] of MAPS) {
    for (const key of [...new Set([...Object.keys(before[map]), ...Object.keys(after[map])])].sort()) {
      const b = before[map][key] ?? null, a = after[map][key] ?? null;
      if (b !== a) out[map][key] = { before: b, after: a, source: "request" };
    }
  }
  return out;
}
const yamlOf = (name, git) => ["apiVersion: v1", "kind: Namespace", "metadata:", `  name: ${name}`, "  labels:", ...Object.entries(git.labels).map(([k, v]) => `    ${k}: ${JSON.stringify(v)}`),
  "  annotations:", ...Object.entries(git.annotations).map(([k, v]) => `    ${k}: ${JSON.stringify(v)}`), ""].join("\n");
/** Merges a request: what it planned goes into Git and onto the cluster, and the lock ends (the bot's merge and Argo CD's sync). */
export function syncRecord(rec) {
  if (rec.pending) rec.git = rec.pending;
  rec.live = { labels: { ...rec.git.labels, "kubernetes.io/metadata.name": rec.name }, annotations: { ...rec.git.annotations } };
  rec.pending = null;
  rec.openRequest = null;
}

const bodyOf = (req) => new Promise((resolve) => {
  let text = "";
  req.on("data", (chunk) => { text += chunk; });
  req.on("end", () => { try { resolve(text ? JSON.parse(text) : null); } catch { resolve(undefined); } });
});

/**
 * The cmapi API: GET /api/v1/me, the requests (list, one, its events, approve, reject), the tiers, the clusters and the
 * namespace create with its dry run. It keeps the rules that the portal must follow: the list contract (q, state,
 * limit, cursor), the Idempotency-Key of a write (400 without it, the request that the key opened, as first answered, for
 * the same key and body, 409 for the same key and another body), the reason that a rejection needs, and the refusal of a
 * self-approval. Unlike the API, a replay is not refreshed to the request's current state (#595).
 * `mode` changes one answer, to show what the portal does with it; `answers` overrides the next answers of one route.
 * `namespaces` (#484) holds the Namespaces tab's namespaces: the lookup, the read with Git and sync, and the change with
 * If-Match (428, 412), the metadata refusal, no-change, the dry run's metadataDiff and the lock (409 change-pending).
 */
/** access.yaml's default allowlists (docs/05): view, edit and admin (the owner, 2026-12-02), nonroot-v2 and anyuid. */
export const SA_ALLOW = { clusterRoles: ["view", "edit", "admin"], sccs: ["nonroot-v2", "anyuid"] };
/** The Roles of each namespace, as the plan reads them live, with why one may not be granted (core/access.py, unsafe_rules). */
export const SA_ROLES = { "secret-reader": [], "config-editor": [], "rbac-manager": ["it may create/delete/patch/update rolebindings"] };

/**
 * The ServiceAccounts of a namespace, as GET .../serviceaccounts answers for it: OpenShift's three (default, builder and deployer,
 * with the RoleBindings it makes), two that cmapi made for the team with their grants, and one made by hand. The grant names
 * are core/access.py's: <sa>-<role> for a ClusterRole, <sa>-role-<role> for a Role, <sa>-scc-<scc> for an SCC.
 */
export function serviceAccountsOf({ name: ns, team = "payments" }) {
  const view = SAMPLES.operations.serviceaccounts_list_serviceaccounts.response.body.items;
  const managed = view.find((s) => s.managedBy === "cmapi"), other = view.find((s) => s.managedBy === "other");
  const grant = (sa, kind, role, managedGrant, name = kind === "ClusterRole" ? `${sa}-${role}` : `${sa}-role-${role}`) => ({ name, kind, role, managed: managedGrant, onCluster: true, inGit: managedGrant });
  const scc = (sa, s) => ({ name: `${sa}-scc-${s}`, scc: s, managed: true, onCluster: true, inGit: true });
  const platform = (name, grants) => ({ ...other, name, managedBy: "platform", grants, sccs: [] });
  const mine = (name, grants, sccs, onCluster = true) => ({ ...managed, name, labels: { ...managed.labels, "cmapi.net/team": team }, onCluster, grants, sccs });
  return [
    platform("builder", [grant("builder", "ClusterRole", "system:image-builder", false, "system:image-builders")]),
    { ...other, name: "ci-runner", grants: [grant("ci-runner", "ClusterRole", "admin", false, "ci-runner-admin")], sccs: [] },
    platform("default", []),
    platform("deployer", [grant("deployer", "ClusterRole", "system:deployer", false, "system:deployers")]),
    mine(`${team}-batch`, [grant(`${team}-batch`, "ClusterRole", "view", true)], [scc(`${team}-batch`, "nonroot-v2")]),
    mine(`${team}-deployer`, [grant(`${team}-deployer`, "ClusterRole", "edit", true)], [])
  ];
}

export function apiHandler({ issuer, portalOrigin }) {
  const recorded = SAMPLES.operations.requests_list_requests.response.body;
  const created = SAMPLES.operations.namespaces_create_namespace.response.body;
  const state = {
    mode: "ok", items: recorded.items, delayMs: 0, seen: [], refuseOnce: new Set(),
    /** The requests of GET /api/v1/requests?decidedSince= (#304): each with its decision event. None by default. */
    decided: [],
    /** A slow answer that the test ends: { match(call), until: Promise }. A matching call waits for `until`, then answers. */
    hold: null,
    clusters: SAMPLES.operations.core_clusters.response.body.items,
    tiers: SAMPLES.operations.tiers_tiers.response.body,
    plan: SAMPLES.operations["namespaces_create_namespace:dryRun"].response.body,
    /** The next answers of a route, first one first: [{ route: "POST /api/v1/clusters/CRC/namespaces", status, body }]. */
    answers: [],
    /**
     * Routes whose answers are lost on the way after the API did the work, as when the network fails after a write.
     * It holds until the test clears it: a browser may send a POST again by itself when a reused connection closes.
     */
    lose: new Set(),
    /** Idempotency-Key and caller → the body's fingerprint and the request that it made. */
    keys: new Map(),
    created: 0,
    /** The namespaces of GET /api/v1/quotas, each with the etag of its folder in Git. */
    quotas: SAMPLES.operations.quotas_quotas.response.body.items,
    /** The `usage` of a quota change's dry run (#310): undefined keeps the recorded one; else an answer, or a function of (body, row). */
    usage: undefined,
    etags: new Map(),
    kpi: SAMPLES.operations.admin_kpi.response.body,
    planUpdate: SAMPLES.operations["namespaces_update_namespace:dryRun"].response.body,
    updated: SAMPLES.operations.namespaces_update_namespace.response.body,
    /** The namespaces of GET /api/v1/expirations, and the day that the API counts from. */
    expirations: [], today: EXP_SAMPLE.today, never: false,
    /** The answer of GET /api/v1/metadata-keys: the instance's rules of labels and annotations. */
    metadataKeys: REFERENCE_KEYS,
    /** "cluster/namespace" → its protectedBy, the protected.labels entries that its labels in Git match (#366). */
    protection: new Map(),
    /** GET /api/v1/policies/results (policyFleet) and the rows of GET /api/v1/policies/rejections (#302). */
    policies: policyFleet(), rejections: rejectionsFrom(3),
    /** GET /api/v1/capacity (capacityFleet), and how many of its reads were answered 304 Not Modified (#302). */
    capacity: capacityFleet(), notModified: 0,
    /** The namespaces of the Namespaces tab (#484): namespaceRecord, each with Git, the live namespace and the lock. */
    namespaces: [],
    /**
     * POST /api/v1/capacity:place (#303): `placement` ranks an ask, `(ask) => ({ ranked, excluded })`, or null for the
     * default; `placements` holds each placement made, by id, until a create claims it; `placed` counts them.
     */
    placement: null, placements: new Map(), placed: 0,
    /**
     * #23 and #24: "cluster/namespace" → its ServiceAccounts (serviceAccountsOf when absent); the environment's allowlists
     * (access.yaml) and the Roles a namespace holds, with why each may not be granted; GET /api/v1/admin/plugins; each token
     * issued, so a test can look for it where it must not be; and `saMode` / `tokenMode` for the refusals of the cluster.
     * `tokenCapSeconds` is the most the cluster grants (null: what was asked): "The token issuer may return a token with a
     * different validity duration" (k8s.io/api authentication/v1, TokenRequestSpec.ExpirationSeconds).
     */
    serviceAccounts: new Map(), saAllow: SA_ALLOW, saRoles: SA_ROLES, plugins: SAMPLES.operations.admin_plugins.response.body, tokens: [], saMode: "ok", tokenMode: "ok", tokenCapSeconds: null,
    /** The requests whose :revert is queued: a second caller is refused (routers/requests.py revert, uq_jobs_pending). */
    reverts: new Set(),
    /**
     * Routes whose 2xx answer is cut after its headers: the API did the work and the caller never reads the answer. Unlike
     * `lose` (the socket closed before a byte), Chrome does not send such a call again by itself (it re-sends a request on a
     * reused connection that closed before any answer), so the page is seen to deal with the lost answer.
     */
    cut: new Set(),
    /** The Quotas and Capacity rounds of #936 (standin-quotas.mjs). */
    round: quotasRoundState(),
    deletePlan: SAMPLES.operations["namespaces_delete_namespace:dryRun"].response.body,
    deleted: SAMPLES.operations.namespaces_delete_namespace.response.body,
    ...clustersState(),
    /** The Admin tab, the Reports card and the bundle card (#26, #27): tests/api/standin-admin.mjs. */
    admin: adminState()
  };
  const problem = (res, body, cors) => {
    res.writeHead(body.status, { ...cors, "content-type": "application/problem+json" });
    res.end(JSON.stringify(body));
  };
  const refuse = (status, code, detail) => ({ type: `https://cmapi.ephico2real.com/problems/${code}`, title: code, status, code, detail });
  const handle = async (req, res) => {
    const url = new URL(req.url, "http://api");
    // The API allows the portal's origin and no other, and takes no cookie. The headers are cmapi/src/cmapi/core/cors.py's.
    // PUT is listed for the Container limits card's Set every limit (#22): cors.py does not list it yet (#970). The front door
    // serves the portal on the API's own origin (#226), which needs no CORS, so the deployed portal sends PUT today.
    const cors = { "access-control-allow-origin": portalOrigin(), "access-control-allow-headers": "authorization, content-type, idempotency-key, if-match",
      "access-control-allow-methods": "GET, POST, PATCH, PUT, DELETE", "access-control-expose-headers": "etag", vary: "origin" };
    if (req.method === "OPTIONS") {
      res.writeHead(204, cors);
      return res.end();
    }
    const bearer = /^Bearer (.+)$/.exec(req.headers.authorization ?? "")?.[1];
    const user = bearer ? issuer.whoHas(bearer) : null;
    const body = req.method === "POST" || req.method === "PATCH" || req.method === "PUT" ? await bodyOf(req) : null;
    const call = { method: req.method, path: url.pathname, query: Object.fromEntries(url.searchParams), user: user?.username ?? null, cookie: req.headers.cookie ?? null,
      origin: req.headers.origin ?? null, key: req.headers["idempotency-key"] ?? null, ifMatch: req.headers["if-match"] ?? null,
      ifNoneMatch: req.headers["if-none-match"] ?? null, body };
    state.seen.push(call);
    if (state.delayMs) await new Promise((resolve) => setTimeout(resolve, state.delayMs));
    if (state.hold?.match(call)) await state.hold.until;
    const unauthenticated = SAMPLES.problems.unauthenticated.response.body;
    if (!user || state.mode === "always401") return problem(res, unauthenticated, cors);
    // "expire-once": the API refuses each token one time, as it refuses a token that just ended.
    if (state.mode === "expire-once" && !state.refuseOnce.has(bearer)) {
      state.refuseOnce.add(bearer);
      state.mode = "ok";
      return problem(res, unauthenticated, cors);
    }
    const route = `${req.method} ${url.pathname}`;
    const next = state.answers.findIndex((a) => a.route === route);
    const answer = next >= 0 ? state.answers.splice(next, 1)[0] : null;
    const ok = (value, status = 200) => {
      if (state.lose.has(route)) return req.socket.destroy();
      if (state.cut.has(route)) {
        res.writeHead(status, { ...cors, "content-type": "application/json", "content-length": String(Buffer.byteLength(JSON.stringify(value))) });
        res.flushHeaders();
        return void setTimeout(() => req.socket.destroy(), 20);
      }
      res.writeHead(status, { ...cors, "content-type": "application/json" });
      res.end(JSON.stringify(value));
    };
    if (answer) return answer.status >= 400 ? problem(res, answer.body, cors) : ok(answer.body, answer.status);
    const permissions = ROLE_PERMISSIONS[user.role];
    const lacks = (permission) => (permissions.includes(permission) ? null
      : refuse(403, "forbidden", `Missing permission ${permission}: no role in your token grants it (roles: ['${user.role}'])`));
    // cmapi/src/cmapi/core/metadata.py check() and pipeline.py _metadata_refusal(): an operator-only label from anyone else
    // is 403; from an operator, a protection label takes "true", or null to remove it (#366).
    const protectionRefusal = (labels, environment) => {
      const sent = Object.keys(labels ?? {}).filter((k) => PROTECTION_LABELS.includes(k));
      if (!sent.length) return null;
      if (!permissions.includes(PROTECT_PERMISSION)) return refuse(403, "forbidden", `${operatorOnlyReason(environment)} Keys: ${sent.join(", ")}.`);
      const errors = sent.filter((k) => labels[k] !== null && labels[k] !== "true")
        .map((key) => ({ code: "invalid_value", key, kind: "label", detail: "only 'true', the value that protects; null removes it" }));
      return errors.length ? { ...SAMPLES.problems["policy-violation"].response.body, errors } : null;
    };
    // authz.py RolePolicy.require: the permission in the object's environment; held elsewhere, 403 environment-forbidden.
    const envDenied = (permission, environment) => {
      const where = ROLE_ENVIRONMENTS[user.role];
      if (!where || where.includes(environment)) return null;
      return refuse(403, "environment-forbidden", `Your roles grant ${permission} only in [${where.map((e) => `'${e}'`).join(", ")}], not ${environment}`);
    };
    const find = (id) => state.items.find((r) => r.requestId === id);
    // A decision makes a new copy: the recorded samples are shared by every check and stay as they were recorded.
    const replace = (r, fields) => {
      const next = { ...r, ...fields };
      state.items = state.items.map((x) => (x === r ? next : x));
      return next;
    };
    // The replays keep the API's rules for what the portal sends, as the header says: a new crypto.randomUUID key for each
    // request or change (src/portal/*Tab.tsx, DeleteNamespace.tsx), its etag in quotes as If-Match, and dryRun=true.
    // plugins/namespaces/router.py _replay: a replay answers request_view of the stored row, the request as it is now. The key
    // map holds the first object, and a decision replaces it in state.items, so the replay looks it up there (#595).
    const replayed = (held) => ok(find(held.request.requestId), 202);
    // Problem.conflict("idempotency-replay", ..., requestId=row.request_id): a held key with another body names its request.
    const replayRefused = (held) => ({ ...refuse(409, "idempotency-replay", "Idempotency-Key was used for a different request"), requestId: held.request.requestId });
    // core/pipeline.py require_if_match: no If-Match, or `*` with only SP or HTAB around it, is 428 precondition-required, on a
    // first write and on a replay alike (#495, #571). An empty value lists no tag, so it is a 412 on a first write.
    const preconditionMissing = (ifMatch) => ifMatch == null || /^[ \t]*\*[ \t]*$/.test(ifMatch);

    if (clustersRoutes({ url, req, res, call, body, state, ok, problem, refuse, lacks, envDenied, permissions, user, cors }) !== false) return;
    if (url.pathname === "/api/v1/me") {
      const me = SAMPLES.operations.core_me.response.body;
      // cmapi/src/cmapi/core/authz.py, is_operator and operator_environments: an operator holds namespaces:protect (#366).
      const operator = permissions.includes(PROTECT_PERMISSION);
      return ok({ ...me, username: user.username, roles: [user.role], groups: user.groups, identity: { ...me.identity, username: user.username, sub: user.sub, email: user.email ?? null },
        access: { permissions, roles: [{ role: user.role, permissions, environments: ROLE_ENVIRONMENTS[user.role] ?? "all" }] },
        operator, operatorEnvironments: operator ? ROLE_ENVIRONMENTS[user.role] ?? "all" : [] });
    }
    if (url.pathname === "/api/v1/requests") {
      if (state.mode === "forbidden") return problem(res, { ...SAMPLES.problems.forbidden.response.body, detail: "Missing permission requests:read: no role in your token grants it (roles: ['cmapi-none'])" }, cors);
      if (state.mode === "error500") return problem(res, { type: "https://cmapi.ephico2real.com/problems/internal-error", title: "internal-error", status: 500, code: "internal-error", detail: "The database did not answer." }, cors);
      const q = (url.searchParams.get("q") ?? "").toLowerCase(), group = url.searchParams.get("state"), limit = Number(url.searchParams.get("limit") ?? 50);
      const status = url.searchParams.get("status"), approver = url.searchParams.get("approver") === "me";
      // decidedSince (#304, routers/requests.py): the requests whose approved, plan_auto_approved or rejected event is in the
      // window, newest decision first.
      const since = url.searchParams.get("decidedSince"), days = since === null ? null : /^([1-9][0-9]{0,2})d$/.exec(since)?.[1];
      if (since !== null && (!days || Number(days) > 395 || approver)) return problem(res, refuse(422, "validation-failed", `decidedSince is 1d to 395d, not '${since}'`), cors);
      const decidedAt = (r) => r.events.find((e) => ["approved", "plan_auto_approved", "rejected"].includes(e.event))?.at;
      const after = since === null ? null : Date.now() - Number(days) * 864e5;
      // approver=me: the pending requests that still need an approval from one of the caller's groups.
      const mine = (r) => r.approval?.remaining.some((slot) => user.groups.some((g) => g.endsWith(`-${slot.group}`)));
      let rows = (state.mode === "empty" ? [] : (since !== null ? state.decided : state.items)).filter((r) =>
        (!q || `${r.requestId} ${r.namespace} ${r.clusterId}`.toLowerCase().includes(q)) && (!group || (group === "open") === OPEN.has(r.status))
        && (!status || r.status === status) && (!approver || (r.status === "pending_approval" && mine(r)))
        && (after === null || (decidedAt(r) && Date.parse(decidedAt(r)) >= after)));
      if (after !== null) rows = rows.sort((a, b) => Date.parse(decidedAt(b)) - Date.parse(decidedAt(a)));
      // The cursor holds the filters that made it. A cursor of other filters is refused, as the list contract says.
      const filters = JSON.stringify([q, group, limit, status, approver, since]);
      let start = 0;
      const cursor = url.searchParams.get("cursor");
      if (cursor) {
        let parsed = null;
        try { parsed = JSON.parse(Buffer.from(cursor, "base64url").toString()); } catch { /* refused below */ }
        if (!parsed || parsed.f !== filters) return problem(res, { type: "https://cmapi.ephico2real.com/problems/invalid-cursor", title: "The cursor is not valid", status: 400, code: "invalid-cursor", detail: "The cursor does not belong to these filters." }, cors);
        start = parsed.at;
      }
      const items = rows.slice(start, start + limit);
      const cursorAt = (at) => Buffer.from(JSON.stringify({ at, f: filters })).toString("base64url");
      return ok({ items, letters: recorded.letters, page: {
        limit, total: rows.length, from: items.length ? start + 1 : 0, to: start + items.length,
        nextCursor: start + limit < rows.length ? cursorAt(start + limit) : null, prevCursor: start > 0 ? cursorAt(Math.max(0, start - limit)) : null } });
    }
    const one = /^\/api\/v1\/requests\/([^/:]+)(\/events|:approve|:reject|:cancel|:retry|:revert)?$/.exec(url.pathname);
    if (one) {
      const [, id, what = ""] = one;
      const r = find(id);
      const PERMISSIONS = { ":approve": "requests:approve", ":reject": "requests:reject", ":cancel": "requests:cancel", ":retry": "requests:retry", ":revert": "requests:retry" };
      const denied = lacks(PERMISSIONS[what] ?? "requests:read");
      if (denied) return problem(res, denied, cors);
      if (!r) return problem(res, refuse(404, "object-not-found", `No request ${id}`), cors);
      if (req.method === "GET" && what === "") return ok(r);
      if (req.method === "GET" && what === "/events") return ok({ requestId: r.requestId, status: r.status, events: r.events });
      if (req.method === "POST" && [":cancel", ":retry", ":revert"].includes(what)) {
        // cmapi/src/cmapi/routers/requests.py cancel, retry and revert, with core/lifecycle.py transition, in their order.
        const forbiddenHere = envDenied(PERMISSIONS[what], r.env);
        if (forbiddenHere) return problem(res, forbiddenHere, cors);
        const conflict = (detail) => problem(res, { ...refuse(409, "invalid-transition", detail), state: r.status }, cors);
        const now = new Date().toISOString();
        const moved = (status, event, note = "") => ok(replace(r, { status, updatedAt: now, events: [...r.events, { at: now, by: user.username, event, note, status }] }));
        if (what === ":cancel") {
          const names = r.status === "pr_open" ? r.events.map((e) => e.event) : [];
          if (names.includes("apply_started")) return conflict(`${id}: an apply has started, so the cluster may be ahead of main; it can no longer be cancelled`);
          if (names.lastIndexOf("merge_started") > names.lastIndexOf("pr_opened")) return conflict(`${id}: its merge was sent to the Git host, so main may hold the change; it can no longer be cancelled`);
          if (r.requester.requester.username !== user.username && !permissions.includes(PROTECT_PERMISSION)) return problem(res, refuse(403, "forbidden", "Only the requester or an operator can cancel"), cors);
          if (!["pending_approval", "approved", "pr_open"].includes(r.status)) return conflict(`cancel is not allowed in state ${r.status}`);
          return moved("cancelled", "cancel");
        }
        if (what === ":retry") {
          const after = { failed: "approved", merge_failed: "merge_failed", sync_failed: "sync_failed" }[r.status];
          if (!after) return conflict(`retry is not allowed in state ${r.status}`);
          return moved(after, "retry", "retry requested");
        }
        if (r.status !== "sync_failed") return conflict(`revert is not allowed in state ${r.status}`);
        if (r.plugin === "adoption") return conflict(`${id} is an adoption: it is never reverted, because a revert would prune objects that existed before cmapi; :retry it once the cause is removed`);
        if (!r.mergeSha) return conflict(`${id} was never merged: there is nothing in Git to revert; :retry applies it again`);
        if (state.reverts.has(id)) return conflict(`A revert of ${id} is already queued`);
        state.reverts.add(id);
        return moved(r.status, "revert_requested");
      }
      if (req.method === "POST" && r.status !== "pending_approval") return problem(res, refuse(409, "not-pending", `Request ${id} is ${r.status}, not pending_approval`), cors);
      const now = new Date().toISOString();
      if (req.method === "POST" && what === ":approve") {
        // cmapi/src/cmapi/core/approvals.py: a requester approves their own request only where the rule allows it.
        if (r.requester.requester.sub === user.sub && !r.approval.selfApproval) return problem(res, refuse(409, "self-approval", "Requesters cannot approve their own request here"), cors);
        const remaining = r.approval.remaining.map((slot) => (user.groups.some((g) => g.endsWith(`-${slot.group}`)) ? { ...slot, needed: slot.needed - 1 } : slot)).filter((slot) => slot.needed > 0);
        const done = remaining.length === 0;
        return ok(replace(r, { status: done ? "approved" : r.status, updatedAt: now,
          approval: { ...r.approval, remaining, approvals: [...r.approval.approvals, { username: user.username, sub: user.sub, at: now, comment: body?.comment ?? "", relayedBy: null }] },
          events: [...r.events, { at: now, by: user.username, event: "approval", note: body?.comment ?? "", status: "pending_approval" },
            ...(done ? [{ at: now, by: user.username, event: "approved", note: "approval count met", status: "approved" }] : [])] }));
      }
      if (req.method === "POST" && what === ":reject") {
        if (!body?.comment?.trim()) return problem(res, refuse(422, "validation-failed", "A comment is required for a rejection"), cors);
        return ok(replace(r, { status: "rejected", updatedAt: now, events: [...r.events, { at: now, by: user.username, event: "rejected", note: body.comment, status: "rejected" }] }));
      }
    }
    if (url.pathname === "/api/v1/tiers") {
      const denied = lacks("objects:read");
      if (denied) return problem(res, denied, cors);
      const env = url.searchParams.get("environment");
      return ok({ ...state.tiers, environments: env ? Object.fromEntries(Object.entries(state.tiers.environments).filter(([k]) => k === env)) : state.tiers.environments });
    }
    if (url.pathname === "/api/v1/metadata-keys") {
      // cmapi/src/cmapi/routers/me.py: objects:read; a strong ETag over the bytes, private, no-cache; 304 on If-None-Match
      // by the weak comparison (RFC 9110, 13.1.2).
      const denied = lacks("objects:read");
      if (denied) return problem(res, denied, cors);
      const text = JSON.stringify(state.metadataKeys);
      const etag = `"${createHash("sha256").update(text).digest("hex").slice(0, 32)}"`;
      const headers = { ...cors, etag, "cache-control": "private, no-cache" };
      const tags = (call.ifNoneMatch ?? "").split(",").map((t) => t.trim().replace(/^W\//, ""));
      if (tags.includes(etag) || tags.includes("*")) {
        res.writeHead(304, headers);
        return res.end();
      }
      res.writeHead(200, { ...headers, "content-type": "application/json" });
      return res.end(text);
    }
    if (url.pathname === "/api/v1/clusters") {
      const denied = lacks("clusters:read");
      if (denied) return problem(res, denied, cors);
      return ok({ items: state.clusters });
    }
    const create = /^\/api\/v1\/clusters\/([^/]+)\/namespaces$/.exec(url.pathname);
    if (create && req.method === "GET") {
      // router.py list_namespaces: objects:read, the cluster, then the page of the lookup.
      const denied = lacks("objects:read");
      if (denied) return problem(res, denied, cors);
      if (!state.clusters.some((c) => c.clusterId === create[1])) return problem(res, refuse(404, "cluster-not-found", `Unknown cluster ${create[1]}`), cors);
      const page = namespacePage(state.metadataKeys, create[1], state.namespaces.filter((r) => r.clusterId === create[1]), url.searchParams);
      return Array.isArray(page) ? problem(res, refuse(...page), cors) : ok(page);
    }
    if (create && req.method === "POST") {
      const denied = lacks("namespaces:create");
      if (denied) return problem(res, denied, cors);
      const clusterId = create[1];
      if (!state.clusters.some((c) => c.clusterId === clusterId)) return problem(res, refuse(404, "cluster-not-found", `Unknown cluster ${clusterId}`), cors);
      if (!body || typeof body.namespace !== "string" || !NAME.test(body.namespace)) return problem(res, refuse(422, "invalid-namespace-name", `${JSON.stringify(body?.namespace)} is not a DNS-1123 name`), cors);
      if (RESERVED.test(body.namespace)) return problem(res, refuse(422, "reserved-namespace", `${body.namespace} is reserved`), cors);
      // cmapi/src/cmapi/core/metadata.py, validate(): each required key of the instance's rules, in the shape of the recorded
      // refusal. The stand-in runs no configured pattern: an operator's pattern can backtrack, and cmapi matches with RE2.
      // A key that cmapi fills in (x-cmapi-derived-from, or x-cmapi-default-from with its source sent) is never missing (#479).
      const env = state.clusters.find((c) => c.clusterId === clusterId).environment;
      const made = createMetadata(state.metadataKeys, body, { namespace: body.namespace, environment: env, cluster: clusterId, instance: "nonprod" });
      const missing = ["labels", "annotations"].flatMap((map) => (state.metadataKeys[map].required ?? [])
        .filter((key) => !made.filled[map.slice(0, -1)][key])
        .map((key) => ({ code: "missing_required_key", key, kind: map.slice(0, -1), detail: state.metadataKeys[map].properties[key]["x-cmapi-rule"] })));
      if (made.errors.length || missing.length) return problem(res, { ...SAMPLES.problems["policy-violation"].response.body, errors: [...made.errors, ...missing] }, cors);
      const late = expiryRefusal(state.metadataKeys, env, body.expiresAt);
      if (late) return problem(res, refuse(...late), cors);
      const protection = protectionRefusal(body.labels, env);
      if (protection) return problem(res, protection, cors);
      // core/pipeline.py _placement (#21): an active, unclaimed placement of this cluster, environment and team. The API answers
      // a replay of a held key before it plans (plugins/namespaces/router.py, _replay), so a create sent again after its answer
      // was lost gets its request, not placement-not-found.
      const replaying = url.searchParams.get("dryRun") !== "true" && call.key && state.keys.has(`${user.sub} ${call.key}`);
      if (body.placementId != null && !replaying) {
        const p = state.placements.get(body.placementId);
        if (!p || p.used) return problem(res, refuse(422, "placement-not-found", `No active placement ${body.placementId}: it expired, was used by another create, or never existed. Place again.`), cors);
        // The team that the namespace will carry: the request's, or the one cmapi fills in (a default), as facts["team"].
        if (p.clusterId !== clusterId || p.env !== env || p.team !== (made.filled.label[state.metadataKeys.labels["x-cmapi-team-key"] ?? "cmapi.net/team"] ?? null)) {
          return problem(res, refuse(422, "placement-mismatch", `Placement ${body.placementId} was made for another target`), cors);
        }
      }
      if (url.searchParams.get("dryRun") === "true") {
        const changes = Object.fromEntries(Object.keys(state.plan.changes).map((path) => [path.replace(/namespaces\/[^/]+\//, `namespaces/${body.namespace}/`).replace(/^clusters\/[^/]+\//, `clusters/${clusterId}/`), "added"]));
        const files = Object.fromEntries(Object.entries(state.plan.files).map(([path, text]) => [path.replace(/namespaces\/[^/]+\//, `namespaces/${body.namespace}/`).replace(/^clusters\/[^/]+\//, `clusters/${clusterId}/`), text]));
        const nsFile = Object.keys(files).find((p) => p.endsWith("/namespace.yaml"));
        if (nsFile) files[nsFile] = namespaceYaml(clusterId, body.namespace, env, body.tier ?? "small", user, made.filled, body.expiresAt);
        return ok({ ...state.plan, changes, files, metadata: made.metadata, capacity: { ...state.plan.capacity, clusterId } });
      }
      const key = call.key;
      if (!key) return problem(res, SAMPLES.problems["idempotency-key-required"].response.body, cors);
      const held = state.keys.get(`${user.sub} ${key}`);
      if (held) return held.fingerprint === fingerprint(body) ? replayed(held) : problem(res, replayRefused(held), cors);
      const now = new Date().toISOString();
      const requestId = `req-${now.slice(0, 10).replaceAll("-", "")}-9${String(++state.created).padStart(3, "0")}`;
      const request = requestWith(created, { requestId, namespace: body.namespace, status: "approved", pr: null, mergeSha: null,
        events: [{ at: now, by: user.username, event: "plan_auto_approved", note: created.approval.auto, status: "approved" }] });
      request.clusterId = clusterId;
      state.items = [request, ...state.items];
      state.keys.set(`${user.sub} ${key}`, { fingerprint: fingerprint(body), request });
      if (body.placementId != null) state.placements.get(body.placementId).used = true;
      return ok(request, 202);
    }

    if (url.pathname === "/api/v1/quotas" || url.pathname === "/api/v1/quotas:suggest" || url.pathname === "/api/v1/quotas:export") {
      const denied = lacks("objects:read");
      if (denied) return problem(res, denied, cors);
      const rows = state.mode === "empty" ? [] : state.quotas;
      if (url.pathname === "/api/v1/quotas:suggest") return ok({ items: quotaSuggest(rows, url.searchParams.get("q") ?? "") });
      const q = quotaQueryOf(url.searchParams);
      if (url.pathname === "/api/v1/quotas:export") {
        if (state.lose.has(route)) return req.socket.destroy();
        res.writeHead(200, { ...cors, "content-type": "text/csv; charset=utf-8", "content-disposition": 'attachment; filename="quotas.csv"' });
        return res.end(quotaCsv(rows, q));
      }
      const page = quotaPage(rows, q);
      if (Array.isArray(page)) return problem(res, refuse(...page), cors);
      return ok(page);
    }
    if (url.pathname === "/api/v1/expirations") {
      const denied = lacks("objects:read");
      if (denied) return problem(res, denied, cors);
      const rows = state.mode === "empty" || state.never ? [] : state.expirations;
      const page = expirationPage(rows, expiryQueryOf(url.searchParams), state.today);
      if (Array.isArray(page)) return problem(res, refuse(...page), cors);
      if (state.mode === "empty" && !state.never) page.rules = { dev: EXP_RULES.dev, rnd: EXP_RULES.dev };
      return ok(page);
    }
    if (url.pathname === "/api/v1/policies/results") {
      const denied = lacks("objects:read");
      if (denied) return problem(res, denied, cors);
      const fleet = state.mode === "empty" ? { ...state.policies, items: [] } : state.policies;
      const page = policyResultsPage(fleet, url.searchParams);
      return Array.isArray(page) ? problem(res, refuse(...page), cors) : ok(page);
    }
    if (url.pathname === "/api/v1/capacity:place" && req.method === "POST") {
      // plugins/capacity/router.py place (#21, #303): capacity:read to rank, namespaces:create to hold; the environment's
      // writable clusters ranked as `state.placement` says (by default each with the recorded figures, first by cluster ID).
      const dry = url.searchParams.get("dryRun") === "true";
      const denied = lacks("capacity:read") ?? (dry ? null : lacks("namespaces:create"));
      if (denied) return problem(res, denied, cors);
      const env = body?.environment;
      const region = body?.constraints?.region ?? null;
      const recorded = SAMPLES.operations["capacity_place:dryRun"].response.body;
      const ranking = state.placement ?? ((ask) => ({
        ranked: state.clusters.filter((c) => c.environment === ask.environment && c.writes && (!region || c.labels.region === region))
          .map((c, i) => ({ ...recorded.ranked[0], clusterId: c.clusterId, score: Math.max(0, recorded.ranked[0].score - 10 * i), reserved: false })),
        excluded: [] }));
      const { ranked, excluded } = ranking(body);
      const asOf = new Date().toISOString();
      if (dry) return ok({ ...recorded, asOf, request: { ...recorded.request, environment: env, team: body.team ?? null, tier: body.tier ?? "small" }, ranked, excluded });
      if (!ranked.length) return problem(res, { ...refuse(422, "no-placement", `No ${env} cluster can take this tier: every candidate was excluded`), excluded }, cors);
      const placementId = `pl-${asOf.slice(0, 10).replaceAll("-", "")}-${String(++state.placed).padStart(8, "0")}`;
      const top = ranked[0].clusterId;
      state.placements.set(placementId, { clusterId: top, env, team: body.team ?? null, used: false });
      return ok({ ...recorded, placementId, clusterId: top, asOf, expiresAt: new Date(Date.now() + 15 * 60_000).toISOString(),
        request: { ...recorded.request, environment: env, team: body.team ?? null, tier: body.tier ?? "small" },
        ranked: ranked.map((r, i) => ({ ...r, reserved: i === 0 })), excluded }, 201);
    }
    if (url.pathname === "/api/v1/capacity") {
      const denied = lacks("capacity:read");
      if (denied) return problem(res, denied, cors);
      const page = state.mode === "empty" ? { ...state.capacity, clusters: [], groups: [] } : state.capacity;
      // As the API's: a strong ETag over the exact bytes and private, no-cache; an If-None-Match that matches is a 304 with no body.
      const text = JSON.stringify(page), etag = `"${createHash("sha256").update(text).digest("hex").slice(0, 32)}"`;
      const headers = { ...cors, etag, "cache-control": "private, no-cache" };
      if ((call.ifNoneMatch ?? "").split(",").map((t) => t.trim().replace(/^W\//, "")).includes(etag)) {
        state.notModified++;
        res.writeHead(304, headers);
        return res.end();
      }
      res.writeHead(200, { ...headers, "content-type": "application/json" });
      return res.end(text);
    }
    if (url.pathname === "/api/v1/policies/rejections") {
      const denied = lacks("requests:read");
      if (denied) return problem(res, denied, cors);
      const page = rejectionsPage(state.mode === "empty" ? [] : state.rejections, url.searchParams);
      return Array.isArray(page) ? problem(res, refuse(...page), cors) : ok(page);
    }
    const expiry = /^\/api\/v1\/clusters\/([^/]+)\/namespaces\/([^/:]+)\/expiration:(extend|set|makePermanent)$/.exec(url.pathname);
    if (expiry && req.method === "POST") {
      const [, clusterId, ns, route] = expiry;
      const denied = lacks("namespaces:write");
      if (denied) return problem(res, denied, cors);
      const dry = url.searchParams.get("dryRun") === "true";
      if (!dry && !call.key) return problem(res, SAMPLES.problems["idempotency-key-required"].response.body, cors);
      // The API's replay comes first (_expiry_write), before the namespace is looked up: the same key and caller with the same
      // route and body is the stored request again, if its If-Match is there and not `*`. The API's fingerprint holds the
      // route's inputs and not the justification, which it passes to the submission apart (#597).
      const { justification: _, ...asked } = body ?? {};
      const print = fingerprint({ ...asked, route, clusterId, namespace: ns });
      const held = dry ? null : state.keys.get(`${user.sub} ${call.key}`);
      if (held) {
        if (held.fingerprint !== print) return problem(res, replayRefused(held), cors);
        if (preconditionMissing(call.ifMatch)) return problem(res, SAMPLES.problems["precondition-required"].response.body, cors);
        return replayed(held);
      }
      const row = state.expirations.find((r) => r.clusterId === clusterId && r.name === ns);
      if (!row) return problem(res, refuse(404, "object-not-found", `${ns} is not managed on ${clusterId}`), cors);
      const etag = state.etags.get(`${clusterId}/${ns}`) ?? createHash("sha256").update(`${clusterId}/${ns}`).digest("hex").slice(0, 16);
      state.etags.set(`${clusterId}/${ns}`, etag);
      if (preconditionMissing(call.ifMatch)) return problem(res, SAMPLES.problems["precondition-required"].response.body, cors);
      if (call.ifMatch.replace(/^"|"$/g, "") !== etag) return problem(res, { ...SAMPLES.problems["precondition-failed"].response.body, etag }, cors);
      // cmapi/src/cmapi/plugins/expiration/rules.py: plan_extend, plan_set and plan_make_permanent.
      const max = EXP_RULES.dev.maxExtensionDays;
      let date = null;
      if (route === "extend") {
        if (!row.expiresAt) return problem(res, refuse(422, "expiration-not-set", "The namespace is permanent; use :set"), cors);
        if (!Number.isInteger(body?.days) || body.days < 1) return problem(res, refuse(422, "validation-failed", "Send days or until"), cors);
        if (body.days > max) return problem(res, refuse(422, "expiration-limit", `One extension adds at most ${max} days`), cors);
        date = isoPlus(row.expiresAt > state.today ? row.expiresAt : state.today, body.days);
      } else if (route === "set") {
        if (row.expiresAt) return problem(res, SAMPLES.problems["expiration-already-set"].response.body, cors);
        if (typeof body?.until !== "string" || body.until <= state.today) return problem(res, refuse(422, "expiration-in-past", "The expiry must be after today"), cors);
        if (Math.round((Date.parse(body.until) - Date.parse(state.today)) / 864e5) > max) return problem(res, refuse(422, "expiration-limit", `A new date is at most ${max} days out`), cors);
        date = body.until;
      } else if (!row.expiresAt) {
        return problem(res, refuse(422, "expiration-not-set", "The namespace is already permanent"), cors);
      }
      const sample = SAMPLES.operations[`namespaces_${route === "extend" ? "extend" : route === "set" ? "set_expiry" : "make_permanent"}:dryRun`].response.body;
      const approval = sample.approval;
      if (dry) {
        const [[path, text]] = Object.entries(sample.files);
        const file = text.replaceAll(/(sprint|notes)-dev/g, ns).replace(/cmapi\.net\/expires-at: '\d{4}-\d{2}-\d{2}'/, `cmapi.net/expires-at: '${date}'`);
        const where = path.replace(/namespaces\/[^/]+\//, `namespaces/${ns}/`).replace(/^clusters\/[^/]+\//, `clusters/${clusterId}/`);
        return ok({ ...sample, etag, changes: { [where]: "changed" }, files: { [where]: file }, capacity: { ...sample.capacity, clusterId } });
      }
      // cmapi/src/cmapi/core/db/repo.py: one open request for each namespace.
      if (row.openRequest) return problem(res, refuse(409, "change-pending", `${row.openRequest} holds ${ns}`), cors);
      const now = new Date().toISOString();
      const requestId = `req-${now.slice(0, 10).replaceAll("-", "")}-7${String(++state.created).padStart(3, "0")}`;
      const pending = approval.slots.length > 0;
      const request = requestWith(state.updated, { requestId, namespace: ns, status: pending ? "pending_approval" : "approved", pr: null, mergeSha: null,
        events: [{ at: now, by: user.username, event: pending ? "plan_needs_approval" : "plan_auto_approved", note: "", status: pending ? "pending_approval" : "approved" }] });
      Object.assign(request, { clusterId, approval, reason: `expiration:${route}`, justification: body?.justification ?? null });
      state.items = [request, ...state.items];
      state.expirations = state.expirations.map((r) => (r === row ? { ...r, openRequest: requestId } : r));
      state.keys.set(`${user.sub} ${call.key}`, { fingerprint: print, request });
      return ok(request, 202);
    }
    // Story #26: the adoption plugin (cmapi/src/cmapi/plugins/adoption/router.py), answered from its recorded samples. The
    // candidates are abc-rnd (the owner's sample); any other namespace is 409 namespace-not-adoptable, as the API says of one
    // without the opt-in label. Self-service (#739): namespaces:write, the permission of every change of a namespace.
    const adoptionList = /^\/api\/v1\/clusters\/([^/]+)\/adoption\/(candidates|skipped)$/.exec(url.pathname);
    if (adoptionList && req.method === "GET") {
      // In the cluster's environment (_authorized_environment), as the scan: before, a role limited to rnd read a dev cluster's.
      const denied = adoptionDenied({ id: adoptionList[1], permission: "namespaces:write", cluster: state.clusters.find((c) => c.clusterId === adoptionList[1]), lacks, envDenied, refuse });
      if (denied) return problem(res, denied, cors);
      const sample = SAMPLES.operations[`adoption_${adoptionList[2]}`].response.body;
      // The cluster asked for, as _view names it (#1037), not the recorded sample's.
      return ok({ ...(state.mode === "empty" ? { ...sample, items: [], total: 0 } : sample), clusterId: adoptionList[1] });
    }
    const adoptPath = /^\/api\/v1\/clusters\/([^/]+)\/namespaces\/([^/:]+):adopt$/.exec(url.pathname);
    if (adoptPath && req.method === "POST") {
      const [, clusterId, ns] = adoptPath;
      const denied = lacks("namespaces:write");
      if (denied) return problem(res, denied, cors);
      const dry = url.searchParams.get("dryRun") === "true";
      if (!dry && !call.key) return problem(res, SAMPLES.problems["idempotency-key-required"].response.body, cors);
      // Only a body that adds keys carries them in the fingerprint (router.py adopt), as the service records it.
      const supplied = { labels: body?.labels ?? {}, annotations: body?.annotations ?? {} };
      const print = fingerprint({ namespace: ns, clusterId, action: "adopt", justification: body?.justification ?? null,
        ...(Object.keys(supplied.labels).length ? { labels: supplied.labels } : {}), ...(Object.keys(supplied.annotations).length ? { annotations: supplied.annotations } : {}) });
      const held = dry ? null : state.keys.get(`${user.sub} ${call.key}`);
      if (held) return held.fingerprint === print ? replayed(held) : problem(res, replayRefused(held), cors);
      const candidates = SAMPLES.operations.adoption_candidates.response.body.items.map((i) => i.name);
      if (!candidates.includes(ns)) {
        const refusal = SAMPLES.problems["namespace-not-adoptable"].response.body;
        return problem(res, { ...refusal, detail: `${ns} is not a candidate for adoption: ${ns} does not carry cmapi.net/adopt: "true"`,
          rule: "not-labelled", state: "unlabelled" }, cors);
      }
      // #739: a key that the candidate does not lack is held (pipeline.py refuse_held_keys); the stand-in knows the namespace
      // by its recorded missingKeys, which is what the portal offers.
      const lacking = SAMPLES.operations.adoption_candidates.response.body.items.find((i) => i.name === ns)?.missingKeys ?? [];
      const heldKeys = MAPS.flatMap(([kind, map]) => Object.keys(supplied[map]).sort().filter((key) => !lacking.some((m) => m.kind === kind && m.key === key)).map((key) => ({ kind, key })));
      if (heldKeys.length) {
        return problem(res, { ...SAMPLES.problems["adoption-key-held"].response.body, keys: heldKeys,
          detail: `${ns} already has the ${heldKeys.map((h) => `${h.kind} ${h.key}`).join(", ")}: an adoption keeps each key it finds as it is. Leave it out, and change it with a request after the adoption` }, cors);
      }
      if (dry) return ok(adoptionPlanWith(SAMPLES.operations["adoption_adopt:dryRun"].response.body, supplied));
      const sample = SAMPLES.operations.adoption_adopt.response.body;
      const now = new Date().toISOString();
      const requestId = `req-${now.slice(0, 10).replaceAll("-", "")}-8${String(++state.created).padStart(3, "0")}`;
      const request = { ...sample, requestId, clusterId, namespace: ns, justification: body?.justification ?? null, createdAt: now, updatedAt: now,
        events: [{ at: now, by: user.username, event: "plan_needs_approval", note: "", status: "pending_approval" }] };
      state.items = [request, ...state.items];
      state.keys.set(`${user.sub} ${call.key}`, { fingerprint: print, request });
      return ok(request, 202);
    }
    const nsPath = /^\/api\/v1\/clusters\/([^/]+)\/namespaces\/([^/:]+)$/.exec(url.pathname);
    const record = nsPath && state.namespaces.find((r) => r.clusterId === nsPath[1] && r.name === nsPath[2]);
    if (record && req.method === "GET") {
      // router.py get_namespace: the live namespace, its Git and sync, and the etag, also as the ETag header.
      const denied = lacks("objects:read");
      if (denied) return problem(res, denied, cors);
      const environment = state.clusters.find((c) => c.clusterId === record.clusterId)?.environment;
      const view = namespaceViewOf(state.metadataKeys, record, true, environment);
      res.writeHead(200, { ...cors, "content-type": "application/json", etag: `"${view.etag}"` });
      return res.end(JSON.stringify(view));
    }
    // PATCH .../metadata (plugins/metadata, patch_metadata, #930): the namespace PATCH with labels and annotations only, whose
    // request names the metadata plugin. The same handler answers both routes; where they differ, `viaMetadata` says so.
    // core/plugins.py: a plugin that plugins.yaml does not enable has no route (state.plugins, as GET /api/v1/admin/plugins gives it).
    const metadataPlugin = state.plugins.items.find((p) => p.name === "metadata");
    const metaPath = req.method === "PATCH" && metadataPlugin?.enabled ? /^\/api\/v1\/clusters\/([^/]+)\/namespaces\/([^/:]+)\/metadata$/.exec(url.pathname) : null;
    const changed = req.method === "PATCH" ? record ?? (metaPath && state.namespaces.find((r) => r.clusterId === metaPath[1] && r.name === metaPath[2])) : null;
    if (changed) {
      // router.py update_namespace (or metadata's patch_metadata), then pipeline.py _plan_namespace, in their order.
      const viaMetadata = !record;
      const denied = lacks("namespaces:write");
      if (denied) return problem(res, denied, cors);
      if (viaMetadata) {
        // MetadataPatch forbids any other field (models.py RequestBody, extra="forbid"): FastAPI's 422, as main.py words it.
        const extra = Object.keys(body ?? {}).filter((k) => !METADATA_PATCH_FIELDS.includes(k));
        if (extra.length) {
          const errors = extra.map((k) => ({ field: `body.${k}`, message: "Extra inputs are not permitted", code: "extra_forbidden" }));
          return problem(res, { ...SAMPLES.problems["validation-failed"].response.body, detail: `The request is not valid: ${errors.map((e) => `${e.field}: ${e.message}`).join("; ")}`, errors }, cors);
        }
      }
      const dry = url.searchParams.get("dryRun") === "true";
      if (!dry && !call.key) return problem(res, SAMPLES.problems["idempotency-key-required"].response.body, cors);
      const raw = Object.fromEntries(Object.entries(body ?? {}).filter(([, value]) => value !== null));
      // The route is part of the metadata write's fingerprint (_metadata_write), so the same key on the namespace PATCH is another request.
      const print = fingerprint({ ...raw, clusterId: changed.clusterId, namespace: changed.name, ...(viaMetadata ? { route: "metadata:patch" } : {}) });
      const held = dry ? null : state.keys.get(`${user.sub} ${call.key}`);
      if (held) {
        if (held.fingerprint !== print) return problem(res, replayRefused(held), cors);
        if (preconditionMissing(call.ifMatch)) return problem(res, SAMPLES.problems["precondition-required"].response.body, cors);
        return replayed(held);
      }
      const scope = ROLE_ENVIRONMENTS[user.role];
      if (scope && !scope.includes(changed.env)) return problem(res, refuse(403, "environment-forbidden", `Your roles do not cover ${changed.env}`), cors);
      // pipeline.py check_plugin_offered, after the role and before Git is read: an override stops the metadata plugin's writes
      // in an environment, its dry runs too, and not the namespace PATCH, which is the namespaces plugin's.
      if (viaMetadata && metadataPlugin.disabledEnvironments.includes(changed.env)) {
        return problem(res, { ...refuse(422, "plugin-disabled", `The metadata plugin takes no writes in ${changed.env} on the nonprod instance: plugins.yaml disables it there`),
          plugin: "metadata", environment: changed.env }, cors);
      }
      const etag = recordEtag(changed);
      if (preconditionMissing(call.ifMatch)) return problem(res, SAMPLES.problems["precondition-required"].response.body, cors);
      if (call.ifMatch.replace(/^"|"$/g, "") !== etag) return problem(res, { ...SAMPLES.problems["precondition-failed"].response.body, etag }, cors);
      const operatorKeys = MAPS.flatMap(([, map]) => Object.keys(body?.[map] ?? {})
        .filter((key) => state.metadataKeys[map].properties[key]?.["x-cmapi-operator-only"]));
      const environment = state.clusters.find((c) => c.clusterId === changed.clusterId)?.environment;
      if (operatorKeys.length && !permissions.includes(PROTECT_PERMISSION)) {
        return problem(res, refuse(403, "forbidden", `${operatorOnlyReason(environment)} Keys: ${operatorKeys.join(", ")}.`), cors);
      }
      const protection = protectionRefusal(body?.labels, environment);
      if (protection) return problem(res, protection, cors);
      const errors = changeRefusal(state.metadataKeys, changed, body ?? {}, environment);
      if (errors.length) return problem(res, { ...SAMPLES.problems["policy-violation"].response.body, errors }, cors);
      const after = { labels: mergePatch(changed.git.labels, body?.labels), annotations: mergePatch(changed.git.annotations, body?.annotations) };
      if (fingerprint(after) === fingerprint(changed.git)) return problem(res, refuse(422, "no-change", "The request changes nothing"), cors);
      const metadataDiff = metadataDiffOf(changed.git, after);
      // A change of a sensitiveKeys entry adds one approver-platform (x-cmapi-edit sensitive; approvals.py sensitiveKeyChanged).
      const sensitive = MAPS.some(([, map]) => Object.entries(metadataDiff[map]).some(([key, change]) => {
        const prop = state.metadataKeys[map].properties[key];
        if (!prop) return state.metadataKeys[map]["x-cmapi-other-keys"]?.sensitiveKeys?.includes(key);
        return prop["x-cmapi-edit"]?.sensitive && (change.before !== null || !prop["x-cmapi-operator-only"]);
      }));
      // approvals.py _matches and _auto: the reference rule team-metadata covers a request of the metadata plugin whose changed
      // keys are all team keys (allowOther), when no rule added an approver, the plan has no finding (warnings) and, as the
      // metadata plugin is one of CAPACITY_PLUGINS, its capacity check says "fits" on fresh data.
      const teamOnly = MAPS.every(([kind, map]) => Object.keys(metadataDiff[map]).every((key) => keyClass(state.metadataKeys, kind, key) === "team"));
      const fits = state.planUpdate.capacity?.status === "fits" && state.planUpdate.capacity.fresh === true;
      const approval = sensitive ? UNPROTECT_APPROVAL
        : viaMetadata && teamOnly && fits && state.planUpdate.findings.length === 0 ? TEAM_METADATA_APPROVAL : state.planUpdate.approval;
      const path = `clusters/${changed.clusterId}/namespaces/${changed.name}/namespace.yaml`;
      if (dry) return ok({ ...state.planUpdate, etag, changes: { [path]: "changed" }, files: { [path]: yamlOf(changed.name, after) }, approval, metadataDiff, metadata: null,
        capacity: { ...state.planUpdate.capacity, clusterId: changed.clusterId } });
      // core/db/repo.py move(): one open request for each namespace; the 409 names the holder (requestId, lines 172-173).
      if (changed.openRequest) return problem(res, { ...refuse(409, "change-pending", `${changed.openRequest.requestId} holds ${changed.name}`), requestId: changed.openRequest.requestId }, cors);
      const now = new Date().toISOString();
      const requestId = `req-${now.slice(0, 10).replaceAll("-", "")}-6${String(++state.created).padStart(3, "0")}`;
      const pending = approval.slots.length > 0;
      // The request of the route's plugin: the recorded 202 of PATCH .../metadata, or of the namespace PATCH. The metadata
      // route's event note is the requirement's auto, as pipeline.py submit writes it.
      const sample = viaMetadata ? SAMPLES.operations.metadata_patch_metadata.response.body : state.updated;
      const request = requestWith(sample, { requestId, namespace: changed.name, status: pending ? "pending_approval" : "approved", pr: null, mergeSha: null,
        events: [{ at: now, by: user.username, event: pending ? "plan_needs_approval" : "plan_auto_approved", note: viaMetadata ? approval.auto ?? "" : "",
          status: pending ? "pending_approval" : "approved" }] });
      Object.assign(request, { clusterId: changed.clusterId, approval, justification: body?.justification ?? null });
      state.items = [request, ...state.items];
      changed.openRequest = { requestId, status: request.status };
      changed.pending = after;
      state.keys.set(`${user.sub} ${call.key}`, { fingerprint: print, request });
      return ok(request, 202);
    }
    // One namespace's quota and expiry (stories #22, #25): GET .../quota and .../expiration read the row with the namespace's
    // etag (plugins/quotas, get_quota; plugins/expiration/router.py, get_expiration), and PATCH .../quota is a custom size,
    // planned as the namespace's change is (plugins/quotas, patch_quota: the sizes over Git's, on the tier that they equal).
    const subPath = /^\/api\/v1\/clusters\/([^/]+)\/namespaces\/([^/:]+)\/(quota|expiration)$/.exec(url.pathname);
    const sub = subPath?.[3] ?? null;
    if ((nsPath && (req.method === "GET" || req.method === "PATCH")) || (sub && (req.method === "GET" || (sub === "quota" && req.method === "PATCH")))) {
      const [, clusterId, ns] = nsPath ?? subPath;
      const denied = lacks(req.method === "GET" ? "objects:read" : sub === "quota" ? "quotas:write" : "namespaces:write");
      if (denied) return problem(res, denied, cors);
      const ofQuotas = state.quotas.find((r) => r.clusterId === clusterId && r.name === ns);
      const ofExpirations = req.method === "GET" ? state.expirations.find((r) => r.clusterId === clusterId && r.name === ns) : undefined;
      const row = sub === "expiration" ? ofExpirations ?? ofQuotas : ofQuotas ?? ofExpirations;
      if (!row) return problem(res, refuse(404, "object-not-found", `No managed namespace ${ns} on ${clusterId}`), cors);
      const etag = state.etags.get(`${clusterId}/${ns}`) ?? createHash("sha256").update(`${clusterId}/${ns}`).digest("hex").slice(0, 16);
      state.etags.set(`${clusterId}/${ns}`, etag);
      if (req.method === "GET" && sub === "quota") {
        const hard = { "requests.cpu": row.cpu[1], "requests.memory": row.memory[1], pods: row.pods[1] };
        const used = { "requests.cpu": row.cpu[0], "requests.memory": row.memory[0], pods: row.pods[0] };
        res.writeHead(200, { ...cors, "content-type": "application/json", etag: `"${etag}"` });
        return res.end(JSON.stringify({ ...SAMPLES.operations.quotas_get_quota.response.body, clusterId, namespace: ns, env: row.env, tier: row.tier,
          custom: row.tier === "custom", etag, resourceQuota: `${ns}-quota`, resourceQuotas: [{ name: `${ns}-quota`, hard, scoped: false }], hard,
          beyondTier: [], tierHash: row.tierHash ?? null, tierOutdated: row.tierOutdated ?? false, live: { hard, used, fresh: true },
          openRequest: row.openRequest ?? null }));
      }
      if (req.method === "GET" && sub === "expiration") {
        res.writeHead(200, { ...cors, "content-type": "application/json", etag: `"${etag}"` });
        return res.end(JSON.stringify({ ...SAMPLES.operations.expiration_get_expiration.response.body, clusterId, namespace: ns, env: row.env,
          team: row.team ?? null, etag, expiresAt: row.expiresAt ?? null, liveExpiresAt: row.expiresAt ?? null, created: row.created ?? null,
          daysLeft: row.daysLeft ?? null, state: row.state ?? "permanent", graceEnds: row.graceEnds ?? null, lifetimeDays: row.lifetimeDays ?? null,
          notices: [], actions: row.actions ?? [], openRequest: row.openRequest ?? null, today: state.today }));
      }
      if (req.method === "GET") {
        const view = SAMPLES.operations.namespaces_get_namespace.response.body;
        res.writeHead(200, { ...cors, "content-type": "application/json", etag: `"${etag}"` });
        // protectedBy: the entries of protected.labels that the labels in Git match (cmapi/src/cmapi/plugins/namespaces/router.py).
        const protectedBy = state.protection.get(`${clusterId}/${ns}`) ?? [];
        // The team in Git is the row's too, as the live label: the Service accounts card fills its create form from Git (#23).
        const git = view.git && { ...view.git, labels: { ...view.git.labels, "cmapi.net/team": row.team } };
        return res.end(JSON.stringify({ ...view, git, name: ns, clusterId, env: row.env, team: row.team, tier: row.tier, etag, openRequest: row.openRequest ?? null,
          expiresAt: row.expiresAt ?? null, protected: protectedBy.length > 0, protectedBy,
          labels: { ...view.labels, "cmapi.net/cluster-id": clusterId, "cmapi.net/env": row.env, "cmapi.net/team": row.team, "cmapi.net/tier": row.tier } }));
      }
      // router.py update_namespace: the Idempotency-Key and its replay come before the plan, so a retry with its first ETag is
      // the stored request even after Git moved; it still needs If-Match, and `*` is 428 (#495, #595).
      const dry = url.searchParams.get("dryRun") === "true";
      if (!dry && !call.key) return problem(res, SAMPLES.problems["idempotency-key-required"].response.body, cors);
      // The route is part of the API's fingerprint (plugins/quotas, _quota_write), so a key of the quota is not one of the namespace.
      const print = fingerprint({ ...body, clusterId, namespace: ns, ...(sub ? { route: `${sub}:patch` } : {}) });
      const held = dry ? null : state.keys.get(`${user.sub} ${call.key}`);
      if (held) {
        if (held.fingerprint !== print) return problem(res, replayRefused(held), cors);
        if (preconditionMissing(call.ifMatch)) return problem(res, SAMPLES.problems["precondition-required"].response.body, cors);
        return replayed(held);
      }
      // cmapi/src/cmapi/core/pipeline.py: If-Match is required, and it must be the folder's etag now (quotes are taken off).
      if (preconditionMissing(call.ifMatch)) return problem(res, SAMPLES.problems["precondition-required"].response.body, cors);
      if (call.ifMatch.replace(/^"|"$/g, "") !== etag) return problem(res, { ...SAMPLES.problems["precondition-failed"].response.body, etag }, cors);
      // PATCH .../quota sends the custom sizes as `hard`: the namespace's PATCH of `tier: custom` with that quota, for the checks below.
      const asked = sub === "quota" ? { tier: "custom", quota: body?.hard, justification: body?.justification ?? null } : body;
      const tiers = state.tiers.environments[row.env]?.tiers ?? [];
      const named = tiers.find((t) => t.name === asked?.tier);
      if (!asked || (asked.tier !== undefined && !named)) return problem(res, refuse(422, "validation-failed", `${JSON.stringify(asked?.tier)} is not a tier of ${row.env}`), cors);
      const bounds = state.tiers.environments[row.env]?.custom;
      for (const k of ["requests.cpu", "requests.memory"]) {
        const v = asked.quota?.[k];
        if (v === undefined) continue;
        const n = quantity(v), lo = quantity(bounds?.min?.[k]), hi = quantity(bounds?.max?.[k]);
        if (n === null || (lo !== null && n < lo) || (hi !== null && n > hi)) return problem(res, refuse(422, "quota-out-of-bounds", `${k} ${v} is outside ${bounds?.min?.[k]} to ${bounds?.max?.[k]}`), cors);
      }
      const protection = protectionRefusal(asked.labels, state.clusters.find((c) => c.clusterId === clusterId)?.environment);
      if (protection) return problem(res, protection, cors);
      const newCpu = quantity(asked.quota?.["requests.cpu"] ?? named?.quota?.["requests.cpu"]) ?? 0, hardCpu = quantity(row.cpu[1]) ?? 0;
      // A larger CPU quota waits for the platform group (the recorded change); another change needs no approval (the recorded dry run).
      // Removing the protection label is a sensitiveKeys change: one approver-platform (test_protected_366.py, measured).
      const unprotect = asked.labels && PROTECT_KEY in asked.labels && asked.labels[PROTECT_KEY] === null;
      const approval = unprotect ? UNPROTECT_APPROVAL : newCpu > hardCpu ? state.updated.approval : state.planUpdate.approval;
      if (dry) {
        const changes = Object.fromEntries(Object.entries(state.planUpdate.changes).map(([path, what]) => [path.replace(/namespaces\/[^/]+\//, `namespaces/${ns}/`).replaceAll("payments-dev", ns).replace(/^clusters\/[^/]+\//, `clusters/${clusterId}/`), what]));
        // The live usage of the plan (#310): the recorded dry run's, or the test's `usage` (a function of the asked, or an answer).
        const usage = state.usage === undefined ? state.planUpdate.usage ?? null : typeof state.usage === "function" ? state.usage(asked, row) : state.usage;
        return ok({ ...state.planUpdate, etag, changes, approval, capacity: { ...state.planUpdate.capacity, clusterId }, usage });
      }
      // cmapi/src/cmapi/core/db/repo.py: one open request for each namespace.
      if (row.openRequest) return problem(res, refuse(409, "change-pending", `${row.openRequest} holds ${ns}`), cors);
      const now = new Date().toISOString();
      const requestId = `req-${now.slice(0, 10).replaceAll("-", "")}-8${String(++state.created).padStart(3, "0")}`;
      const pending = approval.slots.length > 0;
      const request = requestWith(state.updated, { requestId, namespace: ns, status: pending ? "pending_approval" : "approved", pr: null, mergeSha: null,
        events: [{ at: now, by: user.username, event: pending ? "plan_needs_approval" : "plan_auto_approved", note: "", status: pending ? "pending_approval" : "approved" }] });
      Object.assign(request, { clusterId, approval, justification: asked.justification ?? null });
      state.items = [request, ...state.items];
      state.quotas = state.quotas.map((r) => (r === row ? { ...r, openRequest: requestId } : r));
      state.keys.set(`${user.sub} ${call.key}`, { fingerprint: print, request });
      return ok(request, 202);
    }
    // #23 and #24: a namespace's ServiceAccounts with their grants, the writes of each (plugins/serviceaccounts/router.py and
    // core/access_plan.py: a dry run, then a request with an Idempotency-Key; If-Match on a removal), and a token
    // (plugins/sa_tokens/router.py: no key, no dry run, Cache-Control: no-store). GET /api/v1/admin/plugins says where
    // sa-tokens is off.
    if (url.pathname === "/api/v1/admin/plugins") {
      const denied = lacks("clusters:read");
      if (denied) return problem(res, denied, cors);
      return ok(state.plugins);
    }
    const saPath = /^\/api\/v1\/clusters\/([^/]+)\/namespaces\/([^/:]+)\/serviceaccounts(?:\/([^/]+)(?:\/(grants|scc|tokens)(?:\/([^/]+))?)?)?$/.exec(url.pathname);
    if (saPath) {
      const [, clusterId, ns, sa, what, item] = saPath.map((x) => (x === undefined ? x : decodeURIComponent(x)));
      const row = state.quotas.find((r) => r.clusterId === clusterId && r.name === ns);
      const env = row?.env ?? "dev";
      // core/authz.py require(): the permission, then its environment (403 environment-forbidden outside a role's).
      const needs = (permission) => lacks(permission) ?? (ROLE_ENVIRONMENTS[user.role] && !ROLE_ENVIRONMENTS[user.role].includes(env)
        ? refuse(403, "environment-forbidden", `Your roles grant ${permission} only in ${JSON.stringify(ROLE_ENVIRONMENTS[user.role]).replaceAll('"', "'").replaceAll(",", ", ")}, not ${env}`) : null);
      const permission = what === "tokens" ? "serviceaccounts:token" : req.method === "GET" ? "objects:read" : what ? "grants:write" : "serviceaccounts:write";
      const denied = needs(permission);
      if (denied) return problem(res, denied, cors);
      if (!row) return problem(res, refuse(404, "object-not-found", `${ns} is not managed on ${clusterId}`), cors);
      if (state.saMode === "unreachable") return problem(res, { ...refuse(503, "cluster-unreachable", `Cannot list the ServiceAccounts of ${ns} on ${clusterId}: connection refused`), retryAfter: 30 }, cors);
      if (state.saMode === "error500") return problem(res, refuse(500, "internal-error", "The database did not answer."), cors);
      const where = `${clusterId}/${ns}`;
      const etag = state.etags.get(where) ?? createHash("sha256").update(where).digest("hex").slice(0, 16);
      state.etags.set(where, etag);
      if (!state.serviceAccounts.has(where)) state.serviceAccounts.set(where, serviceAccountsOf(row));
      const items = state.serviceAccounts.get(where).map((s) => ({ ...s, clusterId, namespace: ns, etag }));
      const one = sa ? items.find((s) => s.name === sa) : null;
      if (req.method === "GET" && !sa) return ok({ clusterId, items });
      if (req.method === "GET") return what || !one ? problem(res, refuse(404, "object-not-found", `${sa} is not a ServiceAccount of ${ns} on ${clusterId} or in Git`), cors) : ok(one);

      if (what === "tokens") {
        if (req.method !== "POST") return problem(res, refuse(405, "method-not-allowed", "POST only"), cors);
        const off = state.plugins.items.find((p) => p.name === "sa-tokens");
        if (!off?.enabled || off.disabledEnvironments.includes(env)) return problem(res, refuse(422, "plugin-disabled", `The sa-tokens plugin takes no writes in ${env} on the nonprod instance`), cors);
        if (!one?.managed) return problem(res, refuse(422, "serviceaccount-not-managed", `${sa} is not a ServiceAccount that cmapi manages in ${ns}: the namespace's folder in Git does not declare it`), cors);
        // TokenRequestBody: expirationSeconds 600 to 86400; audiences 1 to 10 distinct, each 1 to 253 visible ASCII characters.
        const seconds = body?.expirationSeconds ?? 3600, audiences = body?.audiences ?? null;
        const invalid = (field, message, code) => problem(res, { ...SAMPLES.problems["validation-failed"].response.body, detail: `The request is not valid: ${field}: ${message}`, errors: [{ field, message, code }] }, cors);
        if (!Number.isInteger(seconds) || seconds < 600 || seconds > 86400) return invalid("body.expirationSeconds", "Input should be between 600 and 86400", "less_than_equal");
        if (audiences !== null) {
          const bad = audiences.findIndex((a) => typeof a !== "string" || a.length < 1 || a.length > 253 || !/^[!-~]+$/.test(a));
          if (bad >= 0) return invalid(`body.audiences.${bad}`, "String should match pattern '^[!-~]+$'", "string_pattern_mismatch");
          if (audiences.length < 1 || audiences.length > 10) return invalid("body.audiences", `List should have at most 10 items after validation, not ${audiences.length}`, "too_long");
          if (new Set(audiences).size !== audiences.length) return invalid("body", "Value error, audiences must be distinct", "value_error");
        }
        if (state.tokenMode === "not-bound") return problem(res, refuse(422, "token-issuer-not-bound", `${ns} on ${clusterId} does not list ${sa} for the token issuer yet (annotation cmapi.net/token-serviceaccounts): the namespace's next change delivers the list`), cors);
        if (state.tokenMode === "unavailable") return problem(res, { ...refuse(503, "token-issuer-unavailable", `${clusterId} refused the token issuer's TokenRequest (HTTP 500)`), retryAfter: 30 }, cors);
        // Not a JWT and not a recorded value: a token that no fixture holds, so a test finds it only where the page put it.
        const token = `standin-token-${randomBytes(18).toString("hex")}`;
        state.tokens.push(token);
        if (state.lose.has(route)) return req.socket.destroy();
        res.writeHead(200, { ...cors, "content-type": "application/json", "cache-control": "no-store" });
        return res.end(JSON.stringify({ clusterId, namespace: ns, serviceAccount: sa, token, expiresAt: new Date(Date.now() + Math.min(seconds, state.tokenCapSeconds ?? seconds) * 1000).toISOString().slice(0, 19) + "Z",
          audiences: audiences ?? ["https://kubernetes.default.svc"] }));
      }

      const dry = url.searchParams.get("dryRun") === "true";
      const removal = req.method === "DELETE";
      const op = removal ? (what === "grants" ? "ungrant" : what === "scc" ? "unscc" : "delete") : (what === "grants" ? "grant" : what === "scc" ? "scc" : "create");
      // plugins/serviceaccounts/router.py _raw: the fingerprint holds the body, the cluster, the namespace, the route and the path.
      const print = fingerprint({ ...(body ?? {}), clusterId, namespace: ns, route: op, ...(sa ? { serviceAccount: sa } : {}), ...(item ? { item } : {}) });
      if (!dry && !call.key) return problem(res, SAMPLES.problems["idempotency-key-required"].response.body, cors);
      const held = dry ? null : state.keys.get(`${user.sub} ${call.key}`);
      if (held) {
        if (held.fingerprint !== print) return problem(res, replayRefused(held), cors);
        if (removal && preconditionMissing(call.ifMatch)) return problem(res, SAMPLES.problems["precondition-required"].response.body, cors);
        return replayed(held);
      }
      if (removal) {
        if (preconditionMissing(call.ifMatch)) return problem(res, SAMPLES.problems["precondition-required"].response.body, cors);
        if (call.ifMatch.replace(/^"|"$/g, "") !== etag) return problem(res, { ...SAMPLES.problems["precondition-failed"].response.body, etag }, cors);
      }
      const base = `clusters/${clusterId}/namespaces/${ns}/`;
      const swap = (text, name) => text.replaceAll("clusters/CRC/", `clusters/${clusterId}/`).replaceAll("payments-dev", ns).replaceAll("CRC", clusterId).replaceAll("payments-deployer", name);
      const pickSample = (op) => SAMPLES.operations[op].response.body;
      let plan, plugin, action = removal ? "remove" : "create";
      if (op === "create") {
        plugin = "serviceaccounts";
        const name = String(body?.name ?? "");
        if (!/^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$/.test(name) || name.length > 253)
          return problem(res, refuse(422, "validation-failed", `'${name}' is not a ServiceAccount name: a DNS-1123 subdomain of at most 253 characters`), cors);
        if (["default", "builder", "deployer"].includes(name)) return problem(res, SAMPLES.problems["reserved-serviceaccount"].response.body, cors);
        const same = items.find((s) => s.name === name);
        if (same?.managed) return problem(res, refuse(409, "serviceaccount-exists", `${name} is already a ServiceAccount of ${ns} in Git`), cors);
        if (same) return problem(res, refuse(409, "serviceaccount-exists-unmanaged", `${name} already exists in ${ns} on ${clusterId} and cmapi does not manage it`), cors);
        // core/metadata.py check(): each required governed key, each by its rule (the instance's GET /api/v1/metadata-keys).
        const errors = [];
        for (const [kind, map] of [["label", "labels"], ["annotation", "annotations"]]) {
          const rules = state.metadataKeys[map];
          for (const key of rules.required ?? []) if (!body?.[map]?.[key]) errors.push({ code: "missing_required_key", key, kind, detail: rules.properties[key]["x-cmapi-rule"] ?? "required" });
          for (const [key, value] of Object.entries(body?.[map] ?? {})) {
            const rule = rules.properties[key];
            if (rule?.pattern && !new RegExp(rule.pattern).test(value)) errors.push({ code: rule["x-cmapi-format"] === "email-in-domains" ? "invalid-team-dl" : "invalid_value", key, kind, detail: rule["x-cmapi-rule"] });
          }
        }
        if (errors.length) return problem(res, { ...SAMPLES.problems["policy-violation"].response.body, errors }, cors);
        const sample = pickSample("serviceaccounts_create_serviceaccount:dryRun");
        const files = Object.fromEntries(Object.entries(sample.files).map(([p, text]) => [swap(p, name), swap(text, name)]));
        const meta = (map) => Object.fromEntries(Object.entries(body?.[map] ?? {}).map(([k, v]) => [k, { source: "request", value: v }]));
        plan = { ...sample, files, changes: Object.fromEntries(Object.entries(sample.changes).map(([p, s]) => [swap(p, name), s])), metadata: { namespace: ns, labels: meta("labels"), annotations: meta("annotations") } };
      } else {
        if (!one?.managed) return problem(res, refuse(404, "object-not-found", `${sa} is not a ServiceAccount that cmapi manages in ${ns} on ${clusterId}`), cors);
        if (op === "grant") {
          plugin = "sa-grants";
          const kind = body?.kind, role = String(body?.name ?? "");
          if (!["ClusterRole", "Role"].includes(kind) || !role || /[/%\s]/.test(role)) return problem(res, refuse(422, "validation-failed", `'${role}' is not a ${kind} name`), cors);
          if (kind === "ClusterRole" && !state.saAllow.clusterRoles.includes(role))
            return problem(res, { ...SAMPLES.problems["policy-violation"].response.body, detail: `ClusterRole ${role} is not on the ${env} allowlist`,
              errors: [{ code: "not_allowlisted", field: "name", detail: `the ClusterRoles a ServiceAccount may get in ${env} are ${JSON.stringify(state.saAllow.clusterRoles).replaceAll('"', "'").replaceAll(",", ", ")}` }] }, cors);
          if (kind === "Role" && !(role in state.saRoles)) return problem(res, { ...SAMPLES.problems["policy-violation"].response.body, detail: `Role ${role} is not on ${clusterId}`, errors: [{ code: "role_not_found", field: "name", detail: `no Role ${role} in ${ns}` }] }, cors);
          if (kind === "Role" && state.saRoles[role].length) return problem(res, { ...SAMPLES.problems["policy-violation"].response.body, detail: `Role ${role} cannot be granted to a ServiceAccount`, errors: state.saRoles[role].map((detail) => ({ code: "role_unsafe", field: "name", detail })) }, cors);
          const had = one.grants.find((g) => g.kind === kind && g.role === role);
          if (had) return problem(res, { ...refuse(409, "grant-exists", `${sa} already has ${kind} ${role} through RoleBinding ${had.name}`), grant: had.name }, cors);
          const sample = pickSample("sa_grants_create_grant:dryRun");
          const binding = kind === "ClusterRole" ? `${sa}-${role}` : `${sa}-role-${role}`;
          plan = { ...sample, approval: role === "admin" && kind === "ClusterRole" ? sample.approval : pickSample("sa_grants_create_grant").approval,
            changes: { [`${base}rolebindings.yaml`]: "added" }, files: { [`${base}rolebindings.yaml`]: swap(sample.files["clusters/CRC/namespaces/payments-dev/rolebindings.yaml"], sa).replace("payments-deployer-admin", binding).replace(`${sa}-admin`, binding).replace("kind: ClusterRole\n  name: admin", `kind: ${kind}\n  name: ${role}`) } };
        } else if (op === "scc") {
          plugin = "scc-grants";
          const scc = String(body?.scc ?? "");
          if (!/^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$/.test(scc)) return problem(res, refuse(422, "validation-failed", `'${scc}' is not an SCC name`), cors);
          if (!state.saAllow.sccs.includes(scc)) return problem(res, { ...SAMPLES.problems["policy-violation"].response.body, detail: `SCC ${scc} is not on the ${env} allowlist`,
            errors: [{ code: "not_allowlisted", field: "scc", detail: `the SCCs a ServiceAccount may get in ${env} are ${JSON.stringify(state.saAllow.sccs).replaceAll('"', "'").replaceAll(",", ", ")}` }] }, cors);
          const had = one.sccs.find((g) => g.scc === scc);
          if (had) return problem(res, { ...refuse(409, "grant-exists", `${sa} already has ClusterRole system:openshift:scc:${scc} through RoleBinding ${had.name}`), grant: had.name }, cors);
          const sample = pickSample("scc_grants_create_scc_grant:dryRun");
          plan = { ...sample, approval: scc === "anyuid" ? sample.approval : pickSample("sa_grants_create_grant").approval, changes: { [`${base}rolebindings.yaml`]: "added" },
            files: { [`${base}rolebindings.yaml`]: `apiVersion: rbac.authorization.k8s.io/v1\nkind: RoleBinding\nmetadata:\n  name: ${sa}-scc-${scc}\n  namespace: ${ns}\nroleRef:\n  apiGroup: rbac.authorization.k8s.io\n  kind: ClusterRole\n  name: system:openshift:scc:${scc}\nsubjects:\n- kind: ServiceAccount\n  name: ${sa}\n  namespace: ${ns}\n` } };
        } else if (op === "delete") {
          plugin = "serviceaccounts";
          const sample = pickSample("serviceaccounts_delete_serviceaccount:dryRun");
          // access_plan.delete_service_account: a binding written by hand that also names it is kept, and said.
          const kept = one.grants.filter((g) => !g.managed).map((g) => ({ source: "cmapi", rule: "binding-kept", path: `${base}rolebindings.yaml`,
            message: `RoleBinding ${g.name} also names ${sa}: cmapi did not write it, and keeps it as Git holds it`, severity: "warning", kyvernoRule: null }));
          plan = { ...sample, findings: kept, changes: { [`${base}namespace.yaml`]: "changed", [`${base}serviceaccounts.yaml`]: "changed", ...(one.grants.some((g) => g.managed) || one.sccs.some((g) => g.managed) ? { [`${base}rolebindings.yaml`]: "changed" } : {}) }, files: {} };
        } else {
          plugin = op === "ungrant" ? "sa-grants" : "scc-grants";
          const found = op === "ungrant" ? one.grants.find((g) => g.name === item && g.managed) : one.sccs.find((g) => g.scc === item && g.managed);
          if (!found) return problem(res, refuse(404, "object-not-found", `${item} is not a grant that cmapi made for ${sa} in ${ns}`), cors);
          const sample = pickSample(op === "ungrant" ? "sa_grants_delete_grant:dryRun" : "scc_grants_delete_scc_grant:dryRun");
          plan = { ...sample, changes: { [`${base}rolebindings.yaml`]: "changed" }, files: {} };
        }
      }
      if (dry) return ok({ ...plan, etag, capacity: { ...plan.capacity, source: plugin } });
      // core/db/repo.py: one open request for each namespace.
      if (row.openRequest) return problem(res, refuse(409, "change-pending", `${row.openRequest} holds ${ns}`), cors);
      const now = new Date().toISOString();
      const requestId = `req-${now.slice(0, 10).replaceAll("-", "")}-9${String(++state.created).padStart(3, "0")}`;
      const pending = plan.approval.slots.length > 0;
      const request = requestWith(SAMPLES.operations.serviceaccounts_create_serviceaccount.response.body, { requestId, namespace: ns, status: pending ? "pending_approval" : "approved", pr: null, mergeSha: null,
        events: [{ at: now, by: user.username, event: pending ? "plan_needs_approval" : "plan_auto_approved", note: "", status: pending ? "pending_approval" : "approved" }] });
      Object.assign(request, { clusterId, env, plugin, action, approval: { ...plan.approval, remaining: plan.approval.slots.map((s) => ({ group: s.group, needed: s.count })) }, justification: body?.justification ?? null });
      state.items = [request, ...state.items];
      state.quotas = state.quotas.map((r) => (r === row ? { ...r, openRequest: requestId } : r));
      state.keys.set(`${user.sub} ${call.key}`, { fingerprint: print, request });
      return ok(request, 202);
    }
    if (url.pathname === "/api/v1/admin/prune:confirm" && req.method === "POST") {
      // cmapi/src/cmapi/routers/admin.py prune_confirm: a delete in awaiting_prune or sync_failed, then operations:run in its environment.
      const denied = lacks("operations:run");
      if (denied) return problem(res, denied, cors);
      const r = state.items.find((x) => ["awaiting_prune", "sync_failed"].includes(x.status) && x.action === "delete" && x.namespace === body?.namespace
        && (!body?.clusterId || x.clusterId === body.clusterId));
      if (!r) return problem(res, refuse(409, "nothing-to-prune", `No delete of ${body?.namespace} is awaiting a prune`), cors);
      const forbiddenHere = envDenied("operations:run", r.env);
      if (forbiddenHere) return problem(res, forbiddenHere, cors);
      const now = new Date().toISOString();
      return ok(replace(r, { updatedAt: now, events: [...r.events, { at: now, by: user.username, event: "prune_confirm", note: "operator confirmed the prune", status: r.status }] }));
    }
    if (nsPath && req.method === "DELETE") {
      // cmapi/src/cmapi/plugins/namespaces/router.py delete_namespace: the key and its replay, If-Match (428, 412), a protected
      // namespace (422, the dry run too), then the lock (409 change-pending, never the dry run).
      const [, clusterId, ns] = nsPath;
      const denied = lacks("namespaces:write");
      if (denied) return problem(res, denied, cors);
      const row = state.quotas.find((r) => r.clusterId === clusterId && r.name === ns);
      if (!row) return problem(res, refuse(404, "object-not-found", `No managed namespace ${ns} on ${clusterId}`), cors);
      const forbiddenHere = envDenied("namespaces:write", row.env);
      if (forbiddenHere) return problem(res, forbiddenHere, cors);
      const etag = state.etags.get(`${clusterId}/${ns}`) ?? createHash("sha256").update(`${clusterId}/${ns}`).digest("hex").slice(0, 16);
      state.etags.set(`${clusterId}/${ns}`, etag);
      const dry = url.searchParams.get("dryRun") === "true";
      if (!dry && !call.key) return problem(res, SAMPLES.problems["idempotency-key-required"].response.body, cors);
      const print = fingerprint({ delete: true, clusterId, namespace: ns });
      const held = dry ? null : state.keys.get(`${user.sub} ${call.key}`);
      if (held) {
        if (held.fingerprint !== print) return problem(res, replayRefused(held), cors);
        return replayed(held);
      }
      if (preconditionMissing(call.ifMatch)) return problem(res, SAMPLES.problems["precondition-required"].response.body, cors);
      if (call.ifMatch.replace(/^"|"$/g, "") !== etag) return problem(res, { ...SAMPLES.problems["precondition-failed"].response.body, etag }, cors);
      if ((state.protection.get(`${clusterId}/${ns}`) ?? []).length) return problem(res, refuse(422, "namespace-protected", "Protected namespaces cannot be deleted"), cors);
      const changes = Object.fromEntries(Object.entries(state.deletePlan.changes).map(([path, what]) => [path.replaceAll("search-dev", ns).replace(/^clusters\/[^/]+\//, `clusters/${clusterId}/`), what]));
      if (dry) return ok({ ...state.deletePlan, etag, changes });
      if (row.openRequest) return problem(res, { ...refuse(409, "change-pending", `${row.openRequest} holds ${ns}`), requestId: row.openRequest }, cors);
      const now = new Date().toISOString();
      const requestId = `req-${now.slice(0, 10).replaceAll("-", "")}-9${String(++state.created).padStart(3, "0")}`;
      const request = requestWith(state.deleted, { requestId, namespace: ns, status: "pending_approval", pr: null, mergeSha: null,
        events: [{ at: now, by: user.username, event: "plan_needs_approval", note: "waiting for [('approver-platform', 1)]", status: "pending_approval" }] });
      Object.assign(request, { clusterId, env: row.env, files: changes });
      state.items = [request, ...state.items];
      state.quotas = state.quotas.map((r) => (r === row ? { ...r, openRequest: requestId } : r));
      state.keys.set(`${user.sub} ${call.key}`, { fingerprint: print, request });
      return ok(request, 202);
    }
    if (url.pathname === "/api/v1/admin/kpi") {
      const denied = lacks("reports:read");
      if (denied) return problem(res, denied, cors);
      return ok(state.kpi);
    }
    if (quotasRoundRoute({ req, url, body, call, user, permissions, scope: ROLE_ENVIRONMENTS[user.role], state, SAMPLES, ok, problem: (b) => problem(res, b, cors), refuse,
      preconditionMissing, replayRefused, replayed, fingerprint, requestWith })) return;
    if (await adminRoute({ url, req, user, payload: body, call, state, permissions, environments: ROLE_ENVIRONMENTS[user.role], refuse, lacks,
      ok: (value, status) => { ok(value, status); return true; }, fail: (p) => { problem(res, p, cors); return true; } })) return;
    return problem(res, { type: "https://cmapi.ephico2real.com/problems/not-found", title: "not-found", status: 404, code: "not-found", detail: "No such route." }, cors);
  };
  return { handle, state };
}

export async function startApi(options) {
  const { handle, state } = apiHandler(options);
  const server = createServer(handle);
  const port = await listen(server);
  return { url: `http://127.0.0.1:${port}`, state, close: () => server.close() };
}

const TYPES = { ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".json": "application/json", ".css": "text/css", ".svg": "image/svg+xml", ".woff2": "font/woff2" };

/** A strict static server for a built portal. `config` gives config.json, or null for a deployment that has none. */
export async function servePortal(dir, config) {
  const server = createServer((req, res) => {
    const path = normalize(decodeURIComponent(new URL(req.url, "http://x").pathname)).replace(/^(\.\.[/\\])+/, "");
    if (path === "/config.json") {
      const body = config();
      res.writeHead(body === null ? 404 : 200, { "content-type": "application/json" });
      return res.end(body === null ? "" : typeof body === "string" ? body : JSON.stringify(body));
    }
    try {
      const body = readFileSync(join(dir, path));
      res.writeHead(200, { "content-type": TYPES[extname(path)] || "application/octet-stream" });
      res.end(body);
    } catch {
      res.writeHead(404);
      res.end();
    }
  });
  const port = await listen(server);
  const origin = `http://127.0.0.1:${port}`;
  return { origin, page: `${origin}/index.html`, close: () => server.close() };
}
