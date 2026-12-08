// The confirmations of the round of PR #936 on the API (the mockup's roundPanel(), mockups/portal/Main.dc.html), shared by the
// Quotas detail's cards (QuotasRound.tsx) and the Capacity tab's (CapacityRound.tsx). Two kinds, as the mockup has them:
//   - PlannedRound: a write with a dry run and the namespace's etag (a recommendation's :apply, the LimitRange's PATCH and PUT).
//     Check (dry run) sends the write with ?dryRun=true and If-Match; the confirm stays aria-disabled until a check of the form
//     on the page passes. The send carries the checked write with its Idempotency-Key, one key per write (#282). A 412 or 428
//     reads the namespace again and plans the same write on its new etag: the stale etag is never sent again, and the key stays.
//   - DirectRound: a write with no dry run (a dismissal, an operation's start, a sweep): the page's own checks of the fields,
//     then the send and the API's answer.
// Each opens in its card, takes the focus (its first field, else the panel), says its answers in a live region that is in the
// panel before them, gives the answer the focus, and gives the focus back to the control that opened it when it closes.
import { List, ListItem } from "@patternfly/react-core";
import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import type { ChangeRequest, Outcome, Plan } from "../api/hooks";
import { ApiProblem } from "../api/problem";
import type { ProblemItem } from "../api/problem";
import { useNsWritePlan, useSubmitNsWrite } from "../api/hooks/quotas";
import type { PlannedNsWrite } from "../api/hooks/quotas";
import { RoundPanel } from "../components/quotas/parts";
import type { RoundField, RoundView } from "../components/quotas/parts";
import type { Check } from "../components/ui";
import { focusAfter, focusBack } from "../components/ui";
import { heldOffline, heldStatus, MARK } from "./plan";

export const J = (o: unknown): string => JSON.stringify(o, null, 2);
export const check = (s: "pass" | "warn" | "fail", main: string, note = ""): Check => ({ s, mark: MARK[s], main, note });
/** A refusal as the mockup's problemText() shows it. */
export const problemBody = (o: { status: number; code: string; detail: string; errors: ProblemItem[] }): string =>
  `HTTP ${o.status} · application/problem+json\n${J({ status: o.status, code: o.code, detail: o.detail, ...(o.errors.length ? { errors: o.errors } : {}) })}`;
const errorsText = (errors: ProblemItem[]): string => (errors.length ? `: ${errors.map((e) => e.detail ?? e.code).join("; ")}` : "");
/** The answers that say the etag is not the folder's now (docs/04, If-Match): read the namespace again. */
const PRECONDITION = new Set(["precondition-failed", "precondition-required"]);
/** Why a read did not answer: the API's detail, or the network's silence, as resultOf (api/hooks.ts) words them. */
const causeOf = (error: unknown): string => (error instanceof ApiProblem ? error.detail : "The network did not answer").replace(/\.$/, "");

/** One open confirmation of a card: which, the opening's count (a fresh state each time), and the name of the control that opened it. */
export interface Opened<K extends string> { key: K; n: number; opener: string }

/** The button of a card by its accessible name: its aria-label, or its text. */
const buttonIn = (cardId: string, name: string): HTMLElement | undefined =>
  [...document.querySelectorAll<HTMLElement>(`#${cardId} button`)].find((b) => (b.getAttribute("aria-label") ?? b.textContent?.trim()) === name);

/**
 * The one open confirmation of a card. `start` moves the focus into it (its first field, else the panel) before the click
 * returns (focusAfter, #668); `close` gives the focus back to the control that opened it, else to the card (focusBack; WAI-ARIA
 * APG, Dialog: "When a dialog closes, focus returns to the element that invoked the dialog unless … The invoking element no
 * longer exists"). `drop` closes it and leaves the focus where it is: for a choice in the card (another cluster, another tier)
 * that the confirmation no longer belongs to, where the control the person just pressed keeps the focus.
 */
export function useOpened<K extends string>(cardId: string) {
  const [opened, setOpened] = useState<Opened<K> | null>(null);
  const count = useRef(0);
  const start = (key: K, focusId: string, opener: string) => focusAfter(() => setOpened({ key, n: ++count.current, opener }), focusId);
  const close = () => {
    const name = opened?.opener ?? "";
    focusBack(() => setOpened(null), () => buttonIn(cardId, name), cardId);
  };
  const drop = () => setOpened(null);
  return { opened, start, close, drop };
}

