// The Approvals tab on GET /api/v1/requests?status=pending_approval&approver=me, with :approve and :reject, and the
// "Recently decided" card on GET /api/v1/requests?decidedSince=7d (#304). The words are the mockup's
// (mockups/portal/Main.dc.html, isApprovals and APV_RECENT). The API decides who may approve: the page shows its refusal,
// such as 409 self-approval, and never decides that itself.
import { ActionGroup, Alert, AlertActionLink, Button, EmptyState, EmptyStateBody, FormGroup, Grid, GridItem, List, ListItem, Skeleton, Stack, TextArea } from "@patternfly/react-core";
import { LockIcon } from "@patternfly/react-icons";
import { useEffect, useState } from "react";
import { useApprove, useLinkedPendingApproval, useMe, useReject, useRequests } from "../api/hooks";
import type { ChangeRequest, Me } from "../api/hooks";
import { PERMISSION } from "../api/permissions.generated";
import { Callout, Checks, Head, Hint, KV, Panel, Pill, Small } from "../components/ui";
import type { Check } from "../components/ui";
import { eventView } from "./eventView";
import { countsOf, groupsOf, whenOf } from "./format";
import type { TabProps } from "./route";

const LIMIT = 25;
// The window and the length of the "Recently decided" card: the decisions of the last week, newest first.
const RECENT = { decidedSince: "7d", limit: 10 } as const;
const MARK = { pass: "✓", warn: "!", fail: "✕" } as const;
type Verdict = "approved" | "rejected";

export function ApprovalsTab({ config, params, open }: TabProps) {
  const me = useMe();
  // The request an emailed link opens, "#<instance>/approvals?request=…" (core/channels.py, EmailChannel; #236). The link
  // grants nothing: Approve here is the person's own call with their own sign-in (owner decision 33, #997).
  const wanted = params.get("request");
  const pending = useRequests({ status: "pending_approval", approver: "me", limit: LIMIT });
  const recent = useRequests(RECENT);
  // Each decision made here, with the request as the API answered it. The card stays, with its callout, until the tab
  // is left: the list is not read again at once, so the decision does not vanish from under the person who made it.
  const [decided, setDecided] = useState<Record<string, { verdict: Verdict; request: ChangeRequest; comment: string }>>({});
  const rows = pending.state === "ok" ? pending.data.items : [];
  // The linked request beyond the first page (Codex's review of PR #1001): looked up through the same filter, then shown last.
  const beyond = wanted && pending.state === "ok" && pending.data.page.nextCursor && !rows.some((r) => r.requestId === wanted) ? wanted : null;
  const linked = useLinkedPendingApproval(beyond);
  const items = beyond && linked.state === "ok" && linked.data ? [...rows, linked.data] : rows;
  const waiting = items.filter((r) => !decided[r.requestId]).length;

  const head = (
    <Head
      title="Approvals"
      lede={`Requests waiting for a decision on the ${config.instance} instance. Approval happens here, in cmapi, before anything is written to Git: once a request has all its approvals, the worker opens a bot pull request that merges when CI passes. Email links, chat buttons and ServiceNow all end in the same Approve.`}
      pill={pending.state === "ok" ? <Pill>{waiting ? `${waiting} waiting for you` : "nothing waiting for you"}</Pill> : undefined}
    />
  );
  if (pending.state === "forbidden") {
    return (
      <Stack hasGutter>
        {head}
        <EmptyState titleText="You do not have permission to see approvals." headingLevel="h2" icon={LockIcon}>
          <EmptyStateBody>{pending.detail}</EmptyStateBody>
        </EmptyState>
      </Stack>
    );
  }
  return (
    <Stack hasGutter>
      {head}
      {pending.state === "loading" && <Stack hasGutter><span role="status">Loading approvals…</span><Skeleton /><Skeleton /><Skeleton /></Stack>}
      {pending.state === "error" && (
        <Alert variant="danger" isInline title="The approvals did not load." actionLinks={<AlertActionLink onClick={pending.reload}>Try again</AlertActionLink>}>{pending.cause}</Alert>
      )}
      {beyond && (linked.state === "error" || linked.state === "forbidden") && (
        <Alert variant="danger" isInline title="The linked request did not load." actionLinks={<AlertActionLink onClick={linked.reload}>Try again</AlertActionLink>}>
          {linked.state === "error" ? linked.cause : linked.detail}
        </Alert>
      )}
      {me.state === "ok" && items.map((r) => (
        <ApprovalCard
          key={r.requestId}
          request={decided[r.requestId]?.request ?? r}
          focus={r.requestId === wanted}
          decision={decided[r.requestId]}
          me={me.data}
          onDecided={(verdict, request, comment) => setDecided((d) => ({ ...d, [r.requestId]: { verdict, request, comment } }))}
          onOpen={() => open("workflow", { request: r.requestId })}
        />
      ))}
      {pending.state === "ok" && items.length > 0 && me.state === "ok" && <Small>{approverMe(me.data)}</Small>}
      {pending.state === "ok" && items.length === 0 && (
        <Panel title="Nothing waiting for you">
          <Small>Small and medium rnd and dev namespaces are auto-approved by baseline-rnd-namespace, and expired namespaces by expired-namespace. Anything else waits here.</Small>
          {me.state === "ok" && <Small>{approverMe(me.data)}</Small>}
        </Panel>
      )}
      <Panel title="Recently decided">
        {recent.state === "loading" && <span role="status">Loading the recent decisions…</span>}
        {(recent.state === "error" || recent.state === "forbidden") && (
          <Alert variant="danger" isInline title="The recent decisions did not load." actionLinks={<AlertActionLink onClick={recent.reload}>Try again</AlertActionLink>}>
            {recent.state === "error" ? recent.cause : recent.detail}
          </Alert>
        )}
        {recent.state === "ok" && me.state === "ok" && (recent.data.items.length
          ? <KV rows={recent.data.items.map((r) => ({ k: r.requestId, v: decisionOf(r, me.data.identity.username) }))} />
          : <Small>No request was decided in the last 7 days.</Small>)}
      </Panel>
    </Stack>
  );
}

