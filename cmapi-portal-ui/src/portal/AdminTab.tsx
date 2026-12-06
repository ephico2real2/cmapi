// The Admin tab on the API (story #26): the instance itself, its plugins, the reload of its rules, the auto-approval switch,
// the operations that run on it and the recent commits of cluster-configs. The words and the order are the mockup's
// (mockups/portal/Main.dc.html, isAdmin and adminView()); the cards are src/components/admin/AdminCards.tsx, which the demo
// build draws from the mockup's logic too. MOCKUP-CONTRACT.md, "Where the portal's Admin tab differs from the mockup", lists
// what differs, and why.
//
// Who sees what (the owner's decision 24, answer 4): the tab shows to everyone with clusters:read (PortalApp.tsx, TABS), and
// each card and each action is gated by its own permission, read from GET /api/v1/me. The API checks every call again.
//
// The workflow of one write, as the mockup's roundPanel():
//   1. Reload rules, Pause or Resume auto-approval, a template's chip (Start) and Cancel operation each open one confirmation
//      in its card, never window.confirm; a new one replaces the one open. The focus moves into it: to its first field, or to
//      the confirmation itself when it has none.
//   2. None of these calls has a dry run (each answers 400 dry-run-not-supported to one), so the confirmation says what the call
//      does, the call and its permission, and asks for what the call needs: a reason to pause or resume, the template's
//      parameters to start. The confirm button stays aria-disabled while a field it needs is empty, and the status line under
//      it says which.
//   3. The confirm sends one call, one at a time. A start carries an Idempotency-Key (crypto.randomUUID) that belongs to the
//      start: the same start sent again after a refusal or a lost answer keeps it, so the API starts it once; a changed one
//      gets a new one, and so does the same one confirmed again after the API answered it.
//   4. The answer is said in the confirmation's live region, present from its first render, and takes the focus: the API's
//      2xx with an excerpt of its body, or the problem as the API sent it. A lost answer keeps the question, so the same call
//      can be confirmed again. Close, Not now, Keep it running and Cancel give the focus back to the control that opened it.
import { Stack } from "@patternfly/react-core";
import { useEffect, useRef, useState } from "react";
import { useCatalog, useMe, usePlugins } from "../api/hooks";
import type { Outcome, Result } from "../api/hooks";
import { FINAL_PHASES as FINAL, problemBody, useAutoApproval, useCancelOperation, useGitLog, useIntegrations, useOperation, useOperations, useReload, useStartOperation, useSwitch, useVersion } from "../api/hooks/admin";
import type { Operation, OperationStart, OperationSummary, ReloadView, SwitchView } from "../api/hooks/admin";
import { PERMISSION } from "../api/permissions.generated";
import { AdminHead, GitLogCard, InstanceCards, OperationsCard, ReloadCard, SwitchCard } from "../components/admin/AdminCards";
import type { CardStatus, OfferView, RowView } from "../components/admin/AdminCards";
import type { RoundField, RoundPanelView } from "../components/admin/RoundPanel";
import { Pager, focusAfter, focusBack } from "../components/ui";
import { grantsIn } from "./access";
import { forbiddenText } from "./actions";
import { RELOADED, RESTART, TEMPLATES, instanceForbiddenText, orList, outputsText, paramsText, when } from "./admin";
import { rangeOf } from "./format";
import type { TabProps } from "./route";

const OPS = PERMISSION["POST /api/v1/operations"];
const RELOAD = PERMISSION["POST /api/v1/admin/reload"];
const PAUSE = PERMISSION["POST /api/v1/admin/auto-approval:pause"];
const GIT_LOG = PERMISSION["GET /api/v1/admin/git-log"];
const SWITCH = PERMISSION["GET /api/v1/admin/auto-approval"];
const TIERS = PERMISSION["GET /api/v1/tiers"];
const LIST_LIMIT = 25;

const J = (o: unknown): string => JSON.stringify(o, null, 2);
const excerpt = (status: number, o: unknown): string => `HTTP ${status} · application/json (excerpt)\n${J(o)}`;
const problemText = (status: number, body: Record<string, unknown>): string => `HTTP ${status} · application/problem+json\n${J(body)}`;

