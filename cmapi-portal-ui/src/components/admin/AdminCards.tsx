// The Admin tab (story #26), the KPIs tab's Reports card and the Policies tab's bundle card (#26, #27), as view models: the
// mockup's cards (mockups/portal/Main.dc.html, isAdmin, the kpiExport card and the policyBundle card) in its order and words.
// The demo build fills them from the mockup's logic (adminView(), reportsView(), bundleView()); the portal from the API
// (src/portal/AdminTab.tsx, ReportsCard.tsx, BundleCard.tsx). One renderer for both, so the parity test of the demo holds the
// portal's markup to the mockup. PatternFly gives the look; MOCKUP-CONTRACT.md lists what the portal says differently.
import { Alert, AlertActionLink, Button, Content, Flex, FlexItem, Grid, GridItem, Skeleton, Stack } from "@patternfly/react-core";
import type { ReactNode, Ref } from "react";
import { Callout, Choices, Code, DataTable, Empty, Head, KV, Panel, Pill, Section, Small } from "../ui";
import type { Choice } from "../ui";
import { RoundPanel } from "./RoundPanel";
import type { RoundPanelView } from "./RoundPanel";

/** One table cell, as the mockup's cells() gives it: text, a status pill, or a button. */
export interface CellView {
  t: string;
  tone?: string;
  pill?: boolean;
  btn?: boolean;
  aria?: string;
  pick?: () => void;
}

export interface RowView {
  key: string;
  cells: CellView[];
  selected?: boolean;
}

/** What a card shows while its read has no answer: loading, an error with Try again, or the permission it lacks. */
export type CardStatus =
  | { kind: "loading"; text: string }
  | { kind: "error"; title: string; cause: string; retry: () => void }
  | { kind: "forbidden"; title: string; text: string };

const isStatus = (body: unknown): body is CardStatus => typeof body === "object" && body !== null && "kind" in body;

function StatusView({ status }: { status: CardStatus }) {
  if (status.kind === "loading") return <><span role="status">{status.text}</span><Skeleton /></>;
  if (status.kind === "error") {
    return <Alert variant="danger" isInline title={status.title} actionLinks={<AlertActionLink onClick={status.retry}>Try again</AlertActionLink>}>{status.cause}</Alert>;
  }
  return <Callout tone="info" title={status.title}>{status.text}</Callout>;
}

function Cell({ c }: { c: CellView }) {
  if (c.pill) return <Pill tone={c.tone}>{c.t}</Pill>;
  if (c.btn) return <Button variant="secondary" size="sm" aria-label={c.aria || undefined} onClick={c.pick}>{c.t}</Button>;
  return <>{c.t}</>;
}

function Rows({ label, cols, rows, blank }: { label: string; cols: string[]; rows: RowView[]; blank?: string }) {
  return <DataTable label={label} cols={cols} rows={rows} rowKey={(r) => r.key} blank={blank} selected={(r) => !!r.selected} cells={(r) => r.cells.map((c, i) => <Cell key={i} c={c} />)} />;
}

/** An action that is offered, or kept with its reason in visible text that the button names (isAriaDisabled stays focusable). */
export interface OfferView {
  id: string;
  label: string;
  offered: boolean;
  why: string;
  start: () => void;
}

function Offer({ o, size }: { o: OfferView; size?: "sm" }) {
  if (o.offered) return <Button id={o.id} variant="secondary" size={size} onClick={o.start}>{o.label}</Button>;
  return (
    <Stack>
      <Button id={o.id} variant="secondary" size={size} isAriaDisabled aria-describedby={`${o.id}-why`}>{o.label}</Button>
      <Content component="small" id={`${o.id}-why`}>{o.why}</Content>
    </Stack>
  );
}

const Foot = ({ children }: { children: ReactNode }) => <Small>{children}</Small>;

