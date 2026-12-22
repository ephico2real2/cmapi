// The Quotas tab's cards of the approved round of PR #936 on the API: under the namespace detail, Drift from Git (#15),
// Usage and analysis with the recommendation's Apply and Dismiss (#27, #29; they replace "Use this size", the owner's decision 24,
// answer 2), Container limits with its PATCH and PUT (#22), Labels and annotations, read only (#481; decision 24, answer 3), and
// Roles and role bindings (#15); then the Tier catalog with Re-render outdated (#26). The words are the mockup's
// (mockups/portal/Main.dc.html, nsExtras() and tiersView()); MOCKUP-CONTRACT.md lists what differs, and why.
//
// Each card shows to a person who holds its read's permission in the namespace's environment (/me's access.roles), and each
// action is offered by its own permission there (decision 24): an action the person may not take keeps its button,
// aria-disabled, with the API's answer in words. The page computes no rule of the API: the dry run's plan says what applies.
import { Alert, AlertActionLink, EmptyState, EmptyStateBody, Skeleton, Stack } from "@patternfly/react-core";
import { LockIcon } from "@patternfly/react-icons";
import { useState } from "react";
import type { ReactNode } from "react";
import { useCatalog, useMe, useNamespace } from "../api/hooks";
import type { ChangeRequest, Me, Plan, QuotaRow, Result } from "../api/hooks";
import { TIER_PAGE, useDismiss, useDrift, useLimitRange, useNsAnalysis, useNsMetadata, useNsRoleBindings, useNsRoles, useNsUsage, useStartRerender, useTier, useTierNamespaces } from "../api/hooks/quotas";
import type { BindingView, LimitRangeView, PlannedNsWrite, NamespaceAnalysis, NamespaceDrift, NamespaceUsage, Recommendation, RoleView, TierNamespacePage, TierView } from "../api/hooks/quotas";
import { PERMISSION } from "../api/permissions.generated";
import { AnalysisCard, DriftCard, LimitsCard, MetadataCard, RolesCard, TierCatalogCard } from "../components/quotas/cards";
import type { Offer, RecommendationView } from "../components/quotas/cards";
import { cell, pillCell } from "../components/quotas/parts";
import type { CellRow } from "../components/quotas/parts";
import { Small } from "../components/ui";
import type { Choice } from "../components/ui";
import { deniedCode, grantsIn } from "./access";
import { dayName, fmt, GIB, isoDay, policyOf, quantityOf } from "./format";
import type { PortalConfig } from "./config";
import { check, DirectRound, J, PlannedRound, useOpened } from "./rounds";
import type { FieldProblem, FieldSpec, ReadAgain, RoundText } from "./rounds";

const P = {
  drift: PERMISSION["GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/drift"],
  roles: PERMISSION["GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/roles"],
  usage: PERMISSION["GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/usage"],
  limits: PERMISSION["GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/limitrange"],
  meta: PERMISSION["GET /api/v1/clusters/{cluster_id}/namespaces/{ns}/metadata"],
  apply: PERMISSION["POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/recommendations/{rid}:apply"],
  dismiss: PERMISSION["POST /api/v1/clusters/{cluster_id}/namespaces/{ns}/recommendations/{rid}:dismiss"],
  patchLimits: PERMISSION["PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}/limitrange"],
  start: PERMISSION["POST /api/v1/operations"]
} as const;
/** The namespace change that :apply opens needs this too: plugins/capacity/router.py, apply_recommendation. */
const NAMESPACE_WRITE = PERMISSION["PATCH /api/v1/clusters/{cluster_id}/namespaces/{ns}"];

const cores = (millicores: number | null | undefined): string => (millicores === null || millicores === undefined ? "—" : fmt(millicores / 1000));
const gib = (bytes: number | null | undefined): string => (bytes === null || bytes === undefined ? "—" : fmt(bytes / GIB));
const TONE_OF_KIND = { risk: "bad", waste: "warn", info: "info", ok: "ok" } as const;
const STATE_TONE = { pending: "info", drift: "warn", "in-sync": "ok" } as const;

/**
 * A card's section while its read has no answer, is refused or failed: the portal's three states, in the words of the other
 * cards of the tab ("Loading …", "You do not have permission to see …", "… did not load." with Try again). null once it answered.
 */
function gateOf<T>(r: Result<T> & { reload: () => void }, what: { loading: string; forbidden: string; error: string }): ReactNode | null {
  if (r.state === "loading") return <Stack hasGutter><span role="status">{what.loading}</span><Skeleton /></Stack>;
  if (r.state === "forbidden") return <EmptyState variant="xs" headingLevel="h4" titleText={what.forbidden} icon={LockIcon}><EmptyStateBody>{r.detail}</EmptyStateBody></EmptyState>;
  if (r.state === "error") return <Alert variant="danger" isInline title={what.error} actionLinks={<AlertActionLink onClick={r.reload}>Try again</AlertActionLink>}>{r.cause}</Alert>;
  return null;
}

interface Where { row: QuotaRow; env: string; me: Me; config: PortalConfig; onOpen: (requestId: string) => void }

/** The namespace detail's cards, under the Service accounts card, in the mockup's order. */
export function NamespaceRound({ row, config, onOpen }: { row: QuotaRow; config: PortalConfig; onOpen: (requestId: string) => void }) {
  const me = useMe();
  if (me.state !== "ok") return null;
  const env = row.env ?? "";
  const may = (permission: string) => grantsIn(me.data.access, permission, env);
  const where: Where = { row, env, me: me.data, config, onOpen };
  return (
    <>
      {may(P.drift) && <Drift where={where} />}
      {may(P.usage) && <Analysis where={where} />}
      {may(P.limits) && <Limits where={where} />}
      {may(P.meta) && <Labels where={where} />}
      {may(P.roles) && <Roles where={where} />}
    </>
  );
}

