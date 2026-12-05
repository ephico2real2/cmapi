// The Capacity tab's cards of the approved round of PR #936 on the API, under the Clusters table: the commitment of the last 7
// days with the forecast (#27), Check a size (#27), the stored reports (#29) and the usage analysis by cluster with Run sweep now
// (#27). The words are the mockup's (mockups/portal/Main.dc.html, capExtras()); MOCKUP-CONTRACT.md lists what differs, and why.
// Each card is read with its own permission (capacity:read; reports:read for the reports) and Run sweep now is offered by
// operations:run in the cluster's environment (decision 24).
import { Alert, AlertActionLink, EmptyState, EmptyStateBody, Skeleton, Stack } from "@patternfly/react-core";
import { LockIcon } from "@patternfly/react-icons";
import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { useCatalog, useMe } from "../api/hooks";
import type { CapacityCluster, CapacityPage, Me, Result } from "../api/hooks";
import { ANALYSIS_PAGE, useAnalysisList, useCapacityCheck, useCapacityReports, useFleetHistory, useForecast, useOpenRecommendations, useRunSweep } from "../api/hooks/quotas";
import type { CapacityCheck, Forecast, Kind } from "../api/hooks/quotas";
import { PERMISSION } from "../api/permissions.generated";
import { AnalysisListCard, FleetHistoryCard, ReportsCard, SizeCheckCard } from "../components/quotas/cards";
import { btnCell, cell, pillCell } from "../components/quotas/parts";
import type { CellRow } from "../components/quotas/parts";
import type { Choice } from "../components/ui";
import { deniedCode, grantsIn } from "./access";
import { dayName, isoDay } from "./format";
import type { PortalConfig } from "./config";
import { DirectRound, J, useOpened } from "./rounds";
import type { RoundText } from "./rounds";
import type { TabId } from "./route";

const P = {
  reports: PERMISSION["GET /api/v1/capacity/reports"],
  sweep: PERMISSION["POST /api/v1/clusters/{cluster_id}/analysis/sweeps:run"]
} as const;
const pct = (x: number | null | undefined): string => (x === null || x === undefined ? "—" : `${Math.round(x * 100)}%`);
/** The tone of a verdict's pill, as the Quotas tab's (QuotasTab.tsx, VERDICT_TONE). */
const VERDICT_TONE: Record<string, string> = { "quota-tight": "bad", idle: "info", "quota-oversized": "warn", "requests-oversized": "warn", "right-sized": "ok", "insufficient-data": "" };
const KINDS: Kind[] = ["risk", "waste", "info", "ok"];

/** A card's section while its read has no answer, is refused or failed, in the words of the other cards of the tab. */
function gateOf<T>(r: Result<T> & { reload: () => void }, what: { loading: string; forbidden: string; error: string }): ReactNode | undefined {
  if (r.state === "loading") return <Stack hasGutter><span role="status">{what.loading}</span><Skeleton /></Stack>;
  if (r.state === "forbidden") return <EmptyState variant="xs" headingLevel="h4" titleText={what.forbidden} icon={LockIcon}><EmptyStateBody>{r.detail}</EmptyStateBody></EmptyState>;
  if (r.state === "error") return <Alert variant="danger" isInline title={what.error} actionLinks={<AlertActionLink onClick={r.reload}>Try again</AlertActionLink>}>{r.cause}</Alert>;
  return undefined;
}

export function CapacityRound({ page, config, open }: { page: CapacityPage; config: PortalConfig; open: (tab: TabId, values?: Record<string, string>) => void }) {
  const me = useMe();
  if (me.state !== "ok") return null;
  return (
    <>
      <History />
      {page.clusters.length > 0 && <SizeCheck page={page} />}
      <Reports me={me.data} config={config} />
      {page.clusters.length > 0 && <AnalysisByCluster page={page} me={me.data} open={open} />}
    </>
  );
}

/** "Today" and the six days before it, oldest first, as the mockup's columns: "Nov 28" … "Today". */
const lastWeek = (now: Date): string[] => [6, 5, 4, 3, 2, 1, 0].map((d) => isoDay(now, -d));

/** "61% · +0.21 pt a day": a commitment now and its trend. */
const trend = (now: number | null, slope: number | null): string => (now === null ? "—" : `${pct(now)}${slope === null ? "" : ` · ${slope >= 0 ? "+" : ""}${(slope * 100).toFixed(2)} pt a day`}`);
/** Days until a target: "past warn" at 0, "not rising" when the trend does not reach it. */
const daysTo = (d: number | null): string => (d === null ? "not rising" : `${Math.round(d)} days`);

