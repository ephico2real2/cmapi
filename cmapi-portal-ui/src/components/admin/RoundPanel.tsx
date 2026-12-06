// The confirmation of one write of the round of 2026-12-03, built into its card (mockups/portal/Main.dc.html, roundPanel() and
// its `section.confirm`): what the call does, the call and its permission, the fields it needs, then the send and the API's
// answer. The demo build fills it from the mockup's logic; the portal (src/portal/AdminTab.tsx) from its own state and the
// API's answers. One renderer for both, so the parity test of the demo also holds the portal's markup to the mockup.
import { ActionGroup, Button, Card, CardBody, CardHeader, CardTitle, Content, Flex, FlexItem, Icon, Stack } from "@patternfly/react-core";
import { ExclamationCircleIcon } from "@patternfly/react-icons";
import type { Ref } from "react";
import { SaField } from "../serviceAccounts";
import { Callout, Checks, Code, Hint, KV } from "../ui";
import type { Check } from "../ui";

/** One field of the confirmation: a text field named by its label, with its hint under it. */
export interface RoundField {
  id: string;
  hintId: string;
  label: string;
  hint: string;
  value: string;
  onChange: (value: string) => void;
  /** While the call is in flight: the field keeps the value that was sent. */
  readOnly?: boolean;
}

export interface RoundAction {
  label: string;
  onClick: () => void;
}

/** The view model of one confirmation: what the mockup's roundPanel() returns, as the page needs it. */
export interface RoundPanelView {
  danger: boolean;
  title: string;
  lede: string;
  rows: { k: string; v: string }[];
  /** The question, until it is answered: its fields, its actions and the status line that the confirm button names. */
  asking: {
    fields: RoundField[];
    check: (() => void) | null;
    confirm: { label: string; locked: boolean; loading?: boolean; onClick: () => void };
    keep: RoundAction;
    status: string;
  } | null;
  /** A note under the fields (the portal's own checks); with `list` and `body` when a check answered. */
  note: { tone: string; title: string; text: string } | null;
  list: Check[];
  body: string | null;
  /** The answer: the API's 2xx with an excerpt of its body, or the problem. */
  done: { tone: string; title: string; text: string; body: string; actions: RoundAction[] } | null;
}

/**
 * The confirmation, named by its heading (`headingId`, the mockup's ad-reload-h, ad-sw-h, ad-start-h, ad-cancel-h). Its note and
 * its answer are said in one live region that is in the panel from its first render, empty until then: WCAG technique ARIA22,
 * test 1, "Check that the container destined to hold the status message has a role attribute with a value of status before
 * the status message occurs." The region takes the focus when the answer comes (`noteRef`), as the Service accounts card's does.
 */
export function RoundPanel({ panel, headingId, statusId, noteRef }: { panel: RoundPanelView; headingId: string; statusId: string; noteRef?: Ref<HTMLDivElement> }) {
  const a = panel.asking;
  return (
    <Card id={`${headingId}-panel`} component="section" role="group" aria-labelledby={headingId} tabIndex={-1} isCompact variant="secondary">
      <CardHeader>
        <CardTitle component="h3" id={headingId}>
          {panel.danger && <><Icon status="danger"><ExclamationCircleIcon /></Icon>{" "}</>}{panel.title}
        </CardTitle>
      </CardHeader>
      <CardBody>
        <Stack hasGutter className="cp-wrap">
          <Content component="p">{panel.lede}</Content>
          <KV rows={panel.rows} />
          {a?.fields.map((f) => <SaField key={f.id} id={f.id} hintId={f.hintId} label={f.label} hint={f.hint} value={f.value} onChange={f.onChange} readOnly={f.readOnly} />)}
          <div ref={noteRef} tabIndex={-1} role="status" className="cp-live">
            {panel.note && <Callout tone={panel.note.tone} title={panel.note.title}>{panel.note.text}</Callout>}
            {panel.done && <Callout tone={panel.done.tone} title={panel.done.title}>{panel.done.text}</Callout>}
          </div>
          {panel.list.length > 0 && <Checks items={panel.list} />}
          {panel.body && <Code text={panel.body} />}
          {a && (
            <Stack>
              <ActionGroup>
                {a.check && <Button variant="secondary" onClick={a.check}>Check (dry run)</Button>}
                <Button variant={panel.danger ? "danger" : "primary"} isAriaDisabled={a.confirm.locked} isLoading={a.confirm.loading} aria-describedby={statusId} onClick={a.confirm.onClick}>
                  {a.confirm.label}
                </Button>
                <Button variant="secondary" onClick={a.keep.onClick}>{a.keep.label}</Button>
              </ActionGroup>
              <Hint id={statusId}>{a.status}</Hint>
            </Stack>
          )}
          {panel.done && (
            <>
              <Code text={panel.done.body} />
              <Flex gap={{ default: "gapSm" }}>
                {panel.done.actions.map((x) => <FlexItem key={x.label}><Button variant="secondary" size="sm" onClick={x.onClick}>{x.label}</Button></FlexItem>)}
              </Flex>
            </>
          )}
        </Stack>
      </CardBody>
    </Card>
  );
}

/**
 * The mockup's round panel (roundPanel() of Main.dc.html) as this view model. The demo build's only reader: the mockup's
 * fields take an input event, its locked flag is the text "true" or "false", and its answer has a "Mockup only" switch.
 */
export function roundOfModel(p: any): RoundPanelView {
  return {
    danger: p.tone === "danger",
    title: p.title,
    lede: p.lede,
    rows: p.rows,
    asking: p.asking ? {
        fields: p.fields.map((f: any) => ({ id: f.id, hintId: f.hintId, label: f.label, hint: f.hint, value: f.value, onChange: (value: string) => f.onChange({ target: { value } }) })),
      check: p.hasCheck ? p.check : null,
      confirm: { label: p.confirmLabel, locked: p.locked === "true", onClick: p.confirm },
      keep: { label: p.keepLabel, onClick: p.keep },
      status: p.status
    } : null,
    note: p.hasNote ? { tone: p.noteTone, title: p.noteTitle, text: p.noteText } : null,
    list: p.hasList ? p.list.map((c: any) => ({ s: c.s, mark: c.mark, main: c.l, note: c.n })) : [],
    body: p.hasBody ? p.body : null,
    done: p.done ? { tone: p.resultTone, title: p.resultTitle, text: p.resultText, body: p.resultBody, actions: [{ label: p.flipLabel, onClick: p.flip }, { label: "Close", onClick: p.keep }] } : null
  };
}