/** One difference of GET .../drift as a row: a value of Git or the cluster, "—" where it is absent, JSON where it is not text. */
const valueText = (v: unknown): string => (v === null || v === undefined || v === "" ? "—" : typeof v === "string" ? v : JSON.stringify(v));

function Drift({ where }: { where: Where }) {
  const { row } = where;
  const drift = useDrift(row.clusterId, row.name, true);
  const gate = gateOf(drift, { loading: "Reading the namespace on the cluster beside Git…", forbidden: "You do not have permission to see the drift.", error: "The drift did not load." });
  const d: NamespaceDrift | null = drift.state === "ok" ? drift.data : null;
  const text = !d ? "" : d.state === "pending" ? `${d.openRequest?.requestId ?? "A request"} holds ${row.name}: the cluster may differ from Git until it is synced.`
    : d.state === "drift" ? "The cluster differs from Git. Argo CD's self-heal, or the next request on the namespace, puts Git's values back." : "Every field cmapi manages matches Git.";
  const rows: CellRow[] = d ? [
    ...d.differences.map((x) => ({ cells: [cell(x.object), cell(valueText(x.field)), cell(valueText(x.git)), cell(valueText(x.live))] })),
    ...d.driftedKeys.map((k) => ({ cells: [cell(`${k.kind} ${k.key}`), cell("metadata"), cell(valueText(k.git)), cell(valueText(k.live))] }))
  ] : [];
  return <DriftCard v={{ ns: row.name, cluster: row.clusterId, state: d?.state ?? "", tone: d ? STATE_TONE[d.state] : "", text, rows,
    compared: d ? `${d.compared}, at Git's default branch @ ${d.gitCommit.slice(0, 7)}` : "the namespace's folder in Git and the cluster, read now", gate: gate ?? undefined }} />;
}

/** "risk · quota-tight · memory": the kind and the verdict, and the resource when the verdict holds for one. */
const headOf = (a: NamespaceAnalysis): { tone: string; text: string } => {
  const h = a.headline;
  if (h) return { tone: TONE_OF_KIND[h.kind], text: `${h.kind} · ${h.verdict}${h.resources.length === 1 ? ` · ${h.resources[0]}` : ""}` };
  return { tone: "", text: { "not-swept": "not swept yet", "not-configured": "not configured", shadow: "shadow period", ok: "no verdict", live: "no verdict" }[a.state] };
};

function usageRows(u: NamespaceUsage | null): CellRow[] {
  const line = (name: string, f: NamespaceUsage["cpu"] | undefined, show: (v: number | null | undefined) => string): CellRow =>
    ({ cells: [cell(name), cell(show(f?.now)), cell(show(f?.mean)), cell(show(f?.p95)), cell(show(f?.peak)), cell(show(f?.quotaUsed)), cell(show(f?.quota))] });
  return [line("cpu (cores)", u?.cpu, cores), line("memory (Gi)", u?.memory, gib)];
}

function dayLine(a: NamespaceAnalysis, u: NamespaceUsage | null): string {
  const coverage = a.verdicts.map((v) => v.evidence.coverage).find((c): c is number => typeof c === "number") ?? u?.coverage ?? null;
  const notMeasured = a.notMeasured.length ? ` · not measured: ${a.notMeasured.join(", ")}` : "";
  if (!a.day) return `No sweep yet${a.reason ? `: ${a.reason.replace(/\.$/, "")}` : ""}${notMeasured}`;
  return `Sweep of ${dayName(a.day)} · ${a.sweepStatus ?? "—"}${coverage === null ? "" : ` · coverage ${Math.round(coverage * 100) / 100} of 14 days`}${notMeasured}`;
}

type RecRound = "apply" | "dismiss";

function Analysis({ where }: { where: Where }) {
  const { row } = where;
  const analysis = useNsAnalysis(row.clusterId, row.name, true);
  const usage = useNsUsage(row.clusterId, row.name, true);
  const ns = useNamespace(row.clusterId, row.name);
  const rounds = useOpened<RecRound>("nx-analysis");
  const gate = gateOf(analysis, { loading: "Loading the usage analysis…", forbidden: "You do not have permission to see the usage analysis.", error: "The usage analysis did not load." });
  const a = analysis.state === "ok" ? analysis.data : null;
  const u = usage.state === "ok" ? usage.data : null;
  const head = a ? headOf(a) : { tone: "", text: "" };
  const reason = a ? a.headline?.reason ?? a.reason ?? "" : "";
  const live = usage.state === "error" || usage.state === "forbidden" ? `Live usage: ${usage.state === "error" ? usage.cause : usage.detail}`
    : u && u.state !== "ok" ? `Live usage ${u.state}: ${u.reason ?? ""}` : null;
  // A quota that cmapi cannot read shows "—" like no quota, so the card says which quantity it is (#1189), once.
  const unread = (u?.problems ?? []).map((p) => p.detail).filter((detail) => !reason.includes(detail));
  const view = ns.state === "ok" ? ns.data : null;
  const lock = view?.openRequest ?? row.openRequest ?? null;
  const rec = a?.recommendation ?? null;
  return (
    <AnalysisCard v={{
      ns: row.name, tone: head.tone, head: head.text, reason: [reason, live, ...unread].filter(Boolean).join(" "), usage: usageRows(u), day: a ? dayLine(a, u) : "",
      rec: rec ? recommendationOf(rec, where, lock, rounds, view?.etag ?? null, () => { analysis.reload(); return ns.readAgain(); }) : null,
      gate: gate ?? undefined
    }} />
  );
}

