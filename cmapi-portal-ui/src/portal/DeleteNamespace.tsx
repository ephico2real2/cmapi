// The Quotas tab's "Delete namespace" card (#150, the mockup's qdel in quotaView()): DELETE .../namespaces/{ns}, offered only to a
// person with namespaces:write in the namespace's environment, on a namespace that is not protected and that no request holds,
// with the API's reason otherwise. The confirmation shows the delete's dry run (?dryRun=true) before anything is sent; the delete
// then sends the etag it was planned at as If-Match and one Idempotency-Key, as the quota change does.
import { Alert, AlertActionLink, Button, Modal, ModalBody, ModalFooter, ModalHeader, Stack } from "@patternfly/react-core";
import { useEffect, useRef, useState } from "react";
import { useDeleteNamespace, useDeletePlan } from "../api/hooks";
import type { ChangeRequest, Me, NamespaceView, Outcome, Plan, PlannedDelete } from "../api/hooks";
import { PERMISSION } from "../api/permissions.generated";
import { Callout, Checks, Code, KV, Panel, Pill, Small } from "../components/ui";
import { grantsIn } from "./access";
import { excerptOf, forbiddenText, NOT_DONE } from "./actions";
import { useFocusAfterDialog } from "./focus";
import { policyOf } from "./format";
import { heldOffline, MARK } from "./plan";

/** The delete's permission, from the contract (x-cmapi-permission). */
const WRITE = PERMISSION["DELETE /api/v1/clusters/{cluster_id}/namespaces/{ns}"];
/** The answers that say the etag is not the folder's now (docs/04, If-Match): read the namespace again and plan again. */
const PRECONDITION = new Set(["precondition-failed", "precondition-required"]);
const outdated = (o: Outcome<unknown>): boolean => o.state === "refused" && PRECONDITION.has(o.code);
/** What the delete was refused with: "412 precondition-failed · not deleted". */
const refusedTitle = (o: { status: number; code: string }): string => `${o.status} ${o.code} · ${NOT_DONE.delete}`;

interface Props {
  view: NamespaceView;
  env: string;
  me: Me;
  /** The request that holds the namespace now, from the list row or the read. */
  lock: string | null;
  reread: () => void;
  onOpen: (requestId: string) => void;
}

/** Why the delete is not offered, in the API's words, or null when it is (the mockup's delOff, in its order). */
function refusalOf({ view, env, me, lock }: Pick<Props, "view" | "env" | "me" | "lock">): { tone: string; title: string; text: string } | null {
  if (!grantsIn(me.access, WRITE, env)) {
    return { tone: "bad", title: "Not offered: your roles cannot delete a namespace", text: `Deleting needs ${WRITE} in ${env}. The API answers ${forbiddenText(me, WRITE, env)}.` };
  }
  if (view.protected) {
    return { tone: "warn", title: "Not offered: the namespace is protected",
      text: `It carries ${(view.protectedBy ?? []).join(", ")}. The API answers 422 namespace-protected: "Protected namespaces cannot be deleted". Ask the platform team: a protected namespace is not deleted through the API.` };
  }
  if (lock) return { tone: "warn", title: "Not offered: a request holds the namespace", text: `The API answers 409 change-pending: "${lock} holds ${view.name}". Wait for it to end, or cancel it.` };
  return null;
}

