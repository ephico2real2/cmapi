// The Service accounts card of a namespace (stories #23 and #24), as view models: the table of ServiceAccounts with each
// row's grants and kebab menu, the confirmation section of a write, and the token panel. The portal (src/portal/
// ServiceAccountsCard.tsx) builds these models from the API; the demo build (src/tabs/Quotas.tsx) from the mockup's logic
// (saView() of mockups/portal/Main.dc.html). One renderer for both, so the parity test of the demo also holds the portal's
// markup to the mockup. The words are the mockup's; PatternFly gives the look. MOCKUP-CONTRACT.md lists what differs.
import {
  ActionGroup, Alert, AlertActionLink, Button, Card, CardBody, CardHeader, CardTitle, Content, Flex, FlexItem, FormGroup, Icon, InputGroup, InputGroupItem, Label, MenuToggle,
  Stack, TextArea, TextInput
} from "@patternfly/react-core";
import { EllipsisVIcon, ExclamationCircleIcon } from "@patternfly/react-icons";
import { ActionsColumn, InnerScrollContainer, Table, Tbody, Td, Th, Thead, Tr } from "@patternfly/react-table";
import type { IAction } from "@patternfly/react-table";
import { useRef } from "react";
import type { ReactNode, Ref } from "react";
import { Callout, Checks, Choices, Code, Hint, KV, Small } from "./ui";
import type { Check, Choice } from "./ui";

const STATUS = { ok: "success", warn: "warning", bad: "danger", info: "info" } as const;

/** A grant or an SCC grant of a row: its words, its tone, and the ✕ that removes it where the person may. */
export interface GrantChip {
  text: string;
  tone: string;
  removable: boolean;
  /** The remove button's name: "Remove ClusterRole edit from payments-deployer". */
  aria: string;
  remove: () => void;
}

export interface SaMenuItem {
  label: string;
  why: string;
  pick: () => void;
  /** Delete service account: the danger style, after a separator. */
  danger?: boolean;
}

export interface SaRowView {
  name: string;
  managedBy: string;
  mTone: string;
  on: string;
  grants: GrantChip[];
  sccs: GrantChip[];
  /** The kebab menu's items, or null when the row offers none; `noMenuText` then says why. */
  menu: SaMenuItem[] | null;
  noMenuText: string;
  /** "Actions for payments-deployer": the kebab's name and its menu's. */
  menuLabel: string;
  /** The row of the open panel. */
  selected: boolean;
}

/**
 * A grant as a Label. One the person may remove has PatternFly's close button, named by `aria`: the mockup's ✕ is a glyph
 * that its button's aria-label names, and PatternFly draws it as an icon.
 */
function GrantLabel({ g }: { g: GrantChip }) {
  const status = STATUS[g.tone as keyof typeof STATUS];
  return (
    <Label isCompact status={status} color={status ? undefined : "grey"} onClose={g.removable ? g.remove : undefined} closeBtnAriaLabel={g.removable ? g.aria : undefined}>
      {g.text}
    </Label>
  );
}

function Grants({ items }: { items: GrantChip[] }) {
  if (!items.length) return <Small>none</Small>;
  return <Flex gap={{ default: "gapXs" }}>{items.map((g, i) => <GrantLabel key={i} g={g} />)}</Flex>;
}

/**
 * The row's kebab: PatternFly's actions column, a plain MenuToggle and a Dropdown appended to the document's body, so the
 * table's scroll box cannot clip it (the mockup opens its menu in a row of its own for the same reason). The toggle is a menu
 * button (WAI-ARIA APG): aria-haspopup, aria-expanded, and aria-controls on the menu while it is open; the first item takes
 * the focus when it opens, and Escape or Tab closes it and gives the focus back to the toggle (PatternFly's Dropdown).
 */
function Kebab({ row }: { row: SaRowView }) {
  const id = `sa-menu-${row.name}`;
  // ActionsColumn types no shouldFocusFirstItemOnOpen; its firstActionItemRef is the first item, focused once the menu is in.
  const first = useRef<HTMLButtonElement>(null);
  const items: IAction[] = (row.menu ?? []).flatMap((m): IAction[] => [
    ...(m.danger ? [{ isSeparator: true }] : []),
    { title: m.label, description: m.why, isDanger: m.danger, onClick: () => m.pick() }
  ]);
  return (
    <ActionsColumn
      items={items}
      id={id}
      aria-label={row.menuLabel}
      firstActionItemRef={first}
      popperProps={{ position: "end", direction: "down", appendTo: () => document.body }}
      actionsToggle={({ onToggle, isOpen, toggleRef }) => (
        <MenuToggle ref={toggleRef as Ref<HTMLButtonElement>} variant="plain" aria-label={row.menuLabel} aria-haspopup="menu" aria-controls={isOpen ? id : undefined}
          isExpanded={isOpen} icon={<EllipsisVIcon />} onClick={(event) => {
            onToggle(event);
            if (!isOpen) setTimeout(() => first.current?.focus(), 0);
          }} />
      )}
    />
  );
}