/** One key for each write (#282): the same write sent again keeps it, another write gets a new one. */
export function useKeyOf() {
  const held = useRef<{ key: string; write: string } | null>(null);
  return (fingerprint: string): string => {
    if (held.current?.write !== fingerprint) held.current = { key: crypto.randomUUID(), write: fingerprint };
    return held.current.key;
  };
}

/** A field of a confirmation, as its card describes it. `keepsPlan`: the dry run does not read it, so a change keeps the check. */
export interface FieldSpec { name: string; label: string; kind: RoundField["kind"]; hint: string; min?: string; max?: string; keepsPlan?: boolean }

type Values = Record<string, string>;
/** A problem with the fields that the page finds itself: the field it is about, and its words. */
export interface FieldProblem { field: string; text: string }

/** The parts of a confirmation that do not change while it is open. */
export interface RoundText { prefix: string; title: string; lede: string; rows: { k: string; v: string }[]; confirmLabel: string; keepLabel: string; danger?: boolean }

const fieldsOf = (prefix: string, specs: FieldSpec[], values: Values, set: (name: string, v: string) => void, readOnly: boolean, invalid: Set<string>): RoundField[] =>
  specs.map((f) => ({ id: `${prefix}-${f.name}`, label: f.label, kind: f.kind, hint: f.hint, min: f.min, max: f.max, value: values[f.name] ?? "",
    onChange: (v: string) => set(f.name, v), readOnly, invalid: invalid.has(f.name) }));

const fixThese = (title: string, problems: FieldProblem[]) => ({ tone: "bad", title, text: <List>{problems.map((p) => <ListItem key={p.text}>{p.text}</ListItem>)}</List> });
const fieldsIn = (problems: FieldProblem[]) => new Set(problems.map((p) => p.field));

/** The 202 of a write that opened a request, as the panel shows it. */
export interface Sent { title: string; text: string; body: string }

/** Reads the namespace again after a 412 or 428: resolves with what it read, rejects with why it did not answer (#1008). */
export type ReadAgain = () => Promise<{ etag: string | null }>;

/**
 * A write with a dry run (PlannedRound, above). `writeOf` builds the write from the fields and the etag; `local` lists the page's
 * own problems with the fields, which send nothing; `planOf` says what a passing plan means; `sentOf` the 202.
 */