/** What the list is (#846, #857): approver=me keeps only the requests that :approve would take the caller's approval of now. */
const approverMe = (me: Me): string => `GET /api/v1/requests?status=pending_approval&approver=me lists only what :approve would accept from ${me.username} (#846, #857).`;

/**
 * A request rebuilt from its bot branch after a database restore (#762, #840): what the API holds of the evidence. The rebuild
 * writes the `rebuilt` event, keeps the bot's base and PR, and files the request for the person who started the reconcile run
 * (core/rebuild.py, pipeline.py plan_rebuild); its justification names the operation.
 */
function rebuiltRows(r: ChangeRequest, now: Date): { k: string; v: string }[] | null {
  const event = r.events.find((e) => e.event === "rebuilt");
  if (!event) return null;
  const op = /by operation (\S+) after a database restore/.exec(r.justification ?? "")?.[1];
  const starter = r.requester.requester.username;
  return [
    { k: "Event", v: `${eventView("rebuilt").label} · rebuilt` },
    { k: "Rebuilt", v: `${whenOf(event.at, now)} by ${event.by}` },
    { k: "Branch", v: r.pr ? `${r.pr.branch} at ${r.pr.head}` : event.note },
    { k: "Base", v: r.baseSha ? `${r.baseSha.slice(0, 8)} (one parent on main)` : "—" },
    { k: "Pull request", v: r.pr ? `#${r.pr.number}` : "—" },
    { k: "Plan hash", v: "computed from the files = the commit's trailer = the PR body" },
    { k: "Rebuilt by", v: `${op ? `operation ${op}, ` : ""}started by ${starter}: may not approve it` },
    { k: "First approval", v: "lost with the database; not taken from Git" }
  ];
}

