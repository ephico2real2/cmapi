// The parts that the Clusters and Access tabs share (#15, #21, #26): a table of the mockup's cells, the offer of one action, and the
// confirmation built into a card. Each is a view model, so one renderer draws the demo build (src/tabs/Clusters.tsx and
// Access.tsx, from the mockup's clustersView() and accessView()) and the portal (src/portal/ClustersTab.tsx and AccessTab.tsx,
// from the API): the parity test of the demo holds the portal's markup to the mockup too. The words are the mockup's;
// PatternFly gives the look. MOCKUP-CONTRACT.md, "Where the portal's Clusters and Access tabs differ from the mockup".
import { ActionGroup, Button, Card, CardBody, CardHeader, CardTitle, Content, Flex, FlexItem, FormGroup, Stack, TextArea, TextInput } from "@patternfly/react-core";
import type { ReactNode, Ref } from "react";
import { Callout, Checks, Code, DataTable, Hint, KV, Pill } from "../ui";

/** One cell as the mockup's cells() makes it: plain text, a status pill, or a button in the row. */
export interface CellView {
  t: string;
  tone: string;
  pill: boolean;
  btn: boolean;
  plain: boolean;
  /** A button's accessible name: "Open OCP_GF6". */
  aria: string;
  pick: () => void;
}

/** A row of cells. `cls` "sel" marks the row of the item open below the list. */
export interface RowView {
  cls?: string;
  cells: CellView[];
}

const text = (v: unknown): string => (v == null ? "—" : String(v));

/** The mockup's cells(): a string is plain, an object is a pill or a button. */
export function cells(list: (string | number | null | undefined | Partial<CellView> & { t: string })[]): CellView[] {
  return list.map((v) => (typeof v === "object" && v !== null
    ? { t: v.t, tone: v.tone ?? "", pill: !!v.pill, btn: !!v.btn, plain: !v.pill && !v.btn, aria: v.aria ?? "", pick: v.pick ?? (() => undefined) }
    : { t: text(v), tone: "", pill: false, btn: false, plain: true, aria: "", pick: () => undefined }));
}

export const pill = (t: string, tone = ""): Partial<CellView> & { t: string } => ({ t, tone, pill: true });

function Cell({ cell }: { cell: CellView }) {
  if (cell.pill) return <Pill tone={cell.tone}>{cell.t}</Pill>;
  if (cell.btn) return <Button variant="secondary" size="sm" aria-label={cell.aria || undefined} onClick={cell.pick}>{cell.t}</Button>;
  return <>{cell.t}</>;
}

/** A table of the mockup's rows. A blank heading is a column of buttons, named "Action" for a screen reader. */
export function CellTable({ label, cols, rows, busy = false }: { label: string; cols: string[]; rows: RowView[]; busy?: boolean }) {
  return (
    <DataTable label={label} cols={cols} rows={rows} busy={busy} selected={(r) => r.cls === "sel"}
      cells={(r) => r.cells.map((c, i) => <Cell key={i} cell={c} />)} />
  );
}

/**
 * A card of the tab: its title, the pill beside it, and what it holds. `blocked` replaces the content while its read loads,
 * fails or is not the person's to see (the portal's; the mockup's model cannot wait or fail).
 */
export function TabCard({ id, title, pill: badge, blocked, children }: { id?: string; title: ReactNode; pill?: ReactNode; blocked?: ReactNode; children?: ReactNode }) {
  return (
    <Card id={id} isCompact tabIndex={id ? -1 : undefined}>
      <CardHeader actions={badge ? { actions: badge, hasNoOffset: true } : undefined}>
        <CardTitle component="h2">{title}</CardTitle>
      </CardHeader>
      <CardBody><Stack hasGutter className="cp-wrap">{blocked ?? children}</Stack></CardBody>
    </Card>
  );
}

/** An action's offer, as the mockup's off(): on, or off with the API's words for why. */
export interface OfferView {
  offered: boolean;
  off: boolean;
  why: string;
}

/**
 * The button of one action. Off, it keeps its place and its focus (isAriaDisabled) and points to its reason in visible text:
 * PatternFly, Button: "Include the isAriaDisabled prop if the button is disabled, but should still be focusable"; a tooltip
 * alone is not read on a touch screen.
 */
export function OfferButton({ offer, label, whyId, onClick, show = true }: { offer: OfferView; label: string; whyId: string; onClick: () => void; show?: boolean }) {
  if (offer.offered && show) return <Flex><FlexItem><Button variant="secondary" onClick={onClick}>{label}</Button></FlexItem></Flex>;
  if (!offer.off) return null;
  return (
    <Stack>
      <Flex><FlexItem><Button variant="secondary" isAriaDisabled aria-describedby={whyId}>{label}</Button></FlexItem></Flex>
      <Hint id={whyId}>{offer.why}</Hint>
    </Stack>
  );
}

/** One field of a confirmation, as the mockup's roundPanel() lists it. */
export interface PanelField {
  id: string;
  hintId: string;
  label: string;
  hint: string;
  value: string;
  isText: boolean;
  isArea: boolean;
  isDate: boolean;
  min?: string;
  max?: string;
  onChange: (e: { target: { value: string } }) => void;
}