const RUN_TONE: Record<string, string> = { Running: "info", Succeeded: "ok", Failed: "bad", Error: "bad", Pending: "", Stopped: "" };
const STEP_TONE: Record<string, string> = { Succeeded: "ok", Running: "info", Waiting: "info", Pending: "", Failed: "bad", Error: "bad", Skipped: "", Stopped: "" };

/** The status of a card's read: loading, an error with Try again, or the permission that the API refused. */
function statusOf<T>(r: Result<T> & { reload: () => void }, words: { loading: string; error: string; forbidden: string }): CardStatus | null {
  if (r.state === "loading") return { kind: "loading", text: words.loading };
  if (r.state === "error") return { kind: "error", title: words.error, cause: r.cause, retry: r.reload };
  if (r.state === "forbidden") return { kind: "forbidden", title: words.forbidden, text: r.detail };
  return null;
}

/** The one confirmation open on the tab, as the mockup's `ract`: where it is, its fields, and the control that opened it. */
type Act =
  | { where: "reload" }
  | { where: "switch"; pause: boolean; reason: string }
  | { where: "start"; template: string; f: Record<string, string> }
  | { where: "cancel"; operationId: string };

const OPENER: Record<Act["where"], (act: Act) => string> = {
  reload: () => "ad-reload", switch: () => "ad-sw", start: (a) => `ad-start-${(a as { template: string }).template}`, cancel: () => "ad-cancel"
};

/** The answer of one write as the confirmation shows it, from the hook's outcome and the problem it kept. */
function answerOf<T>(o: Outcome<T>, error: unknown, ok: (data: T) => { title: string; text: string; body: string }, no: (status: number, code: string, detail: string, body: Record<string, unknown>) => string):
  { done: RoundPanelView["done"]; note: RoundPanelView["note"] } {
  if (o.state === "ok") return { done: { tone: "ok", ...ok(o.data), actions: [] }, note: null };
  const body = problemBody(error);
  if (body && (o.state === "refused" || o.state === "error")) {
    const status = Number(body.status ?? (o.state === "refused" ? o.status : 500));
    const code = String(body.code ?? o.code), detail = String(body.detail ?? "");
    return { done: { tone: "bad", title: `${status} ${code} · not sent`, text: no(status, code, detail, body), body: problemText(status, body), actions: [] }, note: null };
  }
  if (o.state === "error") return { done: null, note: { tone: "bad", title: "No answer", text: `${o.cause} Nothing is known to have changed: confirm again to send the same call.` } };
  return { done: null, note: null };
}

