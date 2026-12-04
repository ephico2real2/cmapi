#!/usr/bin/env node
// The actions on a request (#150) and the event labels (#840), with no browser: which action each person is offered on each
// request, the reason of each other one in the API's words, and that those words are still the service's. Node runs the
// TypeScript sources as they are (type stripping); the hook below lets their extensionless imports (as Vite resolves them) load.
// CHECK=<start of a name> runs only those checks, as tests/api/mutants.mjs asks.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

registerHooks({
  resolve(specifier, context, next) {
    try {
      return next(specifier, context);
    } catch (error) {
      if (specifier.startsWith(".") && !/\.[cm]?[jt]sx?$/.test(specifier)) return next(`${specifier}.ts`, context);
      throw error;
    }
  }
});
const { ACTIONS, cancelMark, deliveryOf, forbiddenText, offerOf, offersOf, stepOf } = await import("../../src/portal/actions.ts");
const { PERMISSION } = await import("../../src/api/permissions.generated.ts");
const { eventView } = await import("../../src/portal/eventView.ts");
const { EVENT_LABELS } = await import("../../src/portal/eventLabels.generated.ts");
const { SAMPLES } = await import("./standin.mjs");

const repo = fileURLToPath(new URL("../../..", import.meta.url));
const ME = SAMPLES.operations.core_me.response.body;
const SYNCED = SAMPLES.operations.requests_get_request.response.body;

/** A person as GET /api/v1/me answers for them: one role, its permissions, and where it holds them. */
const person = (username, role, permissions, environments = "all") => ({ ...ME, username, roles: [role],
  identity: { ...ME.identity, username, sub: `sub-${username}` },
  access: { permissions, roles: [{ role, permissions, environments }] },
  operator: permissions.includes("namespaces:protect"), operatorEnvironments: permissions.includes("namespaces:protect") ? environments : [] });
const OPERATOR = ["requests:read", "requests:cancel", "requests:retry", "operations:run", "namespaces:write", "namespaces:protect", "clusters:read"];
const ola = person("ola", "cmapi-requester", ME.access.permissions);
const ops = person("platform-operator", "cmapi-operator", OPERATOR);
const rndOps = person("rnd.operator", "cmapi-operator-rnd", OPERATOR, ["rnd"]);
const vic = person("vic", "cmapi-viewer", ["requests:read"]);

/** The recorded request (ola's, in dev), in another state with other events. */
const request = (status, events = ["plan_needs_approval"], fields = {}) => ({ ...SYNCED, status, events: events.map((event) => ({ at: SYNCED.createdAt, by: "ola", event, note: "", status })), ...fields });
const offered = (r, me) => offersOf(r, me).filter((o) => o.offered).map((o) => o.key);
const why = (key, r, me) => offerOf(key, r, me).why;
/** A merged delete waiting for its prune, its prune_pending written as the worker writes it for the cluster's mode (jobs/watch_sync.py ACTOR). */
const awaitingPrune = (actor = "cmapi-deliverer") => request("awaiting_prune", ["merged"], { action: "delete",
  events: [{ at: SYNCED.createdAt, by: "cmapi-bot", event: "merged", note: "", status: "merged" }, { at: SYNCED.createdAt, by: actor, event: "prune_pending", note: "", status: "awaiting_prune" }] });

const checks = [];
const check = (name, run) => checks.push([name, run]);

check("150-O each person is offered only what the API would take from them, in each state", () => {
  assert.deepEqual(offered(request("pending_approval"), ola), ["cancel"], "the requester cancels her own pending request");
  assert.deepEqual(offered(request("pending_approval"), ops), ["cancel"], "an operator cancels anyone's");
  assert.deepEqual(offered(request("pending_approval"), vic), [], "a viewer is offered nothing");
  assert.deepEqual(offered(request("failed"), ops), ["retry"]);
  assert.deepEqual(offered(request("merge_failed"), ops), ["retry"]);
  assert.deepEqual(offered(request("sync_failed", ["merged", "sync_timeout"]), ops), ["retry", "revert"], "a merged sync_failed request is retried or reverted");
  assert.deepEqual(offered(request("sync_failed", ["apply_started", "sync_timeout"], { mergeSha: null }), ops), ["retry"], "never merged: no revert");
  assert.deepEqual(offered(awaitingPrune(), ops), ["prune"]);
  assert.deepEqual(offered(request("synced"), ops), [], "a finished request has no action");
  assert.deepEqual(offered(request("failed"), ola), [], "requests:retry is the operator's");
});