export function AdminHead({ instance }: { instance: string }) {
  return <Head title="Admin" lede={`The ${instance} instance itself: its version, integrations and plugins, the reload of its rules, the auto-approval switch, the operations that run on it and the recent commits of cluster-configs. Each card shows what your roles may read, and each action what they may do.`} />;
}

/** "This instance" and "Plugins", side by side from PatternFly's lg breakpoint, as the mockup's two-column grid. */
export function InstanceCards({ version, plugins }: { version: { k: string; v: string }[] | CardStatus; plugins: RowView[] | CardStatus }) {
  return (
    <Grid hasGutter>
      <GridItem lg={6}>
        <Panel title="This instance">
          {isStatus(version) ? <StatusView status={version} /> : <KV rows={version} />}
          <Foot>GET /api/v1/version (no token) and GET /api/v1/admin/integrations (clusters:read).</Foot>
        </Panel>
      </GridItem>
      <GridItem lg={6}>
        <Panel title="Plugins">
          {isStatus(plugins) ? <StatusView status={plugins} /> : <Rows label="Plugins" cols={["Plugin", "Version", "Kind", "In this instance's environments"]} rows={plugins} />}
          <Foot>GET /api/v1/admin/plugins (clusters:read). plugins.yaml turns a plugin off per environment; its writes there answer 422 plugin-disabled and its reads still work.</Foot>
        </Panel>
      </GridItem>
    </Grid>
  );
}

export interface ReloadCardView {
  files: RowView[];
  offer: OfferView;
  panel: RoundPanelView | null;
}

export function ReloadCard({ view, noteRef }: { view: ReloadCardView; noteRef?: Ref<HTMLDivElement> }) {
  return (
    <Panel title="Reload the rules">
      <Content component="p">A reload puts changed rules in place with no restart, after checking every file together. A file that only a restart takes is refused, and nothing changes.</Content>
      <Rows label="Config files" cols={["File", "On reload", "Hash in use"]} rows={view.files} />
      <Flex><FlexItem><Offer o={view.offer} /></FlexItem></Flex>
      {view.panel && <RoundPanel panel={view.panel} headingId="ad-reload-h" statusId="ad-reload-status" noteRef={noteRef} />}
      <Foot>POST /api/v1/admin/reload (admin:reload): 200 with what changed, 409 reload-needs-restart, or 422 config-invalid with each problem.</Foot>
    </Panel>
  );
}

export interface SwitchCardView {
  tone: string;
  state: string;
  text: string;
  offer: OfferView;
  panel: RoundPanelView | null;
}

export function SwitchCard({ view, noteRef }: { view: SwitchCardView | CardStatus; noteRef?: Ref<HTMLDivElement> }) {
  const sw = isStatus(view) ? null : view;
  return (
    <Panel title="Auto-approval" pill={sw ? <Pill tone={sw.tone}>{sw.state}</Pill> : undefined}>
      {sw ? (
        <>
          <Content component="p">{sw.text}</Content>
          <Flex><FlexItem><Offer o={sw.offer} /></FlexItem></Flex>
          {sw.panel && <RoundPanel panel={sw.panel} headingId="ad-sw-h" statusId="ad-sw-status" noteRef={noteRef} />}
        </>
      ) : <StatusView status={view as CardStatus} />}
      <Foot>GET /api/v1/admin/auto-approval (requests:read). POST …/auto-approval:pause and :resume (approvals:pause) take effect at once, with no pull request, and are stored with who and why.</Foot>
    </Panel>
  );
}

export interface OperationsView {
  templates: OfferView[];
  startPanel: RoundPanelView | null;
  rows: RowView[] | CardStatus;
  /** The pager of a list longer than one page: the portal's; the mockup lists every run. */
  pager?: ReactNode;
  none: boolean;
  /** The selected run's steps. */
  steps: { title: string; rows: RowView[] | CardStatus } | null;
  cancel: OfferView | null;
  cancelPanel: RoundPanelView | null;
}