export function PlannedRound({ text, specs, initial, etag, local, writeOf, planOf, sentOf, refusedText, reread, onOpen, close }: {
  text: RoundText;
  specs: FieldSpec[];
  initial: Values;
  /** The namespace's etag now, from its last read; null until it is read. */
  etag: string | null;
  local: (v: Values) => FieldProblem[];
  writeOf: (v: Values, etag: string) => PlannedNsWrite;
  planOf: (plan: Plan, v: Values) => { tone: string; title: string; text: string; list: Check[]; body: string };
  sentOf: (r: ChangeRequest) => Sent;
  /** The words of a refusal of the send, by its code. */
  refusedText: (code: string, detail: string) => string;
  reread: ReadAgain;
  onOpen: (requestId: string) => void;
  close: () => void;
}) {
  const [values, setValues] = useState<Values>(initial);
  const [checked, setChecked] = useState<PlannedNsWrite | null>(null);
  const [asked, setAsked] = useState(false);
  // The last send: its write (the Idempotency-Key's fingerprint, which leaves the etag out) and the etag it carried.
  const [sentAt, setSentAt] = useState<{ fingerprint: string; etag: string } | null>(null);
  const [inFlight, setInFlight] = useState(false);
  // The number of the last Check: its dry run is its own query (useNsWritePlan).
  const [checkNumber, setCheckNumber] = useState(0);
  const plan = useNsWritePlan(checked, checkNumber);
  const submit = useSubmitNsWrite();
  const keyOf = useKeyOf();
  const note = useRef<HTMLDivElement>(null);
  const planned = new Set(specs.filter((f) => !f.keepsPlan).map((f) => f.name));
  // What the dry run reads of the form: the write it makes, here (the target, as a recommendation read again can change it), with
  // the fields it does not read left out and no etag. A field it does not read (a justification) keeps the check that passed,
  // and two forms of one write ("4" and "4 ": writeOf trims) are one (#1016).
  const shapeOf = (v: Values) => JSON.stringify(writeOf(Object.fromEntries(Object.entries(v).map(([k, x]) => [k, planned.has(k) ? x : ""])), ""));
  const [checkedShape, setCheckedShape] = useState<string | null>(null);
  const problems = local(values);
  const isOfForm = checked !== null && checkedShape === shapeOf(values);
  const planOk = isOfForm && plan.state === "ok" ? plan.data : null;
  // The write that Submit sends: the checked one, at the etag it was planned at, with the fields the dry run does not read.
  const write = planOk && checked ? writeOf(values, checked.etag) : null;
  const fingerprint = write ? JSON.stringify({ ...write, etag: undefined }) : "";
  const stale = (o: Outcome<unknown>) => o.state === "refused" && PRECONDITION.has(o.code);
  // A send refused for the etag that the checked write still carries: it stands whatever the fields not planned say (a
  // justification), and a late refusal of an etag the write has since moved past is not this write's (the review of #1009).
  const sendStale = sentAt !== null && sentAt.etag === checked?.etag && stale(submit);
  // A 202 is the send's answer whatever the page has planned since: the API stored the request, so its receipt stays when the
  // namespace is read again with a new etag while the send is out, or after it (reviewer 2 of #1009).
  const answered = sendStale || submit.state === "ok" || (sentAt !== null && sentAt.fingerprint === fingerprint && !stale(submit)) ? submit : null;
  const sent = answered?.state === "ok" ? answered.data : null;
  const set = (name: string, v: string) => {
    if (inFlight) return;
    setValues((old) => ({ ...old, [name]: v }));
    if (!planned.has(name)) {
      if (!sendStale) setSentAt(null);
      return;
    }
    setSentAt(null);
    setAsked(false);
    setMoved(false);
    // A changed field the dry run reads ends a refused send, and with it the plan made on the refused etag: restoring the
    // field must not bring that plan back with the confirm on.
    if (sendStale) { setChecked(null); setCheckedShape(null); }
  };
  // The namespace read again (after a 412 or 428) has a new etag: the same write is planned on it, and the status says so.
  // A send that was refused for its etag gives its place to that plan: the person confirms the plan made on the new etag,
  // which the page shows, not a refusal with the confirm on beside it. The write is the same, so its key stays.
  // Until the namespace read again answers, the refusal stands and the plan on the page is of the old etag: the status says the
  // namespace is being read again, never that it was checked again, and the confirm stays off, so the stale write is not offered
  // a second time (#1007).
  const [moved, setMoved] = useState(false);
  const planStale = isOfForm && stale(plan);
  // The etag the refused request carried: the send's own, or the refused plan's.
  const refusedTag = sendStale ? sentAt.etag : planStale && checked ? checked.etag : null;
  useEffect(() => {
    // A write that the API took is not planned again: its 202 stands, and a dry run of it would only be refused.
    if (sent || !checked || !etag || checked.etag === etag) return;
    setChecked({ ...checked, etag } as PlannedNsWrite);
    setMoved(true);
    if (sendStale) setSentAt(null);
  }, [etag]);
  // What the read again answered while the refusal stands (#1008): null while it is in flight, or while a new etag it read is
  // on its way to the `etag` prop; the refused etag again, which leaves nothing new to plan on; or a failure, which Check (dry
  // run) asks again (`reads`). The answer's own etag decides, not the prop's, so no frame says more than was read.
  const [readAgain, setReadAgain] = useState<{ state: "same" } | { state: "failed"; cause: string } | null>(null);
  const [reads, setReads] = useState(0);
  useEffect(() => {
    setReadAgain(null);
    if (refusedTag === null) return;
    let current = true;
    reread().then((ns) => { if (current && ns.etag === refusedTag) setReadAgain({ state: "same" }); },
      (error: unknown) => { if (current) setReadAgain({ state: "failed", cause: causeOf(error) }); });
    return () => { current = false; };
  }, [refusedTag, reads]);
  useEffect(() => { if (answered && answered.state !== "sending" && answered.state !== "idle") note.current?.focus(); }, [answered?.state]);
  // With no etag there is nothing to check on: the namespace's read failed, or has not answered. Check (dry run) reads it, and
  // the status says how far that read got; the check itself is the next press, on the etag that was read (reviewer 2 of #1009).
  const [unread, setUnread] = useState<{ state: "reading" } | { state: "failed"; cause: string } | null>(null);
  useEffect(() => { if (etag !== null) setUnread(null); }, [etag]);

  const onCheck = () => {
    if (inFlight) return;
    // While a refusal for an etag stands, Check never sends that etag again unasked: it reads the namespace again after a failed
    // read (#1008), checks again after a read that found the refused etag, and does nothing while the read is in flight.
    if (refusedTag !== null) {
      if (readAgain?.state === "failed") { setReads((n) => n + 1); return; }
      if (readAgain?.state !== "same") return;
    }
    if (etag === null) {
      setUnread({ state: "reading" });
      reread().then(() => setUnread(null), (error: unknown) => setUnread({ state: "failed", cause: causeOf(error) }));
      return;
    }
    setAsked(true);
    setSentAt(null);
    setMoved(false);
    if (problems.length) { setChecked(null); setCheckedShape(null); return; }
    // Each Check asks the server again, also for a write that was checked before (#527): its own query, by its number (#1016).
    setCheckNumber((n) => n + 1);
    setChecked(writeOf(values, etag));
    setCheckedShape(shapeOf(values));
  };
  const onConfirm = () => {
    if (!write || sendStale || inFlight || sent) return;
    setSentAt({ fingerprint, etag: write.etag });
    setInFlight(true);
    submit.submit(write, keyOf(fingerprint)).catch(() => undefined).finally(() => setInFlight(false));
  };

  const refused = isOfForm && plan.state === "refused" ? plan : null;
  const failed = isOfForm && plan.state === "error" ? plan : null;
  const view = planOk ? planOf(planOk, values) : null;
  const answer: RoundView["note"] = !answered ? null
    : answered.state === "refused" ? { tone: "bad", title: `${answered.status} ${answered.code} · not sent`, text: `${refusedText(answered.code, answered.detail)} No request was stored and nothing was written to Git.` }
      : answered.state === "error" ? { tone: "bad", title: "Not sent", text: `${answered.cause} Send it again: the same request is sent, and the API makes it at most once.` } : null;
  // While a refusal for the etag stands, the status says how far the read again got (#1007, #1008).
  const rereading = readAgain?.state === "failed" ? `The namespace changed in Git, and it could not be read again: ${readAgain.cause}. Press Check (dry run) to read it again; ${text.confirmLabel} stays off until a check passes.`
    : readAgain?.state === "same" ? `The namespace was read again, and its ETag has not changed. Press Check (dry run) again: ${text.confirmLabel} stays off until a check passes.`
      : `The namespace changed in Git: it is being read again, and this write will be checked on its new ETag. ${text.confirmLabel} stays off until then.`;
  // With no etag, the status says why Check (dry run) checks nothing yet, and what it does instead.
  const noTag = unread?.state === "failed" ? `The namespace could not be read: ${unread.cause}. Press Check (dry run) to read it again: ${text.confirmLabel} stays off until a check passes.`
    : unread?.state === "reading" ? `The namespace is being read. Press Check (dry run) when its ETag is here: ${text.confirmLabel} stays off until a check passes.`
      : `The namespace has not been read, so there is no ETag to check on. Press Check (dry run) to read it: ${text.confirmLabel} stays off until a check passes.`;
  const panel: RoundView = {
    title: text.title, lede: text.lede, danger: !!text.danger, rows: text.rows,
    fields: fieldsOf(text.prefix, specs, values, set, inFlight, fieldsIn(asked ? problems : [])),
    // A check held while the browser is offline is not sent: no plan is on the page, so the confirm stays off (#1013).
    busy: !isOfForm ? null : plan.offline ? heldOffline("check") : plan.state === "sending" ? "Checking…" : null,
    note: answer ?? (asked && problems.length ? fixThese("The check did not run. Fix these:", problems)
      : refused ? { tone: "bad", title: `The check failed: ${refused.status} ${refused.code} · nothing written`, text: `No request was stored and nothing was written to Git. ${refused.detail}${errorsText(refused.errors)}.` }
        : failed ? { tone: "bad", title: "The check did not complete.", text: failed.cause }
          : view ? { tone: view.tone, title: view.title, text: view.text } : null),
    list: !answer && view ? view.list : [],
    body: answered?.state === "refused" ? problemBody(answered) : refused ? problemBody(refused) : !answer && view ? view.body : null,
    alt: null,
    asking: sent ? null : {
      check: onCheck,
      confirm: { label: text.confirmLabel, locked: !planOk || sendStale, loading: inFlight, onClick: onConfirm },
      keep: { label: text.keepLabel, onClick: close },
      // A check held offline is sent by itself once the browser is online, so the status says to wait, not to press Check (#1013).
      status: isOfForm && plan.offline ? heldStatus(text.confirmLabel)
        : sendStale || planStale ? rereading
        : moved && isOfForm ? `The namespace changed in Git: it was read again${planOk ? `, and checked again on its new ETag. ${text.confirmLabel} sends this plan.`
          : plan.state === "sending" ? `, and this write is being checked on its new ETag. ${text.confirmLabel} stays off until then.` : "."}`
        : etag === null && !planOk ? noTag
        : !checked ? `Press Check (dry run) first: ${text.confirmLabel} stays off until a check passes.`
          : planOk ? `The check passed. ${text.confirmLabel} sends this plan.`
            : plan.state === "sending" || !isOfForm ? `Press Check (dry run) first: ${text.confirmLabel} stays off until a check passes.`
              : "The check did not pass: change the form and check again."
    },
    done: sent ? { tone: "ok", ...sentOf(sent), actions: [{ label: "Open at current step", onClick: () => { close(); onOpen(sent.requestId); } }, { label: "Close", onClick: close }] } : null
  };
  return <RoundPanel prefix={text.prefix} panel={panel} noteRef={note} />;
}

