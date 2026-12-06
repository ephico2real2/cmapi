// The two parts that every card of the Quotas and Capacity rounds of #936 shares: a table of the mockup's `cells()` rows, and
// the confirmation built into a card (the mockup's roundPanel(), `section.confirm`). The demo build renders them from the
// mockup's logic (src/tabs/), the portal from the API (src/portal/); one renderer, so the parity test of the demo holds the
// portal's markup to the mockup too. The words are the mockup's; PatternFly gives the look.
import { ActionGroup, Button, Card, CardBody, CardHeader, CardTitle, Content, Flex, FlexItem, FormGroup, Icon, Stack, TextArea, TextInput } from "@patternfly/react-core";
import { ExclamationCircleIcon } from "@patternfly/react-icons";
import { InnerScrollContainer, Table, Tbody, Td, Th, Thead, Tr } from "@patternfly/react-table";
import type { ReactNode, Ref } from "react";
import { Callout, Checks, Choices, Code, Hint, KV, Pill, Small } from "../ui";
import type { Check, Choice } from "../ui";

/** One cell of a row, as the mockup's cells() makes it: plain text, a status word, or a button with its own name. */
export interface Cell {
  t: string;
  tone?: string;
  pill?: boolean;
  btn?: boolean;
  aria?: string;
  pick?: () => void;
}

export interface CellRow {
  cells: Cell[];
  /** What names the row when the list is read again (DataTable's rowKey); its position otherwise. */
  key?: string;
}

/** A plain cell; null and undefined read "—", as the mockup's cells() writes a value that is not there. */
export const cell = (t: string | number | null | undefined): Cell => ({ t: t === null || t === undefined ? "—" : String(t) });
export const pillCell = (t: string, tone = ""): Cell => ({ t, tone, pill: true });
export const btnCell = (t: string, aria: string, pick: () => void): Cell => ({ t, btn: true, aria, pick });

function CellView({ c }: { c: Cell }) {
  if (c.btn) return <Button variant="secondary" size="sm" aria-label={c.aria || undefined} onClick={c.pick}>{c.t}</Button>;
  if (c.pill) return <Pill tone={c.tone}>{c.t}</Pill>;
  return <>{c.t}</>;
}

/**
 * A table of cells() rows. The rows stack below PatternFly's `lg` breakpoint (62rem, `grid-lg`), each cell with its column's
 * name, as the Service accounts card's do: at 820 px a table of five to eight columns in a card is wider than the card, and in
 * a scroll box of its own it would hide its first columns (check Q-V measures each box);
 * `wrap` lets a long cell wrap, as the mockup's `table.res.wrapcells` does. A column with no heading is named `blank` for a
 * screen reader and stays blank on screen.
 */
export function CellsTable({ label, cols, rows, wrap = false, blank = "Action" }: { label: string; cols: string[]; rows: CellRow[]; wrap?: boolean; blank?: string }) {
  return (
    <InnerScrollContainer>
      <Table aria-label={label} variant="compact" gridBreakPoint="grid-lg">
        <Thead>
          <Tr>{cols.map((c, i) => (c ? <Th key={i} modifier={wrap ? "wrap" : "nowrap"}>{c}</Th> : <Th key={i} screenReaderText={blank} />))}</Tr>
        </Thead>
        <Tbody>
          {rows.map((row, r) => (
            <Tr key={row.key ?? r}>
              {row.cells.map((c, i) => <Td key={i} dataLabel={cols[i] || undefined} modifier={wrap ? "breakWord" : undefined}>{<CellView c={c} />}</Td>)}
            </Tr>
          ))}
        </Tbody>
      </Table>
    </InnerScrollContainer>
  );
}

/** A label above a group of choices whose name for a screen reader is longer than the label: "Cluster" over "Cluster to check". */
export function Labelled({ label, name, options }: { label: string; name: string; options: Choice[] }) {
  return (
    <Flex alignItems={{ default: "alignItemsCenter" }} gap={{ default: "gapSm" }} flexWrap={{ default: "nowrap" }}>
      <FlexItem><Small>{label}</Small></FlexItem>
      <FlexItem style={{ minWidth: 0 }}><Choices label={name} options={options} /></FlexItem>
    </Flex>
  );
}

/** An action that the person may not take: its button stays, aria-disabled, with the API's reason in text that names it. */
export function OffButton({ id, label, why }: { id: string; label: string; why: string }) {
  return (
    <Stack>
      <div><Button variant="secondary" isAriaDisabled aria-describedby={id}>{label}</Button></div>
      <Hint id={id}>{why}</Hint>
    </Stack>
  );
}

/** One field of a confirmation: text, a longer text, or a date with its bounds. */
export interface RoundField {
  id: string;
  label: string;
  kind: "text" | "area" | "date";
  value: string;
  hint: string;
  min?: string;
  max?: string;
  onChange: (value: string) => void;
  /** While the write is in flight the field keeps the value that was sent. */
  readOnly?: boolean;
  invalid?: boolean;
}