export function OperationsCard({ forbidden, view, noteRef }: { forbidden: string | null; view: OperationsView | null; noteRef?: Ref<HTMLDivElement> }) {
  return (
    <Panel id="ad-ops" focusable title="Operations">
      {forbidden !== null && <Callout tone="info" title="Not shown: operations:run is not granted">{forbidden}</Callout>}
      {view && (
        <>
          <Flex alignItems={{ default: "alignItemsFlexStart" }} gap={{ default: "gapSm" }}>
            <FlexItem><Small>Start</Small></FlexItem>
            {view.templates.map((t) => <FlexItem key={t.id}><Offer o={t} size="sm" /></FlexItem>)}
          </Flex>
          {view.startPanel && <RoundPanel panel={view.startPanel} headingId="ad-start-h" statusId="ad-start-status" noteRef={noteRef} />}
          {isStatus(view.rows) ? <StatusView status={view.rows} />
            : <Rows label="Operations" cols={["Operation", "Template", "Phase", "Started by", "Started", "Parameters", ""]} rows={view.rows} />}
          {view.pager}
          {view.none && <Empty>No operation has run on this instance.</Empty>}
          {view.steps && (
            <>
              <Content component="h3">{`${view.steps.title} · steps`}</Content>
              {isStatus(view.steps.rows) ? <StatusView status={view.steps.rows} />
                : <Rows label="Steps" cols={["Step", "Cluster", "Item", "Phase", "Attempts", "Last error", "Outputs"]} rows={view.steps.rows} />}
            </>
          )}
          {view.cancel && <Flex><FlexItem><Button id={view.cancel.id} variant="secondary" isDanger onClick={view.cancel.start}>Cancel operation</Button></FlexItem></Flex>}
          {view.cancelPanel && <RoundPanel panel={view.cancelPanel} headingId="ad-cancel-h" statusId="ad-cancel-status" noteRef={noteRef} />}
        </>
      )}
      <Foot>{"GET /api/v1/operations and …/operations/{id}, POST /api/v1/operations (with an Idempotency-Key) and …/{id}:cancel, all operations:run. A step that changes a namespace opens an ordinary request, decided by the approval rules; whoever started the run cannot approve it."}</Foot>
    </Panel>
  );
}

export function GitLogCard({ view }: { view: string[] | "forbidden" | CardStatus }) {
  return (
    <Panel title="Recent commits · cluster-configs">
      {view === "forbidden" ? <Empty>Not shown: the commit log needs reports:read (cmapi-operator, cmapi-admin).</Empty>
        : isStatus(view) ? <StatusView status={view} /> : <Code text={view.join("\n")} />}
      <Foot>GET /api/v1/admin/git-log (reports:read).</Foot>
    </Panel>
  );
}

/** The KPIs tab's Reports card (#27): the monthly KPI export, the namespaces created, the quota efficiency, the unmanaged namespaces. */
export interface ReportsView {
  months: Choice[] | CardStatus;
  exportRows: RowView[] | CardStatus;
  exportFoot: string;
  created: { head: string; rows: RowView[]; pager?: ReactNode } | CardStatus;
  efficiency: { head: string; rows: RowView[]; pager?: ReactNode } | CardStatus;
  unmanaged: RowView[] | CardStatus;
}

const Headed = ({ title, pill }: { title: string; pill?: string }) => (
  <Flex justifyContent={{ default: "justifyContentSpaceBetween" }} alignItems={{ default: "alignItemsCenter" }} gap={{ default: "gapSm" }}>
    <FlexItem><Content component="h3">{title}</Content></FlexItem>
    {pill !== undefined && <FlexItem><Pill>{pill}</Pill></FlexItem>}
  </Flex>
);