/** Where a decided request went, in the mockup's APV_RECENT form: "payments-rnd create · auto: baseline-rnd-namespace · bot
 *  PR #413 in CI", "ledger-prod limitrange change · approved by you · synced". Who decided is the request's decision event. */
export function decisionOf(r: ChangeRequest, me: string): string {
  const decision = r.events.find((e) => e.event === "approved" || e.event === "rejected" || e.event === "plan_auto_approved");
  const by = (name: string) => (name === me ? "you" : name);
  const auto = r.approval?.auto;
  const how = auto?.startsWith("auto:") ? `auto: ${auto.slice(5)}`
    : auto === "none-required" ? "no approval needed"
    : decision?.event === "rejected" ? `rejected by ${by(decision.by)}`
    : `approved by ${(r.approval?.approvals ?? []).map((a) => by(a.username)).join(", ") || (decision ? by(decision.by) : "—")}`;
  return [`${r.namespace} ${r.action}`, how, WHERE[r.status]?.(r) ?? r.status.replace(/_/g, " ")].filter(Boolean).join(" · ");
}

/** Where the request is now, in the mockup's words; a rejection needs none beyond who rejected it. */
const WHERE: Partial<Record<ChangeRequest["status"], (r: ChangeRequest) => string>> = {
  approved: () => "the bot PR opens next",
  pr_open: (r) => (r.pr ? `bot PR #${r.pr.number} in CI` : "bot PR opening"),
  applied: (r) => (r.pr ? `applied, bot PR #${r.pr.number} merging` : "applied"),
  merged: () => "merged, waiting for the sync",
  awaiting_prune: () => "awaiting prune confirmation",
  synced: () => "synced",
  rejected: () => ""
};

interface CardProps {
  request: ChangeRequest;
  /** The request of the address: its card takes the focus when it appears. */
  focus: boolean;
  decision?: { verdict: Verdict; comment: string };
  me: Me;
  onDecided: (verdict: Verdict, request: ChangeRequest, comment: string) => void;
  onOpen: () => void;
}