/** "15 cores · 32 Gi · 220 pods": a size of a recommendation, in the mockup's words. */
const sizeOf = (cpu: number | null, memory: number | null, pods: string | null | undefined): string => `${cores(cpu)} cores · ${gib(memory)} Gi · ${pods ?? "—"} pods`;

function closedOf(r: Recommendation): string | null {
  switch (r.state) {
    case "open": return null;
    case "applied": return `Applied: request ${r.requestId ?? "—"} carries it.`;
    case "dismissed": return `Dismissed until ${r.dismissedUntil ? dayName(r.dismissedUntil) : "—"}: ${r.dismissedReason ?? ""}.`;
    case "superseded": return "Superseded: a newer sweep, or a change of the quota in Git, replaced it.";
    case "expired": return `Expired on ${dayName(r.expiresOn)}: no one acted on it, and the next sweep makes it again if the verdict holds.`;
  }
}

function recommendationOf(r: Recommendation, where: Where, lock: string | null, rounds: ReturnType<typeof useOpened<RecRound>>, etag: string | null, reread: ReadAgain): RecommendationView {
  const { row, env, me } = where;
  const freedCpu = r.freed.cpu.quota ?? 0, freedMem = r.freed.memory.quota ?? 0;
  const rows = [
    { k: "Direction", v: r.direction },
    { k: "Proposed", v: `${r.proposed.tier ? `tier ${r.proposed.tier}: ` : "custom: "}${sizeOf(r.proposed.cpu.quota, r.proposed.memory.quota, r.proposed.quota.pods ?? r.current.pods)}` },
    { k: "Current", v: `${sizeOf(r.current.cpu.quota, r.current.memory.quota, r.current.pods)} (tier ${row.tier ?? "—"})` },
    r.direction === "mixed"
      ? { k: "Changes", v: `cpu ${freedCpu >= 0 ? "frees" : "adds"} ${cores(Math.abs(freedCpu))} cores and memory ${freedMem >= 0 ? "frees" : "adds"} ${gib(Math.abs(freedMem))} Gi of quota on ${row.clusterId}` }
      : { k: r.direction === "decrease" ? "Frees" : "Adds", v: `${cores(Math.abs(freedCpu))} cores and ${gib(Math.abs(freedMem))} Gi of quota on ${row.clusterId}` },
    { k: "Why", v: (Array.isArray(r.evidence.verdicts) ? (r.evidence.verdicts as { reason?: string }[]).map((v) => v.reason).filter(Boolean).join(" ") : "") || "—" },
    { k: "Method", v: typeof r.evidence.method === "string" ? r.evidence.method : "—" },
    { k: "Expires", v: `${dayName(r.expiresOn)}, if not acted on` }
  ];
  const open = r.state === "open";
  const quotasWrite = grantsIn(me.access, P.apply, env), namespacesWrite = grantsIn(me.access, NAMESPACE_WRITE, env);
  const held = lock ? `A request holds ${row.name}: the API answers 409 change-pending: "${lock} holds ${row.name}". Wait for it to end, or cancel it.` : null;
  const apply: Offer = !quotasWrite ? { on: false, why: `Apply needs ${P.apply} in ${env}. The API answers ${deniedCode(me, P.apply, true)}.` }
    : !namespacesWrite ? { on: false, why: `Apply opens a change of the namespace, which needs ${NAMESPACE_WRITE} in ${env} too. The API answers ${deniedCode(me, NAMESPACE_WRITE, false)}.` }
      : held ? { on: false, why: held } : { on: true, why: "" };
  const dismiss: Offer = grantsIn(me.access, P.dismiss, env) ? { on: true, why: "" } : { on: false, why: `Dismiss needs ${P.dismiss} in ${env}. The API answers ${deniedCode(me, P.dismiss, true)}.` };
  const o = rounds.opened;
  return {
    id: r.id, rows, closed: closedOf(r),
    apply: open ? { ...apply, start: () => rounds.start("apply", "nx-rec-why", "Apply") } : null,
    dismiss: open ? { ...dismiss, start: () => rounds.start("dismiss", "nx-rec-reason", "Dismiss") } : null,
    // The confirmation stays while it is open, with its answer, after the recommendation it acted on is no longer open.
    round: !o ? null : o.key === "apply"
      ? <ApplyRound key={o.n} r={r} where={where} etag={etag} reread={reread} close={rounds.close} />
      : <DismissRound key={o.n} r={r} where={where} close={rounds.close} />
  };
}

