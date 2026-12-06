// The cards of the approved round of PR #936 for the Quotas tab (the namespace detail's drift, usage and analysis with the
// recommendation, container limits, labels and annotations, Roles and RoleBindings, and the tier catalog) and the Capacity tab
// (the history and forecast, the size check, the stored reports and the usage analysis by cluster), as view models in the
// shape of the mockup's renderVals() (nsExtras(), tiersView(), capExtras() of mockups/portal/Main.dc.html). The demo passes
// the mockup's own values; the portal builds the same shapes from the API (src/portal/QuotasRound.tsx, CapacityRound.tsx).
// `gate` is the portal's: a loading line, a refusal or an error shown in place of the data, which the mockup's model never has.
import { Button, Flex, FlexItem, Stack } from "@patternfly/react-core";
import type { ReactNode, Ref } from "react";
import { Callout, Choices, Code, Empty, Filter, KV, Panel, Pill, Small } from "../ui";
import type { Choice } from "../ui";
import { CellsTable, Labelled, OffButton } from "./parts";
import type { CellRow } from "./parts";

/** An action's offer: on, or off with the API's words for why. */
export interface Offer { on: boolean; why: string }


export interface DriftView { ns: string; cluster: string; state: string; tone: string; text: string; rows: CellRow[]; compared: string; gate?: ReactNode }

/** Drift from Git (#15): where the cluster differs from what cmapi owns in Git, as GET .../drift reads it live (decision 28). */
export function DriftCard({ v }: { v: DriftView }) {
  return (
    <Panel id="nx-drift" focusable title={`Drift from Git · ${v.ns}`} pill={v.gate ? undefined : <Pill tone={v.tone}>{v.state}</Pill>}>
      {v.gate ?? (
        <>
          <Small>{v.text}</Small>
          {v.rows.length > 0 && <CellsTable label="Differences from Git" cols={["Object", "Field", "Git", "Live"]} rows={v.rows} wrap />}
        </>
      )}
      <Small>{`GET /api/v1/clusters/${v.cluster}/namespaces/${v.ns}/drift (objects:read): cmapi's own read of the cluster beside Git, compared on ${v.compared}.`}</Small>
    </Panel>
  );
}

export interface RecommendationView {
  id: string;
  rows: { k: string; v: string }[];
  /** "Not open any more", with what closed it. */
  closed: string | null;
  /** Apply and Dismiss: null when the recommendation is not open. */
  apply: (Offer & { start: () => void }) | null;
  dismiss: (Offer & { start: () => void }) | null;
  /** The confirmation open in the card (a RoundPanel), or nothing. */
  round: ReactNode;
}

export interface AnalysisView { ns: string; tone: string; head: string; reason: string; usage: CellRow[]; day: string; rec: RecommendationView | null; gate?: ReactNode }

/** Usage and analysis (#27), with the recommendation and its Apply and Dismiss (#29), which replace "Use this size" (decision 24). */
export function AnalysisCard({ v }: { v: AnalysisView }) {
  const r = v.rec;
  return (
    <Panel id="nx-analysis" focusable title={`Usage and analysis · ${v.ns}`} pill={v.gate ? undefined : <Pill tone={v.tone}>{v.head}</Pill>}>
      {v.gate ?? (
        <>
          <span>{v.reason}</span>
          <CellsTable label="Usage over 14 days" cols={["Resource", "Now", "Mean", "p95", "Peak", "Requested", "Quota"]} rows={v.usage} />
          <Small>{`${v.day}. GET …/namespaces/${v.ns}/usage?window=14d and …/analysis (capacity:read).`}</Small>
          {r && (
            <Stack hasGutter>
              <b>{`Recommendation ${r.id}`}</b>
              <KV rows={r.rows} />
              {r.closed !== null && <div role="status"><Callout tone="ok" title="Not open any more">{r.closed}</Callout></div>}
              {(r.apply || r.dismiss) && (
                <Flex gap={{ default: "gapSm" }} alignItems={{ default: "alignItemsFlexStart" }}>
                  {r.apply && (r.apply.on
                    ? <FlexItem><Button variant="primary" onClick={r.apply.start}>Apply</Button></FlexItem>
                    : <FlexItem><OffButton id="nx-apply-why" label="Apply" why={r.apply.why} /></FlexItem>)}
                  {r.dismiss && (r.dismiss.on
                    ? <FlexItem><Button variant="secondary" onClick={r.dismiss.start}>Dismiss</Button></FlexItem>
                    : <FlexItem><OffButton id="nx-dismiss-why" label="Dismiss" why={r.dismiss.why} /></FlexItem>)}
                </Flex>
              )}
              {r.round}
              <Small>POST …/recommendations/{"{rid}"}:apply (quotas:write): ?dryRun=true for its plan, then the request with If-Match and an Idempotency-Key. POST …/recommendations/{"{rid}"}:dismiss (quotas:write) with a reason and an end date; it has no dry run.</Small>
            </Stack>
          )}
        </>
      )}
    </Panel>
  );
}