/**
 * The ServiceAccounts of the namespace: the mockup's six columns. Its rows stack below PatternFly's lg breakpoint (62rem), as
 * the Namespaces tab's do: at 820 px the six columns are wider than the card, and a row's kebab, focused at the right, scrolled
 * the names out of the table's own scroll box (check 23-V measures it).
 */
export function SaTable({ rows }: { rows: SaRowView[] }) {
  const cols = ["Service account", "Managed by", "On cluster", "Role grants", "SCC grants", "Actions"];
  return (
    <InnerScrollContainer>
      <Table aria-label="Service accounts" variant="compact" gridBreakPoint="grid-lg">
        <Thead><Tr>{cols.map((c) => <Th key={c} modifier="nowrap">{c}</Th>)}</Tr></Thead>
        <Tbody>
          {rows.map((s) => (
            <Tr key={s.name} isRowSelected={s.selected}>
              <Td dataLabel={cols[0]}>{s.name}</Td>
              <Td dataLabel={cols[1]}><Grants items={[{ text: s.managedBy, tone: s.mTone, removable: false, aria: "", remove: () => undefined }]} /></Td>
              <Td dataLabel={cols[2]}>{s.on}</Td>
              <Td dataLabel={cols[3]}><Grants items={s.grants} /></Td>
              <Td dataLabel={cols[4]}><Grants items={s.sccs} /></Td>
              {s.menu ? <Td dataLabel={cols[5]} isActionCell><Kebab row={s} /></Td> : <Td dataLabel={cols[5]}><Small>{s.noMenuText}</Small></Td>}
            </Tr>
          ))}
        </Tbody>
      </Table>
    </InnerScrollContainer>
  );
}

/**
 * The confirmation of an action, built into the card (the owner's rule: never window.confirm): a section named by its
 * heading, as the mockup's role="group" section. A delete carries PatternFly's danger icon and a danger button. It takes the
 * focus when the action that opens it has no field to start in (tabIndex -1: focusable by script, not in the Tab order).
 */
export function SaSection({ id, headingId, title, danger = false, children }: { id?: string; headingId: string; title: ReactNode; danger?: boolean; children: ReactNode }) {
  return (
    <Card id={id} component="section" role="group" aria-labelledby={headingId} tabIndex={-1} isCompact variant="secondary">
      <CardHeader>
        <CardTitle component="h3" id={headingId}>
          {danger && <><Icon status="danger"><ExclamationCircleIcon /></Icon>{" "}</>}{title}
        </CardTitle>
      </CardHeader>
      <CardBody><Stack hasGutter className="cp-wrap">{children}</Stack></CardBody>
    </Card>
  );
}

/** A text field of a panel's form, with its hint under it and named by its label. */
export function SaField({ id, label, value, onChange, hint, hintId, placeholder, type = "text", mono = true, invalid = false, error, inputRef, readOnly = false }: {
  id: string; label: string; value: string; onChange: (value: string) => void; hint?: ReactNode; hintId?: string; placeholder?: string;
  type?: "text" | "email"; mono?: boolean; invalid?: boolean; error?: string; inputRef?: Ref<HTMLInputElement>;
  /** While the write of the form is in flight: the field keeps the value that was sent. */
  readOnly?: boolean;
}) {
  const describedBy = [hint ? hintId ?? `${id}-hint` : null, error ? `${id}-error` : null].filter(Boolean).join(" ") || undefined;
  return (
    <FormGroup label={label} fieldId={id}>
      <TextInput id={id} ref={inputRef} type={type} value={value} placeholder={placeholder} autoComplete="off" spellCheck={false} className={mono ? "cp-mono" : undefined}
        validated={invalid ? "error" : "default"} aria-invalid={invalid} aria-describedby={describedBy} readOnlyVariant={readOnly ? "default" : undefined}
        onChange={(_, v) => onChange(v)} />
      {hint && <Hint id={hintId ?? `${id}-hint`}>{hint}</Hint>}
      {error && <Hint id={`${id}-error`}>{error}</Hint>}
    </FormGroup>
  );
}

