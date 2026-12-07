// The demo build's cards of the round of PR #936 (#15, #22, #26, #27, #29, #481): the mockup's own view models (nsExtras(),
// tiersView() and capExtras() of mockups/portal/Main.dc.html, through src/model/logic.generated.js) passed to the components that
// the portal renders too (src/components/quotas/), so the parity test of the demo holds the portal's markup to the mockup.
import { AnalysisCard, AnalysisListCard, DriftCard, FleetHistoryCard, LimitsCard, MetadataCard, ReportsCard, RolesCard, SizeCheckCard, TierCatalogCard } from "../components/quotas/cards";
import { RoundPanel } from "../components/quotas/parts";
import type { CellRow, RoundView } from "../components/quotas/parts";
import type { ReactNode } from "react";
import type { TabProps } from "../model/types";

/** The mockup's rows of cells(), as the components take them. */
const rowsOf = (rows: any[]): CellRow[] => rows.map((r: any) => ({ cells: r.cells.map((c: any) => ({ t: c.t, tone: c.tone, pill: c.pill, btn: c.btn, aria: c.aria, pick: c.pick })) }));

/** The mockup's roundPanel() as a RoundView; null while no confirmation of this card is open. */
function roundOf(prefix: string, p: any): ReactNode {
  if (!p.show) return null;
  const panel: RoundView = {
    title: p.title, lede: p.lede, danger: p.tone === "danger", rows: p.rows,
    fields: p.fields.map((f: any) => ({ id: f.id, label: f.label, kind: f.isArea ? "area" : f.isDate ? "date" : "text", value: f.value, hint: f.hint,
      min: f.min || undefined, max: f.max || undefined, onChange: (value: string) => f.onChange({ target: { value } }) })),
    busy: null,
    note: p.hasNote ? { tone: p.noteTone, title: p.noteTitle, text: p.noteText } : null,
    list: p.hasList ? p.list.map((c: any) => ({ s: c.s, mark: c.mark, main: c.l, note: c.n })) : [],
    body: p.hasBody ? p.body : null,
    alt: p.hasAlt ? { label: p.altLabel, onClick: p.alt } : null,
    asking: p.asking ? { check: p.hasCheck ? p.check : null, confirm: { label: p.confirmLabel, locked: p.locked === "true", loading: false, onClick: p.confirm },
      keep: { label: p.keepLabel, onClick: p.keep }, status: p.status } : null,
    done: p.done ? { tone: p.resultTone, title: p.resultTitle, text: p.resultText, body: p.resultBody, actions: [{ label: p.flipLabel, onClick: p.flip }, { label: "Close", onClick: p.keep }] } : null
  };
  return <RoundPanel prefix={prefix} panel={panel} />;
}

/** The namespace detail's cards, under the Service accounts card, in the mockup's order. */
export function NamespaceRound({ v }: TabProps) {
  const { nx, qd } = v;
  const r = nx.rec;
  return (
    <>
      <DriftCard v={{ ns: qd.ns, cluster: qd.cluster, state: nx.drift.state, tone: nx.drift.tone ?? "", text: nx.drift.text ?? "", rows: rowsOf(nx.drift.rows), compared: nx.drift.compared }} />
      <AnalysisCard v={{
        ns: qd.ns, tone: nx.an.tone, head: `${nx.an.kind} · ${nx.an.verdict}`, reason: nx.an.reason, usage: rowsOf(nx.an.usage), day: nx.an.day,
        rec: r.has ? {
          id: r.id, rows: r.rows, closed: r.closed ? r.closedText : null,
          apply: r.applyOn || r.applyOff ? { on: !!r.applyOn, why: r.applyWhy, start: r.apply } : null,
          dismiss: r.dismissOn || r.dismissOff ? { on: !!r.dismissOn, why: r.dismissWhy, start: r.dismiss } : null,
          round: nx.at.rec ? roundOf("nx-rec", nx.panel) : null
        } : null
      }} />
      <LimitsCard v={{ ns: qd.ns, tier: qd.tier, rows: rowsOf(nx.limits.rows), note: nx.limits.note, act: { on: !!nx.limits.canAct, why: nx.limits.why, patch: nx.limits.patch, put: nx.limits.put },
        round: nx.at.limits ? roundOf("nx-lim", nx.panel) : null }} />
      <MetadataCard v={{ ns: qd.ns, rows: rowsOf(nx.meta) }} />
      <RolesCard v={{ ns: qd.ns, roles: rowsOf(nx.roles), bindings: rowsOf(nx.rbs) }} />
    </>
  );
}

/** The tier catalog, under the namespace detail. */
export function TierRound({ v }: TabProps) {
  const t = v.tr;
  return (
    <TierCatalogCard v={{
      range: t.range, opts: t.opts, rows: rowsOf(t.rows), states: t.states, ns: rowsOf(t.ns), none: t.none,
      run: t.canRun || t.runOff ? { on: !!t.canRun, why: t.why, label: t.runLabel, start: t.runStart } : null,
      round: roundOf("tr-run", t.panel), call: t.call
    }} />
  );
}

/** The Capacity tab's cards, under the Clusters table, in the mockup's order. */
export function CapacityRound({ v }: TabProps) {
  const c = v.cx;
  return (
    <>
      <FleetHistoryCard v={{ histCols: c.histCols, hist: rowsOf(c.hist), fc: rowsOf(c.fc) }} />
      <SizeCheckCard v={{ clusterOpts: c.chk.clusterOpts, tierOpts: c.chk.tierOpts, go: c.chk.go, busy: false, call: c.chk.call,
        result: c.chk.has ? { tone: c.chk.tone ?? "", title: c.chk.title, text: c.chk.text, body: c.chk.body } : null }} />
      <ReportsCard v={{ kinds: c.rep.kinds, forbidden: c.rep.forbidden ? c.rep.forbiddenText : null, rows: rowsOf(c.rep.rows),
        table: c.rep.has ? { label: "Placement backtests", cols: ["Period", "Placements", "Breaches", "Better scored elsewhere", "Unknown", "Target"] } : null,
        empty: c.rep.empty ? c.rep.emptyText : null, call: c.rep.call }} />
      <AnalysisListCard v={{ recs: c.an.recs, clusterOpts: c.an.clusterOpts, kinds: c.an.kinds, down: c.an.down ? c.an.downText : null, rows: rowsOf(c.an.rows), none: c.an.none,
        sweep: { on: !!c.an.sweep.offered, why: c.an.sweep.why, start: c.an.sweepStart }, round: roundOf("cx-sweep", c.panel), call: c.an.call, range: c.an.range }} />
    </>
  );
}
