// The KPIs tab's Reports card on the API (story #27): the monthly KPI export, the namespaces created in 30 days, the quota
// efficiency and the unmanaged namespaces by cluster, each reports:read in the caller's environments. The words are the
// mockup's (mockups/portal/Main.dc.html, the kpiExport card and reportsView()); the card is src/components/admin/AdminCards.tsx,
// which the demo build draws from the mockup's logic too. MOCKUP-CONTRACT.md lists what differs.
import { useEffect, useState } from "react";
import type { KpiView, Me, Result } from "../api/hooks";
import { useEfficiencyReport, useKpiExport, useNamespacesReport, useUnmanagedReport } from "../api/hooks/admin";
import type { KpiExport, NamespacesReport, QuotaEfficiencyReport, UnmanagedReport } from "../api/hooks/admin";
import { PERMISSION } from "../api/permissions.generated";
import { ReportsCard as Card } from "../components/admin/AdminCards";
import type { CardStatus, RowView } from "../components/admin/AdminCards";
import { Pager } from "../components/ui";
import { dayName, fmt, rangeOf } from "./format";
import { kpiValue } from "./KpisTab";

const READ = PERMISSION["GET /api/v1/reports/kpis"];
const GIB = 2 ** 30;

/** "31%", the mockup's pct(); a figure not measured is "—", never 0. */
export const pct = (x: number | null | undefined): string => (x === null || x === undefined ? "—" : `${Math.round(x * 100)}%`);

/** "rnd 3 · dev 1": the counts of the window, as the mockup's count() writes them. */
const counted = (by: Record<string, number>): string => Object.entries(by).map(([k, n]) => `${k || "(none)"} ${n}`).join(" · ");

/** "0.6 of 2 cores (30%)", "1 of 4 Gi (25%)"; "—" when the peak or the quota is not known. */
function peakOf(r: { peak: number | null; quota: number | null; ratio: number | null }, scale: number, unit: string): string {
  return r.peak === null || r.quota === null ? "—" : `${fmt(r.peak / scale)} of ${fmt(r.quota / scale)} ${unit} (${pct(r.ratio)})`;
}

function statusOf<T>(r: Result<T> & { reload: () => void }, loading: string, error: string): CardStatus | null {
  if (r.state === "loading") return { kind: "loading", text: loading };
  if (r.state === "error") return { kind: "error", title: error, cause: r.cause, retry: r.reload };
  if (r.state === "forbidden") return { kind: "forbidden", title: "Not shown: reports:read is not granted", text: r.detail };
  return null;
}

/** One page of a report, with the pager when it has more than one. */
function pagerOf(page: { from: number; to: number; total: number; nextCursor: string | null; prevCursor: string | null }, busy: boolean, go: (cursor: string | null) => void) {
  if (!page.nextCursor && !page.prevCursor) return undefined;
  return <Pager range={rangeOf(page)} busy={busy} prevDis={!page.prevCursor} nextDis={!page.nextCursor} prev={() => go(page.prevCursor)} next={() => go(page.nextCursor)} />;
}

export function exportRows(data: KpiExport, kpis: KpiView | null): RowView[] {
  const sourceOf = new Map((kpis?.kpis ?? []).map((k) => [k.id, k.source]));
  return data.items.map((k, i) => ({ key: `${k.kpiId}-${k.scope}-${k.scopeValue}-${i}`, cells: [
    { t: k.name }, { t: k.scope === "instance" ? "instance" : `${k.scope} ${k.scopeValue || "(none)"}` },
    { t: k.value === null ? "null: not measured" : kpiValue(k.value, k.unit) }, { t: sourceOf.get(k.kpiId) ?? "—" }] }));
}

export function createdRows(data: NamespacesReport): RowView[] {
  return data.items.map((r) => ({ key: r.requestId, cells: [{ t: r.namespace }, { t: r.clusterId }, { t: r.environment }, { t: r.team ?? "—" }, { t: r.tier ?? "—" }, { t: r.approval },
    { t: r.leadTimeSeconds >= 3600 ? `${fmt(r.leadTimeSeconds / 3600)} h` : `${Math.round(r.leadTimeSeconds / 60)} min` }, { t: dayName(new Date(r.createdAt).toISOString().slice(0, 10)) }] }));
}