function forecastRows(f: Forecast): CellRow[] {
  return f.groups.map((g) => {
    if (g.state !== "ok") return { key: g.name, cells: [cell(g.name), pillCell(g.state), cell(`${g.historyDays} days`), cell("—"), cell("—"), cell("—"), cell("—")] };
    const c = g.cpu, m = g.memory;
    return { key: g.name, cells: [cell(g.name), pillCell("ok", "ok"), cell(`${g.historyDays} days`), cell(trend(c.commitmentNow, c.commitmentSlopePerDay)),
      c.daysToWarn === 0 ? pillCell("past warn", "warn") : cell(daysTo(c.daysToWarn)), cell(c.daysToCritical === 0 ? "past critical" : daysTo(c.daysToCritical)),
      cell(`${pct(m.commitmentNow)} · ${m.daysToWarn === 0 ? "past warn" : m.daysToWarn === null ? "not rising" : `${Math.round(m.daysToWarn)} days to warn`}`)] };
  });
}

function History() {
  const history = useFleetHistory(true);
  const forecast = useForecast(true);
  const days = lastWeek(new Date());
  const h = history.state === "ok" ? history.data : null;
  const hist: CellRow[] = (h?.groups ?? []).map((g) => ({
    key: g.name,
    cells: [cell(g.name), ...days.map((day) => {
      const point = g.points.find((p) => p.at.slice(0, 10) === day);
      return cell(point?.cpu?.commitment === null || point?.cpu?.commitment === undefined ? "—" : pct(point.cpu.commitment));
    })]
  }));
  return (
    <FleetHistoryCard v={{
      histCols: ["Environment", ...days.map((d, i) => (i === days.length - 1 ? "Today" : dayName(d)))], hist,
      fc: forecast.state === "ok" ? forecastRows(forecast.data) : [],
      gate: gateOf(history, { loading: "Loading the commitment history…", forbidden: "You do not have permission to see the capacity history.", error: "The capacity history did not load." }),
      fcGate: gateOf(forecast, { loading: "Loading the forecast…", forbidden: "You do not have permission to see the forecast.", error: "The forecast did not load." })
    }} />
  );
}

/** The named tiers of one environment of the catalog, in its order, with their sizes: the size check's choices. */
function tiersIn(catalog: Record<string, unknown> | undefined, env: string): { name: string; sub: string }[] {
  const list = (catalog?.[env] as { tiers?: { name?: unknown; custom?: unknown; order?: unknown; quota?: Record<string, string> }[] } | undefined)?.tiers ?? [];
  return [...list].sort((a, b) => Number(a.order ?? 0) - Number(b.order ?? 0)).filter((t): t is typeof t & { name: string } => typeof t.name === "string" && t.custom !== true)
    .map((t) => ({ name: t.name, sub: `${t.quota?.["requests.cpu"] ?? "—"} cores · ${t.quota?.["requests.memory"] ?? "—"}` }));
}

const CHECK_TONE: Record<CapacityCheck["status"], string> = { fits: "ok", warn: "warn", exceeded: "bad", unknown: "" };

/** Check a size (#27): a cluster and a tier, then POST /api/v1/capacity:check. Advice: it holds nothing. */
function SizeCheck({ page }: { page: CapacityPage }) {
  const catalog = useCatalog();
  const checkSize = useCapacityCheck();
  const [clusterId, setClusterId] = useState(page.clusters[0].clusterId);
  const cluster: CapacityCluster = page.clusters.find((c) => c.clusterId === clusterId) ?? page.clusters[0];
  const tiers = tiersIn(catalog.state === "ok" ? catalog.data.environments as Record<string, unknown> : undefined, cluster.env ?? "");
  const [chosen, setChosen] = useState<string | null>(null);
  const tier = chosen && tiers.some((t) => t.name === chosen) ? chosen : tiers.find((t) => t.name === "medium")?.name ?? tiers[0]?.name ?? "small";
  const result = useRef<HTMLDivElement>(null);
  // The answer belongs to the cluster and tier it was asked for: a new choice is a new question, as the mockup's setChk().
  const [askedFor, setAskedFor] = useState<string | null>(null);
  const shown = askedFor === `${cluster.clusterId}/${tier}` && checkSize.asked?.clusterId === cluster.clusterId && checkSize.asked?.tier === tier ? checkSize : null;
  useEffect(() => { if (shown && shown.state !== "sending" && shown.state !== "idle") result.current?.focus(); }, [shown?.state]);
  const go = () => {
    setAskedFor(`${cluster.clusterId}/${tier}`);
    checkSize.check(cluster.clusterId, tier).catch(() => undefined);
  };
  const answer = !shown ? null
    : shown.state === "ok" ? (() => {
      const a = shown.data;
      const text = a.status === "unknown" ? `${a.clusterId} has no fresh complete snapshot (${a.reason ?? "no reason given"}): the check cannot say it fits.`
        : `Tier ${tier} on ${a.clusterId}: CPU ${pct(cluster.cpu.commitment)} → ${pct(a.commitment?.cpu)}, memory ${pct(cluster.memory.commitment)} → ${pct(a.commitment?.memory)} committed; bound by ${a.bindingResource ?? "—"}. Advisory: nothing is held.`;
      return { tone: CHECK_TONE[a.status], title: `200 OK · ${a.status}`, text, body: `HTTP 200 · application/json\n${J(a)}` };
    })()
      : shown.state === "refused" ? { tone: "bad", title: `${shown.status} ${shown.code}`, text: shown.detail, body: "" }
        : shown.state === "error" ? { tone: "bad", title: "The check did not complete.", text: shown.cause, body: "" } : null;
  return (
    <SizeCheckCard v={{
      clusterOpts: page.clusters.map((c): Choice => ({ label: c.clusterId, on: c.clusterId === cluster.clusterId, pick: () => { setClusterId(c.clusterId); setAskedFor(null); } })),
      tierOpts: tiers.map((t): Choice => ({ label: t.name, sub: t.sub, on: t.name === tier, pick: () => { setChosen(t.name); setAskedFor(null); } })),
      go, busy: shown?.state === "sending", result: answer, resultRef: result,
      call: `POST /api/v1/capacity:check · ${JSON.stringify({ clusterId: cluster.clusterId, tier })}`
    }} />
  );
}