check("150-C Cancel follows the open PR's delivery marks (#858)", () => {
  assert.equal(cancelMark([{ event: "pr_opened" }, { event: "apply_started" }]), "apply_started");
  assert.equal(cancelMark([{ event: "pr_opened" }, { event: "merge_started" }]), "merge_started");
  assert.equal(cancelMark([{ event: "pr_opened" }, { event: "merge_started" }, { event: "pr_opened" }]), null, "a mark of an earlier PR says nothing of the open one");
  const applying = request("pr_open", ["pr_opened", "apply_started"]);
  assert.equal(why("cancel", applying, ola), `409 invalid-transition: "${SYNCED.requestId}: an apply has started, so the cluster may be ahead of main; it can no longer be cancelled".`);
  const merging = request("pr_open", ["pr_opened", "merge_started"]);
  assert.equal(why("cancel", merging, ola), `409 invalid-transition: "${SYNCED.requestId}: its merge was sent to the Git host, so main may hold the change; it can no longer be cancelled".`);
  assert.deepEqual(offered(request("pr_open", ["pr_opened", "merge_started", "pr_failed", "retry", "pr_opened"]), ola), ["cancel"]);
});

check("150-W each action that is not offered says why, in the API's words and order", () => {
  const pending = request("pending_approval");
  assert.equal(why("retry", pending, ola), "needs requests:retry in dev. The API answers 403 forbidden: \"Missing permission requests:retry: no role in your token grants it (roles: ['cmapi-requester'])\".");
  assert.equal(why("prune", pending, ola), "only for a delete.");
  const others = request("pending_approval", undefined, { requester: { ...SYNCED.requester, requester: { ...SYNCED.requester.requester, username: "amy" } } });
  assert.equal(why("cancel", others, ola), "only the requester (amy) or an operator. The API answers 403 forbidden: \"Only the requester or an operator can cancel\".");
  assert.equal(why("cancel", request("merged"), ola), "only before an apply or a merge starts: pending_approval, approved or pr_open. This request is merged.");
  assert.equal(why("retry", request("synced"), ops), "only a failed, merge_failed or sync_failed request. This one is synced.");
  assert.equal(why("revert", request("failed"), ops), "only a sync_failed request. This one is failed.");
  assert.equal(why("revert", request("sync_failed", ["sync_timeout"], { mergeSha: null }), ops), `409 invalid-transition: "${SYNCED.requestId} was never merged: there is nothing in Git to revert; :retry applies it again".`);
  assert.match(why("revert", request("sync_failed", ["sync_timeout"], { plugin: "adoption" }), ops), /is an adoption: it is never reverted/);
  // A role limited to rnd holds the permission elsewhere: 403 environment-forbidden, with the environments it covers.
  assert.equal(why("retry", request("failed"), rndOps), "needs requests:retry in dev. The API answers 403 environment-forbidden: \"Your roles grant requests:retry only in ['rnd'], not dev\".");
  assert.deepEqual(offered(request("failed", undefined, { env: "rnd" }), rndOps), ["retry"]);
});

check("150-P Confirm prune only on a cluster in apply delivery (D2), read from the request's prune_pending; Argo CD and GitOps confirm it themselves", () => {
  const prune = awaitingPrune();
  assert.deepEqual(deliveryOf(prune.events), { mode: "apply" });
  assert.equal(offerOf("prune", prune, ops).offered, true);
  assert.match(why("prune", awaitingPrune("argocd"), ops), /^CRC delivers through Argo CD, so the prune is confirmed in Argo CD \(Prune=confirm\)/);
  assert.match(why("prune", awaitingPrune("gitops"), ops), /^CRC delivers through GitOps, so the deliverer removes the namespace/);
  assert.match(why("prune", awaitingPrune("worker"), ops), /^the delivery of CRC is not known here: its prune_pending event was written by worker/);
  assert.match(why("prune", request("awaiting_prune", ["merged"], { action: "delete" }), ops), /the request has no prune_pending event/);
  assert.equal(stepOf("prune", prune, ops).typeToConfirm, prune.namespace, "D4: the name is typed on Confirm prune");
  for (const key of ["cancel", "retry", "revert"]) assert.equal(stepOf(key, request("sync_failed"), ops).typeToConfirm, null, `D4: no typed name on ${key}`);
});

check("150-F the 403 texts are the service's (authz.py RolePolicy.require)", () => {
  assert.equal(forbiddenText(vic, "requests:cancel", "dev"), "403 forbidden: \"Missing permission requests:cancel: no role in your token grants it (roles: ['cmapi-viewer'])\"");
  const two = { ...vic, roles: ["cmapi-viewer", "cmapi-approver"] };
  assert.match(forbiddenText(two, "requests:cancel", "dev"), /\(roles: \['cmapi-approver', 'cmapi-viewer'\]\)/, "sorted, as Python's sorted() writes them");
  assert.match(forbiddenText({ ...vic, roles: [] }, "requests:cancel", "dev"), /\(roles: none\)/);
});