function ApplyRound({ r, where, etag, reread, close }: { r: Recommendation; where: Where; etag: string | null; reread: ReadAgain; close: () => void }) {
  const { row, env, onOpen } = where;
  const cpu = [cores(r.current.cpu.quota), cores(r.proposed.cpu.quota)], mem = [gib(r.current.memory.quota), gib(r.proposed.memory.quota)];
  const text: RoundText = {
    prefix: "nx-rec", confirmLabel: "Apply recommendation", keepLabel: "Cancel",
    title: `Apply recommendation ${r.id} to ${row.name}?`,
    lede: `This opens an ordinary quota change through the pipeline, with the evidence in its pull request. The approval rules decide it like any change${r.adviceOnly ? "; it is advice only: cmapi's weekly loop never applies it." : "."}`,
    rows: [
      { k: "Call", v: `POST …/namespaces/${row.name}/recommendations/${r.id}:apply · If-Match ${JSON.stringify(etag ?? "—")} · Idempotency-Key` },
      { k: "Permission", v: `${P.apply} and ${NAMESPACE_WRITE} in ${env}` },
      { k: "Change", v: `requests.cpu ${cpu[0]} → ${cpu[1]} · requests.memory ${mem[0]}Gi → ${mem[1]}Gi · tier ${r.proposed.tier ?? "custom"}` }
    ]
  };
  const specs: FieldSpec[] = [{ name: "why", label: "Justification (optional)", kind: "area", keepsPlan: true, hint: "Added before the evidence in the request's justification." }];
  const planOf = (plan: Plan) => {
    const need = plan.approval.slots.reduce((n, s) => n + s.count, 0);
    const groups = [...new Set(plan.approval.slots.map((s) => s.group))].join(" + ");
    const auto = plan.approval.auto && plan.approval.auto !== "none-required" ? policyOf(plan.approval.auto) : null;
    const u = plan.usage;
    const ratio = u && u.state === "ok" ? `cpu ${fmt(u.cpu.newOverPeak ?? 0)}× · memory ${fmt(u.memory.newOverPeak ?? 0)}×` : `not measured: ${u?.reason ?? "no usage in the plan"}`;
    const cap = plan.capacity;
    return {
      tone: need ? "info" : "ok", title: "The check passed (dry run, 200). Nothing is written yet.",
      text: need ? `${need} approval${need > 1 ? "s" : ""} in cmapi from ${groups}.` : auto ? `Auto-approved by ${auto}: the request is approved at once.` : `No approval needed: ${plan.approval.rule} needs none, and the request is approved at once.`,
      list: [
        check("pass", "If-Match matches the ETag", plan.etag ?? ""),
        // A check that passed on a cluster over its limit raised nothing over it (#1223): a warning, as plan.ts capacityCheck.
        check(cap.status === "fits" ? "pass" : "warn", `Capacity on ${row.clusterId}`, `${cap.status}${r.direction === "decrease" ? ": a decrease frees quota" : ""}`),
        check("pass", "New quota vs 14-day peak", ratio),
        check(need ? "warn" : "pass", "Approval", `${plan.approval.rule}: ${need ? `${need} from ${groups}` : "none needed"}`)
      ],
      body: `HTTP 200 · application/json (excerpt)\n${J({ changes: plan.changes, approval: { rule: plan.approval.rule, auto: plan.approval.auto, remaining: plan.approval.remaining },
        capacity: { clusterId: cap.clusterId, status: cap.status }, usage: u ? { window: u.window, cpu: { peak: u.cpu.peak, newQuota: u.cpu.newQuota }, memory: { peak: u.memory.peak, newQuota: u.memory.newQuota } } : null })}`
    };
  };
  const sentOf = (req: ChangeRequest) => {
    const left = (req.approval?.remaining ?? []).reduce((n, x) => n + x.needed, 0);
    return { title: `202 Accepted · ${req.requestId} · ${req.status}`,
      text: `${left ? "The approvers are notified. " : "Approved at once: the bot's pull request opens now. "}The recommendation is applied, with this request's ID.`,
      body: `HTTP 202 · application/json (excerpt)\n${J({ requestId: req.requestId, action: req.action, plugin: req.plugin, status: req.status, links: req.links })}` };
  };
  // A 412 or 428 is shown while PlannedRound reads the namespace again and checks the write again by itself; its status says so (#1007).
  const refusedText = (code: string, detail: string) => code === "recommendation-not-open" || code === "recommendation-stale"
    ? `${detail}. Nothing was opened; read the namespace again.`
    : code === "precondition-failed" || code === "precondition-required" ? `Another change reached ${row.name}'s folder.` : detail;
  return (
    <PlannedRound text={text} specs={specs} initial={{ why: "" }} etag={etag} local={() => []} reread={reread} onOpen={onOpen} close={close}
      writeOf={(v, at) => ({ route: "apply", clusterId: row.clusterId, ns: row.name, rid: r.id, etag: at, body: v.why.trim() ? { justification: v.why.trim() } : {} })}
      planOf={planOf} sentOf={sentOf} refusedText={refusedText} />
  );
}

/** The most days a dismissal may last: plugins/capacity/router.py, MAX_DISMISS_DAYS. */
const MAX_DISMISS_DAYS = 180;