export interface LimitsView {
  ns: string;
  tier: string;
  rows: CellRow[];
  note: string;
  /** Change some limits (PATCH) and Set every limit (PUT); off with why. */
  act: Offer & { patch: () => void; put: () => void };
  /** The confirmation open in the card (a RoundPanel), or nothing. */
  round: ReactNode;
  gate?: ReactNode;
}

/** Container limits (#22): the tier's values, Git's and the cluster's, and the PATCH and PUT of .../limitrange. */
export function LimitsCard({ v }: { v: LimitsView }) {
  return (
    <Panel id="nx-limits" focusable title={`Container limits · ${v.ns}`} pill={<Pill>{`tier ${v.tier}`}</Pill>}>
      {v.gate ?? (
        <>
          <CellsTable label="Container limits" cols={["Key", "Tier", "Git", "Live"]} rows={v.rows} />
          <Small>{v.note}</Small>
          {v.act.on ? (
            <Flex gap={{ default: "gapSm" }}>
              <FlexItem><Button variant="secondary" onClick={v.act.patch}>Change some limits</Button></FlexItem>
              <FlexItem><Button variant="secondary" onClick={v.act.put}>Set every limit</Button></FlexItem>
            </Flex>
          ) : <OffButton id="nx-lim-why" label="Change some limits" why={v.act.why} />}
          {v.round}
        </>
      )}
      <Small>{`GET …/namespaces/${v.ns}/limitrange (objects:read). PATCH changes some values and PUT sets the whole set (quotas:write), each with its dry run, If-Match and an Idempotency-Key. Only a namespace on the custom tier takes values of its own.`}</Small>
    </Panel>
  );
}

export interface MetadataView { ns: string; rows: CellRow[]; note?: string; gate?: ReactNode }

/** Labels and annotations (#481), read only: the Namespaces tab is the one editor (decision 24, answer 3). */
export function MetadataCard({ v }: { v: MetadataView }) {
  return (
    <Panel id="nx-meta" focusable title={`Labels and annotations · ${v.ns}`} pill={<Pill>Git beside the cluster</Pill>}>
      {v.gate ?? <CellsTable label="Labels and annotations" cols={["Key", "Kind", "Owner", "Git", "Live"]} rows={v.rows} wrap />}
      {v.note && <Small>{v.note}</Small>}
      <Small>{`GET …/namespaces/${v.ns}/metadata (objects:read): each key with who owns it. The portal's Namespaces tab changes them.`}</Small>
    </Panel>
  );
}

export interface RolesView { ns: string; roles: CellRow[]; bindings: CellRow[]; notes?: string[]; gate?: ReactNode }