/** The panel of one write, as its view model: what the mockup's qsa.panel holds. */
export interface PanelView {
  title: string;
  lede: string;
  danger: boolean;
  /** The fields of a create, a grant or an SCC grant; none for a removal. */
  form: ReactNode;
  why: { value: string; placeholder: string; onChange: (value: string) => void; readOnly?: boolean } | null;
  list: Check[];
  rows: { k: string; v: string }[];
  /** A status line while the API answers ("Checking…"); the portal's, which the mockup's model never needs. */
  busy: string | null;
  note: { tone: string; title: string; text: ReactNode } | null;
  body: string | null;
  asking: {
    check: (() => void) | null;
    confirm: { label: string; danger: boolean; locked: boolean; loading: boolean; onClick: () => void };
    keep: { label: string; onClick: () => void };
    status: string;
  } | null;
  done: { actions: { label: string; onClick: () => void }[] } | null;
}

/**
 * One write's panel: its form, then the dry run, then the answer, in the mockup's order. The Checking… line and the note (a
 * passed check, a refusal, the 202) are each said in a live region that is in the panel from its first render and empty until then: a region that comes with
 * its message is not announced reliably. WCAG technique ARIA22, test 1: "Check that the container destined to hold the status
 * message has a role attribute with a value of status before the status message occurs."
 * (https://www.w3.org/WAI/WCAG22/Techniques/aria/ARIA22). PatternFly, Alert accessibility: "Ensure the alert group exists in
 * the DOM on page load when one is intended or expected to be rendered." The region also takes the focus for an answer.
 */
export function SaPanel({ panel, noteRef }: { panel: PanelView; noteRef?: Ref<HTMLDivElement> }) {
  const a = panel.asking;
  return (
    <SaSection id="sa-act" headingId="sa-act-h" title={panel.title} danger={panel.danger}>
      <Content component="p">{panel.lede}</Content>
      {panel.form}
      {panel.why && (
        <FormGroup label="Justification (optional)" fieldId="sa-why">
          <TextArea id="sa-why" placeholder={panel.why.placeholder} value={panel.why.value} readOnlyVariant={panel.why.readOnly ? "default" : undefined}
            onChange={(_, v) => panel.why!.onChange(v)} />
        </FormGroup>
      )}
      {panel.list.length > 0 && <Checks items={panel.list} />}
      {panel.rows.length > 0 && <KV rows={panel.rows} />}
      <span role="status" className="cp-live">{panel.busy}</span>
      <div ref={noteRef} tabIndex={-1} role="status" className="cp-live">
        {panel.note && <Callout tone={panel.note.tone} title={panel.note.title}>{panel.note.text}</Callout>}
      </div>
      {panel.body && <Code text={panel.body} />}
      {a && (
        <Stack>
          <ActionGroup>
            {a.check && <Button variant="secondary" onClick={a.check}>Check (dry run)</Button>}
            <Button variant={a.confirm.danger ? "danger" : "primary"} isAriaDisabled={a.confirm.locked} isLoading={a.confirm.loading} aria-describedby="sa-act-status" onClick={a.confirm.onClick}>
              {a.confirm.label}
            </Button>
            <Button variant="secondary" onClick={a.keep.onClick}>{a.keep.label}</Button>
          </ActionGroup>
          <Hint id="sa-act-status">{a.status}</Hint>
        </Stack>
      )}
      {panel.done && (
        <Flex gap={{ default: "gapSm" }}>
          {panel.done.actions.map((x) => <FlexItem key={x.label}><Button variant="secondary" size="sm" onClick={x.onClick}>{x.label}</Button></FlexItem>)}
        </Flex>
      )}
    </SaSection>
  );
}

/** The token panel, as its view model: the mockup's qsa.tok. */
export interface TokenView {
  title: string;
  lede: string;
  rows: { k: string; v: string }[];
  asking: { lives: Choice[]; lifeHint: string; aud: string; onAud: (value: string) => void; issue: () => void; issuing: boolean; keep: () => void } | null;
  issued: {
    okTitle: string;
    okText: string;
    /** The token, shown once. The portal's is the API's answer, held by the panel only while it is open. */
    value: string;
    copyLabel: string;
    copyHint: string;
    copy: () => void;
    body: string;
    done: () => void;
    extra: { label: string; onClick: () => void }[];
  } | null;
  refused: { title: string; text: string; body: string; actions: { label: string; onClick: () => void }[] } | null;
  /** The API did not answer (a 5xx, or no answer): no token, and the same call can be sent again. The portal's; the mockup's model cannot fail. */
  failed?: { title: string; text: string; retry: () => void } | null;
}