type ReportKind = "placement-backtest" | "rebalance";
const REPORT_KINDS: [ReportKind, string][] = [["placement-backtest", "Placement backtests"], ["rebalance", "Rebalance reports"]];
const num = (x: unknown): string => (typeof x === "number" ? String(x) : "—");

/** The stored reports (#29). reports:read in any environment reads them, each row of the caller's environments (capacity/reports.py). */
function Reports({ me, config }: { me: Me; config: PortalConfig }) {
  const [kind, setKind] = useState<ReportKind>("placement-backtest");
  const can = me.access.permissions.includes(P.reports);
  const reports = useCapacityReports(kind, can);
  const items = reports.state === "ok" ? reports.data.items : [];
  const rows: CellRow[] = items.map((r) => {
    const s = r.summary;
    if (kind === "rebalance") return { key: r.createdAt, cells: [cell(`${r.periodStart} → ${r.periodEnd}`), cell(num(s.clusters)), cell(num(s.aboveTarget)), cell(num(s.candidates)), cell(num(s.withDestination)), cell(num(s.skipped))] };
    const breaches = typeof s.breaches === "number" ? s.breaches : 0;
    return { key: r.createdAt, cells: [cell(`${r.periodStart} → ${r.periodEnd}`), cell(num(s.placements)), breaches ? pillCell(String(breaches), "bad") : cell("0"), cell(num(s.betterScored)), cell(num(s.unknown)),
      s.met === false ? pillCell("missed", "bad") : s.met === true ? pillCell("met: 0 breaches", "ok") : pillCell("not known yet")] };
  });
  return (
    <ReportsCard v={{
      kinds: REPORT_KINDS.map(([id, label]): Choice => ({ label, on: id === kind, pick: () => setKind(id) })),
      forbidden: can ? null : `The stored reports need ${P.reports}, which ${me.username}'s roles do not grant (${me.roles.join(", ")}). cmapi-operator and cmapi-admin hold it: ask the platform team.`,
      rows, table: kind === "rebalance" ? { label: "Rebalance reports", cols: ["Period", "Clusters", "Above target", "Candidates", "With a destination", "Skipped"] }
        : { label: "Placement backtests", cols: ["Period", "Placements", "Breaches", "Better scored elsewhere", "Unknown", "Target"] },
      empty: can && reports.state === "ok" && !items.length ? (kind === "rebalance" ? `No rebalance report is stored for the ${config.instance} instance yet. The weekly rebalance run writes one.`
        : `No placement backtest is stored for the ${config.instance} instance yet. The daily backtest writes one.`) : null,
      call: `GET /api/v1/capacity/reports?kind=${kind}`,
      gate: can ? gateOf(reports, { loading: "Loading the stored reports…", forbidden: "You do not have permission to see the stored reports.", error: "The stored reports did not load." }) : undefined
    }} />
  );
}