export function efficiencyRows(data: QuotaEfficiencyReport): RowView[] {
  return data.items.map((r) => ({ key: `${r.clusterId}/${r.namespace}`, cells: [{ t: r.namespace }, { t: r.clusterId }, { t: r.environment ?? "—" }, { t: pct(r.efficiency) },
    { t: peakOf(r.cpu, 1, "cores") }, { t: peakOf(r.memory, GIB, "Gi") }] }));
}

export function unmanagedRows(data: UnmanagedReport): RowView[] {
  return data.clusters.map((c) => {
    const n = c.counts;
    const figure = (v: number | undefined) => (c.measured && n ? String(v) : "—");
    return { key: c.clusterId, cells: [{ t: c.clusterId }, { t: c.environment }, { t: figure(n?.managed) }, { t: figure(n?.candidate) }, { t: figure(n?.skipped) }, { t: figure(n?.unlabelled) },
      c.measured ? { t: "measured", pill: true, tone: "ok" } : { t: `not measured: ${c.reason ?? "—"}`, pill: true, tone: "bad" }] };
  });
}

export function ReportsCard({ me, kpis }: { me: Me; kpis: KpiView | null }) {
  const can = me.access.permissions.includes(READ);
  const [month, setMonth] = useState<string | null>(null);
  const [createdCursor, setCreatedCursor] = useState<string | null>(null);
  const [effCursor, setEffCursor] = useState<string | null>(null);
  const exp = useKpiExport(month, can);
  // The months exported, from the last answer: a month that fails to load keeps its chips, so another can be picked.
  const [months, setMonths] = useState<string[]>([]);
  const created = useNamespacesReport(createdCursor, can);
  const eff = useEfficiencyReport(effCursor, can);
  const unmanaged = useUnmanagedReport(can);

  const data = exp.state === "ok" ? exp.data : null;
  useEffect(() => { if (data) setMonths(data.months); }, [data]);
  if (!can) return <Card forbidden={`The reports need ${READ}, which ${me.username}'s roles do not grant (${me.roles.join(", ")}). cmapi-operator and cmapi-admin hold it.`} view={null} />;
  const shown = data?.month ?? month;
  const expStatus = statusOf(exp, "Loading the KPI export…", "The KPI export did not load.");
  const none: CardStatus | null = data && data.month === null ? { kind: "forbidden", title: "No month is exported yet", text: "The worker exports a month after it ends." } : null;
  return (
    <Card
      forbidden={null}
      view={{
        months: months.length ? months.map((m) => ({ label: m, on: m === shown, pick: () => setMonth(m) })) : expStatus ?? [],
        exportRows: expStatus ?? none ?? (data ? exportRows(data, kpis) : []),
        exportFoot: `GET /api/v1/reports/kpis${shown ? `?month=${shown}` : ""} · written once for each complete month (UTC) by the worker's kpi_export; a value not measured is null, never 0.`,
        created: statusOf(created, "Loading the namespaces created…", "The namespaces created did not load.") ?? (created.state === "ok" ? {
          head: [`${created.data.total} in 30 days`, counted(created.data.byEnvironment), counted(created.data.byApproval)].filter(Boolean).join(" · "),
          rows: createdRows(created.data), pager: pagerOf(created.data.page, created.refreshing, setCreatedCursor)
        } : { kind: "loading", text: "Loading the namespaces created…" }),
        efficiency: statusOf(eff, "Loading the quota efficiency…", "The quota efficiency did not load.") ?? (eff.state === "ok" ? {
          head: `median ${pct(eff.data.median)} · target ${eff.data.target} · ${eff.data.measured} measured · lowest first`,
          rows: efficiencyRows(eff.data), pager: pagerOf(eff.data.page, eff.refreshing, setEffCursor)
        } : { kind: "loading", text: "Loading the quota efficiency…" }),
        unmanaged: statusOf(unmanaged, "Loading the unmanaged namespaces…", "The unmanaged namespaces did not load.") ?? (unmanaged.state === "ok" ? unmanagedRows(unmanaged.data) : [])
      }}
    />
  );
}