export function DeleteNamespace({ view, env, me, lock, reread, onOpen }: Props) {
  const [open, setOpen] = useState(false);
  const [sent, setSent] = useState<ChangeRequest | null>(null);
  const refusal = sent ? null : refusalOf({ view, env, me, lock });
  // After the answer the "Delete namespace" button is gone: focus goes to the request it opened, or to why it is not offered now.
  const opened = useRef<HTMLButtonElement>(null);
  const notOffered = useRef<HTMLDivElement>(null);
  useFocusAfterDialog(open, () => opened.current ?? notOffered.current);
  return (
    <Panel title={`Delete namespace · ${view.name}`} pill={<Pill>{`${env} · ${view.clusterId}`}</Pill>}>
      <Small>Opens a delete request. Nothing is removed until it is approved, merged, and an operator confirms the prune.</Small>
      {refusal && <div ref={notOffered} tabIndex={-1}><Callout tone={refusal.tone} title={refusal.title}>{refusal.text}</Callout></div>}
      {sent && (
        <Callout tone="info" title={`Delete requested · ${sent.requestId} · ${sent.status}`}>
          <Stack hasGutter>
            <span>{`Until it ends, this request holds ${view.name}: another change is refused with 409 change-pending. It can be cancelled until its pull request merges.`}</span>
            <div><Button ref={opened} variant="secondary" size="sm" onClick={() => onOpen(sent.requestId)}>Open at current step</Button></div>
          </Stack>
        </Callout>
      )}
      {!refusal && !sent && view.etag && <div><Button variant="danger" onClick={() => setOpen(true)}>Delete namespace</Button></div>}
      {open && view.etag && (
        <DeleteDialog target={{ clusterId: view.clusterId, ns: view.name, etag: view.etag }} env={env} me={me} reread={reread}
          onClose={(answer) => { setOpen(false); if (answer) setSent(answer); }} onOpen={onOpen} />
      )}
      <Small>{`DELETE /api/v1/clusters/${view.clusterId}/namespaces/${view.name} · ${WRITE} in ${env} · If-Match ${view.etag ?? "—"} · Idempotency-Key · the confirmation step shows its dry run (?dryRun=true)`}</Small>
    </Panel>
  );
}

/** "1 from approver-platform", or the policy that approves it at once. */
function approvalNote(plan: Plan): string {
  const a = plan.approval;
  if (a.auto) return `auto: ${policyOf(a.auto)}`;
  return a.slots.map((slot) => `${slot.count} from ${slot.group}`).join(" and ");
}