/**
 * Issue token (#24): the lifetime's four presets and the audiences, then the token shown once in a read-only field with Copy.
 * Not PatternFly's ClipboardCopy: its copy (clipboardCopyFunc, 6.7.0) calls navigator.clipboard.writeText without waiting for
 * its promise and then always says the copy succeeded, and the mockup says when the browser refuses the copy. The field is a
 * read-only TextInput with a Button in an InputGroup, and the result is a status line. The answer (the 200, a refusal, or no
 * answer) is said in one live region that is in the panel before it, as SaPanel's note is (ARIA22).
 */
export function SaTokenPanel({ tok, okRef }: { tok: TokenView; okRef?: Ref<HTMLDivElement> }) {
  return (
    <SaSection id="sa-tok" headingId="sa-tok-h" title={tok.title}>
      <Content component="p">{tok.lede}</Content>
      <KV rows={tok.rows} />
      {tok.asking && (
        <>
          <FormGroup label="Lifetime" role="group" fieldId="sa-life">
            <Choices label="Lifetime" options={tok.asking.lives} />
            <Hint>{tok.asking.lifeHint}</Hint>
          </FormGroup>
          <SaField id="sa-aud" label="Audiences (optional)" placeholder="e.g. vault" value={tok.asking.aud} onChange={tok.asking.onAud}
            hint="Enter up to 10 distinct audiences, separated by commas. Use 1–253 visible ASCII characters per audience. Leave empty for the cluster's API server. A token for many audiences can be used against any of them." />
          <ActionGroup>
            <Button variant="primary" onClick={tok.asking.issue} isLoading={tok.asking.issuing}>Issue token</Button>
            <Button variant="secondary" onClick={tok.asking.keep}>Cancel</Button>
          </ActionGroup>
        </>
      )}
      <div ref={okRef} tabIndex={-1} role="status" className="cp-live">
        {tok.issued && <Callout tone="ok" title={tok.issued.okTitle}>{tok.issued.okText}</Callout>}
        {tok.refused && <Callout tone="bad" title={tok.refused.title}>{tok.refused.text}</Callout>}
        {tok.failed && (
          <Alert variant="danger" isInline title={tok.failed.title} actionLinks={<AlertActionLink onClick={tok.failed.retry}>Try again</AlertActionLink>}>{tok.failed.text}</Alert>
        )}
      </div>
      {tok.issued && (
        <>
          <FormGroup label="Token · shown once" fieldId="sa-token">
            <InputGroup>
              <InputGroupItem isFill>
                <TextInput id="sa-token" readOnlyVariant="default" value={tok.issued.value} autoComplete="off" spellCheck={false} className="cp-mono" aria-describedby="sa-token-copy" />
              </InputGroupItem>
              <InputGroupItem><Button variant="secondary" onClick={tok.issued.copy}>{tok.issued.copyLabel}</Button></InputGroupItem>
            </InputGroup>
            <Hint id="sa-token-copy"><span role="status">{tok.issued.copyHint}</span></Hint>
          </FormGroup>
          <Callout tone="warn" title="Copy it now: it is shown once">
            cmapi does not store the token, log it or keep it for a retry; the answer carries Cache-Control: no-store. Closing this panel removes it from the page. Kubernetes keeps no record of tokens, so one cannot be revoked by itself: it ends at its expiry, or when the ServiceAccount is deleted.
          </Callout>
          <Code text={tok.issued.body} />
          <Flex gap={{ default: "gapSm" }}>
            <FlexItem><Button variant="primary" onClick={tok.issued.done}>Done · discard the token</Button></FlexItem>
            {tok.issued.extra.map((x) => <FlexItem key={x.label}><Button variant="secondary" size="sm" onClick={x.onClick}>{x.label}</Button></FlexItem>)}
          </Flex>
        </>
      )}
      {tok.refused && (
        <>
          <Code text={tok.refused.body} />
          <Flex gap={{ default: "gapSm" }}>
            {tok.refused.actions.map((x) => <FlexItem key={x.label}><Button variant="secondary" size="sm" onClick={x.onClick}>{x.label}</Button></FlexItem>)}
          </Flex>
        </>
      )}
    </SaSection>
  );
}