/** Roles and role bindings (#15), read live: each binding as it is, with who made it (no finding: the owner's decision 29, #986). */
export function RolesCard({ v }: { v: RolesView }) {
  return (
    <Panel id="nx-roles" focusable title={`Roles and role bindings · ${v.ns}`} pill={<Pill>read live</Pill>}>
      {v.gate ?? (
        <>
          <CellsTable label="Roles" cols={["Role", "What it allows"]} rows={v.roles} wrap />
          <CellsTable label="Role bindings" cols={["RoleBinding", "Role", "Subject", "Managed by"]} rows={v.bindings} wrap />
          {(v.notes ?? []).map((n) => <Small key={n}>{n}</Small>)}
        </>
      )}
      <Small>{`GET …/namespaces/${v.ns}/roles and …/rolebindings (objects:read): each binding as it is, with who made it.`}</Small>
    </Panel>
  );
}

export interface TierCatalogView {
  range: string;
  opts: Choice[];
  rows: CellRow[];
  states: Choice[];
  ns: CellRow[];
  none: boolean;
  /** Re-render: on with its label, off with why, or null when on and nothing is outdated. */
  run: (Offer & { label: string; start: () => void }) | null;
  /** The confirmation open in the card (a RoundPanel), or nothing. */
  round: ReactNode;
  call: string;
  gate?: ReactNode;
  /** The namespaces' own loading or error state, under the tier's values. */
  nsGate?: ReactNode;
}

/** The tier catalog (#26): one tier's values in each environment, its namespaces, and the tiers-rerender operation. */
export function TierCatalogCard({ v }: { v: TierCatalogView }) {
  return (
    <Panel id="tier-card" focusable title="Tier catalog" pill={<Pill>{v.range}</Pill>}>
      <Choices label="Catalog tier" options={v.opts} />
      {v.gate ?? (
        <CellsTable label="The tier in each environment" rows={v.rows}
          cols={["Environment", "requests.cpu", "requests.memory", "pods", "requests.storage", "Container default (cpu / memory)", "Default request", "Max"]} />
      )}
      <Filter label="Its namespaces" options={v.states} />
      {v.nsGate ?? (
        <>
          <CellsTable label="Namespaces on the tier" cols={["Namespace", "Cluster", "Env", "Team", "State"]} rows={v.ns} />
          {v.none && <Empty>No namespace on this tier is in this state.</Empty>}
        </>
      )}
      {v.run && (v.run.on ? <div><Button variant="secondary" onClick={v.run.start}>{v.run.label}</Button></div>
        : <OffButton id="tr-run-why" label="Re-render outdated" why={v.run.why} />)}
      {v.round}
      <Small>{`${v.call} (objects:read). A namespace is outdated when its ResourceQuota's tier hash is not the catalog's; the tiers-rerender operation (POST /api/v1/operations, operations:run) renders it again through ordinary requests.`}</Small>
    </Panel>
  );
}

export interface FleetView { histCols: string[]; hist: CellRow[]; fc: CellRow[]; gate?: ReactNode; fcGate?: ReactNode }

/** CPU commitment over the last 7 days, and the forecast (#27). */
export function FleetHistoryCard({ v }: { v: FleetView }) {
  return (
    <Panel id="cx-history" focusable title="CPU commitment · last 7 days" pill={<Pill>daily</Pill>}>
      {v.gate ?? <CellsTable label="CPU commitment by day" cols={v.histCols} rows={v.hist} />}
      <b>Forecast · 90-day window</b>
      {v.fcGate ?? <CellsTable label="Forecast" cols={["Environment", "State", "History", "CPU now · trend", "CPU to warn", "CPU to critical", "Memory now · to warn"]} rows={v.fc} />}
      <Small>GET /api/v1/capacity/history?groupBy=environment&amp;resolution=1d and GET /api/v1/capacity/forecast?groupBy=environment (capacity:read). A forecast needs 30 days of history; with less it says insufficient-history, never a guess.</Small>
    </Panel>
  );
}

export interface SizeCheckView {
  clusterOpts: Choice[];
  tierOpts: Choice[];
  go: () => void;
  busy: boolean;
  result: { tone: string; title: string; text: string; body: string } | null;
  call: string;
  resultRef?: Ref<HTMLDivElement>;
}