function DeleteDialog({ target, env, me, reread, onClose, onOpen }: { target: PlannedDelete; env: string; me: Me; reread: () => void;
  onClose: (answer: ChangeRequest | null) => void; onOpen: (requestId: string) => void }) {
  const plan = useDeletePlan(target);
  const submit = useDeleteNamespace();
  // One key for each delete (#282): the same namespace at the same etag sent again after a lost answer keeps it.
  const key = useRef<{ key: string; of: string } | null>(null);
  const of = JSON.stringify(target);
  if (key.current?.of !== of) key.current = { key: crypto.randomUUID(), of };
  const stale = outdated(plan) || outdated(submit);
  useEffect(() => { if (stale) reread(); }, [stale]);
  // A 409 change-pending says a request took the namespace after it was read: read it again, so the card names that request
  // instead of offering the delete again.
  const held = submit.state === "refused" && submit.code === "change-pending";
  useEffect(() => { if (held) reread(); }, [held]);
  const planned = plan.state === "ok" ? plan.data : null;
  const done = submit.state === "ok" ? submit.data : null;
  // A refusal is the API's answer: the delete is not offered again in this dialog, as the card behind it no longer offers it.
  // Only a 412 or 428 plans it again, at the etag read again, and that is another delete.
  const refused = submit.state === "refused" && !outdated(submit);
  const ns = target.ns, cluster = target.clusterId;
  const send = () => {
    if (!planned || submit.state === "sending" || done || refused) return;
    submit.submit(target, key.current!.key).catch(() => undefined);
  };
  const files = planned ? Object.keys(planned.changes).map((path) => path.split("/").at(-1)).join(", ") : "";
  return (
    <Modal variant="small" isOpen onClose={() => onClose(done)} aria-labelledby="q-del-title" aria-describedby="q-del-lede">
      <ModalHeader title={`Delete ${ns} from ${cluster}?`} labelId="q-del-title" titleIconVariant="warning" />
      <ModalBody>
        <Stack hasGutter className="cp-wrap">
          <span id="q-del-lede">This opens a delete request; nothing is removed now. After its approvals the bot's pull request removes the namespace's folder from Git, and the namespace stays on the cluster until an operator confirms the prune. Then the namespace, its quota and every object and volume in it go, and that cannot be undone. Until its pull request merges, the request can be cancelled.</span>
          {plan.state === "sending" && <span role="status">Planning…</span>}
          {/* A plan held while the browser is offline is not sent: no plan is on the page, so Delete namespace stays off (#1016). */}
          {plan.offline && <span role="status">{heldOffline("plan")}</span>}
          {planned && (
            <>
              <Checks items={[
                { s: "pass", mark: MARK.pass, main: `${WRITE} in ${env}`, note: me.roles.join(", ") },
                { s: "pass", mark: MARK.pass, main: "If-Match matches the ETag", note: target.etag },
                { s: "pass", mark: MARK.pass, main: "Not protected", note: "the dry run found none of protected.labels" },
                { s: "pass", mark: MARK.pass, main: `No open request on ${ns}`, note: "" },
                { s: planned.approval.auto ? "pass" : "warn", mark: planned.approval.auto ? MARK.pass : MARK.warn, main: "Approval", note: approvalNote(planned) }
              ]} />
              <KV rows={[
                { k: "Dry run", v: `DELETE …/namespaces/${ns}?dryRun=true · 200 · no request opened` },
                { k: "Removes", v: `clusters/${cluster}/namespaces/${ns}/: ${files}` },
                { k: "Approval", v: planned.approval.reasons.join(" ") }
              ]} />
            </>
          )}
          {plan.state === "refused" && !outdated(plan) && <Callout tone="bad" title={`Refused: ${plan.code}`}>{plan.detail}</Callout>}
          {plan.state === "error" && (
            <Alert variant="danger" isInline title="The plan did not complete." actionLinks={<AlertActionLink onClick={plan.reload}>Try again</AlertActionLink>}>{plan.cause}</Alert>
          )}
          <div role="status">
            {done && (
              <Stack hasGutter>
                <Callout tone="ok" title={`202 Accepted · ${done.requestId} · ${done.status}`}>
                  {done.status === "pending_approval"
                    ? "Nothing is removed yet. The approvers are notified. After approval the bot's pull request removes the folder; then the namespace waits for an operator to confirm the prune. Until the request ends it holds the namespace: another change is refused with 409 change-pending."
                    : "Nothing is removed yet. It is approved at once: the bot's pull request removes the folder; then the namespace waits for an operator to confirm the prune. Until the request ends it holds the namespace: another change is refused with 409 change-pending."}
                </Callout>
                <Code text={excerptOf(done, 202)} />
                <div><Button variant="secondary" size="sm" onClick={() => { onClose(done); onOpen(done.requestId); }}>Open at current step</Button></div>
              </Stack>
            )}
            {/* Each answer is in this live region, so a screen reader says a refusal as it says the 202. A 412 or 428 is an answer too
                (MOCKUP-CONTRACT.md: "After the call the page shows the API's answer"): the plan above is then of the namespace read again. */}
            {submit.state === "refused" && (outdated(submit)
              ? <Callout tone="warn" title={refusedTitle(submit)}>{`${submit.detail}. Nothing was sent to Git. The namespace was read again and the delete planned again: check the plan, then confirm again.`}</Callout>
              : <Callout tone="bad" title={refusedTitle(submit)}>{submit.detail}</Callout>)}
            {submit.state === "error" && <Callout tone="bad" title="Not submitted">{`${submit.cause} Submit again: the same request is sent, and the API makes it at most once.`}</Callout>}
          </div>
        </Stack>
      </ModalBody>
      <ModalFooter>
        {!done && !refused && <Button variant="danger" onClick={send} isDisabled={!planned} isLoading={submit.state === "sending"}>Delete namespace</Button>}
        <Button variant="link" onClick={() => onClose(done)}>{done || refused ? "Close" : "Keep namespace"}</Button>
      </ModalFooter>
    </Modal>
  );
}
