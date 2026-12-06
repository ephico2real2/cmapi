// The Admin tab's rules and words that are not React (story #26): what a reload replaces, the templates that the tab offers,
// and the API's words for a run's parameters, its outputs and its refusals. Plain TypeScript with type imports only, so the
// checks of tests/api/portal-admin.test.mjs import it and hold it to the service's source. It imports no module at run time,
// so Node reads it as it stands (type stripping, which needs each import's file extension).
import type { Me } from "../api/hooks";
import type { OperationStep } from "../api/hooks/admin";

/**
 * What a reload replaces, and what needs a restart: the API's lists (cmapi/src/cmapi/core/reload.py, RELOADED and RESTART;
 * POST /api/v1/admin/reload's description). No read of the API gives them before a reload, so they are here, and
 * tests/api/portal-admin.test.mjs check A-F holds them to the service's source.
 */
export const RELOADED = ["approval-rules.yaml", "tiers.yaml", "expiration.yaml", "authz-roles.yaml", "adoption.yaml"];
export const RESTART = ["instance.yaml", "metadata-keys.yaml", "plugins.yaml", "clusters.yaml", "integrations.yaml", "capacity.yaml", "analysis.yaml", "placement.yaml"];

/**
 * The templates that the mockup offers, each with its required parameters and what its starter needs beside operations:run
 * (cmapi/src/cmapi/ops/templates/*.yaml, `parameters` and `permissions`; docs/14: "reconcile also needs approvals:pause").
 * Check A-T holds this table to those files. reconcile acts on the whole instance (`scope: instance`), so the API asks for
 * each permission in every environment.
 */
export const TEMPLATES: Record<string, { params: string[]; perms: string[]; instance: boolean; lede: string }> = {
  "tiers-rerender": { params: ["tier", "environments"], perms: [], instance: false, lede: "Renders the outdated namespaces of a tier again, one ordinary request each." },
  reconcile: { params: [], perms: ["approvals:pause"], instance: true,
    lede: "Pauses auto-approval first, then compares Git's bot branches with the database after a restore and rebuilds the requests it lacks; each asks for its approval again. Auto-approval stays paused until an admin resumes it on this tab." },
  "cluster-onboard": { params: ["cluster-id"], perms: [], instance: false, lede: "Registers an imported cluster: preflight, the registry change (a request), then a smoke test." }
};

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "Nov 3 17:35", the mockup's when(): the UTC day and minute (format.ts dayName() and the time). */
export function when(iso: string | null | undefined): string {
  if (!iso) return "—";
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "—";
  const utc = at.toISOString();
  return `${MONTHS[at.getUTCMonth()]} ${at.getUTCDate()} ${utc.slice(11, 16)}`;
}

/** "a, b or c": a list in the mockup's words. */
export const orList = (items: string[]): string => (items.length > 1 ? `${items.slice(0, -1).join(", ")} or ${items.at(-1)}` : items.join(""));

/**
 * The 403 of a run that acts on the whole instance (routers/operations.py, _require with no environment): the permission is
 * needed in every environment, a role limited to some is not enough. Check A-W holds the words to the service's source.
 */
export function instanceForbiddenText(me: Me, permission: string): string {
  const code = me.access.permissions.includes(permission) ? "environment-forbidden" : "forbidden";
  return `403 ${code}: "Missing permission ${permission} in every environment: this operation acts on the whole instance or on a cluster with no environment"`;
}

/** The run's parameters in the mockup's words: "tier: medium · environments: qa", or "none". */
export function paramsText(p: Record<string, unknown>): string {
  const parts = Object.entries(p).map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join(", ") : typeof v === "object" && v !== null ? JSON.stringify(v) : String(v)}`);
  return parts.join(" · ") || "none";
}

/** What a step recorded: its note, or each output, as the mockup's Outputs column says it. */
export function outputsText(o: OperationStep["outputs"]): string {
  if (!o) return "—";
  if (typeof o.note === "string" && o.note) return o.note;
  return Object.entries(o).map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`).join(" · ") || "—";
}