function ApprovalCard({ request: r, focus, decision, me, onDecided, onOpen }: CardProps) {
  const approve = useApprove();
  const reject = useReject();
  const [rejecting, setRejecting] = useState(false);
  const [comment, setComment] = useState("");
  const canReject = me.access.permissions.includes(PERMISSION["POST /api/v1/requests/{request_id}:reject"]);
  const { need, have } = countsOf(r);
  const sending = approve.state === "sending" || reject.state === "sending";
  const refusal = [approve, reject].find((o) => o.state === "refused" || o.state === "error");
  const field = `rej-${r.requestId}`;
  const card = `approval-${r.requestId}`;
  // focus() also scrolls the card into view; Panel's `focusable` (tabIndex -1) keeps it out of the Tab order.
  useEffect(() => { if (focus) document.getElementById(card)?.focus(); }, [focus, card]);
  const who = r.requester.requester;

  // The answer of the API is the decision: the card shows the request as it came back. A refusal stays in the hook's state.
  const onApprove = () => approve.approve(r.requestId).then((answer) => onDecided("approved", answer, ""), () => undefined);
  const onReject = () => {
    if (!rejecting) { setRejecting(true); return; }
    const reason = comment.trim();
    if (!reason) return;
    reject.reject(r.requestId, reason).then((answer) => onDecided("rejected", answer, reason), () => undefined);
  };

  let done: { tone: string; title: string; text: string } | null = null;
  if (decision?.verdict === "approved") {
    done = have >= need
      ? { tone: "ok", title: `Approved · ${need} of ${need}`, text: "The request is approved. The worker opens the bot PR now; it merges when CI and the cmapi check pass, and Argo CD applies it." }
      : { tone: "info", title: `Approved by you · ${have} of ${need}`, text: `Your approval is recorded: ${have} of ${need}. Nothing is in Git yet.` };
  } else if (decision?.verdict === "rejected") {
    done = { tone: "bad", title: "Rejected", text: `The requester sees your reason: “${decision.comment}”. Nothing was written to Git, and any reservation is released.` };
  }

  // The API compares the sub, which a rename in Keycloak does not change (docs/14, "Step 5: who can approve").
  const self = who.sub === me.identity.sub;
  const elig: Check[] = [
    ...me.access.roles.filter((role) => role.permissions.includes(PERMISSION["POST /api/v1/requests/{request_id}:approve"]))
      .map((role) => ({ s: "pass", mark: MARK.pass, main: `Role ${role.role}`, note: "Keycloak token" })),
    self
      ? { s: r.approval?.selfApproval ? "warn" : "fail", mark: r.approval?.selfApproval ? MARK.warn : MARK.fail, main: "Not the requester", note: "you opened this request" }
      : { s: "pass", mark: MARK.pass, main: "Not the requester", note: `requested by ${who.username}` }
  ];
  const so = r.approval?.approvals.map((a) => a.username).join(", ");
  const rebuilt = rebuiltRows(r, new Date());

  return (
    <Grid hasGutter>
      <GridItem md={12} lg={8}>
        <Panel id={card} focusable={focus} title={`${r.requestId} · ${r.namespace} on ${r.clusterId}`} pill={<Pill tone={decision?.verdict === "rejected" ? "bad" : decision && have >= need ? "ok" : "warn"}>{decision?.verdict === "rejected" ? "rejected" : `${have} of ${need} approvals`}</Pill>}>
          <Small>{`${r.action}${r.reason ? ` (${r.reason})` : ""} · requested by ${who.email ?? who.username} · ${whenOf(r.createdAt, new Date())}`}</Small>
          <b>Why it needs approval</b>
          <List>{(r.approval?.reasons ?? []).map((reason, i) => <ListItem key={i}>{reason}</ListItem>)}</List>
          {rebuilt && (
            <>
              <Callout tone="warn" title="Rebuilt after a database restore: its first approval was lost">
                This request reached Git before the database was restored, and its row was lost with the database, together with the approval it had. Git still holds its branch and pull request, but no proof of who approved it, and Git carries no authority (docs/01, Approval of record). So it needs approval again: at least one person, no auto-approval, and no self-approval. Check the plan against the PR before you approve.
              </Callout>
              <b>What Git still holds · read by the reconcile run</b>
              <KV rows={rebuilt} />
            </>
          )}
          {done && <Callout tone={done.tone} title={done.title}>{done.text}</Callout>}
          {refusal?.state === "refused" && <Callout tone="bad" title={`Refused: ${refusal.code}`}>{refusal.detail}</Callout>}
          {refusal?.state === "error" && <Callout tone="bad" title="Not recorded">{refusal.cause}</Callout>}
          {rejecting && !decision && (
            <FormGroup label="Why are you rejecting it? (required, sent to the requester)" fieldId={field}>
              <TextArea id={field} value={comment} onChange={(_, v) => setComment(v)} />
              {!comment.trim() && <Hint>A reason is required before the request can be rejected.</Hint>}
            </FormGroup>
          )}
          <ActionGroup>
            <Button variant="secondary" onClick={onOpen}>Open at current step</Button>
            {!decision && (
              <>
                {canReject && <Button variant="secondary" isDisabled={sending} onClick={onReject}>{rejecting ? "Confirm reject" : "Reject"}</Button>}
                <Button variant="primary" isDisabled={sending} isLoading={approve.state === "sending"} onClick={onApprove}>Approve</Button>
              </>
            )}
          </ActionGroup>
        </Panel>
      </GridItem>
      <GridItem md={12} lg={4}>
        <Panel title="Your eligibility">
          <Checks items={elig} />
          <b>Approvals so far</b>
          <KV rows={[{ k: "Required", v: `${need} from ${groupsOf(r)}` }, { k: "So far", v: so || "none" }]} />
        </Panel>
      </GridItem>
    </Grid>
  );
}