function DismissRound({ r, where, close }: { r: Recommendation; where: Where; close: () => void }) {
  const { row, env } = where;
  const dismiss = useDismiss();
  // Days are counted from today's UTC date, as the rest of the portal counts them; cmapi checks the date again (422).
  const now = new Date(), tomorrow = isoDay(now, 1), last = isoDay(now, MAX_DISMISS_DAYS);
  const text: RoundText = {
    prefix: "nx-rec", confirmLabel: "Dismiss recommendation", keepLabel: "Keep it open",
    title: `Dismiss recommendation ${r.id}?`,
    lede: "It stays dismissed until the date you give, and comes back after it if the verdict still holds. Nothing changes on the cluster and no request is opened, so it has no dry run.",
    rows: [{ k: "Call", v: `POST …/namespaces/${row.name}/recommendations/${r.id}:dismiss` }, { k: "Permission", v: `${P.dismiss} in ${env}` }]
  };
  const specs: FieldSpec[] = [
    { name: "reason", label: "Reason (required)", kind: "text", hint: "Why the team keeps the current size, for example a month-end batch." },
    { name: "until", label: "Dismissed until (required)", kind: "date", min: tomorrow, max: last, hint: `After today, at most ${MAX_DISMISS_DAYS} days away (${dayName(last)}).` }
  ];
  const todo = (v: Record<string, string>): FieldProblem[] => [
    ...(v.reason.trim() ? [] : [{ field: "reason", text: "Reason: say why the team keeps this size." }]),
    ...(v.until && v.until >= tomorrow && v.until <= last ? [] : [{ field: "until", text: `Dismissed until: a date after today, at most ${MAX_DISMISS_DAYS} days away.` }])
  ];
  return (
    <DirectRound text={text} specs={specs} initial={{ reason: "", until: "" }} todo={todo} outcome={dismiss} close={close}
      send={(v) => { dismiss.dismiss({ clusterId: row.clusterId, ns: row.name, rid: r.id, reason: v.reason.trim(), until: v.until }).catch(() => undefined); }}
      doneOf={(d, v) => ({ title: `200 OK · ${d.id} · dismissed until ${dayName(d.dismissedUntil ?? v.until)}`, text: `The daily sweep makes no recommendation for ${row.name} until then.`,
        body: `HTTP 200 · application/json (excerpt)\n${J({ id: d.id, state: d.state, dismissedReason: d.dismissedReason, dismissedUntil: d.dismissedUntil, stateBy: d.stateBy })}` })}
      refusedOf={(code, detail) => (code === "recommendation-not-open" ? `${detail}: it is no longer open.` : detail)}
      failedText="Send it again: a dismissal that the API made is refused the second time as not open." />
  );
}

/** The keys of the LimitRange's container limits, in the mockup's order (TIER_LIMITS: default, defaultRequest, max). */
const LIMIT_PARTS = ["default", "defaultRequest", "max"] as const;
type LimitMap = LimitRangeView["limitRange"] | null | undefined;
const limitOf = (m: LimitMap, type: string, part: string, res: string): string | null => m?.[type]?.[part]?.[res] ?? null;

/** Each key that the tier, Git or the cluster holds: the container's six first, then any other, such as a PVC's storage. */
function limitKeys(v: LimitRangeView): [string, string, string][] {
  const keys: [string, string, string][] = LIMIT_PARTS.flatMap((part) => (["cpu", "memory"] as const).map((res): [string, string, string] => ["container", part, res]));
  for (const m of [v.tierLimitRange, v.limitRange, v.live?.limitRange]) {
    for (const [type, parts] of Object.entries(m ?? {})) for (const [part, values] of Object.entries(parts)) for (const res of Object.keys(values)) {
      if (!keys.some((k) => k[0] === type && k[1] === part && k[2] === res)) keys.push([type, part, res]);
    }
  }
  return keys;
}

/** A CPU or a memory quantity, as the mockup's limitsSpec() checks one before it sends anything. */
const QUANTITY = { cpu: /^[0-9]+(\.[0-9]+)?m?$/, memory: /^[0-9]+(Ki|Mi|Gi|Ti)?$/ } as const;

type LimitsRound = "patch" | "put";

function Limits({ where }: { where: Where }) {
  const { row, env, me } = where;
  const read = useLimitRange(row.clusterId, row.name, true);
  const ns = useNamespace(row.clusterId, row.name);
  const rounds = useOpened<LimitsRound>("nx-limits");
  const gate = gateOf(read, { loading: "Loading the container limits…", forbidden: "You do not have permission to see the container limits.", error: "The container limits did not load." });
  const v = read.state === "ok" ? read.data : null;
  const tier = v?.tier ?? row.tier ?? "—";
  const rows: CellRow[] = v ? limitKeys(v).map(([type, part, res]) => ({
    cells: [cell(`limitRange.${type}.${part}.${res}`), cell(limitOf(v.tierLimitRange, type, part, res)), cell(limitOf(v.limitRange, type, part, res)), cell(limitOf(v.live?.limitRange, type, part, res))]
  })) : [];
  const note = !v ? "" : `Tier ${tier}: ${v.custom ? "the namespace takes values of its own, each beyond the tier with its approval" : "the namespace keeps its tier's LimitRange"}. custom: ${v.custom} · ${v.overrides.length ? `overrides: ${v.overrides.join(", ")}` : "no overrides"} · storage limits ${v.storageLimitRange ? "on" : "off"}${v.live && !v.live.fresh ? " · the cluster's watch of LimitRanges is not fresh: its values may be old" : ""}`;
  const lock = (ns.state === "ok" ? ns.data.openRequest : null) ?? v?.openRequest ?? row.openRequest ?? null;
  const act: Offer = !grantsIn(me.access, P.patchLimits, env) ? { on: false, why: `Changing limits needs ${P.patchLimits} in ${env}. The API answers ${deniedCode(me, P.patchLimits, false)}.` }
    : lock ? { on: false, why: `A request holds ${row.name}: the API answers 409 change-pending: "${lock} holds ${row.name}". Wait for it to end, or cancel it.` } : { on: true, why: "" };
  const o = rounds.opened;
  const etag = ns.state === "ok" ? ns.data.etag : v?.etag ?? null;
  return (
    <LimitsCard v={{
      ns: row.name, tier, rows, note,
      act: { ...act, patch: () => rounds.start("patch", "nx-lim-cpu", "Change some limits"), put: () => rounds.start("put", "nx-lim-cpu", "Set every limit") },
      round: o && v ? <LimitsRoundPanel key={o.n} put={o.key === "put"} v={v} where={where} etag={etag} reread={() => { read.reload(); return ns.readAgain(); }} close={rounds.close} /> : null,
      gate: gate ?? undefined
    }} />
  );
}