/** Check a size (#27): POST /api/v1/capacity:check. Advice only: it holds nothing, so it has no confirmation. */
export function SizeCheckCard({ v }: { v: SizeCheckView }) {
  return (
    <Panel id="cx-check" focusable title="Check a size">
      <Small>Would a namespace of this size fit a cluster now? The answer is advice: nothing is held, and placement checks again when a request is made.</Small>
      <Labelled label="Cluster" name="Cluster to check" options={v.clusterOpts} />
      <Choices label="Size" options={v.tierOpts} />
      <div><Button variant="secondary" isLoading={v.busy} onClick={v.go}>Check</Button></div>
      <div ref={v.resultRef} tabIndex={-1} role="status" className="cp-live">
        {v.result && <Callout tone={v.result.tone} title={v.result.title}>{v.result.text}</Callout>}
      </div>
      {v.result && v.result.body && <Code text={v.result.body} />}
      <Small>{`${v.call} (capacity:read). It changes nothing, so it needs no confirmation.`}</Small>
    </Panel>
  );
}

export interface ReportsView {
  kinds: Choice[];
  forbidden: string | null;
  rows: CellRow[];
  /** The rows' table: the mockup's placement backtests, or the rebalance reports. */
  table: { label: string; cols: string[] } | null;
  empty: string | null;
  call: string;
  gate?: ReactNode;
}

/** The stored reports (#29): placement backtests and rebalance reports (reports:read). */
export function ReportsCard({ v }: { v: ReportsView }) {
  return (
    <Panel id="cx-reports" focusable title="Stored reports">
      <Choices label="Report kind" options={v.kinds} />
      {v.forbidden !== null && <Callout tone="info" title="Not shown: reports:read is not granted">{v.forbidden}</Callout>}
      {v.gate ?? (
        <>
          {v.table && v.rows.length > 0 && <CellsTable label={v.table.label} cols={v.table.cols} rows={v.rows} />}
          {v.empty && <Empty>{v.empty}</Empty>}
        </>
      )}
      <Small>{`${v.call} (reports:read). A backtest replays 30 days of placements on the snapshots that followed, to show whether a placed namespace would have breached its cluster.`}</Small>
    </Panel>
  );
}

export interface AnalysisListView {
  recs: string;
  clusterOpts: Choice[];
  kinds: Choice[];
  down: string | null;
  rows: CellRow[];
  none: boolean;
  sweep: Offer & { start: () => void };
  /** The confirmation open in the card (a RoundPanel), or nothing. */
  round: ReactNode;
  call: string;
  range: string;
  gate?: ReactNode;
}

/** The usage analysis of one cluster (#27): its namespaces by verdict, Open in Quotas, and Run sweep now. */
export function AnalysisListCard({ v }: { v: AnalysisListView }) {
  return (
    <Panel id="cx-analysis" focusable title="Usage analysis · by cluster" pill={<Pill>{v.recs}</Pill>}>
      <Labelled label="Cluster" name="Cluster to analyse" options={v.clusterOpts} />
      <Filter label="Verdict" options={v.kinds} />
      {v.down !== null && <Callout tone="warn" title="The cluster did not answer">{v.down}</Callout>}
      {v.gate ?? (
        <>
          <CellsTable label="Namespaces by verdict" cols={["Namespace", "Team", "Verdict", "Kind", "Recommendation", ""]} rows={v.rows} />
          {v.none && <Empty>No namespace on this cluster has this verdict today.</Empty>}
        </>
      )}
      {v.sweep.on ? <div><Button variant="secondary" onClick={v.sweep.start}>Run sweep now</Button></div>
        : <OffButton id="cx-sweep-why" label="Run sweep now" why={v.sweep.why} />}
      {v.round}
      <Small>{`${v.call} (capacity:read). POST …/analysis/sweeps:run (operations:run) runs the day's sweep now. ${v.range}.`}</Small>
    </Panel>
  );
}
