// The actions on one request (#150): Cancel, Retry, Revert and Confirm prune. Which are offered to the person signed in, and
// why each other one is not, in the words the API answers with. The words and the order of the checks are the mockup's
// (mockups/portal/Main.dc.html: ACT_DEFS, cancelMark, offerOf, actPanel), and the mockup follows the service:
//   - the route's permission in the request's environment: authz.py RolePolicy.require (403 forbidden or environment-forbidden);
//   - :cancel's delivery marks of the open PR (routers/requests.py cancel, repo.py delivery_mark; #858);
//   - :cancel's requester-or-operator rule and each action's states (core/lifecycle.py transition and _T);
//   - :revert's adoption and never-merged refusals (routers/requests.py revert);
//   - the prune confirmation of apply delivery only (routers/admin.py prune_confirm; the owner's D2 of 2026-12-02), the delivery of
//     the request's own cluster read from its prune_pending event (jobs/watch_sync.py).
// Nothing here is an authority: the API checks every call again, and the dialog shows its answer. tests/api/direct.test.mjs
// holds each quoted refusal to the service's source, so a change of the API's words fails a test here.
import type { ChangeRequest, Me, RequestEvent } from "../api/hooks";
import { PERMISSION } from "../api/permissions.generated";
import { grantsIn, operatorIn } from "./access";

export type ActionKey = "cancel" | "retry" | "revert" | "prune";

/**
 * The label, the route's permission and the states of each action (core/lifecycle.py: the transitions of cancel, retry and
 * revert). The permission is the contract's (x-cmapi-permission, src/api/permissions.generated.ts), so a route whose
 * permission changes in the API changes here with the generated file.
 */
export const ACTIONS: Record<ActionKey, { label: string; permission: string; states: readonly ChangeRequest["status"][] }> = {
  cancel: { label: "Cancel", permission: PERMISSION["POST /api/v1/requests/{request_id}:cancel"], states: ["pending_approval", "approved", "pr_open"] },
  retry: { label: "Retry", permission: PERMISSION["POST /api/v1/requests/{request_id}:retry"], states: ["failed", "merge_failed", "sync_failed"] },
  revert: { label: "Revert", permission: PERMISSION["POST /api/v1/requests/{request_id}:revert"], states: ["sync_failed"] },
  prune: { label: "Confirm prune", permission: PERMISSION["POST /api/v1/admin/prune:confirm"], states: ["awaiting_prune"] }
};
export const ACTION_KEYS: readonly ActionKey[] = ["cancel", "retry", "revert", "prune"];

/** How the request's cluster delivers (docs/02, "Delivery modes"), or `unknown` with why it could not be told. */
export type Delivery = { mode: "argocd" | "gitops" | "apply" } | { mode: "unknown"; why: string };

/**
 * The worker writes a delete's prune_pending event as the actor of its cluster's delivery mode (jobs/watch_sync.py: ACTOR, and
 * `repo.move(row, E.PRUNE_PENDING, ACTOR[mode], note)`), and the mode is the cluster's own: clusters.yaml `delivery`, else the
 * instance's (jobs/delivery.py mode_of). So the request itself says who confirms its prune; no other answer of the API names a
 * cluster's mode.
 */
const MODE_OF_ACTOR: Record<string, "apply" | "argocd" | "gitops"> = { "cmapi-deliverer": "apply", argocd: "argocd", gitops: "gitops" };

export function deliveryOf(events: readonly Pick<RequestEvent, "event" | "by">[]): Delivery {
  const pending = events.filter((e) => e.event === "prune_pending").at(-1);
  if (!pending) return { mode: "unknown", why: "the request has no prune_pending event" };
  const mode = MODE_OF_ACTOR[pending.by];
  return mode ? { mode } : { mode: "unknown", why: `its prune_pending event was written by ${pending.by}, which names no delivery mode` };
}

/** One action as the person is offered it: offered, or not with the reason. */
export interface Offer {
  key: ActionKey;
  label: string;
  offered: boolean;
  why: string;
}

/** A Python list of text as the service writes one into a detail (repr of a sorted list): ['a', 'b']. */
const pyList = (items: readonly string[]): string => `[${items.map((x) => `'${x}'`).join(", ")}]`;

/**
 * The service's 403 for a permission the caller does not hold in the environment (authz.py RolePolicy.require): environment-forbidden
 * when a role grants it in other environments, forbidden when none does.
 */
export function forbiddenText(me: Me, permission: string, env: string): string {
  const where = new Set<string>();
  let anywhere = false;
  for (const role of me.access.roles) {
    if (!role.permissions.includes(permission)) continue;
    anywhere = true;
    if (role.environments !== "all") role.environments.forEach((e) => where.add(e));
  }
  if (anywhere) return `403 environment-forbidden: "Your roles grant ${permission} only in ${pyList([...where].sort())}, not ${env}"`;
  const roles = [...me.roles].sort();
  return `403 forbidden: "Missing permission ${permission}: no role in your token grants it (roles: ${roles.length ? pyList(roles) : "none"})"`;
}