function LimitsRoundPanel({ put, v, where, etag, reread, close }: { put: boolean; v: LimitRangeView; where: Where; etag: string | null; reread: ReadAgain; close: () => void }) {
  const { row, env, onOpen } = where;
  const tier = v.tier ?? "—";
  const tierMax = { cpu: limitOf(v.tierLimitRange, "container", "max", "cpu") ?? "—", memory: limitOf(v.tierLimitRange, "container", "max", "memory") ?? "—" };
  const method = put ? "PUT" : "PATCH";
  const text: RoundText = {
    prefix: "nx-lim", confirmLabel: put ? "Set limits" : "Change limits", keepLabel: "Cancel",
    title: `${put ? "Set every container limit of " : "Change container limits of "}${row.name}`,
    lede: put ? "PUT sets the whole set of the namespace's limit overrides: each value you give, and the tier's value for every key you leave empty, so empty fields remove every override."
      : "PATCH changes the values you give and keeps the others. A value beyond the tier adds the beyond-tier approval.",
    rows: [{ k: "Call", v: `${method} …/namespaces/${row.name}/limitrange · If-Match ${JSON.stringify(etag ?? "—")} · Idempotency-Key` }, { k: "Permission", v: `${P.patchLimits} in ${env}` }]
  };
  const specs: FieldSpec[] = [
    { name: "cpu", label: "limitRange.container.max.cpu", kind: "text", hint: `A CPU quantity, for example 4 or 500m. Tier ${tier}: ${tierMax.cpu}.` },
    { name: "mem", label: "limitRange.container.max.memory", kind: "text", hint: `A memory quantity, for example 8Gi. Tier ${tier}: ${tierMax.memory}.` }
  ];
  const local = (f: Record<string, string>): FieldProblem[] => {
    const cpu = f.cpu.trim(), mem = f.mem.trim();
    return [
      ...(!put && !cpu && !mem ? [{ field: "cpu", text: "Enter at least one value." }] : []),
      ...(cpu && !QUANTITY.cpu.test(cpu) ? [{ field: "cpu", text: `max.cpu: '${cpu}' is not a CPU quantity.` }] : []),
      ...(mem && !QUANTITY.memory.test(mem) ? [{ field: "mem", text: `max.memory: '${mem}' is not a memory quantity.` }] : [])
    ];
  };
  const writeOf = (f: Record<string, string>, at: string): PlannedNsWrite => {
    const max: Record<string, string> = {};
    if (f.cpu.trim()) max.cpu = f.cpu.trim();
    if (f.mem.trim()) max.memory = f.mem.trim();
    // PUT is the whole set of overrides: an empty form is `{}`, which removes every override.
    const limitRange: Record<string, Record<string, Record<string, string>>> = Object.keys(max).length ? { container: { max } } : {};
    return put ? { route: "limits" as const, method: "PUT" as const, clusterId: row.clusterId, ns: row.name, etag: at, body: { limitRange } }
      : { route: "limits" as const, method: "PATCH" as const, clusterId: row.clusterId, ns: row.name, etag: at, body: { limitRange } };
  };
  const planOf = (plan: Plan) => {
    const beyond = plan.beyondTier && plan.beyondTier.keys.length ? plan.beyondTier : null;
    const slot = beyond?.approvals[0];
    return {
      tone: beyond ? "warn" : "info", title: "The check passed (dry run, 200). Nothing is written yet.",
      text: beyond ? `A value beyond the tier: +${slot?.count ?? 1} ${slot?.group ?? ""} (${slot?.reason ?? "Value beyond the tier"}).` : `Within the tier's bounds: ${plan.approval.rule} decides it.`,
      list: [
        check("pass", "Order min ≤ defaultRequest ≤ default ≤ max", "per resource"),
        check("pass", "Container max within the namespace's requests quota", `requests.cpu ${row.cpu[1] ?? "—"}, requests.memory ${row.memory[1] ?? "—"}`),
        check(beyond ? "warn" : "pass", "Beyond the tier", beyond ? beyond.keys.map((k) => `${k.key} ${k.requested} above tier ${tier}'s ${k.tier}`).join(" · ") : "no")
      ],
      body: `HTTP 200 · application/json (excerpt)\n${J({ beyondTier: plan.beyondTier ? { keys: plan.beyondTier.keys } : null, changes: plan.changes })}`
    };
  };
  const sentOf = (req: ChangeRequest) => ({
    title: `202 Accepted · ${req.requestId} · ${req.status}`,
    text: req.status === "pending_approval" ? "The request is open; its pull request changes the namespace's LimitRanges once it is approved."
      : "Approved at once: its pull request changes the namespace's LimitRanges now.",
    body: `HTTP 202 · application/json (excerpt)\n${J({ requestId: req.requestId, action: req.action, status: req.status })}`
  });
  // A 412 or 428 is shown while PlannedRound reads the namespace again and checks the write again by itself; its status says so (#1007).
  const refusedText = (code: string, detail: string) => (code === "precondition-failed" || code === "precondition-required"
    ? `Another change reached ${row.name}'s folder.` : detail);
  return <PlannedRound text={text} specs={specs} initial={{ cpu: "", mem: "" }} etag={etag} local={local} writeOf={writeOf} planOf={planOf} sentOf={sentOf}
    refusedText={refusedText} reread={reread} onOpen={onOpen} close={close} />;
}

