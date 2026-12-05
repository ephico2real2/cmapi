// The Clusters tab (#15, #21, #26) as one view model, the mockup's clustersView(): the list, then the open cluster's import and
// health, its delivery, its capacity snapshot, its namespaces and the adoption scan, each card in the mockup's order. The demo
// build passes the mockup's model; the portal builds the same shape from the API (src/portal/ClustersTab.tsx).
import { Grid, GridItem, SearchInput, Stack, Title } from "@patternfly/react-core";
import type { ReactNode, Ref } from "react";
import { Callout, Empty, Head, KV, Pill, Small } from "../ui";
import { CellTable, OfferButton, RoundPanel, TabCard } from "./parts";
import type { OfferView, PanelView, RowView } from "./parts";

export interface ClustersVM {
  head: string;
  rows: RowView[];
  sel: string;
  title: string;
  info: { k: string; v: string }[];
  findings: { t: string }[];
  hasFindings: boolean;
  nodes: string;
  watches: RowView[];
  healthPill: string;
  healthTone: string;
  probe: OfferView;
  probeStart: () => void;
  sync: { mode: string; state: string; tone: string; detail: string; hasDetail: boolean; hasApps: boolean; apps: RowView[]; message: string; hasMessage: boolean };
  cap: { stale: boolean; fresh: boolean; pill: string; tone: string; rows: RowView[]; points: RowView[]; staleText: string };
  snap: OfferView;
  snapStart: () => void;
  ns: { q: string; onType: (e: { target: { value: string } }) => void; rows: RowView[]; none: boolean; range: string; call: string };
  adopt: {
    count: string; forbidden: boolean; forbiddenText: string; candidates: RowView[]; none: boolean; some: boolean; skipped: { k: string; v: string }[]; hasSkipped: boolean;
    scan: OfferView; canScan: boolean; scanStart: () => void;
  };
  at: { probe: boolean; snap: boolean; scan: boolean };
  panel: PanelView;
}

/**
 * What only the portal has: a card whose read loads, fails or is not the person's to see shows that instead of its content, and
 * the refs that the focus moves to. The mockup's model cannot wait or fail.
 */
export interface ClustersPortal {
  list?: ReactNode;
  detail?: ReactNode;
  health?: ReactNode;
  sync?: ReactNode;
  cap?: ReactNode;
  ns?: ReactNode;
  adopt?: ReactNode;
  /** The rows of the list or of the namespaces are the last answer's while the next one loads. */
  listBusy?: boolean;
  nsBusy?: boolean;
  noteRef?: Ref<HTMLDivElement>;
}

