// What the portal's Clusters and Access tabs (#15, #21, #26) share: a read's loading, refused and failed states, the formats of
// the mockup (its when(), pct() and problemText()), and why an action or a card is not the person's, in the API's words.
import { Alert, AlertActionLink, EmptyState, EmptyStateBody, Skeleton, Stack } from "@patternfly/react-core";
import { LockIcon } from "@patternfly/react-icons";
import type { ReactNode } from "react";
import type { Me, Result } from "../api/hooks";
import { grantsIn } from "./access";
import { dayName } from "./format";

/**
 * What a card shows for a read that is not answered yet, refused or failed: a status line and a skeleton, a lock with the
 * problem's detail, or a danger alert with Try again. Null once the read answered, so the card shows its content.
 */
export function blockedOf<T>(r: Result<T> & { reload: () => void }, words: { loading: string; forbidden: string; error: string }): ReactNode | null {
  if (r.state === "loading") return <Stack hasGutter><span role="status">{words.loading}</span><Skeleton /><Skeleton /></Stack>;
  if (r.state === "forbidden") {
    return <EmptyState titleText={words.forbidden} headingLevel="h3" icon={LockIcon} variant="xs"><EmptyStateBody>{r.detail}</EmptyStateBody></EmptyState>;
  }
  if (r.state === "error") {
    return <Alert variant="danger" isInline title={words.error} actionLinks={<AlertActionLink onClick={r.reload}>Try again</AlertActionLink>}>{r.cause}</Alert>;
  }
  return null;
}

/** "Nov 3 17:30": the mockup's when(), a UTC day and minute; "—" for none. */
export function whenOf(iso: string | null | undefined): string {
  if (!iso) return "—";
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "—";
  const utc = at.toISOString();
  return `${dayName(utc.slice(0, 10))} ${utc.slice(11, 16)}`;
}

/** "17:30", the minute of a time in UTC. */
export const minuteOf = (iso: string | null | undefined): string => (iso ? whenOf(iso).slice(-5) : "—");

/** "36%", the mockup's pct(); "—" for a figure not measured. */
export const pct = (x: number | null | undefined): string => (x == null ? "—" : `${Math.round(x * 100)}%`);

export const J = (o: unknown): string => JSON.stringify(o, null, 2);

/** A refusal's body, as the mockup's problemText() shows it. */
export const problemText = (status: number, problem: Record<string, unknown>): string => `HTTP ${status} · application/problem+json\n${J(problem)}`;

/** A list as Python's repr writes it, the form of the API's refusals: ['cmapi-viewer']. */
const pyList = (items: string[]): string => `[${items.map((x) => `'${x}'`).join(", ")}]`;

/**
 * What the API answers a person who may not do `permission` in `env`, in its words (core/authz.py, RolePolicy.require): 403
 * forbidden when no role grants it, 403 environment-forbidden when a role grants it elsewhere. A route that hides a cluster
 * outside the caller's environments (`:probe`, `snapshots:run`) answers 404 cluster-not-found instead (`hidden`).
 */
export function refusalOf(me: Me, permission: string, env: string, clusterId: string, hidden = false): string {
  if (!me.access.permissions.includes(permission)) {
    return `403 forbidden: "Missing permission ${permission}: no role in your token grants it (roles: ${me.roles.length ? pyList([...me.roles].sort()) : "none"})"`;
  }
  if (hidden) return `404 cluster-not-found: "Unknown cluster ${clusterId}"`;
  const where = [...new Set(me.access.roles.filter((r) => r.permissions.includes(permission)).flatMap((r) => (r.environments === "all" ? [] : r.environments)))].sort();
  return `403 environment-forbidden: "Your roles grant ${permission} only in ${pyList(where)}, not ${env}"`;
}

/**
 * A cluster that clusters.yaml does not name has no environment (core/registry.py view(): environment ""). Its capacity routes
 * hide it from every caller (capacity/router.py _scoped_cluster: 404), and its adoption routes refuse every caller
 * (adoption/router.py _authorized_environment: 403), whatever the role. `:probe` and the live reads take a role that no
 * environment limits, which grantsIn already says.
 */
export const NO_ENVIRONMENT = (clusterId: string): string => `${clusterId} has no clusters.yaml entry, so no environment`;
export const unnamedRefusal = (clusterId: string, hidden: boolean): string => (hidden
  ? `404 cluster-not-found: "Unknown cluster ${clusterId}"` : `403 environment-forbidden: "${NO_ENVIRONMENT(clusterId)}"`);

/** The offer of an action that no role has on a cluster with no environment: off, with the route's words. */
export const unnamedOffer = (clusterId: string, label: string, hidden: boolean) =>
  ({ offered: false, off: true, why: `${label}: ${NO_ENVIRONMENT(clusterId)}. The API answers ${unnamedRefusal(clusterId, hidden)}.` });

/** The offer of one action, as the mockup's offer(): on, or off with the API's words for why (shown in text). */
export function offerOf(me: Me, permission: string, env: string, clusterId: string, label: string, hidden = false) {
  const ok = grantsIn(me.access, permission, env);
  return { offered: ok, off: !ok, why: ok ? "" : `${label} needs ${permission} in ${env}. The API answers ${refusalOf(me, permission, env, clusterId, hidden)}.` };
}

/** One key for each write (#282): the same write sent again keeps it, another write gets a new one. */
export function keyFor(held: { current: { key: string; write: string } | null }, fingerprint: string): string {
  if (held.current?.write !== fingerprint) held.current = { key: crypto.randomUUID(), write: fingerprint };
  return held.current.key;
}