/** Labels and annotations (#481): every key of Git and the cluster, with its owner; a key whose two values differ is marked. */
function Labels({ where }: { where: Where }) {
  const { row } = where;
  const read = useNsMetadata(row.clusterId, row.name, true);
  const gate = gateOf(read, { loading: "Loading the labels and annotations…", forbidden: "You do not have permission to see the labels and annotations.", error: "The labels and annotations did not load." });
  const v = read.state === "ok" ? read.data : null;
  const rows: CellRow[] = v ? (["labels", "annotations"] as const).flatMap((map) => Object.entries(v[map]).map(([key, k]) => {
    // A key that only the cluster holds is `unmanaged` (a controller's): not a difference from Git. Any other key differs
    // when the cluster's value is not Git's, as the drift read compares them.
    const drift = k.owner !== "unmanaged" && k.git !== k.value;
    return { cells: [cell(key), cell(map === "labels" ? "label" : "annotation"), cell(k.owner), cell(k.git), drift ? pillCell(`${k.value ?? "—"} (drift)`, "warn") : cell(k.value)] };
  })) : [];
  return <MetadataCard v={{ ns: row.name, rows, note: v && !v.liveFresh ? "The cluster's watch of namespaces is not fresh: the live values may be old." : undefined, gate: gate ?? undefined }} />;
}

/** "get, list pods; create rolebindings (rbac.authorization.k8s.io)": what each rule of a Role grants, as the API reads it. */
function rulesText(r: RoleView): string {
  if (!r.rules.length) return "nothing";
  return r.rules.map((x) => {
    const groups = x.apiGroups.filter((g) => g !== "");
    const what = [...x.resources, ...x.nonResourceURLs].join(", ") || "—";
    return `${x.verbs.join(", ")} ${what}${x.resourceNames.length ? ` named ${x.resourceNames.join(", ")}` : ""}${groups.length ? ` (${groups.join(", ")})` : ""}`;
  }).join("; ");
}

const subjectText = (b: BindingView): string => b.subjects.map((s) => `${s.kind} ${s.namespace && s.kind === "ServiceAccount" ? `${s.namespace}/` : ""}${s.name}`).join(", ") || "none";

/** Roles and role bindings (#15): the namespace's Roles with what they allow, and each binding with who made it. */
function Roles({ where }: { where: Where }) {
  const { row } = where;
  const roles = useNsRoles(row.clusterId, row.name, true);
  const bindings = useNsRoleBindings(row.clusterId, row.name, true);
  const words = { loading: "Loading the Roles and RoleBindings…", forbidden: "You do not have permission to see the Roles and RoleBindings.", error: "The Roles and RoleBindings did not load." };
  const gate = gateOf(roles, words) ?? gateOf(bindings, { ...words, error: words.error });
  const r = roles.state === "ok" ? roles.data : null, b = bindings.state === "ok" ? bindings.data : null;
  const notes = [r, b].flatMap((list) => !list ? [] : [
    ...list.coverage.filter((c) => c.state !== "ok").map((c) => `${c.kind}: ${c.state}${c.detail ? `: ${c.detail}` : ""}${c.asOf ? ` (last read ${c.asOf.slice(11, 16)})` : ""}.`),
    ...(list.page.total > list.items.length ? [`The first ${list.items.length} of ${list.page.total} ${list === r ? "Roles" : "RoleBindings"}.`] : [])
  ]);
  return (
    <RolesCard v={{
      ns: row.name, notes,
      roles: (r?.items ?? []).map((x) => ({ key: x.name, cells: [cell(x.name), cell(rulesText(x))] })),
      bindings: (b?.items ?? []).map((x) => ({ key: x.name, cells: [cell(x.name), cell(`${x.roleRef.kind ?? "—"} ${x.roleRef.name ?? "—"}`), cell(subjectText(x)),
        cell(x.managedBy === "cmapi" ? "cmapi" : "not cmapi")] })),
      gate: gate ?? undefined
    }} />
  );
}

/** The tiers of the catalog that a namespace can be on by name (not the custom tier), each with its size in the first environment that offers it. */
function namedTiers(catalog: Record<string, unknown> | undefined, envs: string[]): { name: string; sub: string }[] {
  const out: { name: string; sub: string }[] = [];
  for (const env of envs) {
    const list = (catalog?.[env] as { tiers?: { name?: unknown; custom?: unknown; order?: unknown; quota?: Record<string, string> }[] } | undefined)?.tiers ?? [];
    for (const t of [...list].sort((a, b) => Number(a.order ?? 0) - Number(b.order ?? 0))) {
      if (typeof t.name !== "string" || t.custom === true || out.some((x) => x.name === t.name)) continue;
      out.push({ name: t.name, sub: `${t.quota?.["requests.cpu"] ?? "—"} cores · ${t.quota?.["requests.memory"] ?? "—"}` });
    }
  }
  return out;
}

type TierState = "" | "outdated" | "current";

