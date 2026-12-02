// The actions on one request (#150) on the API: the Workflow tab's "Actions on this request", the Requests tab's row menu
// (D5: a PatternFly kebab), and the confirmation step both open (D3, D4). Which actions are offered comes from src/portal/actions.ts;
// the answer shown after the call is the API's own: its 200 with an excerpt of the request, or its problem.
import {
  Button, Dropdown, DropdownItem, DropdownList, FormGroup, Icon, List, ListItem, MenuToggle, Modal, ModalBody, ModalFooter, ModalHeader,
  Stack, TextInput, Title
} from "@patternfly/react-core";
import type { MenuToggleElement } from "@patternfly/react-core";
import { CheckCircleIcon, MinusCircleIcon } from "@patternfly/react-icons";
import RhUiEllipsisVerticalFillIcon from "@patternfly/react-icons/dist/esm/icons/rh-ui-ellipsis-vertical-fill-icon";
import { useState } from "react";
import { useIntegrations, useRequestAction } from "../api/hooks";
import type { ChangeRequest, Me } from "../api/hooks";
import { Callout, Code, KV, Small } from "../components/ui";
import { doneOf, excerptOf, NOT_DONE, offersOf, problemText, stepOf } from "./actions";
import type { ActionKey, Delivery, Offer } from "./actions";

/**
 * The instance's delivery mode, read only for a person who holds operations:run somewhere: nobody else is ever offered Confirm
 * prune, so nobody else needs GET /api/v1/admin/integrations (clusters:read).
 */
export function useDelivery(me: Me | null): Delivery {
  const asks = !!me && me.access.permissions.includes("operations:run");
  const integrations = useIntegrations(asks);
  if (integrations.state === "ok") {
    const mode = integrations.data.delivery.mode;
    return mode === "apply" || mode === "argocd" || mode === "gitops" ? { mode } : { mode: "unknown", why: `the API names the mode ${String(mode)}` };
  }
  if (integrations.state === "forbidden") return { mode: "unknown", why: `GET /api/v1/admin/integrations: ${integrations.detail}` };
  if (integrations.state === "error") return { mode: "unknown", why: `GET /api/v1/admin/integrations: ${integrations.cause}` };
  return { mode: "unknown", why: "GET /api/v1/admin/integrations has not answered yet" };
}

/** The Workflow tab's card section: each action, offered as a button or not with the API's reason, as of the request now. */
export function ActionsOnRequest({ request, me }: { request: ChangeRequest; me: Me }) {
  const delivery = useDelivery(me);
  const [picked, setPicked] = useState<ActionKey | null>(null);
  const offers = offersOf(request, me, delivery);
  return (
    <>
      <Title headingLevel="h3" size="md">Actions on this request</Title>
      <Small>{`The request is ${request.status} now. What ${me.username} is offered, and why the rest is not:`}</Small>
      <List isPlain aria-label="Actions on this request">
        {offers.map((o) => (
          <ListItem key={o.key} icon={o.offered ? <Icon status="success"><CheckCircleIcon /></Icon> : <Icon><MinusCircleIcon /></Icon>}>
            {o.offered
              ? <Button variant={o.key === "prune" ? "danger" : "secondary"} size="sm" aria-label={`${o.label} ${request.requestId}`} onClick={() => setPicked(o.key)}>{o.label}</Button>
              : <b>{o.label}</b>} <Small>{o.why}</Small>
          </ListItem>
        ))}
      </List>
      {picked && <ActionDialog action={picked} request={request} me={me} onClose={() => setPicked(null)} />}
    </>
  );
}