export function ClustersView({ cl, instLabel, portal = {} }: { cl: ClustersVM; instLabel: string; portal?: ClustersPortal }) {
  const panelOf = (at: boolean, id: string) => (at ? <RoundPanel id={id} panel={cl.panel} noteRef={portal.noteRef} /> : null);
  return (
    <Stack hasGutter>
      <Head
        title="Clusters"
        lede={`The clusters of the ${instLabel} instance: how each one is imported and whether cmapi can read it, its health from its own watches, how it is delivered, its stored capacity snapshot and its namespaces. Read live; only Probe, a snapshot run and the adoption scan send a call, each after a confirmation.`}
        pill={<Pill>{cl.head}</Pill>}
      />
      <TabCard title={`Clusters of the ${instLabel} instance`} blocked={portal.list}>
        <CellTable label="Clusters" cols={["Cluster", "Env", "Status", "Writes", "Delivery", "Server", "Token expires", "Findings", ""]} rows={cl.rows} busy={portal.listBusy} />
        <Small>GET /api/v1/clusters (clusters:read). A cluster that does not answer keeps its row with its status and since when; every other cluster is read as before.</Small>
      </TabCard>
      {portal.detail ?? (
        <>
          <Grid hasGutter>
            <GridItem lg={6}>
              <TabCard id="cl-health" title={`Import and health · ${cl.title}`} pill={portal.health ? undefined : <Pill tone={cl.healthTone}>{cl.healthPill}</Pill>} blocked={portal.health}>
                <KV rows={cl.info} />
                {cl.hasFindings && (
                  <Callout tone="warn" title="Findings">
                    <Stack>{cl.findings.map((x, i) => <span key={i}>{x.t}</span>)}</Stack>
                  </Callout>
                )}
                <Small>Nodes: {cl.nodes}</Small>
                <CellTable label="Watches" cols={["Watch", "State", "Cache age", "Detail"]} rows={cl.watches} />
                <OfferButton offer={cl.probe} label="Probe now" whyId="cl-probe-why" onClick={cl.probeStart} />
                {panelOf(cl.at.probe, "cl-probe")}
                <Small>{`GET /api/v1/clusters/${cl.sel} and …/health (clusters:read). POST /api/v1/clusters/${cl.sel}:probe (operations:run) runs the import checks again with the held credential.`}</Small>
              </TabCard>
            </GridItem>
            <GridItem lg={6}>
              <TabCard title={`Delivery · ${cl.sync.mode}`} pill={portal.sync ? undefined : <Pill tone={cl.sync.tone}>{cl.sync.state}</Pill>} blocked={portal.sync}>
                {cl.sync.hasDetail && <Small>{cl.sync.detail}</Small>}
                {cl.sync.hasApps && <CellTable label="Argo CD Applications" cols={["Application", "Namespace", "State", "Sync", "Health", "Revision", "Last operation"]} rows={cl.sync.apps} />}
                {cl.sync.hasMessage && <Callout tone="warn" title="Argo CD reports a failed sync">{cl.sync.message}</Callout>}
                <Small>{`GET /api/v1/clusters/${cl.sel}/sync (objects:read): Argo CD's own view of the cluster, a signal for people. cmapi's comparison of one namespace with Git is its drift, in the Quotas tab's namespace detail.`}</Small>
              </TabCard>
            </GridItem>
          </Grid>
          <TabCard id="cl-cap" title={`Capacity snapshot · ${cl.sel}`} pill={portal.cap ? undefined : <Pill tone={cl.cap.tone}>{cl.cap.pill}</Pill>} blocked={portal.cap}>
            {cl.cap.fresh && (
              <>
                <CellTable label="Snapshot by scope" cols={["Scope", "CPU allocatable", "CPU quota committed", "CPU used, peak", "Memory allocatable", "Memory quota committed", "Memory used, peak"]} rows={cl.cap.rows} />
                <Title headingLevel="h3" size="md">Commitment by hour · today</Title>
                <CellTable label="Commitment by hour" cols={["Hour", "CPU commitment", "Memory commitment", "Snapshots in the hour"]} rows={cl.cap.points} />
              </>
            )}
            {cl.cap.stale && <Callout tone="bad" title="No fresh snapshot">{cl.cap.staleText}</Callout>}
            <OfferButton offer={cl.snap} label="Run snapshot now" whyId="cl-snap-why" onClick={cl.snapStart} />
            {panelOf(cl.at.snap, "cl-snap")}
            <Small>{`GET /api/v1/clusters/${cl.sel}/capacity and …/capacity/history?scope=cluster&resolution=1h (capacity:read): the snapshot that placement reads, every 30 minutes. POST …/capacity/snapshots:run (operations:run) takes one now.`}</Small>
          </TabCard>
          <TabCard title={`Namespaces on ${cl.sel}`} pill={portal.ns ? undefined : <Pill>{cl.ns.range}</Pill>}>
            <SearchInput aria-label="Find a namespace or team on this cluster" placeholder="Find a namespace or team on this cluster" value={cl.ns.q}
              onChange={(_, value) => cl.ns.onType({ target: { value } })} onClear={() => cl.ns.onType({ target: { value: "" } })} />
            {portal.ns ?? (
              <>
                <CellTable label="Namespaces on the cluster" cols={["Namespace", "Team", "Tier", "Sync", "Open request", ""]} rows={cl.ns.rows} busy={portal.nsBusy} />
                {cl.ns.none && <Empty>{`No managed namespace on ${cl.sel} matches this search.`}</Empty>}
              </>
            )}
            <Small>{`${cl.ns.call} (objects:read). The list reads no Git, so its sync is pending (a request holds the namespace) or unknown; a namespace's drift is in its detail.`}</Small>
          </TabCard>
          <TabCard id="cl-adopt" title={`Adoption scan · ${cl.sel}`} pill={portal.adopt ? undefined : <Pill>{cl.adopt.count}</Pill>}>
            <Small>{`Namespaces on ${cl.sel} that another tool made and cmapi can adopt, and the labelled ones that a rule skips. The scan plans each candidate as one adoption does, under tier custom, with each difference from the rules as a finding.`}</Small>
            {portal.adopt ?? (
              <>
                {cl.adopt.forbidden && <Callout tone="info" title="Not shown: namespaces:write is not granted">{cl.adopt.forbiddenText}</Callout>}
                {cl.adopt.none && <Empty>{`No namespace on ${cl.sel} is a candidate for adoption.`}</Empty>}
                {cl.adopt.some && <CellTable label="Adoption candidates" cols={["Candidate", "Required keys it lacks", "Recognised"]} rows={cl.adopt.candidates} />}
                {cl.adopt.hasSkipped && (
                  <>
                    <Title headingLevel="h3" size="md">Skipped by a rule</Title>
                    <KV rows={cl.adopt.skipped} />
                  </>
                )}
                <OfferButton offer={{ ...cl.adopt.scan, offered: cl.adopt.canScan }} label="Scan for adoption" whyId="cl-scan-why" onClick={cl.adopt.scanStart} />
                {panelOf(cl.at.scan, "cl-scan")}
              </>
            )}
            <Small>{`GET /api/v1/clusters/${cl.sel}/adoption/candidates and …/adoption/skipped (namespaces:write). POST …/adoption:scan (adoption:write): a dry run unless dryRun=false, at most 25 namespaces a call, with an Idempotency-Key. One namespace at a time is the Namespaces tab's Adopt view.`}</Small>
          </TabCard>
        </>
      )}
    </Stack>
  );
}