check("150-S every refusal the portal quotes is still in the service's source", () => {
  // The service writes its details in f-strings split over lines: joining adjacent string literals gives the sentence back.
  const source = ["routers/requests.py", "routers/admin.py", "core/lifecycle.py", "core/authz.py", "core/approvals.py"]
    .map((file) => readFileSync(join(repo, "cmapi", "src", "cmapi", file), "utf8")).join("\n").replace(/"\s*\n\s*f?"/g, "");
  // The actor of prune_pending names the cluster's delivery mode (jobs/watch_sync.py); deliveryOf reads it.
  const watch = readFileSync(join(repo, "cmapi", "src", "cmapi", "jobs", "watch_sync.py"), "utf8");
  assert.ok(watch.includes('ACTOR = {"apply": "cmapi-deliverer", "argocd": "argocd", "gitops": "gitops"}'), "the worker's actor of each delivery mode");
  assert.ok(watch.includes("repo.move(row, E.PRUNE_PENDING, ACTOR[mode], note)"), "prune_pending is written by the mode's actor");
  for (const text of ["an apply has started, so the cluster may be ahead of main; it can no longer be cancelled",
    "its merge was sent to the Git host, so main may hold the change; it can no longer be cancelled", "Only the requester or an operator can cancel",
    "was never merged: there is nothing in Git to revert; :retry applies it again",
    "is an adoption: it is never reverted, because a revert would prune objects that existed before cmapi; :retry it once the cause is removed",
    "is not allowed in state", "No delete of {body.namespace} is awaiting a prune", "Protected namespaces cannot be deleted",
    "Your roles grant {permission} only in ", "Missing permission {permission}: no role in your token grants it ", "(roles: {sorted(who.roles) or 'none'})",
    "A revert of {request_id} is already queued"]) {
    assert.ok(source.includes(text), `the service no longer says: ${text}`);
  }
});

check("150-K the permission of each action is the contract's (permissions.generated.ts), not a text typed in the portal", () => {
  const ROUTES = { cancel: "POST /api/v1/requests/{request_id}:cancel", retry: "POST /api/v1/requests/{request_id}:retry",
    revert: "POST /api/v1/requests/{request_id}:revert", prune: "POST /api/v1/admin/prune:confirm" };
  for (const [key, route] of Object.entries(ROUTES)) assert.equal(ACTIONS[key].permission, PERMISSION[route], `${key}: the permission of ${route}`);
  // A permission written as text keeps its old value when the API's changes: each one is read from the generated table.
  const portal = join(repo, "cmapi-portal-ui", "src", "portal");
  const typed = /["'`](?:requests|operations|namespaces):[a-z]+(?=["'` ])/g;
  // The words of a sentence may name a permission that another rule of the API holds: the operator's (authz.py is_operator).
  const SAID = new Set(["namespaces:protect"]);
  for (const file of ["actions.ts", "DeleteNamespace.tsx"]) {
    const code = readFileSync(join(portal, file), "utf8").split("\n").filter((line) => !/^\s*(\/\/|\*|\/\*)/.test(line)).join("\n");
    const found = [...new Set((code.match(typed) ?? []).map((m) => m.slice(1)))].filter((p) => !SAID.has(p));
    assert.deepEqual(found, [], `${file} types a permission that permissions.generated.ts holds`);
  }
});

check("840-L each event shows its label, and its name under it; a name with no label says so", () => {
  assert.deepEqual(eventView("rebuilt"), { label: "Rebuilt after a restore", raw: "event rebuilt" });
  assert.deepEqual(eventView("plan_needs_approval"), { label: "Waiting for approval", raw: "event plan_needs_approval" });
  assert.deepEqual(eventView("made_up"), { label: "made_up", raw: "event made_up · no label yet" });
  assert.equal(EVENT_LABELS.length, new Set(EVENT_LABELS.map((e) => e.name)).size, "each name once");
  for (const e of SYNCED.events) assert.notEqual(eventView(e.event).label, e.event, `${e.event} has a label`);
});

let ran = 0;
for (const [name, run] of checks) {
  if (process.env.CHECK && !name.startsWith(process.env.CHECK)) continue;
  try {
    await run();
  } catch (error) {
    console.error(`not ok - ${name}`);
    throw error;
  }
  ran++;
  console.log(`ok - ${name}`);
}
console.log(`${ran} checks passed`);