export function AdminTab({ config }: TabProps) {
  const me = useMe();
  const self = me.state === "ok" ? me.data : null;
  const held = (permission: string): boolean => !!self?.access.permissions.includes(permission);
  const why = (label: string, permission: string): string => (self ? `${label} needs ${permission}. The API answers ${forbiddenText(self, permission, "")}.` : "");

  const version = useVersion();
  const integrations = useIntegrations();
  const plugins = usePlugins();
  // A card the person may not read sends no call: the tab needs clusters:read only, and a site's own role may hold no more.
  const canSwitch = held(SWITCH);
  const sw = useAutoApproval(canSwitch);
  const canOps = held(OPS);
  const [cursor, setCursor] = useState<string | null>(null);
  const ops = useOperations({ limit: LIST_LIMIT, ...(cursor ? { cursor } : {}) }, canOps);
  const [picked, setPicked] = useState<string | null>(null);
  const list = ops.state === "ok" ? ops.data.items : [];
  const selected = list.find((o) => o.operationId === picked)?.operationId ?? picked ?? list[0]?.operationId ?? null;
  const op = useOperation(canOps ? selected : null);
  const gitLog = useGitLog(held(GIT_LOG));
  // The tiers name the start's hint only: read by a person who may start a run and may read them.
  const catalog = useCatalog(canOps && held(TIERS));

  const reload = useReload();
  const toggle = useSwitch();
  const start = useStartOperation();
  const cancel = useCancelOperation();
  const [act, setAct] = useState<Act | null>(null);
  // The answer of the last reload: each file's hash as this process reads it now (ReloadView.hashes).
  const [hashes, setHashes] = useState<ReloadView["hashes"] | null>(null);
  // The key of a start belongs to the start (its template and parameters): the same start sent again keeps it.
  const startKey = useRef<{ print: string; key: string } | null>(null);
  const note = useRef<HTMLDivElement>(null);
  // The writes whose call is in flight, from the click that sends each one to its answer. A write hook's "sending" reaches React
  // a task after the call, later on a loaded machine (TanStack Query notifies on a timer), and until then a field would take
  // keystrokes that the call did not send (#995). A flag set in the click's own handler is rendered before the next event
  // (react.dev: "React does not batch across multiple intentional events like clicks"), as ServiceAccountsCard.tsx does.
  const [inFlight, setInFlight] = useState<ReadonlySet<Act["where"]>>(() => new Set());
  const sendFrom = (where: Act["where"], call: () => Promise<unknown>) => {
    setInFlight((s) => new Set(s).add(where));
    void call().catch(() => undefined).finally(() => setInFlight((s) => { const left = new Set(s); left.delete(where); return left; }));
  };

  // Each write's outcome while its confirmation is open; the hooks are reset when another opens.
  const outcome = act?.where === "reload" ? reload : act?.where === "switch" ? toggle : act?.where === "start" ? start : act?.where === "cancel" ? cancel : null;
  const answered = outcome && outcome.state !== "idle" && outcome.state !== "sending" ? outcome.state : null;
  useEffect(() => { if (answered) note.current?.focus(); }, [answered]);

  const open = (next: Act, focus: string) => {
    for (const w of [reload, toggle, start, cancel]) w.reset();
    focusAfter(() => setAct(next), focus);
  };
  const close = () => {
    const was = act;
    focusBack(() => setAct(null), () => (was ? document.getElementById(OPENER[was.where](was)) : null), "ad-ops");
  };

  const instance = config.instance;
  const served = integrations.state === "ok" ? Object.keys(integrations.data.policy.environments) : config.environments;

  // This instance and Plugins: GET /api/v1/version, /admin/integrations and /admin/plugins.
  const versionView = (() => {
    const s = statusOf(version, { loading: "Loading this instance…", error: "This instance did not load.", forbidden: "Not shown" })
      ?? statusOf(integrations, { loading: "Loading this instance…", error: "This instance did not load.", forbidden: "Not shown: clusters:read is not granted" });
    if (s || version.state !== "ok" || integrations.state !== "ok") return s ?? { kind: "loading" as const, text: "Loading this instance…" };
    const v = version.data, i = integrations.data;
    const sync = i.syncSignal as { default?: string; pollInterval?: string };
    const modes = Object.entries(i.policy.environments).map(([e, m]) => `${e}: ${m}`).join(", ");
    return [
      { k: "API", v: `${v.version} · commit ${v.commit} · component ${v.component}` },
      { k: "Instance", v: `${instance} · serves ${served.join(", ")}` },
      { k: "Delivery", v: `${String((i.delivery as { mode?: string }).mode ?? "—")} by default · syncSignal ${sync.default ?? "—"}${sync.pollInterval ? ` every ${sync.pollInterval}` : ""}` },
      { k: "Operations engine", v: String((i.operations as { engine?: string }).engine ?? "—") },
      { k: "Events publisher", v: String((i.events as { publisher?: string }).publisher ?? "—") },
      { k: "Policy engine", v: i.policy.engine === "none" ? "none" : `${i.policy.engine} · ${modes}` },
      { k: "Clusters", v: Object.entries(i.clusters).map(([id, status]) => `${id} ${status}`).join(" · ") || "—" }
    ];
  })();
  const pluginRows: RowView[] | CardStatus = statusOf(plugins as Result<unknown> & { reload: () => void }, { loading: "Loading the plugins…", error: "The plugins did not load.", forbidden: "Not shown: clusters:read is not granted" })
    ?? (plugins.state === "ok" ? plugins.data.items.map((p) => ({
      key: p.name,
      cells: [{ t: p.name }, { t: p.version ?? "—" }, { t: p.core ? "core" : "plugin" },
        !p.enabled ? { t: "off", pill: true, tone: "warn" } : p.disabledEnvironments.length ? { t: `off in ${p.disabledEnvironments.join(", ")}`, pill: true, tone: "warn" } : { t: "on", pill: true, tone: "ok" }]
    })) : []);

  // Reload the rules: POST /api/v1/admin/reload, admin:reload.
  const reloadOffer: OfferView = { id: "ad-reload", label: "Reload rules", offered: held(RELOAD), why: why("Reload", RELOAD), start: () => open({ where: "reload" }, "ad-reload-h-panel") };
  const files: RowView[] = [...RELOADED.map((f) => [f, "reloads"]), ...RESTART.map((f) => [f, "needs a restart"])].map(([f, on]) => ({
    key: f, cells: [{ t: f }, { t: on }, { t: hashes ? (hashes[f] ?? "absent") : "—" }]
  }));
  useEffect(() => { if (reload.state === "ok") setHashes(reload.data.hashes); }, [reload.state]);

  // Auto-approval: GET /api/v1/admin/auto-approval (requests:read); :pause and :resume (approvals:pause), with a reason.
  const swData: SwitchView | null = sw.state === "ok" ? sw.data : null;
  const paused = !!swData?.paused;
  const swLabel = paused ? "Resume auto-approval" : "Pause auto-approval";
  const swOffer: OfferView = { id: "ad-sw", label: swLabel, offered: held(PAUSE), why: why(paused ? "Resume" : "Pause", PAUSE),
    start: () => open({ where: "switch", pause: !paused, reason: "" }, "ad-sw-reason") };

  // Operations: GET /api/v1/operations and /operations/{id}; POST /api/v1/operations and …/{id}:cancel (operations:run).
  const templates: OfferView[] = Object.entries(TEMPLATES).map(([t, def]) => {
    const lack = def.perms.filter((p) => !(def.instance ? self && grantsIn(self.access, p, "") : held(p)));
    const runAll = !def.instance || (self ? grantsIn(self.access, OPS, "") : false);
    const offered = lack.length === 0 && runAll;
    // The API checks operations:run first, then each permission of the template (routers/operations.py, start).
    const needs = [...(runAll ? [] : [`${OPS} in every environment`]), ...lack];
    const first = runAll ? lack[0] : OPS;
    return { id: `ad-start-${t}`, label: t, offered,
      why: !offered && self ? `${t} also needs ${needs.join(", ")}. The API answers ${instanceForbiddenText(self, first)}.` : "",
      start: () => open({ where: "start", template: t, f: Object.fromEntries(def.params.map((p) => [p, ""])) }, def.params.length ? `ad-start-${def.params[0]}` : "ad-start-h-panel") };
  });
  const opRows: RowView[] = list.map((o: OperationSummary) => {
    const on = o.operationId === selected;
    return { key: o.operationId, selected: on, cells: [{ t: o.operationId }, { t: o.template },
      { t: `${o.phase}${o.cancelRequestedAt ? " · cancel asked" : ""}`, pill: true, tone: RUN_TONE[o.phase] ?? "" },
      { t: o.startedBy }, { t: when(o.startedAt) }, { t: paramsText(o.parameters) },
      { t: on ? "Selected" : "Open", btn: true, aria: `${on ? "Selected: " : "Open "}${o.operationId}`, pick: () => { setPicked(o.operationId); if (act?.where === "cancel") setAct(null); } }] };
  });
  const detail: Operation | null = op.state === "ok" ? op.data : null;
  const steps = selected === null ? null : {
    title: `${selected} · ${detail?.template ?? list.find((o) => o.operationId === selected)?.template ?? ""}`,
    rows: statusOf(op, { loading: "Loading the steps…", error: "The steps did not load.", forbidden: "Not shown: operations:run is not granted here" })
      ?? (detail ? detail.steps.map((s, i) => ({ key: `${s.step}-${s.item}-${i}`, cells: [{ t: s.step }, { t: s.clusterId || "—" }, { t: s.item || "—" },
        { t: s.phase, pill: true, tone: STEP_TONE[s.phase] ?? "" }, { t: String(s.attempts) }, { t: s.lastError || "—" }, { t: outputsText(s.outputs) }] })) : [])
  };
  const canCancel = !!detail && !FINAL.has(detail.phase) && !detail.cancelRequestedAt;
  const page = ops.state === "ok" ? ops.data.page : null;

  // The confirmation that is open, as the mockup's roundPanel() builds it.
  const panel = ((): RoundPanelView | null => {
    if (!act) return null;
    const keep = (label: string) => ({ label, onClick: close });
    const closeOnly = [{ label: "Close", onClick: close }];
    if (act.where === "reload") {
      const a = answerOf(reload, reload.error, (d) => ({
        title: `200 OK · ${d.outcome}`,
        text: d.outcome === "reloaded"
          ? `${d.changed.join(", ")} changed and ${d.changed.length === 1 ? "is" : "are"} in place; the other files were unchanged. The other processes follow within ${d.othersWithinSeconds} s.`
          : "No file changed: the files are the running ones.",
        body: excerpt(200, { outcome: d.outcome, changed: d.changed, reloadedFiles: d.reloadedFiles, othersWithinSeconds: d.othersWithinSeconds })
      }), (_, code, detail, body) => (code === "reload-needs-restart" && Array.isArray(body.files)
        ? `Nothing changed: the running rules stay. Restart the pods to take ${(body.files as string[]).join(", ")}.`
        : code === "config-invalid" ? "Nothing changed: the running rules stay." : detail));
      return { danger: false, title: `Reload the ${instance} instance's rules?`,
        lede: "cmapi reads its config files again, checks them all together as the start does, and puts the new rules in place in the process that answers. The other processes follow within 30 seconds. A request being planned keeps the rules it started with.",
        rows: [{ k: "Call", v: "POST /api/v1/admin/reload" }, { k: "Permission", v: "admin:reload (cmapi-admin)" }, { k: "Reloads", v: `${RELOADED.join(", ")}, and renders the Kyverno bundle again` }, { k: "Needs a restart", v: RESTART.join(", ") }],
        asking: a.done ? null : { fields: [], check: null, confirm: { label: "Reload rules", locked: false, loading: inFlight.has("reload"), onClick: () => sendFrom("reload", reload.reload) }, keep: keep("Not now"), status: "" },
        note: a.note, list: [], body: null, done: a.done && { ...a.done, actions: closeOnly } };
    }
    if (act.where === "switch") {
      const pausing = act.pause, reason = act.reason.trim();
      const todo = reason ? [] : ["Reason: say why."];
      const a = answerOf(toggle, toggle.error, (d) => ({
        title: `200 OK · ${d.paused ? "paused" : "running"}`, text: d.paused ? "Auto-approval is paused. Every new request waits for its approvers." : "Auto-approval runs again.",
        body: excerpt(200, d)
      }), (_, code, detail) => (code === "rate-limited" ? "Nothing changed. Try again after the wait." : detail));
      const sending = inFlight.has("switch");
      const field: RoundField = { id: "ad-sw-reason", hintId: "ad-sw-reason-hint", label: "Reason (required)", value: act.reason, readOnly: sending,
        hint: `Stored with who ${pausing ? "paused" : "resumed"} it, and shown on this card, for example an incident number.`,
        onChange: (value) => { if (!sending) setAct({ ...act, reason: value }); } };
      const label = pausing ? "Pause auto-approval" : "Resume auto-approval";
      return { danger: pausing, title: `${pausing ? "Pause" : "Resume"} auto-approval on ${instance}?`,
        lede: pausing ? "From now every request waits for a person, whatever approval-rules.yaml says, until someone resumes it. It takes effect at once, with no pull request, and overrides Git." : "The auto-approval policies of approval-rules.yaml apply again to new plans.",
        rows: [{ k: "Call", v: `POST /api/v1/admin/auto-approval:${pausing ? "pause" : "resume"}` }, { k: "Permission", v: "approvals:pause (cmapi-admin)" }],
        asking: a.done ? null : { fields: [field], check: null, confirm: { label, locked: todo.length > 0, loading: sending, onClick: () => { if (!todo.length) sendFrom("switch", () => toggle.send(pausing, reason)); } },
          keep: keep("Not now"), status: todo.length ? `Before ${label}: ${todo.join(" ")}` : "" },
        note: a.note, list: [], body: null, done: a.done && { ...a.done, actions: closeOnly } };
    }
    if (act.where === "start") {
      const def = TEMPLATES[act.template];
      const todo = def.params.filter((p) => !(act.f[p] ?? "").trim()).map((p) => `${p}: required.`);
      const body: OperationStart = { template: act.template, parameters: Object.fromEntries(def.params.map((p) => [p, p === "environments"
        ? (act.f[p] ?? "").split(",").map((e) => e.trim()).filter(Boolean) : (act.f[p] ?? "").trim()])) };
      const a = answerOf(start, start.error, (d) => ({
        title: `202 Accepted · ${d.operationId} · ${d.phase}`, text: "Its steps show below as they run.",
        body: excerpt(202, { operationId: d.operationId, template: d.template, phase: d.phase, engine: d.engine, parameters: d.parameters })
      }), (_, code, detail) => (code === "operations-engine-unavailable" ? "Nothing was started. Requests are not affected." : detail));
      const sending = inFlight.has("start");
      // The catalog's named tiers: the custom tier has no values of the catalog to render again.
      const tiers = catalog.state === "ok" ? [...new Set(Object.values(catalog.data.environments).flatMap((e) => ((e as { tiers?: { name: string; custom?: boolean }[] }).tiers ?? []).filter((t) => !t.custom).map((t) => t.name)))] : [];
      const hints: Record<string, string> = { tier: tiers.length ? orList(tiers) : "a tier of GET /api/v1/tiers", environments: `comma-separated, of ${served.join(", ")}`,
        "cluster-id": "an imported cluster: the ID that its import Secret's cmapi.net/cluster-id names" };
      const send = () => {
        if (todo.length) return;
        const print = JSON.stringify(body);
        if (startKey.current?.print !== print) startKey.current = { print, key: crypto.randomUUID() };
        // An answered start used its key up: the API keeps it for as long as the run is kept, so the same template and
        // parameters confirmed again must be a new run with a new key, never a replay of the one that ended (start_key: "A new
        // random value for each new operation"). A refusal or a lost answer keeps the key, for the same start sent again.
        const key = startKey.current.key;
        sendFrom("start", () => start.start(body, key).then((d) => { startKey.current = null; setPicked(d.operationId); }));
      };
      return { danger: false, title: `Start ${act.template}`, lede: `${def.lede} The run's steps that change a namespace open ordinary requests, which you cannot approve.`,
        rows: [{ k: "Call", v: "POST /api/v1/operations · Idempotency-Key" }, { k: "Permission", v: `${OPS}${def.perms.map((p) => ` and ${p} (cmapi-admin)`).join("")}` }],
        asking: a.done ? null : {
          fields: def.params.map((p) => ({ id: `ad-start-${p}`, hintId: `ad-start-${p}-hint`, label: `${p} (required)`, hint: hints[p] ?? "", value: act.f[p] ?? "", readOnly: sending,
            onChange: (value: string) => { if (!sending) setAct({ ...act, f: { ...act.f, [p]: value } }); } })),
          check: null, confirm: { label: "Start the operation", locked: todo.length > 0, loading: sending, onClick: send }, keep: keep("Cancel"),
          status: todo.length ? `Before Start the operation: ${todo.join(" ")}` : "" },
        note: a.note, list: [], body: null, done: a.done && { ...a.done, actions: closeOnly } };
    }
    const id = act.operationId;
    const a = answerOf(cancel, cancel.error, (d) => ({
      title: "200 OK · cancel asked", text: "The run stops after its current step; its phase becomes Stopped.",
      body: excerpt(200, { operationId: d.operationId, phase: d.phase, cancelRequestedAt: d.cancelRequestedAt, cancelRequestedBy: d.cancelRequestedBy })
    }), (_, code, detail) => (code === "invalid-transition" ? "It finished before the call: there is nothing to cancel." : detail));
    return { danger: true, title: `Cancel ${id}?`, lede: "The run stops after the step it is on. Requests that it opened stay as they are: cancel each one on the Requests tab if it should not go on.",
      rows: [{ k: "Call", v: `POST /api/v1/operations/${id}:cancel` }, { k: "Permission", v: OPS }],
      asking: a.done ? null : { fields: [], check: null, confirm: { label: "Cancel operation", locked: false, loading: inFlight.has("cancel"), onClick: () => sendFrom("cancel", () => cancel.cancel(id)) },
        keep: keep("Keep it running"), status: "" },
      note: a.note, list: [], body: null, done: a.done && { ...a.done, actions: closeOnly } };
  })();

  const at = act?.where ?? null;
  const opsForbidden = self && !canOps ? `Operations need ${OPS}, which ${self.username}'s roles do not grant (${self.roles.join(", ")}). cmapi-operator and cmapi-admin hold it.` : null;
  return (
    <Stack hasGutter>
      <AdminHead instance={instance} />
      <InstanceCards version={versionView} plugins={pluginRows} />
      <ReloadCard view={{ files, offer: reloadOffer, panel: at === "reload" ? panel : null }} noteRef={note} />
      <SwitchCard
        view={(self && !canSwitch ? { kind: "forbidden" as const, title: `Not shown: ${SWITCH} is not granted`,
          text: `The switch needs ${SWITCH}, which ${self.username}'s roles do not grant (${self.roles.join(", ")}).` } : null) ?? statusOf(sw, { loading: "Loading the auto-approval switch…", error: "The auto-approval switch did not load.", forbidden: "Not shown: requests:read is not granted" }) ?? {
          tone: paused ? "warn" : "ok", state: paused ? "paused" : "running",
          text: paused ? `Paused by ${swData?.setBy ?? "—"} at ${when(swData?.setAt)}: ${swData?.reason ?? "—"}. Every request waits for a person.`
            : swData?.setAt ? `Resumed by ${swData.setBy ?? "—"} at ${when(swData.setAt)}: ${swData.reason ?? "—"}.` : "Running: approval-rules.yaml's auto-approval policies apply.",
          offer: swOffer, panel: at === "switch" ? panel : null
        }}
        noteRef={note}
      />
      <OperationsCard
        forbidden={opsForbidden}
        noteRef={note}
        view={canOps ? {
          templates,
          startPanel: at === "start" ? panel : null,
          rows: statusOf(ops, { loading: "Loading the operations…", error: "The operations did not load.", forbidden: "Not shown: operations:run is not granted" }) ?? opRows,
          pager: page && (page.nextCursor || page.prevCursor)
            ? <Pager range={rangeOf(page)} busy={ops.state === "ok" && ops.refreshing} prevDis={!page.prevCursor} nextDis={!page.nextCursor}
              prev={() => setCursor(page.prevCursor)} next={() => setCursor(page.nextCursor)} />
            : undefined,
          none: ops.state === "ok" && list.length === 0,
          steps,
          cancel: canCancel ? { id: "ad-cancel", label: "Cancel operation", offered: true, why: "", start: () => open({ where: "cancel", operationId: detail!.operationId }, "ad-cancel-h-panel") } : null,
          cancelPanel: at === "cancel" ? panel : null
        } : null}
      />
      <GitLogCard view={!held(GIT_LOG) ? "forbidden"
        : statusOf(gitLog, { loading: "Loading the commit log…", error: "The commit log did not load.", forbidden: "Not shown: the commit log needs reports:read (cmapi-operator, cmapi-admin)." }) ?? (gitLog.state === "ok" ? gitLog.data.log : [])} />
    </Stack>
  );
}