/**
 * The event that ends a pr_open request's cancel, or null: any apply_started, or a merge_started of the pull request that is open
 * now, which is one written after the last pr_opened (routers/requests.py cancel, repo.py delivery_mark; #858). Events are oldest first.
 */
export function cancelMark(events: readonly Pick<RequestEvent, "event">[]): "apply_started" | "merge_started" | null {
  const names = events.map((e) => e.event);
  if (names.includes("apply_started")) return "apply_started";
  return names.lastIndexOf("merge_started") > names.lastIndexOf("pr_opened") ? "merge_started" : null;
}

/** The detail of :cancel's 409 after a mark (routers/requests.py cancel). */
export function cancelConflict(id: string, mark: "apply_started" | "merge_started"): string {
  return `${id}${mark === "apply_started" ? ": an apply has started, so the cluster may be ahead of main" : ": its merge was sent to the Git host, so main may hold the change"}; it can no longer be cancelled`;
}

const STATE_WHY: Record<ActionKey, (status: string) => string> = {
  cancel: (s) => `only before an apply or a merge starts: pending_approval, approved or pr_open. This request is ${s}.`,
  retry: (s) => `only a failed, merge_failed or sync_failed request. This one is ${s}.`,
  revert: (s) => `only a sync_failed request. This one is ${s}.`,
  prune: (s) => `only a delete awaiting its prune. This one is ${s}.`
};

/** Why Confirm prune is not offered on an instance that does not deliver by apply (D2: Argo CD or the deliverer confirms it). */
function pruneElsewhere(cluster: string, delivery: Delivery): string {
  if (delivery.mode === "unknown") return `the delivery of ${cluster} is not known here: ${delivery.why}. POST /admin/prune:confirm is the confirmation only in apply delivery.`;
  if (delivery.mode === "argocd") return `${cluster} delivers through Argo CD, so the prune is confirmed in Argo CD (Prune=confirm) and cmapi reads the result. POST /admin/prune:confirm is the confirmation only in apply delivery.`;
  return `${cluster} delivers through GitOps, so the deliverer removes the namespace and cmapi reads that it is gone. POST /admin/prune:confirm is the confirmation only in apply delivery.`;
}

/** Whether the person is offered one action on the request, and why not; the checks run in the API's order. */
export function offerOf(key: ActionKey, r: ChangeRequest, me: Me): Offer {
  const { label, permission, states } = ACTIONS[key];
  const no = (why: string): Offer => ({ key, label, offered: false, why });
  const requester = r.requester.requester.username;
  if (key === "prune" && r.action !== "delete") return no("only for a delete.");
  if (!grantsIn(me.access, permission, r.env)) return no(`needs ${permission} in ${r.env}. The API answers ${forbiddenText(me, permission, r.env)}.`);
  const mark = key === "cancel" && r.status === "pr_open" ? cancelMark(r.events) : null;
  if (mark) return no(`409 invalid-transition: "${cancelConflict(r.requestId, mark)}".`);
  if (key === "cancel" && requester !== me.username && !operatorIn(me, r.env)) {
    return no(`only the requester (${requester}) or an operator. The API answers 403 forbidden: "Only the requester or an operator can cancel".`);
  }
  if (!states.includes(r.status)) return no(STATE_WHY[key](r.status));
  if (key === "revert" && r.plugin === "adoption") {
    return no(`409 invalid-transition: "${r.requestId} is an adoption: it is never reverted, because a revert would prune objects that existed before cmapi; :retry it once the cause is removed".`);
  }
  if (key === "revert" && !r.mergeSha) return no(`409 invalid-transition: "${r.requestId} was never merged: there is nothing in Git to revert; :retry applies it again".`);
  if (key === "prune") {
    const delivery = deliveryOf(r.events);
    if (delivery.mode !== "apply") return no(pruneElsewhere(r.clusterId, delivery));
  }
  const why: Record<ActionKey, string> = {
    cancel: requester === me.username ? "your request" : "as an operator",
    retry: `${ACTIONS.retry.permission} in ${r.env}`,
    revert: "opens a request that restores the folder",
    prune: "apply delivery: this call is the confirmation"
  };
  return { key, label, offered: true, why: why[key] };
}

/** Every action on the request, in the mockup's order. */
export const offersOf = (r: ChangeRequest, me: Me): Offer[] => ACTION_KEYS.map((key) => offerOf(key, r, me));

/** The confirmation step of one action: the mockup's actPanel() words, with the request's own values. */
export interface Step {
  title: string;
  lede: string;
  rows: { k: string; v: string }[];
  confirmLabel: string;
  keepLabel: string;
  danger: boolean;
  /** Confirm prune only (D4): the namespace's name must be typed before the call can be sent. */
  typeToConfirm: string | null;
}