/** The confirmation of one write, as its view model: what the mockup's roundPanel() returns, in the portal's types. */
export interface RoundView {
  title: string;
  lede: string;
  danger: boolean;
  rows: { k: string; v: string }[];
  fields: RoundField[];
  /** "Checking…" while the API answers a dry run: the portal's, which the mockup's model never needs. */
  busy: string | null;
  note: { tone: string; title: string; text: ReactNode } | null;
  list: Check[];
  body: string | null;
  /** The mockup's switch between two sample plans ("Mockup only: …"); the portal has none. */
  alt: { label: string; onClick: () => void } | null;
  asking: {
    check: (() => void) | null;
    confirm: { label: string; locked: boolean; loading: boolean; onClick: () => void };
    keep: { label: string; onClick: () => void };
    status: string;
  } | null;
  done: { tone: string; title: string; text: string; body: string; actions: { label: string; onClick: () => void }[] } | null;
}

/**
 * The confirmation built into a card (the owner's rule: never window.confirm), named by its heading as the mockup's
 * role="group" section: what the call does, the call and its permission, its fields, Check (dry run) where the API has one,
 * then the send and the API's answer. The note of a check and the answer of the send are said in one live region that is in
 * the panel from its first render and empty until then: WCAG technique ARIA22, test 1, "Check that the container destined to
 * hold the status message has a role attribute with a value of status before the status message occurs." The region takes the
 * focus for an answer (`noteRef`). The section itself takes the focus when its action has no field to start in (tabIndex -1).
 */
export function RoundPanel({ prefix, panel, noteRef }: { prefix: string; panel: RoundView; noteRef?: Ref<HTMLDivElement> }) {
  const a = panel.asking, d = panel.done;
  const status = `${prefix}-status`;
  return (
    <Card id={`${prefix}-panel`} component="section" role="group" aria-labelledby={`${prefix}-h`} tabIndex={-1} isCompact variant="secondary">
      <CardHeader>
        <CardTitle component="h3" id={`${prefix}-h`}>{panel.danger && <><Icon status="danger"><ExclamationCircleIcon /></Icon>{" "}</>}{panel.title}</CardTitle>
      </CardHeader>
      <CardBody>
        <Stack hasGutter className="cp-wrap">
          <Content component="p">{panel.lede}</Content>
          {panel.rows.length > 0 && <KV rows={panel.rows} />}
          {a && panel.fields.map((f) => (
            <FormGroup key={f.id} label={f.label} fieldId={f.id}>
              {f.kind === "area" ? (
                <TextArea id={f.id} value={f.value} aria-describedby={`${f.id}-hint`} readOnlyVariant={f.readOnly ? "default" : undefined} validated={f.invalid ? "error" : "default"}
                  onChange={(_, v) => f.onChange(v)} />
              ) : (
                <TextInput id={f.id} type={f.kind === "date" ? "date" : "text"} min={f.min} max={f.max} value={f.value} autoComplete="off" spellCheck={false}
                  className={f.kind === "text" ? "cp-mono" : undefined} aria-describedby={`${f.id}-hint`} readOnlyVariant={f.readOnly ? "default" : undefined}
                  validated={f.invalid ? "error" : "default"} aria-invalid={f.invalid || undefined} onChange={(_, v) => f.onChange(v)} />
              )}
              <Hint id={`${f.id}-hint`}>{f.hint}</Hint>
            </FormGroup>
          ))}
          <span role="status" className="cp-live">{a ? panel.busy : null}</span>
          <div ref={noteRef} tabIndex={-1} role="status" className="cp-live">
            {a && panel.note && <Callout tone={panel.note.tone} title={panel.note.title}>{panel.note.text}</Callout>}
            {d && <Callout tone={d.tone} title={d.title}>{d.text}</Callout>}
          </div>
          {a && panel.list.length > 0 && <Checks items={panel.list} />}
          {a && panel.body && <Code text={panel.body} />}
          {a && panel.alt && <div><Button variant="secondary" size="sm" onClick={panel.alt.onClick}>{panel.alt.label}</Button></div>}
          {a && (
            <Stack>
              <ActionGroup>
                {a.check && <Button variant="secondary" onClick={a.check}>Check (dry run)</Button>}
                <Button variant={panel.danger ? "danger" : "primary"} isAriaDisabled={a.confirm.locked} isLoading={a.confirm.loading} aria-describedby={status} onClick={a.confirm.onClick}>
                  {a.confirm.label}
                </Button>
                <Button variant="secondary" onClick={a.keep.onClick}>{a.keep.label}</Button>
              </ActionGroup>
              <Hint id={status}>{a.status}</Hint>
            </Stack>
          )}
          {d && (
            <>
              <Code text={d.body} />
              <Flex gap={{ default: "gapSm" }}>
                {d.actions.map((x) => <FlexItem key={x.label}><Button variant="secondary" size="sm" onClick={x.onClick}>{x.label}</Button></FlexItem>)}
              </Flex>
            </>
          )}
        </Stack>
      </CardBody>
    </Card>
  );
}