/** The tier catalog (#26), under the namespace detail. */
export function TierCatalog({ config }: { config: PortalConfig }) {
  const me = useMe();
  const catalog = useCatalog();
  const tiers = namedTiers(catalog.state === "ok" ? catalog.data.environments as Record<string, unknown> : undefined, config.environments);
  const [chosen, setChosen] = useState<string | null>(null);
  const [state, setState] = useState<TierState>("");
  const tier = chosen ?? (tiers.some((t) => t.name === "medium") ? "medium" : tiers[0]?.name ?? "");
  const one = useTier(tier, tier !== "");
  const page = useTierNamespaces(tier, state, tier !== "");
  const all = useTierNamespaces(tier, "", tier !== "" && state !== "");
  const rounds = useOpened<"run">("tier-card");
  if (me.state !== "ok") return null;
  const t: TierView | null = one.state === "ok" ? one.data : null;
  const p: TierNamespacePage | null = page.state === "ok" ? page.data : null;
  const envs = t ? config.environments.filter((e) => e in t.environments).concat(Object.keys(t.environments).filter((e) => !config.environments.includes(e))) : [];
  const pair = (m: Record<string, unknown> | undefined, part: string) => {
    const v = (m?.container as Record<string, Record<string, string>> | undefined)?.[part];
    return `${v?.cpu ?? "—"} / ${v?.memory ?? "—"}`;
  };
  const rows: CellRow[] = t ? envs.map((e) => {
    const x = t.environments[e];
    return { key: e, cells: [cell(e), cell(`${x.quota["requests.cpu"] ?? "—"} cores`), cell(x.quota["requests.memory"]), cell(x.quota.pods), cell(x.quota["requests.storage"]),
      cell(pair(x.limitRange, "default")), cell(pair(x.limitRange, "defaultRequest")), cell(pair(x.limitRange, "max"))] };
  }) : [];
  const total = state === "" ? p?.page.total : all.state === "ok" ? all.data.page.total : undefined;
  const outdated = p?.facets.outdated ?? 0;
  const states: Choice[] = ([["", "All", total], ["outdated", "Outdated", p?.facets.outdated], ["current", "Current", p?.facets.current]] as const)
    .map(([id, label, n]) => ({ label, n: n === undefined ? "…" : String(n), on: state === id, pick: () => { setState(id); } }));
  const opts: Choice[] = tiers.map((x) => ({ label: x.name, sub: x.sub, on: x.name === tier, pick: () => { setChosen(x.name); setState(""); rounds.drop(); } }));
  // tiers-rerender acts on each environment of its parameters: operations:run is checked in each one (routers/operations.py, _require).
  const runEnvs = envs.length ? envs : config.environments;
  const canRun = runEnvs.every((e) => grantsIn(me.data.access, P.start, e));
  const run = !canRun ? { on: false, why: `Re-rendering needs ${P.start}${runEnvs.length === 1 ? ` in ${runEnvs[0]}` : ` in ${runEnvs.join(", ")}`}. The API answers ${deniedCode(me.data, P.start, false)}.`, label: "", start: () => undefined }
    : outdated > 0 && p ? { on: true, why: "", label: `Re-render ${outdated} outdated`, start: () => rounds.start("run", "tr-run-panel", `Re-render ${outdated} outdated`) } : null;
  const o = rounds.opened;
  return (
    <TierCatalogCard v={{
      range: p ? (p.page.total ? `${p.page.from}–${p.page.to} of ${p.page.total}` : "0 namespaces") : "…",
      opts, rows, states, none: !!p && p.items.length === 0,
      ns: (p?.items ?? []).map((x) => ({ key: `${x.clusterId}/${x.name}`, cells: [cell(x.name), cell(x.clusterId), cell(x.env), cell(x.team), x.state ? pillCell(x.state, x.state === "outdated" ? "warn" : "ok") : cell("not compared")] })),
      run, call: `GET /api/v1/tiers/${tier} · GET /api/v1/tiers/${tier}/namespaces?${state ? `state=${state}&` : ""}limit=${TIER_PAGE}`,
      round: o && t ? <RerenderRound key={o.n} tier={tier} outdated={outdated} environments={runEnvs} close={rounds.close} /> : null,
      gate: (catalog.state !== "ok" ? gateOf(catalog, { loading: "Loading the tier catalog…", forbidden: "You do not have permission to see the tier catalog.", error: "The tier catalog did not load." }) : null)
        ?? gateOf(one, { loading: "Loading the tier…", forbidden: "You do not have permission to see the tier.", error: "The tier did not load." }) ?? undefined,
      nsGate: gateOf(page, { loading: "Loading the tier's namespaces…", forbidden: "You do not have permission to see the tier's namespaces.", error: "The tier's namespaces did not load." }) ?? undefined
    }} />
  );
}

function RerenderRound({ tier, outdated, environments, close }: { tier: string; outdated: number; environments: string[]; close: () => void }) {
  const start = useStartRerender();
  const body = { template: "tiers-rerender", parameters: { tier, environments } };
  const text: RoundText = {
    prefix: "tr-run", confirmLabel: "Start the operation", keepLabel: "Not now",
    title: `Re-render the ${outdated} outdated namespaces of tier ${tier}?`,
    lede: "This starts the tiers-rerender operation. For each namespace whose ResourceQuota carries an older tier hash, it opens one ordinary request that writes the catalog's values, at most 5 open per cluster; the approval rules decide each, and you cannot approve the ones your run opens.",
    rows: [{ k: "Call", v: "POST /api/v1/operations · Idempotency-Key" }, { k: "Body", v: JSON.stringify(body) }, { k: "Permission", v: P.start }]
  };
  return (
    <DirectRound text={text} specs={[]} initial={{}} todo={() => []} outcome={start} close={close}
      send={() => { start.start({ tier, environments }).catch(() => undefined); }}
      doneOf={(op) => ({ title: `202 Accepted · ${op.operationId} · ${op.phase}`, text: "Its progress is on the Admin tab, under Operations.",
        body: `HTTP 202 · application/json (excerpt)\n${J({ operationId: op.operationId, template: op.template, phase: op.phase, engine: op.engine, parameters: op.parameters })}` })}
      refusedOf={(_, detail) => `${detail} Nothing was started.`}
      failedText="Nothing was started. Requests are not affected. Start it again: the same Idempotency-Key is sent, so the API starts it at most once." />
  );
}
