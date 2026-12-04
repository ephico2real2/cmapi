// The mockup's confirmation step of an action (#150, Main.dc.html actPanel(), `section.confirm`), as the demo build draws it:
// inline, where the mockup puts it, so that the parity test reads it in the page. The portal (src/portal/) asks the same
// question in a Modal and shows the API's own answer.
import { ActionGroup, Button, Card, CardBody, FormGroup, Stack, TextInput, Title } from "@patternfly/react-core";
import type { ChangeEvent } from "react";
import { Callout, Checks, Code, KV, RowButton } from "./ui";

/** The view-model of one confirmation step: the mockup's actPanel() return value. */
export interface StepView {
  show: boolean;
  tone: string;
  title: string;
  lede: string;
  rows: { k: string; v: string }[];
  list: { s: string; mark: string; l: string; n: string }[];
  asking: boolean;
  needsType: boolean;
  typeLabel: string;
  typed: string;
  onType: (e: ChangeEvent<HTMLInputElement>) => void;
  confirmCls: string;
  locked: boolean;
  confirm: () => void;
  confirmLabel: string;
  keep: () => void;
  keepLabel: string;
  done: boolean;
  resultTone: string;
  resultTitle: string;
  resultText: string;
  resultBody: string;
  flip: () => void;
  flipLabel: string;
}

/** `id` names the step's heading, as the mockup's `wf-act-h`, `req-act-h` and `q-del-h` do. */
export function ConfirmStep({ step, id }: { step: StepView; id: string }) {
  if (!step.show) return null;
  return (
    <Card isCompact component="section" role="group" aria-labelledby={id}>
      <CardBody>
        <Stack hasGutter className="cp-wrap">
          <Title headingLevel="h3" size="md" id={id}>{step.title}</Title>
          <p>{step.lede}</p>
          {step.list.length > 0 && <Checks items={step.list.map((c) => ({ s: c.s, mark: c.mark, main: c.l, note: c.n }))} />}
          <KV rows={step.rows} />
          {step.asking && (
            <>
              {step.needsType && (
                <FormGroup label={step.typeLabel} fieldId={`${id}-type`}>
                  <TextInput id={`${id}-type`} className="cp-mono" autoComplete="off" spellCheck={false} value={step.typed} onChange={(e) => step.onType(e as ChangeEvent<HTMLInputElement>)} />
                </FormGroup>
              )}
              <ActionGroup>
                <Button variant={step.confirmCls === "danger" ? "danger" : "primary"} isDisabled={step.locked} onClick={step.confirm}>{step.confirmLabel}</Button>
                <Button variant="secondary" onClick={step.keep}>{step.keepLabel}</Button>
              </ActionGroup>
            </>
          )}
          {step.done && (
            <>
              <Callout tone={step.resultTone} title={step.resultTitle}>{step.resultText}</Callout>
              <Code text={step.resultBody} />
              <ActionGroup>
                <RowButton onClick={step.flip}>{step.flipLabel}</RowButton>
                <RowButton onClick={step.keep}>Close</RowButton>
              </ActionGroup>
            </>
          )}
        </Stack>
      </CardBody>
    </Card>
  );
}