/**
 * The confirmation of one write, as the mockup's roundPanel() returns it: what the call does, the call and its permission, its
 * fields, Check (dry run) where the API has one, then the send and the API's answer. The portal adds `busy` (the Checking… or
 * Sending… line; while it is set the button that closes the panel is off, so the answer is not dropped) and leaves `flipLabel`
 * empty: the mockup's "Mockup only" switch is the demo's.
 */
export interface PanelView {
  show: boolean;
  tone: string;
  title: string;
  lede: string;
  rows: { k: string; v: string }[];
  fields: PanelField[];
  asking: boolean;
  hasCheck: boolean;
  check: () => void;
  hasNote: boolean;
  noteTone: string;
  noteTitle: string;
  noteText: string;
  hasList: boolean;
  list: { s: string; mark: string; l: string; n: string }[];
  hasBody: boolean;
  body: string;
  hasAlt: boolean;
  alt: () => void;
  altLabel: string;
  confirmCls: string;
  /** "true" or "false" in the mockup's model; a boolean in the portal's. */
  locked: string | boolean;
  confirm: () => void;
  confirmLabel: string;
  keep: () => void;
  keepLabel: string;
  status: string;
  done: boolean;
  resultTone: string;
  resultTitle: string;
  resultText: string;
  resultBody: string;
  flip: () => void;
  flipLabel: string;
  busy?: string;
  /** The send is in flight: its button shows it, and a second press sends nothing. */
  sending?: boolean;
}

/**
 * The confirmation, built into its card (the owner's rule: never window.confirm): a section named by its heading, as the
 * mockup's role="group" section. Its note and its answer are said in one live region that is in the section from its first
 * render, empty until then (WCAG technique ARIA22, test 1: "Check that the container destined to hold the status message has a
 * role attribute with a value of status before the status message occurs."). The region takes the focus for an answer.
 */
export function RoundPanel({ id, panel, noteRef }: { id: string; panel: PanelView; noteRef?: Ref<HTMLDivElement> }) {
  if (!panel.show) return null;
  const locked = String(panel.locked) === "true";
  return (
    <Card id={id} component="section" role="group" aria-labelledby={`${id}-h`} tabIndex={-1} isCompact variant="secondary">
      <CardHeader><CardTitle component="h3" id={`${id}-h`}>{panel.title}</CardTitle></CardHeader>
      <CardBody>
        <Stack hasGutter className="cp-wrap">
          <Content component="p">{panel.lede}</Content>
          <KV rows={panel.rows} />
          {panel.asking && panel.fields.map((f) => (
            <FormGroup key={f.id} label={f.label} fieldId={f.id}>
              {f.isArea
                ? <TextArea id={f.id} value={f.value} aria-describedby={f.hintId} onChange={(_, value) => f.onChange({ target: { value } })} />
                : <TextInput id={f.id} type={f.isDate ? "date" : "text"} min={f.min || undefined} max={f.max || undefined} className={f.isText ? "cp-mono" : undefined}
                  autoComplete="off" spellCheck={false} value={f.value} aria-describedby={f.hintId} onChange={(_, value) => f.onChange({ target: { value } })} />}
              <Hint id={f.hintId}>{f.hint}</Hint>
            </FormGroup>
          ))}
          <span role="status" className="cp-live">{panel.asking ? panel.busy : null}</span>
          <div ref={noteRef} tabIndex={-1} role="status" className="cp-live">
            {panel.asking && panel.hasNote && <Callout tone={panel.noteTone} title={panel.noteTitle}>{panel.noteText}</Callout>}
            {panel.done && <Callout tone={panel.resultTone} title={panel.resultTitle}>{panel.resultText}</Callout>}
          </div>
          {panel.asking && panel.hasList && <Checks items={panel.list.map((c) => ({ s: c.s, mark: c.mark, main: c.l, note: c.n }))} />}
          {panel.asking && panel.hasBody && <Code text={panel.body} />}
          {panel.asking && panel.hasAlt && <div><Button variant="secondary" size="sm" onClick={panel.alt}>{panel.altLabel}</Button></div>}
          {panel.asking && (
            <Stack>
              <ActionGroup>
                {panel.hasCheck && <Button variant="secondary" onClick={panel.check}>Check (dry run)</Button>}
                <Button variant={panel.confirmCls === "danger" ? "danger" : "primary"} isAriaDisabled={locked} isLoading={!!panel.sending} aria-describedby={`${id}-status`} onClick={panel.confirm}>
                  {panel.confirmLabel}
                </Button>
                <Button variant="secondary" isAriaDisabled={!!panel.busy} onClick={panel.keep}>{panel.keepLabel}</Button>
              </ActionGroup>
              <Hint id={`${id}-status`}>{panel.status}</Hint>
            </Stack>
          )}
          {panel.done && (
            <>
              <Code text={panel.resultBody} />
              <Flex gap={{ default: "gapSm" }}>
                {panel.flipLabel && <FlexItem><Button variant="secondary" size="sm" onClick={panel.flip}>{panel.flipLabel}</Button></FlexItem>}
                <FlexItem><Button variant="secondary" size="sm" onClick={panel.keep}>Close</Button></FlexItem>
              </Flex>
            </>
          )}
        </Stack>
      </CardBody>
    </Card>
  );
}