/**
 * A write with no dry run (DirectRound, above). `todo` lists what the fields still need before the send, which stays
 * aria-disabled meanwhile, its status saying what is left; `send` makes the call; `doneOf` gives the 200 or 202; `refusedOf` the words of a refusal, which ends
 * the question as the mockup's does. No answer, or a 5xx, keeps the question, so the same call can be sent again.
 */
export function DirectRound<T>({ text, specs, initial, todo, send, outcome, doneOf, refusedOf, failedText, close }: {
  text: RoundText;
  specs: FieldSpec[];
  initial: Values;
  todo: (v: Values) => FieldProblem[];
  send: (v: Values) => void;
  outcome: Outcome<T>;
  doneOf: (data: T, v: Values) => Sent;
  refusedOf: (code: string, detail: string) => string;
  failedText: string;
  close: () => void;
}) {
  const [values, setValues] = useState<Values>(initial);
  const [sentValues, setSentValues] = useState<Values | null>(null);
  const note = useRef<HTMLDivElement>(null);
  const left = todo(values);
  const busy = outcome.state === "sending";
  const set = (name: string, v: string) => { if (!busy) setValues((old) => ({ ...old, [name]: v })); };
  useEffect(() => { if (sentValues && outcome.state !== "sending" && outcome.state !== "idle") note.current?.focus(); }, [outcome.state]);
  const onConfirm = () => {
    if (busy) return;
    // The confirm is aria-disabled while a field still needs something (PatternFly's isAriaDisabled takes no click); the status says what.
    if (left.length) return;
    setSentValues(values);
    send(values);
  };
  const ended = sentValues !== null && (outcome.state === "ok" || outcome.state === "refused");
  const done: RoundView["done"] = !ended || !sentValues ? null
    : outcome.state === "ok" ? { tone: "ok", ...doneOf(outcome.data, sentValues), actions: [{ label: "Close", onClick: close }] }
      : outcome.state === "refused" ? { tone: "bad", title: `${outcome.status} ${outcome.code} · not sent`, text: refusedOf(outcome.code, outcome.detail), body: problemBody(outcome), actions: [{ label: "Close", onClick: close }] }
        : null;
  const panel: RoundView = {
    title: text.title, lede: text.lede, danger: !!text.danger, rows: text.rows,
    fields: fieldsOf(text.prefix, specs, values, set, busy, new Set()),
    busy: null,
    note: sentValues && outcome.state === "error" ? { tone: "bad", title: "Not sent", text: `${outcome.cause} ${failedText}` }
      : null,
    list: [], body: null, alt: null,
    asking: done ? null : {
      check: null,
      confirm: { label: text.confirmLabel, locked: left.length > 0, loading: busy, onClick: onConfirm },
      keep: { label: text.keepLabel, onClick: close },
      status: left.length ? `Before ${text.confirmLabel}: ${left.map((p) => p.text).join(" ")}` : ""
    },
    done
  };
  return <RoundPanel prefix={text.prefix} panel={panel} noteRef={note} />;
}

/** A section's state while its read has no answer: the portal's words, which the mockup's model never needs. */
export type Gated = ReactNode;