/** The usage analysis of one cluster (#27): its namespaces of one verdict kind, Open in Quotas, and Run sweep now. */
function AnalysisByCluster({ page, me, open }: { page: CapacityPage; me: Me; open: (tab: TabId, values?: Record<string, string>) => void }) {
  const [clusterId, setClusterId] = useState(page.clusters[0].clusterId);
  const [kind, setKind] = useState<Kind>("risk");
  const cluster = page.clusters.find((c) => c.clusterId === clusterId) ?? page.clusters[0];
  const rows = useAnalysisList(cluster.clusterId, kind, true);
  // The counts of each kind: the answer counts over its filters, the kind among them, so the chips read the answer with no kind.
  const every = useAnalysisList(cluster.clusterId, null, true);
  const recs = useOpenRecommendations(cluster.clusterId, true);
  const rounds = useOpened<"sweep">("cx-analysis");
  const env = cluster.env ?? "";
  const p = rows.state === "ok" ? rows.data : null;
  const counts = every.state === "ok" ? every.data.counts : null;
  const n = recs.state === "ok" ? recs.data.items.length : null;
  const down = cluster.state === "unreachable" || cluster.state === "not-imported"
    ? `${cluster.clusterId} is ${cluster.state === "unreachable" ? "unreachable" : "not imported"}: the last sweep's verdicts stay, dated, and the next sweep skips it.` : null;
  const sweepOn = grantsIn(me.access, P.sweep, env);
  const o = rounds.opened;
  const notSwept = p && p.state !== "ok" ? p.reason ?? p.state : null;
  return (
    <AnalysisListCard v={{
      recs: n === null ? "…" : `${n} open recommendation${n === 1 ? "" : "s"} on ${cluster.clusterId}`,
      clusterOpts: page.clusters.map((c): Choice => ({ label: c.clusterId, on: c.clusterId === cluster.clusterId, pick: () => { setClusterId(c.clusterId); rounds.drop(); } })),
      kinds: KINDS.map((k): Choice => ({ label: k, n: counts ? String(counts[k] ?? 0) : "…", on: k === kind, pick: () => setKind(k) })),
      down,
      rows: (p?.items ?? []).map((r) => ({ key: r.name, cells: [cell(r.name), cell(r.team), pillCell(`${r.verdict}${r.resources.length === 1 ? ` · ${r.resources[0]}` : ""}`, VERDICT_TONE[r.verdict] ?? ""), cell(r.kind),
        cell(r.recommendationId ?? "—"), btnCell("Open in Quotas", `Open in Quotas: ${r.name}`, () => open("quotas", { ns: `${r.clusterId}/${r.name}` }))] })),
      none: !!p && p.state === "ok" && p.items.length === 0,
      sweep: sweepOn ? { on: true, why: "", start: () => rounds.start("sweep", "cx-sweep-panel", "Run sweep now") }
        : { on: false, why: `Run sweep now needs ${P.sweep} in ${env}. The API answers ${deniedCode(me, P.sweep, true)}.`, start: () => undefined },
      round: o ? <SweepRound key={o.n} cluster={cluster} close={rounds.close} /> : null,
      call: `GET /api/v1/clusters/${cluster.clusterId}/analysis/namespaces?kind=${kind}&limit=${ANALYSIS_PAGE} · GET …/analysis/recommendations?state=open`,
      range: p ? (p.page.total ? `${p.page.from}–${p.page.to} of ${p.page.total}` : "0 namespaces") : "…",
      gate: gateOf(rows, { loading: "Loading the usage analysis…", forbidden: "You do not have permission to see the usage analysis.", error: "The usage analysis did not load." })
        ?? (notSwept ? <span>{notSwept}</span> : undefined)
    }} />
  );
}

function SweepRound({ cluster, close }: { cluster: CapacityCluster; close: () => void }) {
  const sweep = useRunSweep();
  const env = cluster.env ?? "";
  const text: RoundText = {
    prefix: "cx-sweep", confirmLabel: "Run sweep now", keepLabel: "Not now",
    title: `Run ${cluster.clusterId}'s usage sweep now?`,
    lede: `The worker reads ${cluster.clusterId}'s namespaces from its Thanos at one instant, outside the off-peak hour, replaces today's verdicts and remakes the recommendations. It is one query per measure over 14 days, so it is not free: run it after a change you need judged today.`,
    rows: [{ k: "Call", v: `POST /api/v1/clusters/${cluster.clusterId}/analysis/sweeps:run` }, { k: "Permission", v: `${P.sweep} in ${env}` }]
  };
  return (
    <DirectRound text={text} specs={[]} initial={{}} todo={() => []} outcome={sweep} close={close}
      send={() => { sweep.run(cluster.clusterId).catch(() => undefined); }}
      doneOf={(r) => ({ title: `202 Accepted · ${r.queued ? "queued" : "already queued"}`,
        text: r.queued ? "The verdicts above change when the sweep completes." : "A sweep of this cluster was already waiting: it runs once, and the verdicts above change when it completes.",
        body: `HTTP 202 · application/json (excerpt)\n${J(r)}` })}
      refusedOf={(code, detail) => (code === "plugin-disabled" ? `${detail}. Nothing was queued. The verdicts of the last sweep stay.` : `${detail} Nothing was queued.`)}
      failedText="Nothing was queued. Run it again: a sweep already waiting is not queued twice." />
  );
}