export function ReportsCard({ forbidden, view }: { forbidden: string | null; view: ReportsView | null }) {
  const created = view && !isStatus(view.created) ? view.created : null;
  const efficiency = view && !isStatus(view.efficiency) ? view.efficiency : null;
  return (
    <Panel id="kpi-reports" title="Reports">
      {forbidden !== null && <Callout tone="info" title="Not shown: reports:read is not granted">{forbidden}</Callout>}
      {view && (
        <>
          <Flex alignItems={{ default: "alignItemsCenter" }} gap={{ default: "gapSm" }} flexWrap={{ default: "nowrap" }}>
            <FlexItem><Small>Monthly KPI export</Small></FlexItem>
            <FlexItem style={{ minWidth: 0 }}>{isStatus(view.months) ? <StatusView status={view.months} /> : <Choices label="Month" options={view.months} />}</FlexItem>
          </Flex>
          {isStatus(view.exportRows) ? <StatusView status={view.exportRows} /> : <Rows label="Monthly KPI export" cols={["KPI", "Scope", "Value", "Source"]} rows={view.exportRows} />}
          <Foot>{view.exportFoot}</Foot>
          <Headed title="Namespaces created · 30 days" pill={created?.head} />
          {created ? <Rows label="Namespaces created" cols={["Namespace", "Cluster", "Env", "Team", "Tier", "Approval", "Lead time", "Created"]} rows={created.rows} /> : <StatusView status={view.created as CardStatus} />}
          {created?.pager}
          <Foot>GET /api/v1/reports/namespaces?createdSince=30d: each namespace that a create request made and that reached synced.</Foot>
          <Headed title="Quota efficiency" pill={efficiency?.head} />
          {efficiency ? <Rows label="Quota efficiency" cols={["Namespace", "Cluster", "Env", "Efficiency", "CPU peak of quota", "Memory peak of quota"]} rows={efficiency.rows} /> : <StatusView status={view.efficiency as CardStatus} />}
          {efficiency?.pager}
          <Foot>GET /api/v1/reports/quota-efficiency: the 14-day peak over the quota, the higher of CPU and memory, from each cluster's latest sweep. A namespace with no figure is listed as null, never 0.</Foot>
          <Headed title="Unmanaged namespaces by cluster" />
          {isStatus(view.unmanaged) ? <StatusView status={view.unmanaged} />
            : <Rows label="Unmanaged namespaces" cols={["Cluster", "Env", "Managed", "Candidates", "Skipped by a rule", "Unlabelled", "Measured"]} rows={view.unmanaged} />}
          <Foot>GET /api/v1/reports/unmanaged-namespaces: unlabelled namespaces are reported, never adopted. A cluster that is not read is reported as not measured, never as empty.</Foot>
        </>
      )}
      <Foot>The reports of story #27, each reports:read, in the caller's environments.</Foot>
    </Panel>
  );
}

/** The Policies tab's "Bundle on each cluster" (#26): closed at first, as the mockup's. */
export interface BundleView {
  engine: string;
  rows: RowView[];
  foot: string;
}

export function BundleSection({ open, onToggle, view }: { open: boolean; onToggle: () => void; view: BundleView | CardStatus }) {
  return (
    <Section title="Bundle on each cluster" count={isStatus(view) ? undefined : String(view.rows.length)} open={open} onToggle={onToggle}>
      {isStatus(view) ? <StatusView status={view} /> : (
        <>
          <Content component="p">{`Engine: ${view.engine}. Each cluster's policies against this instance's render, by each policy's digest.`}</Content>
          <Rows label="Bundle on each cluster" cols={["Cluster", "Env", "Mode", "Bundle", "Policies live", "Ready", "Missing", "Differing", "Reports"]} rows={view.rows} />
          <Foot>{view.foot}</Foot>
        </>
      )}
    </Section>
  );
}

/** The mockup's cells() rows as this file's rows. */
// The model's rows are plain JavaScript objects, typed `any` by inference (src/model/types.ts).
export const rowsOfModel = (rows: any[], prefix: string): RowView[] =>
  rows.map((r, i) => ({ key: `${prefix}-${i}`, selected: r.cls === "sel", cells: r.cells.map((c: any) => ({ t: c.t, tone: c.tone, pill: c.pill, btn: c.btn, aria: c.aria, pick: c.pick })) }));