/** The Requests tab's row menu (D5): only the actions the person may take now; none, and there is no menu. */
export function RowActions({ request, me, delivery }: { request: ChangeRequest; me: Me; delivery: Delivery }) {
  const [open, setOpen] = useState(false);
  const [picked, setPicked] = useState<ActionKey | null>(null);
  const offered: Offer[] = offersOf(request, me, delivery).filter((o) => o.offered);
  if (!offered.length) return null;
  return (
    <>
      <Dropdown
        isOpen={open}
        onSelect={() => setOpen(false)}
        onOpenChange={(isOpen) => setOpen(isOpen)}
        shouldFocusToggleOnSelect
        popperProps={{ position: "right" }}
        toggle={(ref: React.Ref<MenuToggleElement>) => (
          <MenuToggle ref={ref} variant="plain" aria-label={`Actions on ${request.requestId}`} isExpanded={open} onClick={() => setOpen(!open)}
            icon={<RhUiEllipsisVerticalFillIcon />} />
        )}
      >
        <DropdownList>
          {offered.map((o) => (
            <DropdownItem key={o.key} value={o.key} isDanger={o.key === "prune"} description={o.why} onClick={() => setPicked(o.key)}>{o.label}</DropdownItem>
          ))}
        </DropdownList>
      </Dropdown>
      {picked && <ActionDialog action={picked} request={request} me={me} onClose={() => setPicked(null)} />}
    </>
  );
}

/**
 * The confirmation step built into the page (no window.confirm), then the API's answer. Nothing is sent until the person
 * confirms; Confirm prune also waits for the namespace's name (D4). A refusal (4xx) is the API's decision and is shown with its
 * code and detail; no answer, or a 5xx, leaves the step open so the same call can be sent again.
 */
export function ActionDialog({ action, request, me, onClose }: { action: ActionKey; request: ChangeRequest; me: Me; onClose: () => void }) {
  const step = stepOf(action, request, me);
  const run = useRequestAction();
  const [typed, setTyped] = useState("");
  const locked = step.typeToConfirm !== null && typed !== step.typeToConfirm;
  const titleId = `act-${action}-title`;
  const asking = run.state !== "ok" && run.state !== "refused";
  const confirm = () => {
    if (locked || run.state === "sending") return;
    run.run(action, request).catch(() => undefined);
  };
  return (
    <Modal variant="small" isOpen onClose={onClose} aria-labelledby={titleId} aria-describedby={`${titleId}-lede`}>
      <ModalHeader title={step.title} labelId={titleId} titleIconVariant={step.danger ? "danger" : undefined} />
      <ModalBody>
        <Stack hasGutter className="cp-wrap">
          <span id={`${titleId}-lede`}>{step.lede}</span>
          <KV rows={step.rows} />
          {asking && step.typeToConfirm !== null && (
            <FormGroup label={`Type ${step.typeToConfirm} to confirm`} fieldId={`${titleId}-type`}>
              <TextInput id={`${titleId}-type`} className="cp-mono" autoComplete="off" spellCheck={false} value={typed} onChange={(_, value) => setTyped(value)} />
            </FormGroup>
          )}
          <div role="status">
            {run.state === "ok" && (
              <Stack hasGutter>
                <Callout tone="ok" title={doneOf(action, run.data).title}>{doneOf(action, run.data).text}</Callout>
                <Code text={excerptOf(run.data)} />
              </Stack>
            )}
            {run.state === "refused" && (
              <Stack hasGutter>
                <Callout tone="bad" title={`${run.status} ${run.code} · ${NOT_DONE[action]}`}>{run.detail}</Callout>
                <Code text={problemText(run)} />
              </Stack>
            )}
            {run.state === "error" && <Callout tone="bad" title="No answer">{`${run.cause} Nothing is known to have changed: confirm again to send the same call.`}</Callout>}
          </div>
        </Stack>
      </ModalBody>
      <ModalFooter>
        {asking ? (
          <>
            <Button variant={step.danger ? "danger" : "primary"} isDisabled={locked} isLoading={run.state === "sending"} onClick={confirm}>{step.confirmLabel}</Button>
            <Button variant="link" onClick={onClose}>{step.keepLabel}</Button>
          </>
        ) : <Button variant="primary" onClick={onClose}>Close</Button>}
      </ModalFooter>
    </Modal>
  );
}