export function stepOf(key: ActionKey, r: ChangeRequest, me: Me): Step {
  const id = r.requestId;
  const pr = r.pr ? `#${r.pr.number}` : "—";
  const call = (route: string) => ({ k: "Call", v: route });
  if (key === "cancel") {
    const mine = r.requester.requester.username === me.username;
    return {
      title: `Cancel ${id}?`, confirmLabel: "Cancel request", keepLabel: "Keep request", danger: false, typeToConfirm: null,
      lede: `This withdraws the request. ${r.status === "pr_open" ? `Its pull request ${pr} is closed and its branch deleted. ` : "Nothing is in Git yet, so nothing there changes. "}The namespace's lock and any capacity hold are released at once. A cancelled request cannot be resumed: to make the change later, ask for it again.`,
      rows: [call(`POST /api/v1/requests/${id}:cancel`), { k: "Permission", v: `${ACTIONS.cancel.permission} in ${r.env}${mine ? ", as the requester" : ", as an operator (namespaces:protect)"}` }]
    };
  }
  if (key === "retry") {
    // What :retry queues from each state (routers/requests.py retry).
    const what = r.status === "failed" ? "Pushes the branch and opens the pull request again. It takes the namespace's lock and its capacity hold again: 409 change-pending if another request holds the namespace now, 422 capacity-exceeded if the cluster can no longer take it."
      : r.status === "merge_failed" ? "Merges again, pinned to the head that was applied. It never rolls back."
      : r.action === "delete" ? "Looks for the pruned namespace again. It confirms nothing by itself."
      : r.mergeSha ? "Watches the sync again. Use it once the cause is fixed: nothing in Git changes, and the request keeps the namespace's lock."
      : "Applies the pull request's head again.";
    return { title: `Retry ${id}?`, confirmLabel: "Retry", keepLabel: "Not now", danger: false, typeToConfirm: null, lede: what,
      rows: [call(`POST /api/v1/requests/${id}:retry`), { k: "Permission", v: `${ACTIONS.retry.permission} in ${r.env}` }] };
  }
  if (key === "revert") {
    return {
      title: `Revert ${id}?`, confirmLabel: "Revert request", keepLabel: "Keep request", danger: false, typeToConfirm: null,
      lede: `This marks ${id} reverted and opens a new request that restores clusters/${r.clusterId}/namespaces/${r.namespace}/ as it was before the plan, through the same approval rules. You are the submitter of that new request, so where self-approval is off you cannot approve it. Nothing changes on the cluster until the new request is approved, merged and synced.`,
      rows: [call(`POST /api/v1/requests/${id}:revert`), { k: "Permission", v: `${ACTIONS.revert.permission} in ${r.env}` }, { k: "The new request", v: "opened by the worker; the event revert_opened names it" }]
    };
  }
  return {
    title: `Confirm the prune of ${r.namespace}?`, confirmLabel: "Confirm prune", keepLabel: "Not now", danger: true, typeToConfirm: r.namespace,
    lede: `This lets cmapi delete ${r.namespace} from ${r.clusterId}, with every object and PersistentVolumeClaim in it. In apply delivery this call is the confirmation: the worker deletes the namespace, and a read that finds it gone ends the request. It cannot be undone.`,
    rows: [call(`POST /api/v1/admin/prune:confirm · ${JSON.stringify({ namespace: r.namespace, clusterId: r.clusterId })}`), { k: "Permission", v: `${ACTIONS.prune.permission} in ${r.env}` },
      { k: "Delete", v: `${id} · approved and merged` }]
  };
}

/** The API's 200, in the mockup's words: what happened, and what the worker does next. */
export function doneOf(key: ActionKey, r: ChangeRequest): { title: string; text: string } {
  const id = r.requestId;
  if (key === "cancel") return { title: `200 OK · ${id} · ${r.status}`, text: `Cancelled. ${r.pr ? "The worker closes the pull request and deletes the branch (events pr_closed and branch_deleted). " : ""}The namespace is free for another change.` };
  if (key === "retry") return { title: `200 OK · ${id} · retry queued`, text: "The worker runs the next step after this answer. The request moves to synced when a read confirms the cluster matches the plan." };
  if (key === "revert") return { title: `200 OK · ${id} · revert queued`, text: "The worker marks this request reverted and opens the request that restores the folder; its ID appears as the event revert_opened. That request waits for its approvals like any other." };
  return { title: `200 OK · ${id} · prune confirmed`, text: "Recorded as the event prune_confirm. The worker deletes the namespace (pruned), then a read that finds it gone moves the request to synced (prune_confirmed)." };
}

/** What a refused call did not do, after its status and code: "409 invalid-transition · not cancelled". */
export const NOT_DONE: Record<ActionKey | "delete", string> = {
  cancel: "not cancelled", retry: "not retried", revert: "not queued", prune: "nothing confirmed", delete: "not deleted"
};

/** The mockup's excerpt of an answer: the request's ID, its status and its last event, as the API sent them. */
export function excerptOf(r: ChangeRequest, status = 200): string {
  const last = r.events.at(-1);
  return `HTTP ${status} · application/json (excerpt)\n${JSON.stringify({ requestId: r.requestId, status: r.status, events: last ? [last] : [] }, null, 2)}`;
}

/** A refusal as the API sent it (RFC 9457). */
export const problemText = (p: { status: number; code: string; detail: string }): string =>
  `HTTP ${p.status} · application/problem+json\n${JSON.stringify({ status: p.status, code: p.code, detail: p.detail }, null, 2)}`;
